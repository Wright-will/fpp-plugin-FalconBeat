"""Upstream issue #2: on FPP 10 the media position stays 0 until fppd's
audio sink has really started (1.2-1.8 s after the media callback on a
BeagleBone). Devices must not anchor to that 0, must end up aligned with
fppd's real audio start, and the learned latency must survive a restart.

"ahead" = how much earlier than fppd's audio a phone has position 0 of
the track (ms; >0 = phone early). Numbers are simulated, not hardware.

Run: python -m unittest discover -s tests -v
Set FALCONBEAT_TEST_REPORT=1 to print a per-track table.
"""

import os
import time
import unittest

from harness import Devices, Sim, fb

REPORT = bool(os.environ.get("FALCONBEAT_TEST_REPORT"))
MAIN = "2024 - Main"
TOL_MS = 50          # final alignment after any correction
LEARNED_TOL_MS = 120  # first PLAY, once latencies are learned (= VERIFY_ERR_S)


def report(title, rows):
    if not REPORT:
        return
    print("\n" + title)
    print("  %-14s %8s %12s %10s %12s" % ("track", "lag s", "first PLAY",
                                         "final", "corrections"))
    for r in rows:
        print("  %-14s %8.2f %10.0fms %8.0fms %12d" % r)


def first_play_ahead_ms(dev, name, audio_start, off=0.0):
    p = dev.plays_for(name)[0]
    return (audio_start + off - (p["exec_local"] - p["pos"])) * 1000.0


def play_single(sim, name, lag, settle=None):
    t_cb, ok = sim.media(name, lag=lag)
    time.sleep(settle if settle is not None else lag + 1.2)
    return t_cb + lag


class SingleStartTests(unittest.TestCase):

    def test_first_track_position_held_at_zero(self):
        """Sequence started on its own, fppd silent for 1.6 s."""
        with Sim() as sim:
            audio = play_single(sim, "Song.mp3", lag=1.6)
            dev = Devices(sim.log)
            ahead = dev.ahead_ms("Song.mp3", audio)
            report("single start, lag 1.6 s",
                   [("Song.mp3", 1.6,
                     first_play_ahead_ms(dev, "Song.mp3", audio), ahead,
                     dev.audible_corrections("Song.mp3"))])
            self.assertLess(abs(ahead), TOL_MS,
                            "devices %+.0f ms vs fppd" % ahead)
            # Unlearned first start: at most one correction, sent after
            # fppd's clock was running (never against a 0 reading).
            plays = dev.plays_for("Song.mp3")
            self.assertLessEqual(len(plays), 2)
            for p in plays[1:]:
                self.assertGreater(p["t"], audio,
                                   "corrective PLAY sent before fppd's "
                                   "audio had started")
            # the latency was learned and persisted
            self.assertGreater(sim.daemon._start_lag["first"], 1.0)
            self.assertTrue(os.path.exists(sim.daemon.TIMING_PATH))

    def test_sync_offset_positive_adds_listener_delay(self):
        with Sim(settings={"syncOffsetMs": "250"}) as sim:
            audio = play_single(sim, "Song.mp3", lag=1.3)
            dev = Devices(sim.log)
            # devices should sit 250 ms LATER than fppd
            ahead = dev.ahead_ms("Song.mp3", audio, offset_s=0.25)
            self.assertLess(abs(ahead), TOL_MS,
                            "offset not honored: %+.0f ms" % ahead)
            self.assertEqual(sim.daemon._extra_gap,
                             sim.daemon.PREP_DELAY_S,
                             "a deliberate offset must not be learned")

    def test_restart_uses_persisted_latency(self):
        """After learning, a daemon restart (FPP reboot) starts the first
        song without an audible correction."""
        with Sim() as sim:
            play_single(sim, "Song.mp3", lag=1.5)
            learned = dict(sim.daemon._start_lag)
        with Sim(keep_data=True) as sim:
            self.assertAlmostEqual(sim.daemon._start_lag["first"],
                                   learned["first"], places=2)
            audio = play_single(sim, "Other.mp3", lag=1.55)
            dev = Devices(sim.log)
            ahead = dev.ahead_ms("Other.mp3", audio)
            self.assertEqual(dev.audible_corrections("Other.mp3"), 0)
            self.assertLess(abs(ahead), LEARNED_TOL_MS)

    def test_corrupt_timing_file_ignored(self):
        with Sim() as sim:
            pass
        with open(fb.FalconBeatDaemon.TIMING_PATH, "w") as f:
            f.write('{"version": 1, "startLag": {"first": 99}, '
                    '"extraGap": -3, "gapMeasured": true}')
        with Sim(keep_data=True) as sim:
            d = sim.daemon
            self.assertEqual(d._start_lag["first"], d.PREP_DELAY_S)
            self.assertFalse(d._gap_measured)


