# Changelog

## 0.3.0 (unreleased)

Bar input, rebuilt from measurements on a real touchpad
(docs/dev/DESIGN-v0.3-input.md).

### Added

- Native Waybar module `cffi/vinyl` (`vinyl_bar_waybar.so`, C, GTK 3). It
  sees each touchpad gesture from start to end: one song change per sideways
  swipe within ~20 ms, volume that follows the fingers smoothly (1 % changes,
  about 1 % per unit of travel, at most one message per 30 ms) and stops when
  they stop, 5 % per mouse wheel notch. No process per scroll step. Touch
  area at least 36 px wide, full bar height. Built and installed by
  `make install` and the Arch package.
- Control socket words `g-next`, `g-prev` and `g-vol <±pct>` for the module.
  They skip the burst debounce; the old words keep it.
- CI builds the module on Arch, Debian and Fedora, replays the recorded
  touchpad trace in C tests, loads the module in a Waybar-like host under
  headless Sway, and builds it from the sdist.
- `contrib/systemd/spotifyd-low-latency.conf`: an optional spotifyd drop-in
  with a 30 ms audio buffer. Volume changes are heard after 35–45 ms instead
  of ~150 ms (measured on a PipeWire laptop; no dropouts under full CPU load).

### Changed

- `custom/vinyl` is now the fallback; the Waybar snippet and CSS cover both.
- The Arch package is `x86_64`/`aarch64` (it holds compiled code) and depends
  on `gtk3`.

### Fixed

- Touchpad volume swipes on the native module changed the volume in audible
  jumps: one 5 % step (~3 dB with spotifyd's log volume curve) per 5 units of
  travel. The volume now moves in 1 % changes with the same total per swipe
  (1 % per unit of travel). The module adds the changes up and sends at most
  one `g-vol` per 30 ms (the rest at once when the fingers stop), so the
  helper's socket queue stays far from full. The helper starts each step from
  the volume it set last (for 1 s) instead of reading the player back, so no
  small step is lost while spotifyd is still applying the previous one; the
  volume stays within 0–100 %.
- Volume steps work before the player's volume has been changed once. A
  player whose MPRIS volume is unreadable, or (spotifyd 0.4.2) reads 1.0
  until its first change, made up swipes do nothing and down swipes jump to
  95 %. Vinyl Bar now takes the Spotify Web API level as the start value in
  that case and sets the volume over MPRIS. (Reproduced with test players;
  not yet confirmed on real hardware.)
- While the panel was open, its transparent click catcher covered Waybar, so a
  tap on the bar icon (to close the panel) and swipes on it did nothing. The
  catcher now covers only the screen area that bars leave free. The panel
  stays where it was.
- Short lists (for example a playlist with 5 to 8 songs, or a short queue)
  scroll to the last song again. Before, scrolling made Now Playing compact,
  the list then fit, it jumped back to the top and Now Playing grew again: the
  panel jittered and the last songs could not be reached. Now Playing now
  becomes compact only if the list can still scroll after that, and grows back
  only when you scroll to the top.
- spotifyd could stay `active (running)` but lose its Spotify connection
  for good (log: `Websocket peer does not respond.`; librespot 0.8.0 does
  not recover from it). Spotify then listed no device and the panel said
  "Spotify player not found" until a manual `systemctl --user restart
  spotifyd`. The bar helper now has a player watchdog: when the spotifyd user
  service is active, no Spotify MPRIS player is present and Spotify has not
  listed `device_name` for at least 60 s (2 checks), it restarts spotifyd, at
  most once every 10 minutes, never while offline. A "player not found" from a
  bar or panel command checks at once. The panel shows "Reconnecting the
  player…" after a restart, and `vinyl-bar doctor` reports "spotifyd active
  but not connected to Spotify". New setting `player_watchdog` (default
  `true`). (Tested with fakes; not yet confirmed on real hardware.)

## 0.2.0 (9 December 2026)

Vinyl Bar now runs on more desktops and players, not only Hyprland with a
patched spotifyd.

