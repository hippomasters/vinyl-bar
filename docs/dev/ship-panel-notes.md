# ship-panel notes (v0.2, package B)

Branch `ship-panel`, from main `5e8b6a4`. Owns `vinyl_bar/panel/*` except
`controller.py`, and the panel tests.

## What changed

### Window mode
- `panel_mode` (`auto` | `layer` | `window`, read with `getattr`, default `auto`).
  `position.choose_mode()`: `window` when the setting says so or when
  gtk4-layer-shell is not usable (GNOME, X11, KDE without the protocol, missing
  library). `layer` that cannot work falls back to a window with one stderr line;
  the panel no longer exits.
- The window is the same `PanelWindow` without layer-shell: undecorated,
  not resizable, 420x600, title "Vinyl Bar", same CSS. No click catcher.
- Esc closes (same key handler as layer mode).
- Focus loss closes: `notify::is-active` false after it was true, checked again
  after 150 ms (`FOCUS_GRACE_MS`). Popover menus (song menu, device list) do
  not close it (checked on headless sway with a keyboard on the seat).
- Single instance and `toggle` work as before (same `Gtk.Application` id).
- Bar-icon race: a click on the bar icon takes focus first (the panel closes),
  then Waybar runs `vinyl-bar toggle`, which would open it again. On a
  focus-loss close the panel writes `$XDG_RUNTIME_DIR/vinyl-bar-panel.closed`
  (0600, no symlink follow, private runtime dir only). A `toggle` within 0.8 s
  of that mark exits without opening and removes the mark (`closemark.py`).
- Removed `VINYL_BAR_DEV_WINDOW` and the "development only" text in `layer.py`.
  README lines about it (README.md "Production requires layer-shell…
  `VINYL_BAR_DEV_WINDOW=1`") are not mine; package D must update them.
- No blur in window mode: the Hyprland blur rule matches the layer namespace
  only. The glass is still drawn, just not blurred.

### Placement (layer mode)
- `panel_anchor` (`auto`, `bottom-right`, `bottom-left`, `top-right`,
  `top-left`, `bottom-center`, `top-center`) and `panel_margin` (int ≥ 0,
  default 56), both read with `getattr`; bad values fall back to defaults.
- Compositor from the environment (`position.detect_compositor`):
  `HYPRLAND_INSTANCE_SIGNATURE` → hyprland, `SWAYSOCK` → sway, then
  `XDG_CURRENT_DESKTOP` (Hyprland / sway / GNOME, ubuntu, unity / KDE), else other.
- `auto`: Hyprland → the v0.1 cursor maths (`hyprctl cursorpos`,
  `hyprctl -j monitors`), with `panel_margin` as bottom margin; Sway →
  focused output from `swaymsg -t get_outputs`, bottom-right; other → bottom-right,
  output chosen by the compositor.
- Explicit anchors override. Side anchors keep the 15 px edge gap; centre
  anchors anchor only TOP or BOTTOM, so layer-shell centres them. Top anchors use
  `panel_margin` from the top. On Hyprland and Sway the explicit anchor goes to the
  monitor under the pointer / the focused output.
- Tools run with argv lists, `timeout=1.0`, never a shell; any failure falls back
  to bottom-right.
- `position.layer_edges()` turns a placement into layer-shell anchors. For
  bottom-right it gives BOTTOM then RIGHT with the same margins as v0.1.

## Files
- `vinyl_bar/panel/position.py` — anchors, settings readers, mode choice,
  compositor detection, Sway parsing, `fixed_placement`, `resolve`, `layer_edges`.
- `vinyl_bar/panel/closemark.py` — new; focus-loss close mark.
- `vinyl_bar/panel/app.py` — mode choice, placement from settings, focus-loss close,
  toggle race guard.
- `vinyl_bar/panel/window.py` — anchors from `layer_edges`; removed unused
  `placement()` helper.
- `vinyl_bar/panel/layer.py` — docstring, removed `dev_window_allowed()`.
- `tests/test_panel_position.py` — every anchor, compositor detection, Sway parsing,
  settings fallbacks, mode choice, subprocess argv/timeout, tool timeout.
- `tests/test_panel_window_mode.py` — new; close mark, layer edges, process tests
  (window opens 420x600 titled "Vinyl Bar"; second toggle closes; `panel_mode=window`;
  Esc closes; focus loss closes and the next toggle is swallowed).
- `tests/_panel_run.py` — new; runs the panel with `VINYL_TEST_NO_LAYER=1`
  (simulates layer-shell not usable) or `VINYL_TEST_MODE=window`.
- `tests/panel_screens.py` — test-only `VINYL_SCREEN_MODE/ANCHOR/MARGIN/NO_LAYER/FULL`.

## Verified (headless sway, fake data)
- Layer mode is pixel-identical to main `5e8b6a4`: now-playing, library and queue,
  in paused and off states, byte-for-byte equal screenshots; also with `SWAYSOCK`
  set (the Sway path). The playing state differs run to run only in the spinning
  disc area (animation), for old and new code alike.
- Window mode renders the same panel (sway floats it, centred); song menu and device
  list popovers stay open with a keyboard on the seat.
- `top-right` anchor: panel at x 1485–1905, y 56–656 on 1920x1080.

## Not verified
- GNOME (Mutter) and X11 for real: window placement, focus-loss events, and
  transparent corners on X11 (needs a compositing window manager; without one
  the corners may be black).
- Hyprland for real (no Hyprland in the sandbox); the cursor maths is unit-tested
  and unchanged.
- Headless sway has no keyboard: GTK reports window focus only when the seat has
  one, so the process tests keep a `wtype` virtual keyboard on the seat.
- Settings fields come from `ship-core`; before that merge `settings.load()` drops
  them, so only defaults apply. Tests set them on the object directly.
