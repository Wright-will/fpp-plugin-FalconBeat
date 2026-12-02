# fpp-plugin-FalconBeat

FPP plugin: mirrors show audio to visitors' devices via a self-hosted
FalconBeat server. Sibling project `../FalconBeat-Server` holds the server, ingest
service and `bridge/` — the canonical protocol reference this plugin
replicates in Python (stdlib only, zero deps — FPP images ship python3 and
pip installs are system-wide across plugins).

## Layout

- `callbacks.py` — fppd entry point, keep it FAST (fppd waitpid()s on it)
- `falconbeatd.py` — the daemon: MiniWS client + FalconBeat session + control socket
- `js/qrcode.js` — vendored qrcode-generator (MIT © Kazuhiko Arase) for the
  signage QR on the config page; FPP auto-includes plugin `js/` files on
  every plugin page, exposing the global `qrcode`
- `settings.json` — declarative field/group schema FPP renders natively
  (PrintSettingGroup, per-field AJAX save, uiLevel-gated groups:
  0 Basic / 1 Advanced / 3 Developer)
- `content.php` / `status.php` / `about.php` + `menu.inc` — FPP UI
- `scripts/{fpp_install,fpp_uninstall,postStart,preStop}.sh` — lifecycle
- `pluginInfo.json` — strict JSON (no comments); `repoName` must equal the
  GitHub repo name. URLs point at `github.com/GraphicHealer/fpp-plugin-FalconBeat`.

## FPP callback contract (verified in fpp src/Plugins.cpp)

- fppd probes `callbacks{,.sh,.pl,.php,.py}` — `callbacks.py` is used.
- `callbacks.py --list` → `media,playlist,lifecycle` (10s answer timeout).
- `--type media --data '<json>'` — media JSON: `{type: both|media|
  sequence|pause|video|event, Sequence, Media, <id3 tags>}`. Blocking —
  fppd waitpid()s on the MAIN LOOP inside PreparePlay, so the callback
  must never wait on the daemon: it forwards the event over the control
  socket and exits (fire-and-forget). Events are also dropped unless the
  plugin is enabled AND serverAddr+token are set (`plugin_ready()`).
- `--type playlist --data '<json>'` — `Playlist::GetInfo()` + `{Action:
  start|playing|query_next|stop, Section: LeadIn|MainPlaylist|LeadOut,
  Item: int index within that section}` (PlaylistCallback::run @
  Plugins.cpp:1482). GetInfo() carries `name`, `currentState`,
  `currentEntry`, `size`, repeat/loop flags — **never the entry list**.
  The queue must come from `GET /api/playlist/<name>?mergeSubs=1`,
  which returns `leadIn|mainPlaylist|leadOut[]` with media under
  `.mediaName` (or `media.mediaFilename` / `.mediaFilename` on other
  entry shapes; `type:"playlist"` entries only expand via mergeSubs).
- `--type lifecycle startup|shutdown` — no --data. Waited max 5s.

## FalconBeat server protocol (server beatsync submodule @ 94c38ab)

