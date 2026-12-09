/* Vinyl Bar: scroll gesture recognizer. See gesture.h for the contract.
 *
 * Default values, tuned on tests/data/touchpad-trace-elan.log (16 real
 * gestures on the owner's ELAN touchpad; GTK reports one event every ~7 ms):
 *
 * quiet_gap_us = 250 ms
 *     Longest pause inside one gesture: 164 ms (slow up/down swipe).
 *     Shortest pause between two gestures: 462 ms. 250 ms keeps a margin on
 *     both sides. 15 of 16 gestures end with is_stop; the gap is for the one
 *     that does not (and for devices that never send is_stop).
 * decide_travel = 1.5 units
 *     Sideways swipes reach 1.5 units 7-21 ms after the first event, so the
 *     song changes within ~20 ms. The smallest real gesture moved 2.1 units,
 *     so every recorded gesture is decided.
 * dominance = 2.0
 *     At the decision, sideways swipes have no vertical travel at all (the
 *     compositor locks the axis: delta_y is exactly 0); up/down swipes have
 *     at most 0.06 x per y. 2.0 accepts swipes up to ~26 degrees off the
 *     axis and is far from both.
 * give_up_travel = 6.0 units
 *     A swipe that is still diagonal after this is ignored: doing nothing is
 *     better than the wrong action.
 * volume_pct_per_unit = 1.0 %
 *     The same gain as the old 5 % per 5 units, in 1 % changes instead of
 *     5 % jumps. Recorded up/down swipes travel 2-21 units: 2-21 %.
 *     The position is round(travel), so the first 1-2 % come at the
 *     decision (1.5 units, fast feedback) and the end position is within
 *     0.5 + hysteresis = 0.8 % of the travel.
 * volume_hysteresis = 0.3 units
 *     A change needs the finger 0.3 units past the half-way point between
 *     two positions, so a finger must move back 2 x 0.3 = 0.6 units to undo
 *     a change: jitter smaller than that never flips the volume up and down.
 *     Less than 0.5, so the position never lags a whole percent.
 * wheel_step_pct = 5 %
 *     One wheel notch, as before.
 */
#include "gesture.h"

#include <math.h>
#include <stddef.h>

/* Wheel: a half notch is forgotten after this pause (X11 smooth wheels). */
#define WHEEL_FORGET_US 500000

void vb_gesture_config_default(vb_gesture_config *cfg) {
  cfg->quiet_gap_us = 250000;
  cfg->decide_travel = 1.5;
  cfg->dominance = 2.0;
  cfg->give_up_travel = 6.0;
  cfg->volume_pct_per_unit = 1.0;
  cfg->volume_hysteresis = 0.3;
  cfg->wheel_step_pct = 5;
  cfg->reverse = false;
}

void vb_gesture_init(vb_gesture *g, const vb_gesture_config *cfg) {
  vb_gesture zero = {0};
  *g = zero;
  if (cfg)
    g->cfg = *cfg;
  else
    vb_gesture_config_default(&g->cfg);
}

void vb_gesture_reset(vb_gesture *g) {
  g->active = false;
  g->x = g->y = 0;
  g->axis = VB_AXIS_NONE;
  g->volume_emitted = 0;
}

static vb_action none(void) {
  vb_action a = {VB_ACT_NONE, 0};
  return a;
}

static vb_action song(const vb_gesture *g, bool right) {
  vb_action a = {(right != g->cfg.reverse) ? VB_ACT_NEXT : VB_ACT_PREV, 0};
  return a;
}

static vb_action volume(int pct) {
  vb_action a = {pct ? VB_ACT_VOLUME : VB_ACT_NONE, pct};
  return a;
}

/* Volume position (signed percent) for finger travel p, up = positive:
 * the travel times the gain, rounded to whole percent. */
static int volume_position(const vb_gesture_config *c, double p) {
  double a = floor(fabs(p) * c->volume_pct_per_unit + 0.5);
  if (a > 1000) a = 1000; /* far beyond 0..100 %; keeps the int safe */
  int n = (int)a;
  return p > 0 ? n : -n;
}

