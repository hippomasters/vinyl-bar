# Development notes

Notes for people who change Vinyl Bar. User documentation is in the
[README](../../README.md). Module interfaces are in [INTERFACE.md](INTERFACE.md).

## Tests

```sh
python3 -m unittest discover -s tests -v
```

Logic and fake-client tests do not need GTK. GTK tests skip themselves if GTK or
a display is missing. To run the GUI tests, start a Wayland compositor with
layer-shell (headless Sway works), then run the same command. A full run in a
container:

```sh
XDG_RUNTIME_DIR=/tmp/xdg-rt WAYLAND_DISPLAY=wayland-1 \
  PYTHONPATH=/usr/lib/python3/dist-packages:$PWD \
  dbus-run-session -- /usr/bin/python3 -m unittest discover -s tests -q
```

On Debian the system `/usr/bin/python3` sees the apt-installed GI and Cairo
modules. A separately installed Python may not.

CI: `.github/workflows/tests.yml` runs `packaging/ci/run.sh all <distro>` on Arch,
Debian trixie and Fedora. See [packaging/DEPENDENCIES.md](../../packaging/DEPENDENCIES.md).

## Fake data

`VINYL_BAR_FAKE=1 vinyl-bar panel` runs without Spotify credentials or a player.
The panel then uses `FakeSpotify` and `FakePlayer`. All fake data is invented
and deterministic. Fake covers are drawn locally.

| Variable | Effect |
|---|---|
| `VINYL_BAR_FAKE=1` | Use the fake client and player (panel and `vinyl-bar status`). |
| `VINYL_BAR_FAKE_STATE` | `playing`, `paused`, `stopped`, `off`, `idle`, `phone`, `login`, `noconn`, `ratelimit`, `premium`, `forbidden`. |
| `VINYL_BAR_FAKE_DELAY` | Added latency in seconds (default 0.03). |
| `VINYL_BAR_FAKE_STOCK_SPOTIFYD=1` | The fake device refuses `uris` plays, like stock spotifyd 0.4.2. |
| `VINYL_BAR_FAKE_PLAYER=other` | The fake player is not spotifyd and systemd cannot start it. |
| `VINYL_BAR_DEBUG=1` | `vinyl-bar status` logs each control event to stderr. |
| `VINYL_BAR_TIMING=1` | The panel prints process start to first painted frame on stderr. |
| `VINYL_BAR_PYTHON` | Python used by `bin/vinyl-bar`. |

Tests can make `FakeSpotify` raise any `errors.*` per method with
`FakeSpotify.fail(method, error, times=None)` and clear it with
`clear_failures()`.

## Screenshots

`tests/panel_screens.py SCENE OUT.png` captures a fake-data scene with `grim`.
Scenes: `now-playing`, `library`, `search`, `queue`, `context-menu`,
`error-player-off`, `error-login`, `settings`, `artist`, `devices`, `error-line`,
`search-more`, `compact-scroll`. Use a 1920 × 1080 output. The helper crops
scenes to a 900 × 720 frame. Set fake state `off` for `error-player-off` and
`login` for `error-login`. Test-only variables: `VINYL_SCREEN_MODE`,
`VINYL_SCREEN_ANCHOR`, `VINYL_SCREEN_MARGIN`, `VINYL_SCREEN_NO_LAYER`,
`VINYL_SCREEN_FULL`.

`dbus-run-session -- python3 tests/panel_process_probe.py` checks that a second
process closes the first panel and, with `wtype`, that Esc closes it through the
compositor. For an outside-click check, set `VINYL_BAR_TEST_POINTER` to a helper
that moves a virtual pointer to (100,100) on the 1920 × 1080 output and clicks.
The pointer must stay connected between the move and the click; separate
short-lived `wlrctl` calls lose pointer focus on headless Sway.

## Bar helper

- Waybar starts `vinyl-bar status` once per bar. It prints one JSON line per
  change and wakes on MPRIS and NameOwnerChanged signals.
- While a song plays, the tooltip time moves once per second from the last known
  position. The player is read again every 5 s, so a seek shows within 5 s.
- Every 5 s it retries what is missing (player, D-Bus watch, control socket) and
  checks for a new login. Every 30 s it reads the player again. It exits on
  SIGTERM or when its output pipe closes.
- `vinyl-bar ctl` sends one word (`next`, `prev`, `toggle`, `play-pause`,
  `vol-up`, `vol-down`) to `$XDG_RUNTIME_DIR/vinyl-bar.sock` (mode 0600) and
  exits. The helper owns the 1.0 s song lock and the 0.5 s volume guard. Without
  a helper, `ctl` does the action itself and keeps the song lock in a file under
  a file lock.
- With two monitors, the first helper owns the socket. The other takes over
  within 5 s if it exits.
