# Vinyl Bar: interface contract (v0.2)

The parts of Vinyl Bar must follow this file. Change it together with the code.

## Layout

```
vinyl_bar/
  __init__.py        __version__
  __main__.py        -> cli.main()
  cli.py             subcommands, dispatch
  doctor.py          `vinyl-bar doctor`
  paths.py           XDG paths
  settings.py        settings load/save
  private_fs.py      no-follow private files and folders
  auth.py            login / tokens
  api.py             Spotify Web API client
  errors.py          exception types
  models.py          dataclasses
  player.py          local player over MPRIS (D-Bus), Web API fallback
  status.py          Waybar status helper + control socket
  ctl.py             `vinyl-bar ctl` client side
  fake.py            FakeSpotify for tests and UI work
  fake_player.py     FakePlayer for tests and UI work
  panel/             GTK 4 app
    __init__.py      run(argv) -> int
    app.py           Gtk.Application, mode choice, single instance
    controller.py    state, polling, actions (no GTK widgets)
    position.py      compositor detection, anchors, placement
    layer.py         gtk4-layer-shell loading
    closemark.py     focus-loss close mark (window mode)
    window.py, views.py, nowplaying.py, menu.py, widgets.py, ...
contrib/waybar/      module JSONC + CSS snippet
contrib/hyprland/    vinyl-bar.lua gesture snippet
bin/vinyl-bar        launcher: python3 -m vinyl_bar "$@"
tests/               test_*.py, stdlib unittest
```

## cli.py

`vinyl-bar login [--import-env PATH] [--client-id ID] [--redirect-uri URI] [--no-browser]`
· `logout` · `status` · `ctl next|prev|toggle|vol-up|vol-down|play-pause`
· `panel` · `toggle` (opens or closes the single instance)
· `doctor [--test-playback]` · `--version`.

Exit codes: 0 ok, 1 error (one short line on stderr), 2 usage.
`status`, `ctl`, `panel` and `doctor` are imported only when their command
runs. Each exposes `run(argv: list[str]) -> int`.

## paths.py

`config_dir()`, `cache_dir()`, `runtime_dir()` (XDG; without
`XDG_RUNTIME_DIR` a per-UID folder in the temp dir), `credentials_file()`,
`settings_file()` (`settings.json`), `covers_dir()`,
`control_socket()` = `runtime_dir()/vinyl-bar.sock`.

## settings.py

`Settings` dataclass:

| Field | Default | Valid |
|---|---|---|
| `device_name` | `"Vinyl"` | non-empty str |
| `notify_on_track_change` | `False` | bool |
| `swipe_reverse` | `False` | bool |
| `cover_cache_mb` | `50` | int > 0 |
| `vinyl_env_path` | `None` | str or None |
| `mpris_bus_prefix` | `"auto"` | `"auto"` or `org.mpris.MediaPlayer2.<name>[.<name>...]` |
| `panel_anchor` | `"auto"` | `PANEL_ANCHORS`: auto, bottom-right, bottom-left, top-right, top-left, bottom-center, top-center |
| `panel_margin` | `56` | int, 0 to `PANEL_MARGIN_MAX` (1000) |
| `panel_mode` | `"auto"` | `PANEL_MODES`: auto, layer, window |

`load() -> Settings`: a bad field falls back to its default; valid fields are
kept. `save(Settings)` writes atomically in a private folder.
`valid_mpris_prefix(value) -> bool`.

## errors.py

`VinylBarError(Exception)` with `.user_message` (one line for the UI).
Subclasses: `NotLoggedIn`, `NoConnection`, `RateLimited(retry_after)`,
`PremiumRequired`, `DeviceNotFound`, `PlayerNotRunning`, `Forbidden`,
`ApiError(status, reason)`.

In `api.py`: `RestrictionViolated(Forbidden)` for 403 "Restriction violated" on
`/me/player*`; `ServerUnavailable(ApiError)` for 500/502/503/504, message
"Spotify is not answering. Try again in a moment."

