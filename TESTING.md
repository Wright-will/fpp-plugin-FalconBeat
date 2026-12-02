# Testing

Two layers: a simulated harness you can run anywhere, and a checklist for
real FPP hardware. **Simulation results are not hardware results** — the
harness proves the daemon's logic against modelled fppd behaviour; only
the on-hardware checklist proves the show.

## 1. Simulated harness

Stdlib only (no pip installs), runs on Windows/macOS/Linux and on FPP's own
`python3`:

```sh
python -m unittest discover -s tests -v
```

It runs the real `FalconBeatDaemon` with fakes swapped in
(`tests/harness.py`):

- **FakeFpp**: fppd's status API. A media callback happens at `t_cb`; the
  position (`milliseconds_elapsed`) stays 0 until `t_cb + lag`, the way FPP
  10's GStreamer/PipeWire output reports 0 until audio has really started.
- **FakeIngest**: `PUT`/`DELETE /media/*`, `PUT /config/*` and
  `POST /upload/complete`, tracking which files exist (so "registered a
  deleted file" is detectable). An optional `put_delay` makes uploads slow
  to provoke races.
- **FakeSession**: the admin WebSocket. Records every `PLAY`/`PAUSE` with
  its execute instant, and `DELETE_AUDIO_SOURCES`.
- **Devices**: turns the recorded PLAYs into "where a phone has position 0
  of each track", compared with FakeFpp's real audio start (ms ahead/behind
  and how many audible corrections were sent).

The daemon's log goes to a temp file (`FALCONBEAT_TEST_LOG=1` echoes it to
stderr).

| Test file | Covers |
|---|---|
| `tests/test_uploads.py` | Upstream issue #1: sequence started on its own, Remote Falcon request that is not the queue's next entry, a lookahead upload racing a request, playlist start window not re-uploaded, eviction still keeps only {current, next}. |
| `tests/test_start_timing.py` | Upstream issue #2 (FPP 10 holds position 0 for 1.2-1.8 s): first track, full playlist loop with per-song latency jitter and the reconciler running, Remote Falcon request mid-playlist, Sync Offset direction, persisted timing after a restart, corrupt timing file ignored. Takes about 80 s. |

| `tests/test_mirror.py` | Playlist mirror: picked playlists uploaded once (shared songs once), unpicked not; a mirrored song plays with no upload and stays on the server after eviction/stop; unmirrored request still uploads on demand and is deleted after; a locally changed song is re-uploaded (by the check or at song start); server lost its files; unpicking removes songs; an unreadable playlist deletes nothing; missing file reported; no upload in a track's first seconds; speed cap during a show; a starting song lifts the cap on its own upload; manifest survives restart. |

| `tests/test_show_cases.py` | Skip mid-song; a sequence-only animation between songs (phones paused, nothing armed into the gap); an overnight entry whose audio can't be uploaded, e.g. internet radio (no crash, no retry storm, phones paused, page off air, show resumes next morning); radio started by a script entry (fppd playing with no song). |

`FALCONBEAT_TEST_REPORT=1` prints a per-track table for the timing tests
("ahead" = how much earlier than fppd's audio a phone starts the track).
Simulated results at the time of writing, same scenario, old vs new code:

| | old code | this code |
|---|---|---|
| single start, 1.6 s hold | 684 ms early after its correction | 3 ms |
| 6-song loop, final | 0-794 ms early, varies per song | within ±90 ms (the lag jitter) |
| corrections after the 2nd song | 2 of 4 songs | none |

The first song after a fresh install and the first handoff each still get
one audible correction while the latencies are learned; after that they
come from `plugindata/fpp-plugin-FalconBeat/timing.json`, so an FPP restart
does not repeat it. Delete that file to make the plugin re-learn (for
example after changing audio hardware or FPP version).

To see a test fail on old code: `git stash -- falconbeatd.py`, run the
suite, then `git stash pop`.

## 2. Installing this fork on FPP

FPP 9 or 10 is required (the plugin is not for FPP 7.x).

1. FPP UI → Content Setup → Plugin Manager. Uninstall the upstream
   FalconBeat plugin if it is installed (same folder name).
2. If there is no box for installing from a URL, raise the UI level to
   Advanced (Settings → UI).
3. Install from this pluginInfo.json URL:
   `https://raw.githubusercontent.com/Wright-will/fpp-plugin-FalconBeat/master/pluginInfo.json`
4. Restart fppd when prompted, then configure it under Input/Output Setup →
   FalconBeat (server address, token, Sync Offset).

FPP installs `master`. To test an unmerged branch, SSH to the Pi:

```sh
cd /home/fpp/media/plugins/fpp-plugin-FalconBeat
git fetch origin
git checkout <branch-name>
```

then restart fppd. `git checkout master && git pull` goes back.

The daemon log is File Manager → Logs → `plugin-fpp-plugin-FalconBeat.log`.

## 3. On-hardware checklist

Run with the FM radio on (91.5) and at least one phone on the listener page.

- [ ] **Full playlist loop** of `2024 - Main`: every track starts within
      about 100 ms of FM after the first measured handoff, with no
      song-to-song variation that Sync Offset can't remove.
- [ ] **Remote Falcon request** for a song that is *not* next in the main
      playlist plays on phones (log: `pushed`, then no `deleted media file`
      for it until after it has played).
- [ ] **Single sequence started directly** (no playlist) plays on phones.
- [ ] **The `.mp4`-backed entry (Helena)** plays (log: `extracted audio from
      video`).
- [ ] **Join mid-song**: lands at the right position.
- [ ] **Locked screen** keeps playing.
- [ ] **FPP restart**: the first songs after it do not each get an audible
      correction (log: count `sent corrective PLAY` lines).
- [ ] **Sync Offset semantics**: a positive value makes phones play later.
- [ ] **Animation (no audio)** entry: phones pause and the page shows off
      air during it, then the next song starts normally.
- [ ] **Overnight radio**: phones go off air within a few seconds, the
      plugin log shows one `PLAY ... failed` line (not one per tick), and
      the next show starts normally.
- [ ] **Playlist mirror**: tick `2024 - Main` and `Falcon` under Playlist
      mirror, press *Check / sync now*, and watch Status → FalconBeat
      Status reach "N of N songs on the server" (log: `mirror check:`).
      Then during the show the log says `using mirrored /media/...`
      instead of `pushing ... -> ingest` for those songs.
- [ ] **Mirror update**: re-save one song's audio file on the Pi, press
      *Check / sync now*; only that song is uploaded again.
- [ ] **No stutter**: with the mirror uploading during a show, FPP's own
      FM audio doesn't stutter at track starts (lower *Mirror upload cap*
      under Advanced if it does).