- Errors go to stderr (Waybar's log), the same message at most once a minute.

## Panel

### Windowing

- The panel uses GTK 4, libadwaita and gtk4-layer-shell. `libgtk4-layer-shell.so`
  is loaded with `ctypes.CDLL` before `gi` is imported.
- Size 420 × 600 logical px (the login view is shorter). Fill
  `rgba(20,20,25,0.70)`, cream `#f0e8d8` text, 20 px radius. The cover label
  turns at 33⅓ rpm while playing.
- Application ID `io.github.hippomasters.VinylBar`. A second `toggle` goes to
  the open instance over the session bus.
- `position.choose_mode()` picks `window` when `panel_mode` is `window` or
  layer-shell is not usable. A `layer` setting that cannot work falls back to a
  window with one stderr line.

**Layer mode.** The panel is on OVERLAY with namespace `vinyl-bar` and EXCLUSIVE
keyboard focus. A transparent catcher (`vinyl-bar-catcher`, TOP, keyboard NONE)
takes the closing click; it does not pass the click on. It is anchored to all
four edges with exclusive zone 0, so the compositor fits it into the area that
bars leave free: taps and swipes on Waybar still reach Waybar while the panel
is open (`tests/test_panel_catcher.py`). It uses a
transparent texture, because an empty `Gtk.Box` gives no buffer and the layer
never maps. The panel's exclusive zone is −1, so its margins are measured from
the screen edge.

**Window mode.** The same `PanelWindow` without layer-shell: undecorated, not
resizable, title "Vinyl Bar", no catcher. Esc closes it. Focus loss closes it
(`notify::is-active` false after true, checked again after 150 ms, so popovers
do not close it). A click on the bar icon first takes focus (the panel closes),
then Waybar runs `vinyl-bar toggle`. To stop this from opening the panel again,
a focus-loss close writes `$XDG_RUNTIME_DIR/vinyl-bar-panel.closed` (0600). A
`toggle` within 0.8 s of that mark removes it and exits (`closemark.py`).

### Placement

`position.detect_compositor()`: `HYPRLAND_INSTANCE_SIGNATURE` → Hyprland,
`SWAYSOCK` → Sway, then `XDG_CURRENT_DESKTOP`, else other.

| `panel_anchor` | Hyprland | Sway | Other |
|---|---|---|---|
| `auto` | Centred on the pointer x (`hyprctl cursorpos`, `hyprctl -j monitors`; offsets, scale and rotation), 15 px edge clamp, `panel_margin` from the bottom | Bottom right of the focused output (`swaymsg -t get_outputs`) | Bottom right; the compositor picks the output |
| explicit | That anchor on the monitor under the pointer | That anchor on the focused output | That anchor |

Side anchors keep a 15 px gap from the side. Centre anchors anchor only TOP or
BOTTOM. Top anchors use `panel_margin` from the top. Tools run as argv lists with
a 1 s timeout; any failure falls back to bottom right.

### Network and covers

- Spotify calls and cover downloads run in worker threads. Results go back to
  GTK with `GLib.idle_add`. Old searches and stale cover results are dropped.
  Volume changes are coalesced.
- Rate limits pause polling and show a countdown. Network errors keep the last
  known song.
- HTTP 500/502/503/504 raise `api.ServerUnavailable` ("Spotify is not answering.
  Try again in a moment."). GET reads and pause, resume, next, previous, seek and
  volume are retried once after 1 s. Play, queue, transfer, shuffle, repeat and
  library writes are not retried. A retried next/previous can skip twice if
  Spotify did the first skip before the error.
- Covers: `$XDG_CACHE_HOME/vinyl-bar/covers`, default 50 MB, oldest-used files
  removed first. File names are hashes of the URLs. Downloads have a timeout and
  a 5 MB limit. The URL and every redirect must be HTTPS. No Authorization
  header goes to image servers.

### Playback rules

- Albums and playlists play with their context URI and the clicked song as
  `offset.uri`. Liked Songs plays the context `spotify:user:<id>:collection`
  (`SpotifyClient.liked_context_uri()`).
- Search and Recently played use `Controller.play_uris()` →
  `SpotifyClient.play_tracks()`. On 403 "Restriction violated"
  (`api.RestrictionViolated`) it retries once as a context play: the given
  `context_uri`, else the song's album (`GET /tracks/{id}`). The device is then
  remembered for the life of the client. Other errors are not retried. Nothing
  reports success unless a play succeeded.
- The panel sends play/pause, next, previous, seek and volume over MPRIS first
  (`Player.local_command`, `local_seek`, `local_set_volume`). Conditions: the
  displayed device is active, its name is `device_name`, and an MPRIS player is
  present. Otherwise, or if MPRIS fails, it uses the Web API on the displayed
  device.
- Queue jump sends consecutive Next commands. It is best effort, not atomic.
- Play next is disabled: the Web API can only append to the queue.

## Known limits

- The panel's off state always says "spotifyd is stopped." and shows the start
  button. `Controller.off_hint()` and the `player-hint` event give the right text
  for other players, but `nowplaying.py` does not use them yet.
- The fallback info line is cut off at 420 px.
- With `mpris_bus_prefix = "auto"`, if spotifyd's MPRIS name is gone but the
  official Spotify app runs, local commands go to the official app.
- The panel holds EXCLUSIVE keyboard focus in layer mode. If its GTK thread
  hangs, close it with `pkill -f "vinyl_bar panel"` from a keybind or a TTY.
- Not tested on real hardware: the official Spotify client, Sway, KDE Plasma,
  GNOME window mode, X11.

## Other developer documents

- [INTERFACE.md](INTERFACE.md): module interfaces (v0.2).
- [BUILD-BRIEF.md](BUILD-BRIEF.md): the original design decisions.
- [SHIP-PLAN.md](SHIP-PLAN.md), [ship-core-notes.md](ship-core-notes.md),
  [ship-panel-notes.md](ship-panel-notes.md): the v0.2 work plan and notes.
- [security-review.md](security-review.md), [core-bar-review.md](core-bar-review.md),
  [integrated-review.md](integrated-review.md): reviews.
