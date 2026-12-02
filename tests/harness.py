"""Simulated FPP + FalconBeat server for exercising falconbeatd.py offline.

Stdlib only; runs on Windows, macOS and Linux (and on FPP's own python3).
Nothing here touches the network: the daemon's HTTP helper, session class
and FPP API helpers are swapped for in-process fakes that record what the
daemon did, in order, into one shared event log.

  FakeFpp     — fppd status API. A track's media callback happens at t_cb;
                its audio (and milliseconds_elapsed) only starts advancing
                at t_cb + lag, the way FPP 10's GStreamer/PipeWire sink
                reports position 0 until it has really started.
  FakeIngest  — ingest + edge HTTP: PUT/DELETE /media/*, PUT /config/*,
                POST /upload/complete. Tracks which files exist so a
                registration of a deleted file is detectable.
  FakeSession — the admin WS: records PLAY/PAUSE (with execute instants)
                and DELETE_AUDIO_SOURCES; echoes executeAtServerTime as
                honored. Server clock == local clock (offset 0).

Device model (Devices): from the recorded PLAYs, where would a listener's
phone have position 0 of each track? Compared against FakeFpp's real
audio start, that gives "devices ahead of fppd" in ms, plus how many
corrective PLAYs landed after a track was already sounding (audible).
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# falconbeatd reads MEDIADIR at import time — point it at a scratch tree
# before importing so state/settings/logs never land anywhere real.
_TMP = tempfile.mkdtemp(prefix="falconbeat-test-")
os.environ["MEDIADIR"] = _TMP
for sub in ("config", "logs", "music", "videos", "plugindata"):
    os.makedirs(os.path.join(_TMP, sub), exist_ok=True)

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import falconbeatd as fb  # noqa: E402
import logging  # noqa: E402

# Daemon log goes to a file (path printed by run_tests.py), not the
# unittest output. Set FALCONBEAT_TEST_LOG=1 to also echo it to stderr.
LOG_PATH = os.path.join(_TMP, "logs", "falconbeatd-test.log")
_h = logging.FileHandler(LOG_PATH)
_h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logging.getLogger().addHandler(_h)
logging.getLogger().setLevel(logging.INFO)
if os.environ.get("FALCONBEAT_TEST_LOG"):
    logging.getLogger().addHandler(logging.StreamHandler())


class EventLog(object):
    def __init__(self):
        self._lock = threading.Lock()
        self.items = []

    def add(self, kind, **kw):
        kw["kind"] = kind
        kw["t"] = time.time()
        with self._lock:
            self.items.append(kw)

    def of(self, *kinds):
        with self._lock:
            return [e for e in self.items if e["kind"] in kinds]

    def kinds(self, name=None):
        """Compact ['PUT a.mp3', 'REGISTER a.mp3', ...] view."""
        out = []
        with self._lock:
            for e in self.items:
                n = e.get("name")
                if name is not None and n != name:
                    continue
                if e["kind"] in ("PUT", "DELETE", "REGISTER", "ROOM_DELETE",
                                 "PLAY", "PAUSE"):
                    out.append("%s %s" % (e["kind"], n))
        return out


def _name_of(url):
    return urllib.parse.unquote(url.rsplit("/", 1)[-1])


class FakeIngest(object):
    def __init__(self, log, put_delay=0.0):
        self.log = log
        self.files = set()
        self.sizes = {}         # name -> stored byte count (for HEAD)
        self.put_delay = put_delay
        self.configs = {}

    def http_head(self, url, timeout=5):
        name = urllib.parse.unquote(
            urllib.parse.urlsplit(url).path[len("/media/"):])
        self.log.add("HEAD", name=name)
        if name in self.files:
            return 200, self.sizes.get(name)
        return 404, None

    def http_request(self, method, url, body=None, headers=None, timeout=15):
        path = urllib.parse.urlsplit(url).path
        auth = (headers or {}).get("Authorization", "")
        assert auth.startswith("Bearer "), "write without Bearer: %s" % url
        if path.startswith("/media/") and method == "PUT":
            name = urllib.parse.unquote(path[len("/media/"):])
            t0 = time.time()
            size = 0
            if hasattr(body, "read"):
                while True:  # stream it like http.client does
                    chunk = body.read(8192)
                    if not chunk:
                        break
                    size += len(chunk)
            if self.put_delay:
                time.sleep(self.put_delay)
            self.files.add(name)
            self.sizes[name] = size
            self.log.add("PUT", name=name, size=size, started=t0)
            return 200, json.dumps({"stored": name}).encode()
        if path.startswith("/media/") and method == "DELETE":
            name = urllib.parse.unquote(path[len("/media/"):])
            self.files.discard(name)
            self.log.add("DELETE", name=name)
            return 200, b"{}"
        if path.startswith("/config/") and method == "PUT":
            self.configs[path[len("/config/"):]] = json.loads(body)
            return 200, b"{}"
        if path == "/upload/complete" and method == "POST":
            doc = json.loads(body)
            name = _name_of(doc["publicUrl"])
            self.log.add("REGISTER", name=name,
                         file_present=name in self.files)
            return 200, b"{}"
        return 404, b"not found"


class FakeFpp(object):
    """fppd status. start_track() models a media callback at t_cb whose
    audio becomes audible (position starts counting) lag seconds later."""

    def __init__(self):
        self.status_name = "idle"
        self.song = ""
        self.sequence = ""
        self.t_cb = None
        self.audio_start = None
        self.durations = {}      # media name -> seconds
        self.playlists = {}      # name -> playlist JSON (FPP API shape)
        self.lock = threading.Lock()

    def start_track(self, name, lag, t_cb=None):
        with self.lock:
            self.t_cb = time.time() if t_cb is None else t_cb
            self.audio_start = self.t_cb + lag
            self.song = name
            self.sequence = os.path.splitext(name)[0] + ".fseq"
            self.status_name = "playing"
        return self.t_cb

    def stop(self):
        with self.lock:
            self.status_name = "idle"
            self.song = ""
            self.sequence = ""

    def position(self):
        with self.lock:
            if self.status_name != "playing" or self.audio_start is None:
                return 0.0
            return max(0.0, time.time() - self.audio_start)

    def status(self):
        pos = self.position()
        with self.lock:
            return {
                "status_name": self.status_name,
                "status": 1 if self.status_name == "playing" else 0,
                "current_song": self.song,
                "current_sequence": self.sequence,
                "milliseconds_elapsed": int(pos * 1000),
                "seconds_played": int(pos),
                "current_playlist": {"playlist": ""},
            }

    def media_duration(self, name):
        return self.durations.get(name)

    def playlist_entries(self, name):
        pl = self.playlists.get(name)
        return fb.playlist_entries(pl) if pl else []


def make_session_class(log, ingest):
    class FakeSession(fb.FalconBeatSession):
        def connect(self):
            self.http_base = self.cfg["httpBase"]
            self._closed.clear()
            self._connected.set()

        def close(self):
            self._closed.set()
            self._connected.clear()

        def _http(self, method, url, body=None, headers=None, timeout=15):
            return ingest.http_request(method, url, body, headers, timeout)

        def _send(self, obj):
            if obj.get("type") == "DELETE_AUDIO_SOURCES":
                for u in obj.get("urls", []):
                    log.add("ROOM_DELETE", name=_name_of(u), url=u)
            else:
                log.add("WS", msg=obj)

        def send_command(self, request, timeout=8.0):
            exec_ms = request.get("executeAtServerTime")
            if exec_ms is None:
                exec_ms = self.server_now_ms() + \
                    self.expected_delay_s() * 1000.0
            name = _name_of(request["audioSource"])
            log.add(request["type"], name=name,
                    url=request["audioSource"],
                    pos=request["trackTimeSeconds"],
                    exec_local=exec_ms / 1000.0,
                    file_present=name in ingest.files)
            return {"type": "SCHEDULED_ACTION",
                    "serverTimeToExecute": exec_ms,
                    "scheduledAction": dict(request)}

    return FakeSession


class Sim(object):
    """One daemon wired to fakes. Use as a context manager."""

    def __init__(self, put_delay=0.0, settings=None, reconcile=False,
                 fast=True, keep_data=False):
        self.log = EventLog()
        self.ingest = FakeIngest(self.log, put_delay=put_delay)
        self.fpp = FakeFpp()
        self.settings = {
            "enabled": "1", "serverAddr": "fake-edge:8000",
            "falconbeatToken": "test-token-not-real",
        }
        self.settings.update(settings or {})
        self.reconcile = reconcile
        self.fast = fast
        self.keep_data = keep_data  # True: simulate a daemon restart
        self._saved = {}
        self.absent = set()  # media names with no local file (streams etc.)

    # -- wiring -----------------------------------------------------------
    def _patch(self, name, value):
        self._saved[name] = getattr(fb, name)
        setattr(fb, name, value)

    def __enter__(self):
        # fresh plugindata per sim (status.json, persisted timing, ...)
        if not self.keep_data:
            shutil.rmtree(fb.DATADIR, ignore_errors=True)
        os.makedirs(fb.DATADIR, exist_ok=True)
        with open(fb.SETTINGS_PATH, "w") as f:
            for k, v in self.settings.items():
                f.write('%s = "%s"\n' % (k, v))
        fb._settings_cache.clear()
        self._patch("http_request", self.ingest.http_request)
        self._patch("FalconBeatSession",
                    make_session_class(self.log, self.ingest))
        self._patch("fpp_status", self.fpp.status)
        self._patch("fpp_system_info", lambda: {})
        self._patch("http_head", self.ingest.http_head)
        self._patch("fpp_media_duration_seconds", self.fpp.media_duration)
        self._patch("fpp_sequence_duration_seconds", lambda n: None)
        self._patch("fpp_playlist_entries", self.fpp.playlist_entries)
        self._patch("find_media_file", self._find_media_file)
        self.daemon = fb.FalconBeatDaemon()
        if self.fast:
            self.daemon.RECONCILE_PERIOD_S = 0.1
            # Scaled-down lookahead delay (real: 5 s into the track).
            self.daemon.PUSH_AHEAD_DELAY_S = 0.1
        if self.reconcile:
            threading.Thread(target=self.daemon._reconcile_loop,
                             daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.daemon._shutdown.set()
        self.daemon._tick.set()
        time.sleep(0.05)
        for name, value in self._saved.items():
            setattr(fb, name, value)
        return False

    def write_media(self, name, size=64, sub="music"):
        """Create/replace a local media file (a new size = a new version;
        the mtime moves too)."""
        path = os.path.join(fb.MEDIADIR, sub, name)
        with open(path, "wb") as f:
            f.write(b"x" * size)
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1000000))
        return path

    def mirror_now(self):
        """Run one mirror check synchronously (the daemon's thread would
        do this on start / playlist start / every 15 min)."""
        cfg = fb.load_settings()
        self.daemon.cfg = cfg
        self.daemon._mirror_sync(cfg)
        return self.daemon._mirror_status

    def _find_media_file(self, name):
        if not name or os.path.basename(name) != name or name in self.absent:
            return None, None
        path = os.path.join(fb.MEDIADIR, "music", name)
        if not os.path.exists(path):
            with open(path, "wb") as f:
                f.write(b"\0" * 64)
        return path, "music"

    # -- driving events (what callbacks.py would forward) -----------------
    def playlist(self, name, media, repeat=False):
        self.fpp.playlists[name] = {
            "name": name,
            "mainPlaylist": [{"type": "both", "mediaName": m,
                              "sequenceName": os.path.splitext(m)[0]
                              + ".fseq"} for m in media],
        }
        for m in media:
            self.fpp.durations.setdefault(m, 10.0)

    def playlist_start(self, name, repeat=False):
        # fppd reports "playing" from the moment a playlist starts; an idle
        # status here would make the reconciler tear the playlist down.
        with self.fpp.lock:
            self.fpp.status_name = "playing"
        return self.daemon.handle_event({
            "cb_type": "playlist",
            "data": {"Action": "start", "name": name,
                     "repeat": 1 if repeat else 0, "loopCount": 0,
                     "loop": 0},
        })

    def media(self, name, lag=0.0, t_cb=None):
        """fppd starts `name`: callback now, audio audible `lag` s later.
        Returns once the daemon has handled the event (the real callback
        is fire-and-forget; fppd keeps going regardless)."""
        t_cb = self.fpp.start_track(name, lag, t_cb)
        self.fpp.durations.setdefault(name, 10.0)
        ok = self.daemon.handle_event({
            "cb_type": "media", "ts": t_cb,
            "data": {"type": "both", "Media": name,
                     "Sequence": os.path.splitext(name)[0] + ".fseq"},
        })
        return t_cb, ok

    def sequence_only(self, seq):
        """fppd starts a sequence with no audio (an animation, or a
        script/stream entry): status playing, no current_song."""
        with self.fpp.lock:
            self.fpp.status_name = "playing"
            self.fpp.song = ""
            self.fpp.sequence = seq
            self.fpp.t_cb = time.time()
            self.fpp.audio_start = self.fpp.t_cb
        return self.daemon.handle_event({
            "cb_type": "media", "ts": self.fpp.t_cb,
            "data": {"type": "sequence", "Sequence": seq, "Media": ""},
        })

    def media_async(self, name, lag=0.0, t_cb=None):
        """Like media(), but returns at once — fppd never waits for the
        plugin, so a playlist driver must not either."""
        t_cb = self.fpp.start_track(name, lag, t_cb)
        self.fpp.durations.setdefault(name, 10.0)
        threading.Thread(target=self.daemon.handle_event, args=({
            "cb_type": "media", "ts": t_cb,
            "data": {"type": "both", "Media": name,
                     "Sequence": os.path.splitext(name)[0] + ".fseq"},
        },), daemon=True).start()
        return t_cb

    def wait_idle(self, seconds):
        time.sleep(seconds)

    def stop(self):
        self.fpp.stop()
        return self.daemon.handle_event({
            "cb_type": "playlist", "data": {"Action": "stop"}})


class Devices(object):
    """Where a listener's phone has each track's position 0 (local clock),
    from the PLAYs the daemon sent. Later PLAYs supersede earlier ones the
    way the web client's startPlayback() does."""

    def __init__(self, log):
        self.plays = log.of("PLAY")

    def plays_for(self, name):
        return [p for p in self.plays if p["name"] == name]

    def final_pos0(self, name):
        ps = self.plays_for(name)
        if not ps:
            return None
        p = ps[-1]
        return p["exec_local"] - p["pos"]

    def audible_corrections(self, name):
        """PLAYs for name sent after an earlier PLAY for it had already
        started sounding — each one is a jump a listener can hear."""
        ps = self.plays_for(name)
        if not ps:
            return 0
        first_exec = ps[0]["exec_local"]
        n = 0
        for p in ps[1:]:
            if p["t"] > first_exec:
                n += 1
        return n

    def ahead_ms(self, name, audio_start, offset_s=0.0):
        """>0: devices ahead of (earlier than) fppd's audio. Sync Offset
        semantics: positive offset_s should put devices offset_s later."""
        p0 = self.final_pos0(name)
        if p0 is None:
            return None
        return (audio_start + offset_s - p0) * 1000.0
