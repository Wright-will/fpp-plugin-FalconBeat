# fpp-plugin-FalconBeat

A self-hosted way to put your light show's audio on your visitors' devices:
they open your listener page, press play, and hear the soundtrack in sync
with the sequence — served entirely by infrastructure you control, through
the [FalconBeat](https://github.com/GraphicHealer/FalconBeat) stack.

## How it works

- fppd calls `callbacks.py` on media/playlist events; it forwards them to a
  background daemon (`falconbeatd.py`) and exits.
- The daemon holds the server's admin socket open for the playlist and
  keeps a rolling two-track window: only the current and next tracks are
  uploaded to ingest and registered on the room, so devices download each
  track during the previous song instead of the whole show at once. On a
  repeating playlist the window wraps — while the last song plays, the
  first song is already back in the room as "next".
- Playback events are fire-and-forget — FPP's timing is never held up.
  Near each track's end the daemon pre-schedules the next song's play on
  the server's synchronized clock, so every song starts at a pinned
  instant with the same bias — consistent song after song (an older
  server build just ignores the pinned time and each play lands at the
  right offset a schedule-delay late). A self-check after each start
  corrects any large miss once. Video entries upload their extracted
  soundtrack, not the whole video. Pauses and stops send PAUSE.
- Played or skipped tracks are evicted from the room and deleted from
  ingest. `nowplaying.json` (heartbeated while playing) drives the listener
  page's title/artist and off-air banner; the status page shows the live
  listener count.

## Install this fork

This is the WrightLites fork of
[GraphicHealer/fpp-plugin-FalconBeat](https://github.com/GraphicHealer/fpp-plugin-FalconBeat)
(MIT, upstream credit kept). It is not in FPP's public plugin list, so
install it from its `pluginInfo.json` URL:

1. FPP UI → Content Setup → Plugin Manager. If the upstream FalconBeat
   plugin is installed, uninstall it first (both use the same folder name).
2. Set the UI level to Advanced (Settings → UI) if the manual install box
   isn't visible.
3. Paste this URL into the plugin-info URL box and retrieve/install:
   `https://raw.githubusercontent.com/Wright-will/fpp-plugin-FalconBeat/master/pluginInfo.json`
4. Restart fppd when prompted.

FPP installs the `master` branch; "Check for Updates" then pulls new
commits merged there. To try an unmerged branch on the Pi instead, SSH in
and run
`cd /home/fpp/media/plugins/fpp-plugin-FalconBeat && git fetch origin && git checkout <branch>`,
then restart fppd.

## Configure

Input/Output Setup &rarr; FalconBeat. Enable it, then three fields:

- **Server (LAN)** — `falconbeat.local` or `host:port`; one published port
  carries everything.
- **Server Token** — the `FALCONBEAT_TOKEN` from your server.
- **Sync Offset** — adds delay on the listener side to line up with FPP.
  Raise it if the audio runs ahead of the lights, lower it if it trails.

An Advanced group appears when you raise FPP's UI level.
Status &rarr; FalconBeat Status shows the live connection state.

Want a gap between songs so devices can settle? Add a Pause entry to the
playlist — FPP handles it natively.

**Playlist mirror** (same page): tick the playlists whose songs should
live on the server ahead of time — include your Remote Falcon request
playlist. The plugin uploads them in the background (on start, at each
playlist start, every 15 minutes, or when you press *Check / sync now*),
re-uploads a song when its file changes or the server lost it, and keeps
them there, so those songs start on phones without waiting for an upload.
Songs from other playlists still upload as they start. During a show,
background uploads skip the first seconds of each track and are capped
by *Mirror upload cap* (Advanced). Progress shows on the Status page.

**Show Info** (same page): name, tagline, hosted-by, schedule, location,
description, links (`Label = URL`, one per line), and your public listener
URL — the daemon pushes them to the server's `show.json` on every change and
the listener page renders them in its Show Info sheet. Name/tagline default
to FPP's HostName/HostDescription. The **Signage QR** at the bottom of the
page encodes the public listener URL for your yard sign.

## Notes

- Secrets are stored in `plugindata/fpp-plugin-FalconBeat/secrets` mode
  `0600` — never in `config/`, so backups and crash bundles don't carry
  them. The token field on the settings page renders blank even when a
  value is saved.
- Logs: File Manager &rarr; Logs &rarr; `plugin-fpp-plugin-FalconBeat.log`.
- The admin socket, `/upload/complete`, and ingest are LAN-only by design;
  only browsers reach the server through public ingress.
