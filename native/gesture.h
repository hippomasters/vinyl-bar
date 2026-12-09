/* Vinyl Bar: scroll gesture recognizer (no GTK; unit-tested on its own).
 *
 * Input: the scroll events GTK 3 gives a widget.
 *   - Touchpad (and other continuous sources): smooth deltas plus is_stop,
 *     the end of the gesture. Fed to vb_gesture_scroll() with VB_SRC_FINGER.
 *   - Mouse wheel: discrete notches (vb_gesture_notch()). GTK 3 on Wayland
 *     also sends a smooth event for each notch; feed it with VB_SRC_WHEEL and
 *     the recognizer drops it once it has seen a notch. On X11 a wheel only
 *     sends smooth events; then one unit of travel = one notch.
 *
 * Output: at most one vb_action per event.
 *   - A sideways swipe gives exactly one NEXT or PREV, at the moment the
 *     direction is clear. The rest of that gesture does nothing.
 *   - An up/down swipe gives VOLUME changes in whole percent while the
 *     fingers move, one 1 % change per unit of travel. The volume follows
 *     the finger position since the start of the gesture (like a knob), so
 *     a back-and-forth swipe goes up and down again, and nothing comes after
 *     the fingers stop. The module coalesces these small changes in time
 *     (coalesce.h).
 *   - A mouse wheel notch gives one VOLUME change of wheel_step_pct.
 *   - A gesture ends at is_stop or after quiet_gap_us without events. Every
 *     gesture starts from zero: nothing carries over.
 *
 * Times are in microseconds and only need to be monotonic.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum { VB_SRC_FINGER = 0, VB_SRC_WHEEL = 1 } vb_source;

typedef enum { VB_DIR_UP = 0, VB_DIR_DOWN, VB_DIR_LEFT, VB_DIR_RIGHT } vb_dir;

typedef enum { VB_ACT_NONE = 0, VB_ACT_NEXT, VB_ACT_PREV, VB_ACT_VOLUME } vb_kind;

typedef struct {
  vb_kind kind;
  int pct; /* VB_ACT_VOLUME only: signed change in percent (+3 = 3 % up) */
} vb_action;

typedef struct {
  /* A gesture ends after this long without events (if is_stop never came). */
  int64_t quiet_gap_us;
  /* Travel (GTK scroll units) on the larger axis before the direction is
   * decided. */
  double decide_travel;
  /* The larger axis must be at least this many times the smaller one. */
  double dominance;
  /* No clear axis after this much travel: the gesture is ignored. */
  double give_up_travel;
  /* Touchpad volume gain in percent per unit of vertical travel. The volume
   * position is round(travel * gain), counted from the gesture start. */
  double volume_pct_per_unit;
  /* Hysteresis for the volume position, in travel units. Must be less than
   * half a percent step (0.5 / volume_pct_per_unit). */
  double volume_hysteresis;
  /* Mouse wheel: percent per notch. */
  int wheel_step_pct;
  /* Swap NEXT and PREV (volume is not changed). */
  bool reverse;
} vb_gesture_config;

typedef enum {
  VB_AXIS_NONE = 0, /* not decided yet */
  VB_AXIS_X,
  VB_AXIS_Y,
  VB_AXIS_IGNORED
} vb_axis;

typedef struct {
  vb_gesture_config cfg;
  /* current touchpad gesture */
  bool active;
  int64_t last_us;
  double x, y;       /* signed travel since the gesture started */
  vb_axis axis;
  int volume_emitted; /* signed volume percent given in this gesture */
  /* mouse wheel */
  bool seen_notch;
  int64_t wheel_last_us;
  double wheel_x, wheel_y;
} vb_gesture;

/* Defaults tuned on tests/data/touchpad-trace-elan.log (see gesture.c). */
void vb_gesture_config_default(vb_gesture_config *cfg);

void vb_gesture_init(vb_gesture *g, const vb_gesture_config *cfg);

/* Forget the current gesture (for example when the pointer leaves). */
void vb_gesture_reset(vb_gesture *g);

vb_action vb_gesture_scroll(vb_gesture *g, int64_t t_us, double dx, double dy, bool is_stop,
                            vb_source src);

vb_action vb_gesture_notch(vb_gesture *g, int64_t t_us, vb_dir dir);

/* "next", "prev", "volume" or "none". */
const char *vb_action_name(vb_kind kind);

#ifdef __cplusplus
}
#endif
