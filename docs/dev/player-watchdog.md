# Player watchdog: research and design

## The incident

spotifyd 0.4.2 (librespot 0.8.0 with the PR #1870 backport, systemd user unit,
`Restart=always`) logged `[WARN] Websocket peer does not respond.` and then
stayed `active (running)` but disconnected: no MPRIS player, an empty Web API
device list, and "Spotify player not found" in the panel.
`systemctl --user restart spotifyd` fixed it (device back after 14 s).

Startup retries do exist (`connection to spotify failed: Service unavailable`,
`retrying connection in 5 seconds (retry 1/4)`). A websocket that dies in the
middle of a session is not recovered.

## Upstream (checked December 2026)

- librespot 0.8.0 dealer, `core/src/dealer/mod.rs`
  (https://github.com/librespot-org/librespot/blob/v0.8.0/core/src/dealer/mod.rs):
  a ping every 30 s (`PING_INTERVAL`); no pong within 3 s (`PING_TIMEOUT`)
  logs "Websocket peer does not respond." and drops the socket. The dealer
  task then reconnects every 10 s (`RECONNECT_INTERVAL`), but an error from
  `get_url()` ends that task (`?`), and (per the analysis in PR #1692 below)
  spirc keeps waiting on subscription channels that never get messages
  again. The process stays alive, so systemd's `Restart=always` never fires.
- spotifyd 0.4.2 `src/main_loop.rs`
  (https://github.com/Spotifyd/spotifyd/blob/v0.4.2/src/main_loop.rs): the
  retry with backoff covers only creating the connection (`get_connection`).
  The main loop reconnects only when the spirc task ends. A hung spirc never
  ends.
- librespot PR #1692, "dealer reconnect and session loss recovery"
  (https://github.com/librespot-org/librespot/pull/1692): describes this exact
  hang ("Websocket peer does not respond." then a 63.5 hour gap until a manual
  restart). Closed, not merged; continued in PR #1861
  (https://github.com/librespot-org/librespot/pull/1861), open, +914/−67
  lines in 14 files (core, connect and the librespot binary).
- librespot PR #1716 (https://github.com/librespot-org/librespot/pull/1716):
  one line, open. It keeps spirc running after a failed connection-id update.
  A different failure (spirc ends; spotifyd's main loop already reconnects
  then). It does not fix the hang above.
- Same symptom, still open: librespot #1700 "librespot vanishes from spotify
  clients" (0.8.0, systemd)
  (https://github.com/librespot-org/librespot/issues/1700), #1627 "stops
  working when switching networks"
  (https://github.com/librespot-org/librespot/issues/1627). Older spotifyd
  reports: #458 (https://github.com/Spotifyd/spotifyd/issues/458), #903
  (https://github.com/Spotifyd/spotifyd/issues/903).
- librespot `dev` since v0.8.0 has no merged dealer reconnect fix (only
  #1651 socket address retry, #1665 dealer proxy, #1786 plain JSON
  messages).

Backport: there is no small, safe one. The real fix (#1861) changes how
spirc, the dealer and the session reconnect, is not reviewed or merged, and
is too large to carry in a private spotifyd build. The spotifyd build is not
changed here. Restarting the unit is the reliable recovery, so Vinyl Bar
does that, carefully.

## Design

`vinyl_bar/watchdog.py`, run by `vinyl-bar status` (see INTERFACE.md for the
exact rules). Main points:

- Only the control socket owner runs it: two bars never restart twice.
- Own thread, own `Player` and `SpotifyClient`; never on the GLib thread or
  the action worker.
- No MPRIS is normal for an idle spotifyd (spotifyd shows on D-Bus only while
  it is the active device), so only a successful device list read is
  evidence. Errors, 429 and offline reset the evidence and back off.
- A Spotify MPRIS player (spotifyd or the official app) always blocks a
  restart; a browser tab does not. A D-Bus failure is "unknown", never
  "absent".
- The device list is read only when no Spotify MPRIS player is present, at
  most every 30 s (60 s while healthy).
- Restart needs ≥ 60 s and ≥ 2 missing checks, then a fresh look at MPRIS,
  the unit and the settings. Never starts a stopped unit.
- At most one restart per 10 min; doubling to 1 h while restarts do not help.
- The panel gets a hint through a private runtime file and shows
  "Reconnecting the player…" for 60 s after a restart.

Tradeoff: a wrong `device_name` looks like a lost device. Then the watchdog
restarts an idle spotifyd at most hourly after the backoff. The doctor already
reports `Device "<name>" not found` for that case, and `player_watchdog: false`
turns the watchdog off.