static vb_action follow_volume(vb_gesture *g) {
  double p = -g->y; /* fingers up = negative delta_y = volume up */
  double h = g->cfg.volume_hysteresis;
  int target = g->volume_emitted;
  int ahead = volume_position(&g->cfg, p - h);
  int behind = volume_position(&g->cfg, p + h);
  if (ahead > g->volume_emitted)
    target = ahead;
  else if (behind < g->volume_emitted)
    target = behind;
  int change = target - g->volume_emitted;
  g->volume_emitted = target;
  return volume(change);
}

static vb_action decide(vb_gesture *g) {
  double ax = fabs(g->x), ay = fabs(g->y);
  double big = ax > ay ? ax : ay;
  if (big < g->cfg.decide_travel) return none();
  if (ax >= g->cfg.dominance * ay) {
    g->axis = VB_AXIS_X;
    return song(g, g->x > 0);
  }
  if (ay >= g->cfg.dominance * ax) {
    g->axis = VB_AXIS_Y;
    /* The position right away, without hysteresis: fast feedback. */
    g->volume_emitted = volume_position(&g->cfg, -g->y);
    return volume(g->volume_emitted);
  }
  if (ax + ay >= g->cfg.give_up_travel) g->axis = VB_AXIS_IGNORED;
  return none();
}

static vb_action finger(vb_gesture *g, int64_t t_us, double dx, double dy, bool is_stop) {
  if (g->active && t_us - g->last_us > g->cfg.quiet_gap_us) vb_gesture_reset(g);
  if (is_stop) {
    /* End of the gesture: nothing happens on the stop itself. */
    vb_gesture_reset(g);
    return none();
  }
  if (!g->active) {
    vb_gesture_reset(g);
    g->active = true;
  }
  g->last_us = t_us;
  g->x += dx;
  g->y += dy;
  switch (g->axis) {
    case VB_AXIS_NONE:
      return decide(g);
    case VB_AXIS_Y:
      return dy != 0 ? follow_volume(g) : none();
    case VB_AXIS_X:      /* one song change per gesture, already done */
    case VB_AXIS_IGNORED:
    default:
      return none();
  }
}

static vb_action wheel_smooth(vb_gesture *g, int64_t t_us, double dx, double dy) {
  /* GTK 3 on Wayland sends a notch event and a smooth event for each wheel
   * click (and fractional smooth events for high-resolution wheels). Once a
   * notch was seen, notches alone count. */
  if (g->seen_notch) return none();
  if (t_us - g->wheel_last_us > WHEEL_FORGET_US) g->wheel_x = g->wheel_y = 0;
  g->wheel_last_us = t_us;
  g->wheel_x += dx;
  g->wheel_y += dy;
  if (fabs(g->wheel_y) >= 1.0) {
    int n = (int)trunc(g->wheel_y);
    g->wheel_y -= n;
    return volume(-n * g->cfg.wheel_step_pct);
  }
  if (fabs(g->wheel_x) >= 1.0) {
    bool right = g->wheel_x > 0;
    g->wheel_x -= right ? 1.0 : -1.0;
    return song(g, right);
  }
  return none();
}

vb_action vb_gesture_scroll(vb_gesture *g, int64_t t_us, double dx, double dy, bool is_stop,
                            vb_source src) {
  if (src == VB_SRC_WHEEL) return is_stop ? none() : wheel_smooth(g, t_us, dx, dy);
  return finger(g, t_us, dx, dy, is_stop);
}

vb_action vb_gesture_notch(vb_gesture *g, int64_t t_us, vb_dir dir) {
  g->seen_notch = true;
  g->wheel_last_us = t_us;
  switch (dir) {
    case VB_DIR_UP:
      return volume(g->cfg.wheel_step_pct);
    case VB_DIR_DOWN:
      return volume(-g->cfg.wheel_step_pct);
    case VB_DIR_RIGHT:
      return song(g, true);
    case VB_DIR_LEFT:
      return song(g, false);
    default:
      return none();
  }
}

const char *vb_action_name(vb_kind kind) {
  switch (kind) {
    case VB_ACT_NEXT:
      return "next";
    case VB_ACT_PREV:
      return "prev";
    case VB_ACT_VOLUME:
      return "volume";
    case VB_ACT_NONE:
    default:
      return "none";
  }
}
