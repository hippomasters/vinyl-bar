# Vinyl Bar — interface contract

All parts must follow this. Changes to this file need the coordinator.

## Layout
```
vinyl_bar/
  __init__.py        __version__ = "0.1.0"
  __main__.py        -> cli.main()
  cli.py             (core)   subcommands, dispatch
  paths.py           (core)   XDG paths
  settings.py        (core)   settings load/save
  auth.py            (core)   login / tokens
  api.py             (core)   Spotify Web API client
  errors.py          (core)   exception types
  models.py          (core)   dataclasses
  player.py          (core)   spotifyd + MPRIS (D-Bus) layer
  status.py          (bar)    Waybar status helper + control socket
  ctl.py             (bar)    `vinyl-bar ctl` client side
  panel/             (panel)  GTK4 app
    __init__.py      run(argv) -> int
    ...
  fake.py            (panel)  FakeSpotify for tests and UI dev
  fake_player.py     (bar)    FakePlayer for tests and UI dev
contrib/waybar/      (bar)    module JSON + CSS snippet
contrib/hyprland/    (bar)    vinyl-bar.lua gesture snippet
bin/vinyl-bar        (core)   launcher: exec python3 -m vinyl_bar "$@"
tests/               test_*.py per part, stdlib unittest
```

## cli.py
`vinyl-bar login [--import-env PATH] [--client-id ID]` · `logout` · `status` (bar) · `ctl next|prev|toggle|vol-up|vol-down|play-pause` (bar) · `panel` / `toggle` (panel; `toggle` opens or closes the single instance) · `--version`.
Exit codes: 0 ok, 1 error (message on stderr, short plain English), 2 usage.

## paths.py
`config_dir()`, `cache_dir()`, `runtime_dir()` (XDG with fallbacks); `credentials_file()`; `settings_file()` (`settings.json`); `covers_dir()`; `control_socket()` = `runtime_dir()/vinyl-bar.sock`.

## settings.py
`Settings` dataclass: `device_name="Vinyl"`, `notify_on_track_change=False`, `swipe_reverse=False`, `cover_cache_mb=50`, `vinyl_env_path=None`. `load() -> Settings`, `save(Settings)`.

## errors.py
`VinylBarError(Exception)` base with `.user_message` (one line shown in UI).
Subclasses: `NotLoggedIn`, `NoConnection`, `RateLimited(retry_after: int)`, `PremiumRequired`, `DeviceNotFound`, `PlayerNotRunning`, `Forbidden` (e.g. followed playlist items), `ApiError(status, reason)`.

## models.py (frozen dataclasses)
`Image(url, width, height)`; `Artist(id, uri, name)`; `Album(id, uri, name, artists: tuple[Artist], images: tuple[Image], release_date)`; `Track(id, uri, name, artists, album: Album|None, duration_ms, explicit)`; `Playlist(id, uri, name, owner_name, images, total_tracks)`; `Device(id, name, type, is_active, volume_percent)`; `PlaybackState(is_playing, track: Track|None, progress_ms, shuffle, repeat: "off"|"context"|"track", device: Device|None, context_uri|None)`; `Page[T](items: tuple[T], total, offset, limit, has_next)`; `SearchResults(tracks: Page[Track], albums: Page[Album], artists: Page[Artist], playlists: Page[Playlist])`.

## api.py
`class SpotifyClient(session_provider)` — all methods raise `errors.*`, never raw `requests` exceptions. Retries: none automatic except one token refresh on 401.
Read: `playback_state() -> PlaybackState|None`, `devices() -> list[Device]`, `find_device(name) -> Device` (raises `DeviceNotFound`), `queue() -> (Track|None, list[Track])`, `recently_played(limit=20) -> list[Track]`, `saved_tracks(offset=0, limit=50) -> Page[Track]`, `saved_albums(offset, limit) -> Page[Album]`, `my_playlists(offset, limit) -> Page[Playlist]`, `playlist_items(id, offset, limit) -> Page[Track]`, `album(id) -> Album`, `album_tracks(id, offset, limit) -> Page[Track]`, `artist(id) -> Artist`, `artist_albums(id, offset, limit) -> Page[Album]`, `search(q, types=("track","album","artist","playlist"), limit=5, offset=0) -> SearchResults` (limit capped at 10), `library_contains(uris) -> list[bool]`.
Write: `transfer(device_id, play=False)`, `play(device_id=None, context_uri=None, uris=None, offset_uri=None, offset_position=None, position_ms=0)`, `pause()`, `resume()`, `next()`, `previous()`, `seek(ms)`, `set_shuffle(bool)`, `set_repeat(mode)`, `set_volume(pct)`, `add_to_queue(uri)`, `library_save(uris)`, `library_remove(uris)`.
Helper: `ensure_vinyl_device(settings) -> Device` (find by name; transfer if not active).

## auth.py
`login(client_id, client_secret|None, redirect_uri, open_browser=True) -> None` (local HTTP server on the redirect host/port, state check, code exchange, save 0600). `logout() -> None` (delete credentials + cache). `load_session() -> Session` with `.access_token()` that refreshes when <60 s left; raises `NotLoggedIn`. `import_env(path) -> (client_id, client_secret, redirect_uri)`.

## player.py
`class Player` (GDBus, works without a GLib main loop for one-shot calls, and offers signal subscription for the status helper):
`spotifyd_running() -> bool` (bus name `rs.spotifyd.instance*` or `org.mpris.MediaPlayer2.spotifyd*` present, or `systemctl --user is-active spotifyd`); `mpris_name() -> str|None`; `state() -> LocalState(status: "Playing"|"Paused"|"Stopped"|"Off", title, artist, album, length_us, position_us, art_url, volume)`; `play_pause()`, `next()`, `previous()`, `volume_step(delta_pct)` — use MPRIS when spotifyd is active, else fall back to `SpotifyClient` on the Vinyl device; `subscribe(callback)` for MPRIS PropertiesChanged + NameOwnerChanged (needs a GLib main loop); `start_spotifyd()` runs `systemctl --user start spotifyd`.

## status.py (bar) — Waybar protocol
Prints one JSON line per change: `{"text": "<glyph>", "alt": "playing|paused|off", "class": "playing|paused|off", "tooltip": "<pango-escaped lines>"}`. Never prints song text in `text`. Listens on `control_socket()` for one-word commands from `ctl`. Debounce: track change at most 1 per 1.0 s; volume ignored 0.5 s after a track change.

## panel (panel)
`panel.run(argv) -> int`. Uses only `api`, `player`, `settings`, `errors`, `models`, `paths`. Must run against `fake.FakeSpotify`/`FakePlayer` when `VINYL_BAR_FAKE=1` (for development and screenshots).

## fake.py (panel) and fake_player.py (bar)
Already committed by the coordinator (do not change without asking): `__init__.py`, `__main__.py`, `errors.py`, `models.py` (also holds `LocalState` used by `player.py`), `paths.py`, `settings.py`.

`fake.FakeSpotify` (panel agent) implements the full `SpotifyClient` surface with deterministic in-memory data (≥3 playlists, ≥30 liked songs, albums, artists, a queue, search over names) and can be told to raise any `errors.*`. `fake_player.FakePlayer` (bar agent) implements `Player` with settable `LocalState`. The core agent tests `api`/`auth`/`player` with its own HTTP and D-Bus mocks.

`cli.py` is owned by core; it imports `vinyl_bar.status`, `vinyl_bar.ctl` and `vinyl_bar.panel` lazily inside each subcommand so missing parts do not break other commands.
