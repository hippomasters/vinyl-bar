# ship-core notes (v0.2, package A)

Branch `ship-core`. What changed, for the coordinator and package B.

## Settings added (`vinyl_bar/settings.py`)

| Field | Default | Valid values |
|---|---|---|
| `mpris_bus_prefix` | `"auto"` | `"auto"` or a bus name prefix such as `"org.mpris.MediaPlayer2.spotify"` |
| `panel_anchor` | `"auto"` | `auto`, `bottom-right`, `bottom-left`, `top-right`, `top-left`, `bottom-center`, `top-center` |
| `panel_margin` | `56` | int, 0–1000 (px) |
| `panel_mode` | `"auto"` | `auto`, `layer`, `window` |

A bad value falls back to its default; other fields are kept (same as before).
Constants for B: `settings.PANEL_ANCHORS`, `settings.PANEL_MODES`.

## Stock-spotifyd fallback

- `api.RestrictionViolated` (a `Forbidden`) is raised for 403 "Restriction violated" on `/me/player*`.
- `api.SpotifyClient.track(id)` (new) and `play_tracks(uris, offset_uri=None, device_id=None, context_uri=None) -> "uris" | "context" | "album"`.
- `play_tracks` first sends a normal `uris` play. On `RestrictionViolated` it retries once as a context play that starts at the chosen song (`offset.uri`):
  - `context_uri` given (songs from a playlist, album or Liked Songs) -> that context;
  - otherwise -> the song's album (one `GET /tracks/{id}`).
- The device ID is remembered in the client for this process, so the next play skips the `uris` try.
- Errors: if the retry fails, its error is raised. If the song has no album or is not a `spotify:track:` URI, the original restriction error is raised. Other errors (Premium, 404, 5xx) are not retried. Nothing reports success unless a play succeeded.
- `Controller.play_uris(uris, offset_uri=None, context_uri=None)` uses `play_tracks` and emits one `info` line the first time per panel process:
  - album: "This player can't start single songs; playing from the album instead." (plan text)
  - known list: "This player can't start single songs; playing from the list instead."
- `FakeSpotify(uris_restricted=True)` or `VINYL_BAR_FAKE_STOCK_SPOTIFYD=1` acts like stock spotifyd.

For B / coordinator:
- `views.py` does not pass `context_uri` yet. The Library "Liked" list (`play_uris(uris[i:])`) would get the Liked context on stock spotifyd if it passed `context_uri=ctx.ctl.client.liked_context_uri()` (looked up off the GTK thread). Until then those songs fall back to their album.
- The info line is ellipsized at 420 px ("This player can't start single songs: playing from th…", seen in a headless-sway screenshot). The label in `window.py` needs wrapping, or the text needs to be shorter. I kept the plan text.

## Any player (`vinyl_bar/player.py`)

- `mpris_name()` with `"auto"`: `org.mpris.MediaPlayer2.spotifyd*`, then `org.mpris.MediaPlayer2.spotify*` (official app), then any `org.mpris.MediaPlayer2.*` whose `Identity` contains "spotify" (any case; looked up once per name). With an explicit prefix only that prefix matches (exact name or `prefix.*`).
- `spotifyd_running()` (alias `player_running()`) means "the configured player is running". `rs.spotifyd.*` names and `systemctl --user is-active spotifyd` count only when the configured player is spotifyd (`auto` or a spotifyd prefix).
- `can_start_player()` (new): true only when the configured player is spotifyd and `systemctl --user show --property=LoadState --value spotifyd.service` says `loaded`. Cached 30 s. `start_spotifyd()` refuses with "Start your Spotify player" when the configured player is not spotifyd.
- NameOwnerChanged now wakes the status helper for the official app, the configured prefix, or new MPRIS names in `auto` mode (players already known not to be Spotify are ignored).
- `Controller.off_hint() -> (text, show_start_button)` and event `player-hint(text, show_button)` (emitted on change, before the mode change): `("spotifyd is stopped.", True)` or `("Start your Spotify player.", False)`. **B must use it in `nowplaying.py`**: today it always shows "spotifyd is stopped." and the start button.
- `FakePlayer.can_start` / `VINYL_BAR_FAKE_PLAYER=other` simulate a player systemd cannot start.

