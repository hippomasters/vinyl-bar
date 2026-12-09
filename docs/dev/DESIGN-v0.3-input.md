# Vinyl Bar v0.3 — bar input, redesigned

Status: APPROVED 9 Dec 2026: D1 = A (native Waybar module in C), D2 = A
(Previous keeps the Spotify rule). Based on measurements on the owner's laptop (Arch, Hyprland 0.57, Waybar 0.16.0, ELAN touchpad) and on Waybar 0.16.0 source code, not on code comments.

Built on branch `native-bar` (section 5 lists what differs from this draft).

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

## 5. As built (branch `native-bar`)

Parameters, tuned on `tests/data/touchpad-trace-elan.log` (16 gestures; the
reasons are at the top of `native/gesture.c`):

| Parameter | Value | From the trace |
|---|---|---|
| Gesture end | `is_stop`, or 250 ms without events | longest pause inside a gesture 164 ms; shortest between gestures 462 ms |
| Direction decided at | 1.5 units on the larger axis | sideways swipes reach it 7–21 ms after the first event; smallest real gesture 2.1 units |
| Dominance | larger axis ≥ 2 × smaller | sideways: no vertical travel (axis lock); up/down: ≤ 0.06 x per y at the decision |
| Diagonal give-up | 6 units without a clear axis | — (nothing happens) |
| Volume | 1 % per unit of travel (position = round(travel)), 0.3 unit hysteresis; at most one `g-vol` per 30 ms, flushed at `is_stop` | 15 units = 15 %, 20 units = 20 %, in 1 % changes (0.3.0 before release: 5 % steps per 5 units, heard as jumps) |

Differences from the draft:

- Up/down swipes in the trace often go back and forth inside one gesture
  (e.g. 29 units up, then 49 down). The volume follows the finger position
  like a knob, so it goes back down too, and stops with the fingers.
- Volume is sent as relative steps (`g-vol ±pct`), not absolute targets: the
  module does not know the player's volume. The helper adds queued steps
  together, so a burst cannot run behind.
- The helper's `swipe_reverse` setting also applies to `g-next`/`g-prev`.
- #4 (volume only after a manual change): spotifyd 0.4.2 caches its MPRIS
  `Volume` at 1.0 until a librespot VolumeChanged event (source:
  `src/dbus_mpris.rs`). librespot 0.8 also sends that event when the device
  becomes active (`connect/src/spirc.rs` `handle_activate`), so on the laptop
  the stale window may be short or absent; the cause is not proven there.
  Reproduced with fake players (stale 1.0, and unreadable until set) and
  fixed in `Player.volume_step` for both; confirm on the laptop.
- 2.3 panel click-catcher (#2) and the `vol-set` message are not part of this
  branch.
- Known limit: Linux queues at most `net.unix.max_dgram_qlen` (default 10)
  datagrams for the helper. If the helper's main loop stalls, extra volume
  steps are dropped (logged), never delayed. The 30 ms coalescing keeps the
  module at ~33 messages per second at most, so the queue only fills if the
  helper's main loop stalls for about 300 ms.