## models.py (frozen dataclasses)

`Image(url, width, height)`; `Artist(id, uri, name)`;
`Album(id, uri, name, artists, images, release_date)`;
`Track(id, uri, name, artists, album: Album|None, duration_ms, explicit)`;
`Playlist(id, uri, name, owner_name, images, total_tracks)`;
`Device(id, name, type, is_active, volume_percent)`;
`PlaybackState(is_playing, track, progress_ms, shuffle, repeat: "off"|"context"|"track", device, context_uri)`;
`Page[T](items, total, offset, limit, has_next)`;
`SearchResults(tracks, albums, artists, playlists)`;
`LocalState(status: "Playing"|"Paused"|"Stopped"|"Off", title, artist, album, length_us, position_us, art_url, volume)`.

## api.py

`class SpotifyClient(session_provider=None, *, timeout)`. All methods raise
`errors.*`, never raw `requests` exceptions.

Retries: one token refresh on 401. On 500/502/503/504, one retry after 1 s for
every GET and for pause, resume, next, previous, seek and volume. Play,
transfer, queue, shuffle, repeat and library writes are not retried.

Read: `playback_state()`, `devices()`, `find_device(name)` (raises
`DeviceNotFound`), `user_id()` (cached), `liked_context_uri()` →
`spotify:user:<id>:collection`, `queue()`, `recently_played(limit=20)`,
`saved_tracks(offset, limit)`, `saved_albums(offset, limit)`,
`my_playlists(offset, limit)`, `playlist_items(id, offset, limit)`,
`track(id)`, `album(id)`, `album_tracks(id, offset, limit)`, `artist(id)`,
`artist_albums(id, offset, limit)`, `search(q, types, limit=5, offset=0)` (limit
capped at 10), `library_contains(uris)`.

Write (each takes `device_id=None` where Spotify allows it):
`transfer(device_id, play=False)`,
`play(device_id=None, context_uri=None, uris=None, offset_uri=None, offset_position=None, position_ms=0)`,
`pause()`, `resume()`, `next()`, `previous()`, `seek(ms)`, `set_shuffle(bool)`,
`set_repeat(mode)`, `set_volume(pct)`, `add_to_queue(uri)`,
`library_save(uris)`, `library_remove(uris)`.

Fallback: `play_tracks(uris, offset_uri=None, device_id=None, context_uri=None) -> "uris"|"context"|"album"`
(module function `play_tracks_with_fallback`). It sends a `uris` play. On
`RestrictionViolated` it retries once as a context play at the chosen song:
`context_uri` if given, else the song's album. The device ID is then remembered
for the life of the client (`uris_blocked(device_id)`), and later plays skip the
`uris` try. It raises the error of the play that failed.

Helpers: `ensure_vinyl_device(settings) -> Device` (find by name; transfer
paused if not active; never store the ID), `iter_all(fetch, ...)`.

## auth.py

`login(client_id, client_secret|None, redirect_uri, open_browser=True)`: local
HTTP server on the loopback redirect host and port, state check, code exchange
(PKCE S256 without a secret), save with mode 0600. `logout()`: delete the
credentials and the cache folder under the credentials lock (the lock file
stays). `load_session()` → session whose `.access_token()` refreshes when less
than 60 s are left; raises `NotLoggedIn`. `import_env(path) -> (client_id,
client_secret, redirect_uri)`. `DEFAULT_REDIRECT_URI` =
`http://127.0.0.1:3000/callback`.

## player.py

`class Player(bus=None, client=None, settings=None, run=subprocess.run)`, over
GDBus.

- `mpris_name()`: with `mpris_bus_prefix = "auto"`,
  `org.mpris.MediaPlayer2.spotifyd*`, then `org.mpris.MediaPlayer2.spotify*`,
  then any `org.mpris.MediaPlayer2.*` whose `Identity` contains "spotify" (any
  case). With an explicit prefix, only that prefix (exact or `prefix.*`).