One published port carries everything (server commit 5ef262b): `/ws` →
beatsync WS, `/health`, Bearer-gated `/upload/complete` + `/discover`,
ingest `PUT/DELETE /media/*` + `PUT /config/*` (token-checked by ingest
itself), public `GET /media/*`, and the listener SPA. `serverAddr` in
settings is the LAN edge (`host[:port]` or full URL — `_split_addr`
derives `wsBase`/`httpBase`). ONE shared secret, `falconbeatToken`
(= the server's FALCONBEAT_TOKEN), is the `Authorization: Bearer` upgrade
header on the admin WS AND the Bearer on `/upload/complete` AND ingest
writes — never a query string (proxy access logs would capture it).

- WS: `ws://host[:port]/ws?roomId&username&clientId` with header
  `Authorization: Bearer TOKEN` (server build accepts header or legacy
  `?creator=`; `?admin=` is demo-only). Plaintext JSON, not binary.
- Send `{"type":"PLAY","audioSource":url,"trackTimeSeconds":pos,
  "executeAtServerTime":ms}` / `{"type":"PAUSE",...}` — the
  `SCHEDULED_ACTION` echo (match type + audioSource) is the ONLY
  acceptance signal; rejections are silent.
- `executeAtServerTime` (optional, server Dockerfile patch) pins the
  absolute server-clock instant the action executes. The first PLAY of a
  session is a capability probe (+77ms skew so a server's own ~450ms
  delay can't false-positive): the echo's `serverTimeToExecute` is
  compared to what we sent — honored => `execat_supported`, rejected =>
  all commands that session fall back to server-chosen instants
  (`now + max(400, 1.5*maxClientRTT+200, maxCompensation+200)` capped 3s,
  computed from CLIENT_CHANGE stats + our own NTP RTT; `nudgeMs` adds on).
- `trackTimeSeconds` is the playback offset at execute time — the daemon
  extrapolates the sampled FPP position to the execute instant and adds
  `syncOffsetMs` (the user-facing tune knob). The offset goes in the
  position ONLY: a device is at `trackTimeSeconds` at `executeAt`, so
  its pos-0 instant = `executeAt - pos`; adding the offset to the
  execute instant too shifts both terms and cancels the knob entirely.
  The verify pass subtracts the stored offset from its error term for
  the same reason — a deliberate offset must not read as anchor error
  or be learned into `_extra_gap`.
- Anchored transitions (patched server): media event T2 = callback ts +
  PREP_DELAY_S (fppd fires media callbacks in PreparePlay, before the
  audio pipeline starts — "most of a second on slow boards" per fppd
  src) — devices start from pos~0 at one anchored instant, same bias
  every song, tunable. Pre-schedule: near the entry's end the reconciler
  broadcasts the NEXT track's PLAY early. Remaining time is computed
  precisely — fppd's `seconds_remaining`/`seconds_played` are int-
  truncated (up to ~1s low), so the daemon uses `milliseconds_elapsed`
  plus durations from `/api/media/<name>/duration` (response nests the
  record under the filename: `{"song.mp3":{"duration":...}}`) and
  `/api/sequence/<name>/meta` (entry end = min(media, seq) — fppd's
  GetLengthInMS for "both" entries). The armed instant = entry end +
  `_extra_gap` (learned boundary→audio-start delay, converged by the
  verify pass, seeded 0.45s) + SCHEDULE_GAP_S, with pos0 placed at
  entry-end + `_extra_gap` + syncOffset — the real audio start plus the
  user's deliberate listener-side delay, not the silent boundary. Pre-scheduling only arms when the very next playlist ENTRY
  is that media item — `_entries`/`_entry_of_media` keep pause,
  sequence-only and event slots alongside the media-only `_queue`, so a
  track after a gap is never armed early (its own callback plays it;
  the gap entry's callback PAUSEs listeners + cancels any armed
  schedule). When the media event then arrives, the armed instant STANDS
  (PreparePlay can fire well ahead of the real transition; anchoring to
  it cut the outgoing tail and made the verify pass rewind the head
  audibly). Fallback when no pre-schedule exists: the callback-anchored
  path. On stop/pause the daemon PAUSEs the pending source just before
  its armed start so a stale schedule never fires into the gap. ~0.9s
  after each PLAY (and re-armed ~0.5s after a kept pre-schedule fires) a
  verify pass compares device-vs-fppd position (`milliseconds_elapsed`);
  a >0.12s miss (`VERIFY_ERR_S`) sends ONE corrective pos-anchored PLAY.
  Old server: every PLAY is
  `pos + predicted delay` at `now + delay` — devices land a
  schedule-delay late but on the right beat; no gating of FPP, ever.
- FPP 10 position-0 hold (upstream issue #2): fppd reports position 0
  until its GStreamer/PipeWire sink has really started (1.2-1.8s after
  the media callback on a BeagleBone). A reading below
  `MEDIA_CLOCK_MIN_S` means "not started", never "starting now":
  `_play()` then aims pos-0 at `t_ev + _start_lag[first|handoff]`
  (learned callback→audio latency, seeded `PREP_DELAY_S`) instead of
  extrapolating from 0, and `_verify_start()` re-checks every 0.1s (≤6s)
  until the clock runs before judging or correcting. Each verify measures
  the real audio start (`t_pos - pos2`) and learns `_start_lag` (first
  measurement replaces the seed, then 50/50 average) and, on handoffs, the
  entry-end→audio gap `_extra_gap` from the predicted boundary — whether or
  not an armed start stood. Nothing is pre-scheduled until one handoff
  has been measured (a url-less `_presched` just records the boundary).
  Learned values persist in `plugindata/.../timing.json` (bounds-checked
  on load; delete the file to re-learn). The outgoing track is cut at
  `callback + PREP_DELAY_S`, and the lookahead upload starts
  `PUSH_AHEAD_DELAY_S` (5s) into a track so it doesn't compete with fppd
  opening it.
- Server load-coordination clock starts at PLAY: it waits ≤3s for client
  AUDIO_SOURCE_LOADED ACKs, then schedules regardless. Devices fetch audio
  over WAN — a freshly registered URL may not fit in 3s → they SYNC in
  late at the right offset. The lookahead usually has the file on-device
  well before its PLAY, so the load window is a safety net, not the plan.
- Push flow (no S3): `PUT <edge>/media/<name>` (Bearer TOKEN) →
  `POST <edge>/upload/complete {roomId, originalName, publicUrl}` with
  the same Bearer TOKEN (Caddy gates it — 403 without). The registered
  `publicUrl` is path-only (`/media/<name>`): the listener resolves it
  against the page origin, so devices always fetch through the ingress
  they arrived on and no public-base setting exists.
- Rolling lookahead, not bulk pre-push: the room only ever holds
  {current, next}. Playlist `start` stores the ordered queue (callback
  payload sections if present, else `GET /api/playlist/<name>` using the
  callback's `name`, then `current_playlist` in `/api/fppd/status`) —
  kept twice: `_entries` holds every entry's `(type, media_name)` so
  non-audio entries stay visible, `_queue` is the media-only view used
  for lookahead/eviction. It pushes entries 0+1 at start; each PLAY then
  advances the cursor and pushes `queue[idx+1]` in the background so
  devices download during the current track. Every PLAY also evicts registered sources outside
  {current, next} — played tracks, parked (paused) sources, AND tracks
  skipped mid-list all leave the room + get DELETE'd from ingest.
  Eviction pops `_pushed`/`_registered` atomically under `_reg_lock`
  AFTER the DELETE frame sends — an evicted source must never again be
  eligible for `_connect()`'s re-register recovery (which re-registers
  ONLY the {current, next} keep-set and evicts any other `_pushed`
  entry). A failed ingest file-DELETE goes to `_pending_file_dels` and
  retries on the next eviction. The keep-set also holds every name in
  `_in_flight` (`_hold()`: held by `ensure_source()` and by `play()` until
  the track is current) and, while the cursor is still -1, the start
  window `queue[0:2]` (`_window_names()`). Without that, a fresh upload
  that is neither current nor next (Remote Falcon request, sequence
  started on its own) was DELETE'd between its PUT and its registration
  (upstream issue #1).
  `query_next` fires when the current entry finishes (its `Item` is the
  finished index): it lazy-fetches the queue if start missed us, then
  pushes `queue[cursor+1]` — the true next entry.
  Playlist repeat: GetInfo() carries `repeat`/`loop`/`loopCount`; when
  another pass exists (`repeat && (loopCount==0 || loop+1<loopCount)`,
  core's own test in Playlist.cpp) the last entry's "next" is `queue[0]` —
  pushed, kept in the room, and advertised as nowplaying `next`.
  ensure_source stays the on-demand fallback for manual plays.
- Playlist mirror (`mirrorPlaylists`, newline list saved via the
  content.php picker; `mirrorMaxKBps`): songs of the picked playlists are
  uploaded to ingest ahead of time and kept there — the ROOM still only
  holds {current, next}, mirroring only pre-places FILES. Manifest
  `plugindata/.../mirror.json`: name → {url, stored, src_size, src_mtime
  (ns), up_size}. `_mirror_loop` checks on daemon start, every playlist
  start (upcoming queue first), a picker change, a Sync-now request file
  (`mirror.request`, polled by the reconcile tick) and every 15 min. A
  song is current when the local file's size+mtime match the manifest AND
  `HEAD /media/<stored>` returns 200 at `up_size` (no server change
  needed; Caddy serves HEAD). `ensure_source()` uses a current mirrored
  copy (register only, no PUT) — it re-checks stat+HEAD, so a song edited
  or lost on the server since the last check uploads on demand as before.
  Eviction/stop still DELETE_AUDIO_SOURCES but skip the ingest file DELETE
  for mirrored files; unpicked songs are deleted on the next check, but
  never when a picked playlist couldn't be read. Mirror uploads share
  `_pushing` with ensure_source (never two PUTs of one file), wait out
  the first `PUSH_AHEAD_DELAY_S` of a track during a show, and stream
  through `ThrottledReader` capped at `mirrorMaxKBps` while a show plays —
  a song start that needs the file adds it to `_urgent`, which lifts the
  cap mid-upload. Caveat: Caddy serves /media/* as immutable for 1h, so
  behind Cloudflare a re-uploaded SAME-NAME file can reach listeners up
  to an hour late (server-side fix: versioned names or a shorter cache).
- Show metadata: plugin PUTs `{ingest}/config/show` (Bearer) whenever the
  rendered doc changes — FPP settings are the single source of truth (no
  web settings page on the server). `_show_doc()` builds it from the
  show* settings; links parse as `Label = URL` lines; showName/tagline
  default to FPP `/api/system/info` HostName/HostDescription. Re-checked
  every reconcile tick (~3s), so settings saves propagate automatically;
  skipped entirely while `enabled` is off.
- Now-playing metadata (server commit e0a318b): plugin PUTs
  `{ingest}/config/nowplaying` (Bearer) per media event —
  `{playing, title?, artist?, album?, filename, updatedAtMs}` — and
  `{playing:false}` on stop/pause/shutdown. Page treats `updatedAtMs` stale
  >90s as off air → daemon heartbeats the doc every 30s while playing.
  Rides plain ingest HTTP — no persistent WS needed for metadata.
- Listener count = non-admin clients in `CLIENT_CHANGE` (our creator socket
  is isAdmin → not counted). Surfaced in status.json → status.php.
- Ingest test endpoints: `GET /health` → {status:ok}; token probe =
  `PUT /config/show` with invalid JSON → 401 bad token / 400 good token
  (auth checked before parse; nothing written). The server has `/health` too.
- `LIVENESS_PING` → reply `LIVENESS_PONG`; room dies 60s after last client
  leaves, so the WS is held for the playlist duration only.
- NTP probes: `NTP_REQUEST {t0, probeGroupId, probeGroupIndex 0|1}` — pairs
  25ms apart, 50ms cadence for first 16, then 2.5s. Keep the min-RTT
  sample's offset.
- Room→source bindings are in-memory only → re-run `upload/complete` after
  any server restart (daemon does this on every (re)connect).

## Daemon ops notes (§ guidelines compliance)

- Nothing runs until configured: `enabled` defaults 0 and events/reconcile
  early-out on `configured(cfg)` = enabled + serverAddr + token all set.
  An unconfigure mid-run drops the admin session too.
- Single instance via `fcntl.flock(LOCK_EX|NB)` on `plugindata/.../
  falconbeatd.lock` held for process life — postStart, the lifecycle
  callback and the first event may all launch; extras exit cleanly. The
  unix control socket is 0600 (root↔root only).
- Only files under `media/music/` or `media/videos/` are uploadable —
  `find_media_file` realpaths and refuses traversal, subdirs, symlink
  escapes and loose files under media/ (the daemon is root).
- Uploads stream from disk (Content-Length set, http.client block-reads).
- Video entries: `_video_audio` extracts the soundtrack via ffmpeg into
  `plugindata/.../audio/` keyed on path+size+mtime — stream copy for
  aac/mp3 (bit-identical timing), `nice -n 19 -threads 1 -readrate 2` AAC
  transcode otherwise (refused while a show plays on single-core). Stored
  name = the extracted file's basename; ingest DELETE derives it from the
  room URL, not the media name.
- Idle cost ≈ 0: reconcile polls fppd every 3s while a playlist is active,
  30s otherwise; settings re-parse only on mtime/size change; status.json
  writes only on change (+60s freshness touch); server outages log once
  per failure class, then again on recovery.
- Logging goes through `WatchedFileHandler` so the daemon follows the file
  across FPP's logrotate (rename+create, not copytruncate); postStart and
  the respawn path send stdout/stderr to /dev/null so no held fd writes
  into the rotated .1.
- fppd status reconcile: the callbacks only fire on NEW transitions — a
  playlist already playing when the daemon comes up converges via the
  fppd-status poll (handlers dedupe on _current_media).

## Dev/testing

```bash
# Compile check
python -m py_compile falconbeatd.py callbacks.py

# Simulated harness (stdlib unittest, no network) — see TESTING.md
python -m unittest discover -s tests -v

# Fake-stack integration test (works on Windows too — control channel falls
# back from unix socket to a localhost TCP port written to falconbeatd.port).
# The throwaway script isn't in the repo — recreate from fbtest.py (kept in
# the dev machine's temp dir): it spins up ONE fake edge (:18080 — WS +
# Bearer-gated HTTP + ingest), fake fppd (:13232), starts the daemon and
# drives playlist/media events through the control socket.
# Verified: queue fetch, start-window push, PLAY(pos+delay+offset), loop
# wrap, eviction + pending-delete retry, reconnect keep-set, stop cleanup,
# Bearer on every write, media-root/../ name refusal.
```

FPP settings live in `config/plugin.fpp-plugin-FalconBeat` (key=value);
settings.json fields save there via FPP's SetPluginSetting — EXCEPT the
credential field (`falconbeatToken`): it keeps the native
password row but override `onChange` to POST back to content.php, which
writes `plugindata/.../secrets` (0600) — §14.11 keeps credentials out of
config/ because the JSON backup carries plugin configs in clear. The daemon
reads plugin.* first, then secrets on top; a pre-migration token still in
plugin.* is used until the settings page migrates it. Daemon re-reads them
per event — no restart needed. Plugin log:
`logs/plugin-fpp-plugin-FalconBeat.log` (FPP rotates; keep exactly this name).
Daemon runtime state: `plugindata/fpp-plugin-FalconBeat/{falconbeatd.sock,
falconbeatd.pid,falconbeatd.lock,status.json,timing.json,mirror.json,
mirror.request,audio/}`.