## `vinyl-bar doctor [--test-playback]` (`vinyl_bar/doctor.py`)

Prints ✓ / ✗ / – (not checked) lines, with one `Fix:` line under each ✗.
Checks: Python, PyGObject, GTK 4, libadwaita, gtk4-layer-shell (loaded and `is_supported()` in a child process), Wayland/X11, desktop (Hyprland/Sway/KDE/GNOME/other from env), login, Spotify reachable, device by name (lists the devices Spotify sees), MPRIS player, spotifyd version, single-song play (only with `--test-playback`; pauses again if nothing was playing before), Waybar running (`pgrep -x waybar`).
Exit 0 when the essentials pass: Python 3.11+, PyGObject, GTK 4, libadwaita, login, Spotify reachable. Other ✗ lines do not change the exit code.

## Tests

New: `tests/test_controller.py`, `tests/test_doctor.py`, `tests/test_core_gui.py`; more cases in `test_api.py`, `test_player.py` (incl. a real-GDBus Identity lookup), `test_settings.py`, `test_fake.py`, `test_fake_player.py`, `test_cli.py`.
Changed: `test_integrated_review.py` — the old test expected a restricted single-song play to end as an error after one request; it now expects the album retry (success case) and an error only when the retry is refused too.

Known flaky panel tests (not changed here; both also seen on `main` 5e8b6a4 or explained by timing): `test_panel_gui.PanelGtkTest.test_cover_request_from_previous_track_is_ignored` (reads the cover before the async cover load ends; failed once in my full runs, passed 6/6 alone) and `test_failed_playback_write_restores_confirmed_state` (a poll's "ok" can hide the error line; failed 1/4 on unchanged `main`, 0/4 on this branch).

## Spotify not answering (field bug, 8 Dec: 502 during an internet drop)

- `api.ServerUnavailable` (an `ApiError`, keeps `.status`) for HTTP 500/502/503/504. Its message: "Spotify is not answering. Try again in a moment." (was "Spotify error 502: Bad gateway").
- One retry after `SERVER_RETRY_DELAY_S` (1 s) for all GET reads and for pause, resume, next, previous, seek and volume. Never for play (`uris` or context), add_to_queue, transfer, shuffle, repeat or library writes. Note: next/previous are retried as asked; if a 5xx came after Spotify already did the skip, the retry skips a second time.
- Panel: play/pause, next, previous, seek and volume now go over the local player first (`Player.local_command("Play"|"Pause"|"Next"|"Previous")`, `local_seek(ms)` = MPRIS `SetPosition` with the track ID, else relative `Seek`; `local_set_volume(pct)` = MPRIS `Volume`). Rule: the displayed device is active and its name is `settings.device_name`, and an MPRIS player is present. If not, or MPRIS fails, the old Web API path runs on the displayed device (same device targeting as before). Shuffle, repeat, play, queue and transfer still use the Web API.
- After a local command the panel keeps its optimistic state; the next Web API poll may lag or fail while Spotify is down.
- Limit: with `mpris_bus_prefix = "auto"`, if spotifyd's MPRIS name is gone but the official Spotify app runs, the local command goes to the official app. Not checked on a real desktop.
- `FakePlayer.local_mpris` (default False, so `VINYL_BAR_FAKE=1` still drives FakeSpotify) turns the local commands on in tests.

## Not verified against real Spotify

- The fallback against a real stock spotifyd (only the measured 403 body and the measured context play behaviour are used, through mocks/fakes).
- `GET /tracks/{id}` in Development Mode (assumed allowed, like `/albums/{id}`).
- The official Spotify client and Identity matching on a real desktop (only fake and private-bus D-Bus tests).
- `systemctl --user show` output on a real host.
- `vinyl-bar doctor` was run here in the sandbox only (not logged in, no Waybar, no spotifyd); `--test-playback` only against the fake.
- `INTERFACE.md` was not updated (coordinator-owned); the new API above should go there. (Done later: `docs/dev/INTERFACE.md` v0.2.)
- The local-first path against real spotifyd during a real outage (tested with a fake player and a private D-Bus service that implements `SetPosition`/`PlayPause`). spotifyd's `SetPosition` support is assumed from MPRIS; if it refuses, the panel falls back to the Web API.