- `uses_spotifyd()`, `spotifyd_running()` (alias `player_running()`): the
  configured player runs. spotifyd names and `systemctl --user is-active
  spotifyd` count only when the configured player is spotifyd.
- `can_start_player()`: the configured player is spotifyd and
  `systemctl --user show --property=LoadState --value spotifyd.service` is
  `loaded`. Cached 30 s.
- `state() -> LocalState`.
- `play_pause()`, `next()`, `previous()`, `volume_step(delta_pct)`: MPRIS when
  the player is present, else the Web API on the `device_name` device.
- `local_command("Play"|"Pause"|"PlayPause"|"Next"|"Previous") -> bool`,
  `local_seek(ms) -> bool` (MPRIS `SetPosition`, else relative `Seek`),
  `local_set_volume(pct) -> bool`: MPRIS only; False when not possible.
- `subscribe(callback)`: PropertiesChanged, Seeked and NameOwnerChanged (needs a
  GLib main loop). Returns an unsubscribe function.
- `start_spotifyd()`: `systemctl --user start spotifyd`; refuses with "Start your
  Spotify player" when the configured player is not spotifyd.

## status.py — Waybar protocol

One JSON line per change:
`{"text": "<glyph>", "alt": "playing|paused|off", "class": "playing|paused|off", "tooltip": "<pango-escaped lines>"}`.
`text` never holds song text. Listens on `control_socket()` for the words in
`ctl.COMMANDS` (`next`, `prev`, `toggle`, `play-pause`, `vol-up`, `vol-down`).
Debounce: one song change per 1.0 s; volume ignored for 0.5 s after a song
change. `swipe_reverse` is read for each command.

## doctor.py

`Doctor(env, run, which, version_info, gui_probe, credentials, client_factory, player_factory, settings)`
(all injectable). `checks(test_playback) -> list[Check]`,
`run(test_playback, out) -> int`. `Check(text, ok: bool|None, fix, essential)`;
marks ✓, ✗, –. Exit 0 when Python 3.11+, PyGObject, GTK 4, libadwaita, login
and the Spotify connection pass. GTK and gtk4-layer-shell are probed in a child
Python. `--test-playback` sends one `uris` play and pauses again if nothing was
playing.

## panel

`panel.run(argv) -> int`. Uses `api`, `player`, `settings`, `errors`, `models`,
`paths`. Runs against `FakeSpotify` / `FakePlayer` when `VINYL_BAR_FAKE=1`.

- Mode: `position.choose_mode(panel_mode, layer_usable) -> "layer"|"window"`.
- Placement: `position.detect_compositor()`, `position.placement_for(settings)`,
  `position.layer_edges(L, placement)`.
- Controller events: `state`, `track`, `progress`, `mode`, `like`, `error`,
  `info`, `ok`, `player-hint(text, show_button)`, `player-started`,
  `queue-changed`, `library-changed`.
- `Controller.play_context(context_uri, offset_uri=None)`,
  `Controller.play_uris(uris, offset_uri=None, context_uri=None)` (uses
  `play_tracks`; emits one `info` line per panel process when it falls back),
  `Controller.off_hint() -> (text, show_start_button)`.
- Play/pause, next, previous, seek and volume use MPRIS first when the displayed
  device is active and named `device_name` and an MPRIS player is present;
  otherwise the Web API on the displayed device.

## fake.py and fake_player.py

`FakeSpotify` implements the full `SpotifyClient` surface with invented,
deterministic data and can raise any `errors.*` (`fail()`, `clear_failures()`).
`FakeSpotify(uris_restricted=True)` or `VINYL_BAR_FAKE_STOCK_SPOTIFYD=1` acts
like stock spotifyd. `FakePlayer` implements `Player` with a settable
`LocalState`; `can_start` and `local_mpris` (default False) control the new
paths; `VINYL_BAR_FAKE_PLAYER=other` simulates a player that systemd cannot
start.
