# Vinyl Bar v0.3 — bar input, redesigned (draft for approval)

Status: DRAFT, 9 Dec 2026. Nothing changed yet. Based on measurements on the owner's laptop (Arch, Hyprland 0.57, Waybar 0.16.0, ELAN touchpad) and on Waybar 0.16.0 source code, not on code comments.

## 1. What is broken, with evidence

| # | Symptom (owner) | Evidence | Root cause |
|---|---|---|---|
| 1 | Two-finger swipes on the icon do nothing, or do the wrong thing | Touchpad recorder: 12 clean swipes (right/left/up/down). Vinyl Bar received 0 commands. Earlier run: a right swipe arrived as `prev`. | Waybar `src/AModule.cpp` `getScrollDir()`: smooth-scroll deltas are added to `distance_scrolled_x_/y_` across ALL gestures and are reset only when one axis passes `smooth-scrolling-threshold`. There is no reset when a gesture ends. A short swipe stays under the threshold; its leftover is added to the next swipe, so a later swipe can fire in the old direction. Vertical is checked before horizontal. |
| 2 | Swipes on the icon do nothing while the panel is open | Panel processes were open during the failed swipes; `hyprctl layers` shows the click-catcher on the same layer as Waybar, created later, so it is on top. | The full-screen click-catcher layer covers Waybar. |
| 3 | Gestures lag "real bad" | One event: 50 ms process, volume changes after ~100 ms. Burst of 25 events (one swipe): first change after 326 ms, changes kept arriving for 3 s. | Waybar starts a new `sh -c "vinyl-bar ctl …"` process (a full Python start) for EVERY scroll step. |
| 4 | Volume swipe works only "after I set the volume once" | MPRIS `Volume` reads 0.75 now; not reproduced yet. | Not proven. Check in the new design's tests (spotifyd may not report Volume until it is set once). |
| 5 | Four-finger left "restarts the song" | Log: four-finger left = `prev`. | Works as designed today: Previous restarts the song when it has played more than ~3 s (Spotify rule). Needs a decision (D2). |
| 6 | Short playlist (6 songs) jitters, last songs unreachable | Being fixed on branch `fix-scroll` (agent). | Suspected feedback loop of the compact Now Playing; the agent must prove it with a failing test first. |

Waybar cannot give a custom module (`"custom/…"`) the scroll deltas or the end of a gesture. So #1 and #3 cannot be fixed properly while the icon is a custom module.

## 2. Proposed design

### 2.1 Native Waybar module (CFFI) — replaces `custom/vinyl`
Waybar 0.16 loads C shared libraries as modules (`"cffi/vinyl"`, `waybar-cffi(5)`). The module lives inside Waybar's process:
- Draws the icon (same glyphs, same white colour) and the tooltip.
- Gets every `GdkEventScroll` with `delta_x`, `delta_y` and `is_stop` (end of the touchpad gesture), and every click.
- Runs a gesture recognizer (2.2) and sends one short message per decision to the Vinyl Bar helper over the existing UNIX socket (non-blocking, never freezes Waybar).
- Starts no process per event. Clicks: tap still runs `vinyl-bar toggle` (one process per tap is fine).
- Written in C (GTK 3, glib only). About 400–600 lines. Built with meson. Unit-tested gesture logic in C; recorded real event traces replayed in tests.

### 2.2 Gesture recognizer (one swipe = one action)
- A gesture starts with the first scroll event after the last `is_stop` (or after 250 ms with no events).
- Direction is decided once per gesture, from the larger axis after a minimum travel (tuned from recorded traces of this touchpad, not guessed).
- Song change: fires once per gesture, immediately when the direction is decided (low latency). Never twice in one gesture. Leftover distance is discarded at gesture end.
- Volume: steps while the fingers move (e.g. 5 % per N units of travel), sent as absolute targets so a late message cannot overshoot.
- Mouse wheel (discrete events): one notch = one step, as today.
- `swipe_reverse` setting kept.

### 2.3 Helper and panel
- Helper keeps the socket; adds a `vol-set <pct>` message and timestamps every message for latency logs (`VINYL_BAR_DEBUG=1`).
- Panel: the click-catcher must not cover the bar. Use layer-shell exclusive zone 0 so the compositor keeps Waybar's area free; tap and swipe on the icon keep working while the panel is open (tap closes it).
- Volume (#4): reproduce first with a test against a fake MPRIS player without `Volume`; then fix the fallback.

### 2.4 Without Waybar CFFI
`custom/vinyl` and the `vinyl-bar ctl` commands stay as a fallback for other bars and keybinds, documented with its limits.

## 3. Tests and acceptance (all on real hardware before release)
- Record 20 real swipes per direction on this laptop (touchpad trace + module trace). Replay them in CI tests.
- Acceptance on the laptop: 20/20 swipes per direction do the right action exactly once; first action within 100 ms of the gesture start; volume follows the fingers with no trailing changes after the fingers stop; same with the panel open; four-finger swipes unchanged.
- CI: C unit tests + replay tests + the existing 578 tests on Arch, Debian, Fedora; packaging builds the module (PKGBUILD, Makefile, Debian/Fedora deps documented).

## 4. Decisions for the owner

| # | Question | Options |
|---|---|---|
| D1 | Bar input | **A (recommended): native Waybar module in C** as above. Needs a C compiler to build (packages provide it). / B: keep the custom module and tune it (cannot fix the leftover-distance and per-event-process problems; known limits stay). |
| D2 | Previous (swipe left, four-finger left, ⏮) | A: like Spotify: restart the song if it played more than 3 s, otherwise previous song. / B: always go to the previous song. |