class PlaylistLoopTests(unittest.TestCase):
    """A playlist driven like fppd does: each entry ends when its media
    position reaches its duration; the next callback fires ~20 ms later
    and its audio starts `lag` after that. The reconciler runs (scaled
    down) so pre-scheduling and gap learning are exercised too."""

    DUR = 5.0
    # first track opens the output stream (slow), handoffs vary per song
    LAGS = [1.7, 1.30, 1.38, 1.25, 1.33, 1.28]

    def run_loop(self, sim, tracks, lags, extra=None):
        sim.daemon.PRE_SCHEDULE_AHEAD_S = 2.5
        starts = {}
        t_cb = None
        for i, name in enumerate(tracks):
            if extra and i in extra:
                name = extra[i]
            if t_cb is None:
                t_cb = sim.media_async(name, lag=lags[i])
            else:
                t_cb = sim.media_async(name, lag=lags[i], t_cb=boundary
                                       + 0.02)
            starts[name] = t_cb + lags[i]
            boundary = starts[name] + sim.fpp.durations[name]
            # hold until just before this entry's next callback
            time.sleep(max(0.0, boundary + 0.02 - time.time()))
        time.sleep(1.5)  # let the last verify pass run
        sim.fpp.stop()
        return starts

    def test_loop_aligns_after_first_handoff(self):
        tracks = ["S%d.mp3" % i for i in range(len(self.LAGS))]
        with Sim(reconcile=True) as sim:
            sim.playlist(MAIN, tracks)
            for t in tracks:
                sim.fpp.durations[t] = self.DUR
            sim.playlist_start(MAIN)
            starts = self.run_loop(sim, tracks, self.LAGS)
            dev = Devices(sim.log)
            rows = []
            for i, name in enumerate(tracks):
                rows.append((name, self.LAGS[i],
                             first_play_ahead_ms(dev, name, starts[name]),
                             dev.ahead_ms(name, starts[name]),
                             dev.audible_corrections(name)))
            report("playlist loop", rows)
            for name, _lag, first, final, corr in rows:
                # corrected starts land on fppd's running clock; the rest
                # are left alone only when inside the verify tolerance
                tol = TOL_MS if corr else LEARNED_TOL_MS
                self.assertLess(abs(final), tol,
                                "%s final %+.0f ms" % (name, final))
            # after the first measured handoff: no audible corrections and
            # the first PLAY already lands within the verify tolerance
            for name, _lag, first, final, corr in rows[2:]:
                self.assertEqual(corr, 0, "%s corrected audibly" % name)
                self.assertLess(abs(first), LEARNED_TOL_MS,
                                "%s first PLAY %+.0f ms" % (name, first))
            self.assertTrue(sim.daemon._gap_measured)

    def test_remote_falcon_request_mid_playlist(self):
        tracks = ["S%d.mp3" % i for i in range(4)]
        lags = [1.6, 1.3, 1.35, 1.3]
        with Sim(reconcile=True) as sim:
            sim.playlist(MAIN, tracks)
            for t in tracks + ["Request.mp3"]:
                sim.fpp.durations[t] = self.DUR
            sim.playlist_start(MAIN)
            # entry 2 is replaced by a viewer request from 'Falcon'
            starts = self.run_loop(sim, tracks, lags,
                                   extra={2: "Request.mp3"})
            dev = Devices(sim.log)
            self.assertTrue(dev.plays_for("Request.mp3"))
            ahead = dev.ahead_ms("Request.mp3", starts["Request.mp3"])
            self.assertLess(abs(ahead), LEARNED_TOL_MS,
                            "request %+.0f ms" % ahead)
            regs = [e for e in sim.log.of("REGISTER")
                    if e["name"] == "Request.mp3"]
            self.assertTrue(regs and all(r["file_present"] for r in regs))


if __name__ == "__main__":
    unittest.main()