### Added

- Window mode: if gtk4-layer-shell is not usable (GNOME, X11, or the library is
  missing), the panel opens as a normal 420 × 600 window. Esc or focus loss
  closes it.
- Settings `panel_mode`, `panel_anchor` and `panel_margin`. On Sway the panel
  opens on the focused output. Other layer-shell compositors use a fixed
  corner.
- Setting `mpris_bus_prefix`. With `auto`, Vinyl Bar finds spotifyd, then the
  official Spotify app, then any MPRIS player named like Spotify.
- `vinyl-bar doctor [--test-playback]`: checks the setup and prints one fix
  per problem.
- Stock spotifyd fallback: if the player refuses a single song (403
  "Restriction violated"), Vinyl Bar plays the song inside its album.
- The panel sends play/pause, next, previous, seek and volume to the local
  player over MPRIS first, when that player is the active device.
- Install with `make install`, pip (`pyproject.toml`) or the Arch PKGBUILD
  (`vinyl-bar-git`).
- CI on GitHub Actions: Arch, Debian trixie and Fedora, with GUI tests under
  headless Sway and a PKGBUILD build on Arch.
- `THIRD-PARTY.md` and this changelog.

### Changed

- Python 3.11 or newer is enough.
- HTTP 500/502/503/504 errors now show "Spotify is not answering. Try again in a
  moment." Reads and safe commands are retried once after 1 s.
- Open in Spotify closes the panel after the link opens and explains failures.
- `VINYL_BAR_DEV_WINDOW` is removed. Window mode is now a normal fallback.
- Developer documents moved to `docs/dev/`.

### Fixed

- Open in Spotify crashed the panel on Hyprland (Wayland protocol error 71).
  The link now opens without a parent window.
- The panel could not pause while Spotify's servers returned 5xx errors.
- In window mode, a click on the bar icon could close the panel and then open
  it again.

### Verified on real hardware

Arch Linux, Hyprland, Waybar, Spotify Premium:

- `vinyl-bar doctor` passes.
- With stock spotifyd 0.4.2, a single song falls back to its album and plays the
  right song.
- A song from Liked Songs plays inside Liked Songs, and Next follows the Liked
  order.
- MPRIS seek, volume and pause work on spotifyd.

Not verified on real hardware: the official Spotify client, Sway, KDE Plasma,
GNOME window mode, X11.

### Fixed

- "Open in Spotify" closed the panel on Hyprland and opened nothing (Wayland
  protocol error 71). The link now opens and the panel closes so the page is
  visible.
- A short internet outage ("Bad gateway") left the panel unable to pause. Play,
  pause, seek and volume now go to the local player first.
- The player-off state now names your player and shows the Start button only
  for spotifyd.
- Long info lines wrap instead of being cut off.
- Shuffle, repeat and volume on a player that has not started a song yet show
  "Start a song first" instead of a server error.

## 0.1.0 (8 December 2026)

First working version, for Hyprland, Waybar and spotifyd.

- Waybar module `custom/vinyl`: one glyph, a tooltip with the song and time,
  updates from MPRIS events.
- Touchpad controls on the icon: tap opens the panel, two-finger tap plays or
  pauses, two-finger swipes change the song (one per second) and the volume.
- `vinyl-bar ctl` sends commands to the bar helper over a private UNIX socket.
- Hyprland 4-finger swipe gesture for previous and next song.
- GTK 4 glass panel on a layer surface: Now Playing, Library, Search, Queue,
  devices, song menu, keyboard shortcuts and settings.
- Liked Songs plays as Spotify's Liked Songs context.
- Login with your own Spotify app (Authorization Code, or PKCE without a
  secret). `vinyl-bar logout` deletes the local credentials and cache.
- Cover art cache with a size limit.
- Private file handling for credentials, locks and the socket; HTTPS-only cover
  downloads; escaped song titles in notifications.
- Fake Spotify data for tests and screenshots (`VINYL_BAR_FAKE=1`).
- Released into the public domain (The Unlicense).
