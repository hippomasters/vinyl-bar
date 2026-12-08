# Ship plan v0.2 — make Vinyl Bar usable by others

Owner decision (8 Dec 2026): "make it shippable and make it work for everyone to an extent possible." License: The Unlicense (public domain). Keep the approved look and all current behaviour on the owner's setup (Arch + Hyprland + Waybar + patched spotifyd) unchanged unless a row below says otherwise.

## Facts this plan relies on (verified 8 Dec 2026 on the owner's laptop)
- Stock spotifyd 0.4.2 rejects Web API plays that use `uris` with 403 `Player command failed: Restriction violated` (librespot bug, fixed by unmerged librespot PR #1870). Context plays (`context_uri` album/playlist/`spotify:user:<id>:collection` + `offset`) work on stock spotifyd.
- Liked Songs context `spotify:user:<id>:collection` + offset uri plays correctly and `next` follows Liked order.
- The Web API controls any Spotify Connect device (official Spotify app, spotifyd, librespot, phones, speakers).
- gtk4-layer-shell does not work on GNOME (no wlr-layer-shell) or X11. `hyprctl` exists only on Hyprland.

## Work packages (parallel branches; each owns only its files)

### A. `ship-core` — player-agnostic playback (owns api.py, player.py, settings.py, cli.py, fake.py, fake_player.py, status.py, ctl.py, panel/controller.py, their tests)
1. **Stock-spotifyd fallback.** When a `uris` play fails with 403 whose message contains `Restriction violated`, retry once as a context play: single song -> its album context with `offset_uri`; list from a known context (playlist/album/liked) -> that context. Remember per device for this session that `uris` plays fail, and go straight to the fallback next time. Never report success unless the retry succeeded. Show one info line the first time: "This player can't start single songs; playing from the album instead."
2. **Any player.** Settings: `device_name` (default `"Vinyl"`), new `mpris_bus_prefix` (default `"auto"`: try `org.mpris.MediaPlayer2.spotifyd`, then `org.mpris.MediaPlayer2.spotify` (official client), then any MPRIS player whose `Identity` contains "Spotify"). `systemctl --user start spotifyd` button only when the configured player is spotifyd and a `spotifyd` user unit exists; otherwise the off-state says "Start your Spotify player".
3. **First-run doctor.** New `vinyl-bar doctor`: prints a checklist with ✓/✗ and one fix line each: Python version, PyGObject, GTK4, libadwaita, gtk4-layer-shell usable on this session, Wayland vs X11, compositor (Hyprland/Sway/KDE/GNOME/other via env), login present, Spotify reachable, device found by name, MPRIS player found, spotifyd version + whether `uris` plays work (only if user passes `--test-playback`, because it starts music), Waybar running. Exit 0 when the essentials pass.
4. **Settings additions** (consumed by B): `panel_anchor` (`"auto"`, `"bottom-right"`, `"bottom-left"`, `"top-right"`, `"top-left"`, `"bottom-center"`, `"top-center"`), `panel_margin` (int px, default 56 = Waybar 38 + 10 + 8), `panel_mode` (`"auto"`, `"layer"`, `"window"`). Validate like existing fields.
5. Keep every existing test green; add tests for each row above.

### B. `ship-panel` — run on more desktops (owns panel/ except controller.py; panel tests)
1. **Window mode.** If layer-shell is not usable (GNOME, X11, or `panel_mode = "window"`), open a normal undecorated, non-resizable 420×600 window instead of exiting, titled "Vinyl Bar", same look, Esc closes, closes on focus loss. Remove the "dev only" wording; it is a supported fallback.
2. **Placement.** `panel_anchor = "auto"`: Hyprland -> current cursor maths; Sway -> `swaymsg -t get_outputs` focused output, anchor bottom-right; other layer-shell compositors -> bottom-right. Explicit anchors override. Top anchors use `panel_margin` from the top (for top bars). Keep the 15 px edge clamp.
3. Keep the approved look pixel-identical in layer mode. Screenshot window mode and a top-anchored panel into `/workspace/hermes/spotify-menu/build-screens/v0.2/`.

### C. `ship-pack` — install anywhere, CI (owns pyproject.toml, Makefile, packaging/, .github/, tests/test_packaging.py; may add `vinyl_bar/data/` only for non-code files)
1. `pyproject.toml` (setuptools, no compiled code, `requires-python >= 3.11`, deps: `requests`; PyGObject documented as a system package, not a pip dep), console entry point `vinyl-bar = vinyl_bar.cli:main`, package data (`panel/style.css`, contrib files).
2. `Makefile`: `make install PREFIX=~/.local` / `make uninstall` (copies package + launcher + contrib to share/vinyl-bar; no sudo by default). Keep `bin/vinyl-bar` working from a git clone.
3. `packaging/arch/PKGBUILD` (`vinyl-bar-git`, depends on python python-requests python-gobject gtk4 libadwaita gtk4-layer-shell; optdepends spotifyd waybar playerctl). Validate with `makepkg --printsrcinfo` in an Arch container.
4. Clean-container install + test runs: Arch (`archlinux:latest`), Debian trixie, Fedora latest: install system deps, `make install`, run the non-GUI test suite, and the GUI suite under headless sway where the distro packages gtk4-layer-shell. Record exact package names per distro in `packaging/DEPENDENCIES.md`.
5. `.github/workflows/tests.yml`: same matrix as far as practical (at least Arch + Debian), non-GUI tests + headless-sway GUI tests.

### D. After A–C merge — docs and release (separate step)
User-facing README (what it is, screenshots, requirements matrix by desktop, Spotify developer app setup with screenshots-free steps, player choices incl. stock spotifyd limits and how to build the patched one, install per distro, Waybar/Hyprland/Sway/KDE snippets, no-Waybar keybinds, troubleshooting via `vinyl-bar doctor`, uninstall), `THIRD-PARTY.md` (runtime deps and their licenses, Spotify trademark note), `CHANGELOG.md`, move internal build docs to `docs/dev/` and remove owner-specific paths and IDs, tag `v0.2.0` + GitHub release.

## Rules for every agent
- Sandbox only; never touch the owner's host. Never push. Commit on your branch with author `Aditya Gadwal <237522030+hippomasters@users.noreply.github.com>` (already the git config).
- Test first. Full suite command: `XDG_RUNTIME_DIR=/tmp/xdg-rt WAYLAND_DISPLAY=wayland-1 PYTHONPATH=/usr/lib/python3/dist-packages:$PWD dbus-run-session -- /usr/bin/python3 -m unittest discover -s tests -q` (start headless sway first if it is not running).
- No new runtime dependencies beyond what is listed. Plain short English in UI strings and docs.
- Use native read/write/patch tools for edits; avoid `python -c`/heredoc shell edits (they trigger approval prompts).
- Report: commits, files, real test output, what is not verified.
