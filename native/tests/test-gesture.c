/* Unit tests for gesture.c. Usage: test-gesture <touchpad trace file>
 *
 * The trace is a real recording from the owner's laptop (ELAN touchpad,
 * Hyprland 0.57, Waybar 0.16, natural scrolling off): one GdkEventScroll per
 * line, "t_us source direction delta_x delta_y is_stop x y". It holds 16
 * gestures in this order: 6 up/down swipes, 5 swipes right, 5 swipes left.
 */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "gesture.h"

static int failures = 0;
static int checks = 0;

#define CHECK(cond, ...)                                              \
  do {                                                                \
    checks++;                                                         \
    if (!(cond)) {                                                    \
      failures++;                                                     \
      fprintf(stderr, "FAIL %s:%d: %s: ", __FILE__, __LINE__, #cond); \
      fprintf(stderr, __VA_ARGS__);                                   \
      fprintf(stderr, "\n");                                          \
    }                                                                 \
  } while (0)

/* ------------------------------------------------------------------ trace */

typedef struct {
  int64_t t_us;
  double dx, dy;
  int is_stop;
} event;

typedef struct {
  event *ev;
  size_t n;
} trace;

static trace load_trace(const char *path) {
  trace tr = {0};
  FILE *f = fopen(path, "r");
  if (!f) {
    perror(path);
    exit(2);
  }
  size_t cap = 0;
  char line[256];
  while (fgets(line, sizeof line, f)) {
    if (line[0] == '#' || line[0] == '\n') continue;
    event e;
    char src[32], dir[32];
    long long t;
    double x, y;
    if (sscanf(line, "%lld %31s %31s %lf %lf %d %lf %lf", &t, src, dir, &e.dx, &e.dy, &e.is_stop,
               &x, &y) != 8) {
      fprintf(stderr, "bad trace line: %s", line);
      exit(2);
    }
    e.t_us = t;
    if (tr.n == cap) {
      cap = cap ? cap * 2 : 1024;
      tr.ev = realloc(tr.ev, cap * sizeof *tr.ev);
    }
    tr.ev[tr.n++] = e;
  }
  fclose(f);
  return tr;
}

/* Split the trace into the 16 recorded gestures. This uses a wide 400 ms gap
 * (inside a gesture the trace has at most 165 ms between events, between
 * gestures at least 460 ms), independent of the recognizer's own rule. */
typedef struct {
  size_t first, last; /* inclusive */
} span;

static size_t split(const trace *tr, span *out, size_t max) {
  size_t n = 0;
  size_t start = 0;
  for (size_t i = 0; i < tr->n; i++) {
    int end = tr->ev[i].is_stop || i + 1 == tr->n || tr->ev[i + 1].t_us - tr->ev[i].t_us > 400000;
    if (end && n < max) {
      out[n].first = start;
      out[n].last = i;
      n++;
      start = i + 1;
    }
  }
  return n;
}

typedef struct {
  int next, prev, vol_up, vol_down; /* vol_* in steps */
  int volume_actions;
  int wrong_direction_steps; /* volume step against the finger direction */
  int after_stop;            /* actions on an is_stop event */
  int64_t first_action_us;   /* event time of the first action - gesture start */
  int net_volume;
} result;

static result replay(vb_gesture *g, const trace *tr, span s) {
  result r = {0};
  r.first_action_us = -1;
  for (size_t i = s.first; i <= s.last; i++) {
    const event *e = &tr->ev[i];
    vb_action a = vb_gesture_scroll(g, e->t_us, e->dx, e->dy, e->is_stop, VB_SRC_FINGER);
    if (a.kind == VB_ACT_NONE) continue;
    if (r.first_action_us < 0) r.first_action_us = e->t_us - tr->ev[s.first].t_us;
    if (e->is_stop) r.after_stop++;
    if (a.kind == VB_ACT_NEXT) r.next++;
    if (a.kind == VB_ACT_PREV) r.prev++;
    if (a.kind == VB_ACT_VOLUME) {
      r.volume_actions++;
      if (a.steps > 0) r.vol_up += a.steps;
      if (a.steps < 0) r.vol_down -= a.steps;
      r.net_volume += a.steps;
      /* fingers up (dy < 0) must give volume up, and the other way round */
      if ((a.steps > 0 && !(e->dy < 0)) || (a.steps < 0 && !(e->dy > 0))) r.wrong_direction_steps++;
    }
  }
  return r;
}

static int same_result(const result *a, const result *b) {
  return a->next == b->next && a->prev == b->prev && a->vol_up == b->vol_up &&
         a->vol_down == b->vol_down && a->volume_actions == b->volume_actions &&
         a->wrong_direction_steps == b->wrong_direction_steps && a->after_stop == b->after_stop &&
         a->first_action_us == b->first_action_us && a->net_volume == b->net_volume;
}

/* Expected volume position for a finger travel p (up = positive), matching
 * the documented rule: first step at decide_travel, then one per step. */
static int expected_steps(const vb_gesture_config *c, double p) {
  double a = fabs(p);
  if (a < c->decide_travel) return 0;
  int n = 1 + (int)floor((a - c->decide_travel) / c->volume_step_travel);
  return p > 0 ? n : -n;
}

static void test_trace(const char *path, bool reverse) {
  trace tr = load_trace(path);
  span s[64];
  size_t n = split(&tr, s, 64);
  CHECK(n == 16, "trace has %zu gestures, want 16", n);
  if (n != 16) return;

  vb_gesture_config cfg;
  vb_gesture_config_default(&cfg);
  cfg.reverse = reverse;
  vb_gesture g;
  vb_gesture_init(&g, &cfg);

  int total_next = 0, total_prev = 0;
  for (size_t i = 0; i < n; i++) {
    result r = replay(&g, &tr, s[i]);
    total_next += r.next;
    total_prev += r.prev;
    CHECK(r.after_stop == 0, "gesture %zu: action on the is_stop event", i);
    double y = 0;
    for (size_t k = s[i].first; k <= s[i].last; k++) y += tr.ev[k].dy;
    if (i < 6) {
      /* up/down: only volume, every step in the direction the fingers move */
      CHECK(r.next == 0 && r.prev == 0, "vertical gesture %zu changed the song", i);
      CHECK(r.wrong_direction_steps == 0, "vertical gesture %zu: %d steps against the fingers", i,
            r.wrong_direction_steps);
      int want = expected_steps(&cfg, -y);
      CHECK(abs(r.net_volume - want) <= 1, "vertical gesture %zu: net %d steps, travel %.2f wants %d",
            i, r.net_volume, -y, want);
      printf("vertical %zu: travel %+6.2f -> up %d down %d (net %+d), first step after %.1f ms\n",
             i, -y, r.vol_up, r.vol_down, r.net_volume, r.first_action_us / 1000.0);
    } else {
      int right = i < 11;
      int want_next = right != reverse;
      CHECK(r.volume_actions == 0, "sideways gesture %zu changed the volume", i);
      CHECK(r.next + r.prev == 1, "sideways gesture %zu: %d next, %d prev", i, r.next, r.prev);
      CHECK(want_next ? r.next == 1 : r.prev == 1, "sideways gesture %zu went the wrong way", i);
      CHECK(r.first_action_us >= 0 && r.first_action_us < 30000,
            "sideways gesture %zu: first action after %.1f ms", i, r.first_action_us / 1000.0);
      printf("%s %zu: %s after %.1f ms\n", right ? "right" : "left", i, r.next ? "next" : "prev",
             r.first_action_us / 1000.0);
    }
  }
  CHECK(total_next == 5 && total_prev == 5, "trace gave %d next and %d prev", total_next,
        total_prev);

  /* The single clean up swipe (gesture 1: 13.7 units up) gives 3 steps. */
  vb_gesture_init(&g, &cfg);
  result r1 = replay(&g, &tr, s[1]);
  CHECK(r1.vol_up == 3 && r1.vol_down == 0, "gesture 1: up %d down %d, want 3 up", r1.vol_up,
        r1.vol_down);

  /* Each gesture alone gives the same result as in the full replay: nothing
   * leaks from one gesture into the next. */
  for (size_t i = 0; i < n; i++) {
    vb_gesture fresh, chained;
    vb_gesture_init(&fresh, &cfg);
    vb_gesture_init(&chained, &cfg);
    if (i > 0) replay(&chained, &tr, s[i - 1]);
    result a = replay(&fresh, &tr, s[i]);
    result b = replay(&chained, &tr, s[i]);
    CHECK(same_result(&a, &b), "gesture %zu differs after the gesture before it", i);
  }
  free(tr.ev);
}

/* -------------------------------------------------------------- synthetic */

typedef struct {
  vb_gesture g;
  int64_t t;
  int next, prev, vol;
} sim;

static void sim_init(sim *s, bool reverse) {
  vb_gesture_config cfg;
  vb_gesture_config_default(&cfg);
  cfg.reverse = reverse;
  vb_gesture_init(&s->g, &cfg);
  s->t = 1000000;
  s->next = s->prev = s->vol = 0;
}

static void sim_count(sim *s, vb_action a) {
  if (a.kind == VB_ACT_NEXT) s->next++;
  if (a.kind == VB_ACT_PREV) s->prev++;
  if (a.kind == VB_ACT_VOLUME) s->vol += a.steps;
}

/* n events 7 ms apart, each moving (dx, dy). */
static void sim_move(sim *s, int n, double dx, double dy) {
  for (int i = 0; i < n; i++) {
    s->t += 7000;
    sim_count(s, vb_gesture_scroll(&s->g, s->t, dx, dy, false, VB_SRC_FINGER));
  }
}

static void sim_stop(sim *s) {
  s->t += 7000;
  sim_count(s, vb_gesture_scroll(&s->g, s->t, 0, 0, true, VB_SRC_FINGER));
}

static void sim_wait(sim *s, int ms) { s->t += (int64_t)ms * 1000; }

static void test_leftover_does_not_leak(void) {
  sim s;
  /* The old Waybar bug: short swipes add up across gestures. */
  sim_init(&s, false);
  for (int k = 0; k < 5; k++) {
    sim_move(&s, 5, 0.25, 0); /* 1.25 units right: under the threshold */
    sim_stop(&s);
    sim_wait(&s, 500);
  }
  CHECK(s.next == 0 && s.prev == 0 && s.vol == 0, "short swipes added up: next %d", s.next);

  /* A short up swipe, then a sideways one: the sideways one is a song change,
   * never volume. */
  sim_init(&s, false);
  sim_move(&s, 4, 0, -0.3); /* 1.2 up */
  sim_stop(&s);
  sim_wait(&s, 400);
  sim_move(&s, 10, 0.5, 0);
  sim_stop(&s);
  CHECK(s.next == 1 && s.vol == 0, "after a short up swipe: next %d vol %d", s.next, s.vol);

  /* Same without is_stop: the quiet gap ends the first gesture. */
  sim_init(&s, false);
  sim_move(&s, 4, -0.3, 0); /* 1.2 left, no stop */
  sim_wait(&s, 300);
  sim_move(&s, 10, 0.5, 0);
  CHECK(s.next == 1 && s.prev == 0, "leftover without stop: next %d prev %d", s.next, s.prev);

  /* A long swipe's travel does not carry into the next gesture either. */
  sim_init(&s, false);
  sim_move(&s, 60, 0.8, 0);
  sim_stop(&s);
  sim_wait(&s, 300);
  sim_move(&s, 2, 0.5, 0); /* 1.0: not enough on its own */
  sim_stop(&s);
  CHECK(s.next == 1, "long swipe leaked into the next one: next %d", s.next);
}

static void test_one_action_per_swipe(void) {
  sim s;
  sim_init(&s, false);
  sim_move(&s, 80, 0.7, 0); /* 56 units, like the longest recorded swipe */
  sim_stop(&s);
  CHECK(s.next == 1, "long swipe gave %d next", s.next);

  /* Two swipes 0.5 s apart give two song changes (no 1 s lock here). */
  sim_init(&s, false);
  sim_move(&s, 70, 0.7, 0);
  sim_stop(&s);
  sim_wait(&s, 500);
  sim_move(&s, 70, 0.7, 0);
  sim_stop(&s);
  CHECK(s.next == 2, "two swipes gave %d next", s.next);

  /* After the decision, the other axis is ignored. */
  sim_init(&s, false);
  sim_move(&s, 10, -0.6, 0);
  sim_move(&s, 30, 0, -0.8);
  sim_stop(&s);
  CHECK(s.prev == 1 && s.vol == 0, "prev %d vol %d", s.prev, s.vol);

  sim_init(&s, false);
  sim_move(&s, 10, 0, 0.6); /* down: decided vertical */
  sim_move(&s, 30, 0.9, 0); /* then sideways: ignored */
  sim_stop(&s);
  CHECK(s.next == 0 && s.prev == 0 && s.vol < 0, "next %d prev %d vol %d", s.next, s.prev, s.vol);
}

static void test_missing_stop(void) {
  sim s;
  sim_init(&s, false);
  sim_move(&s, 40, 0.8, 0); /* no is_stop */
  sim_wait(&s, 150);        /* short pause: same gesture */
  sim_move(&s, 40, 0.8, 0);
  CHECK(s.next == 1, "pause inside a gesture: next %d", s.next);
  sim_wait(&s, 300); /* longer than the quiet gap: new gesture */
  sim_move(&s, 40, 0.8, 0);
  CHECK(s.next == 2, "after the quiet gap: next %d", s.next);
}

static void test_diagonal(void) {
  sim s;
  /* 45 degrees: no clear axis, nothing happens, even when long. */
  sim_init(&s, false);
  sim_move(&s, 40, 0.4, -0.4);
  sim_stop(&s);
  CHECK(s.next == 0 && s.prev == 0 && s.vol == 0, "45 deg: next %d prev %d vol %d", s.next, s.prev,
        s.vol);

  /* Mostly sideways with some vertical noise: a song change. */
  sim_init(&s, false);
  sim_move(&s, 20, 0.6, -0.1);
  sim_stop(&s);
  CHECK(s.next == 1 && s.vol == 0, "mostly sideways: next %d vol %d", s.next, s.vol);

  /* Mostly up with sideways noise (like trace gesture 2): volume only. */
  sim_init(&s, false);
  sim_move(&s, 30, 0.08, -0.5);
  sim_stop(&s);
  CHECK(s.next == 0 && s.prev == 0 && s.vol > 0, "mostly up: next %d prev %d vol %d", s.next,
        s.prev, s.vol);

  /* Diagonal start that becomes clear before the give-up travel. */
  sim_init(&s, false);
  sim_move(&s, 2, 0.4, 0.4);
  sim_move(&s, 10, 0.6, 0);
  sim_stop(&s);
  CHECK(s.next == 1, "late clear axis: next %d", s.next);
}

static void test_volume_steps(void) {
  vb_gesture_config cfg;
  vb_gesture_config_default(&cfg);
  sim s;
  /* 15 and 20 units up give 3 and 4 steps of 5 %. */
  sim_init(&s, false);
  sim_move(&s, 30, 0, -0.5);
  sim_stop(&s);
  CHECK(s.vol == 3, "15 units up: %d steps", s.vol);
  sim_init(&s, false);
  sim_move(&s, 40, 0, -0.5);
  sim_stop(&s);
  CHECK(s.vol == 4, "20 units up: %d steps", s.vol);
  sim_init(&s, false);
  sim_move(&s, 40, 0, 0.5);
  sim_stop(&s);
  CHECK(s.vol == -4, "20 units down: %d steps", s.vol);

  /* The first step comes at the decision (fast feedback). */
  sim_init(&s, false);
  sim_move(&s, 3, 0, -0.5);
  CHECK(s.vol == 1, "1.5 units up: %d steps", s.vol);

  /* Back and forth: the volume goes back too, and ends where the fingers end. */
  sim_init(&s, false);
  sim_move(&s, 40, 0, -0.5); /* +20 */
  sim_move(&s, 40, 0, 0.5);  /* back to 0 */
  sim_stop(&s);
  CHECK(s.vol == 0, "up and back: net %d", s.vol);

  /* Jitter around a step boundary does not flip the volume up and down. */
  sim_init(&s, false);
  int changes = 0;
  int64_t t = 1000000;
  vb_action a;
  double travel = 0;
  while (travel < 6.5 + cfg.volume_hysteresis + 0.01) {
    t += 7000;
    travel += 0.25;
    a = vb_gesture_scroll(&s.g, t, 0, -0.25, false, VB_SRC_FINGER);
    if (a.kind == VB_ACT_VOLUME) changes++;
  }
  CHECK(changes == 2, "steps before jitter: %d", changes);
  for (int i = 0; i < 40; i++) {
    t += 7000;
    double d = (i % 2) ? 0.1 : -0.1;
    a = vb_gesture_scroll(&s.g, t, 0, d, false, VB_SRC_FINGER);
    if (a.kind == VB_ACT_VOLUME) changes++;
  }
  CHECK(changes == 2, "jitter made %d steps", changes - 2);

  /* Nothing at all after the fingers stop. */
  sim_init(&s, false);
  sim_move(&s, 20, 0, -0.5);
  int before = s.vol;
  sim_stop(&s);
  sim_wait(&s, 1000);
  CHECK(s.vol == before, "steps after stop");
}

static void test_reverse(void) {
  sim s;
  sim_init(&s, true);
  sim_move(&s, 20, 0.6, 0);
  sim_stop(&s);
  sim_wait(&s, 400);
  sim_move(&s, 20, -0.6, 0);
  sim_stop(&s);
  sim_wait(&s, 400);
  sim_move(&s, 20, 0, -0.5);
  sim_stop(&s);
  CHECK(s.prev == 1 && s.next == 1 && s.vol > 0, "reverse: prev %d next %d vol %d", s.prev, s.next,
        s.vol);
}

static void test_mouse_wheel(void) {
  vb_gesture_config cfg;
  vb_gesture_config_default(&cfg);
  vb_gesture g;
  vb_gesture_init(&g, &cfg);
  int64_t t = 1000000;
  vb_action a = vb_gesture_notch(&g, t, VB_DIR_UP);
  CHECK(a.kind == VB_ACT_VOLUME && a.steps == 1, "notch up");
  /* GTK 3 on Wayland sends a smooth event with every notch: dropped. */
  a = vb_gesture_scroll(&g, t, 0, -1.0, false, VB_SRC_WHEEL);
  CHECK(a.kind == VB_ACT_NONE, "smooth twin of a notch was used");
  a = vb_gesture_notch(&g, t + 10000, VB_DIR_DOWN);
  CHECK(a.kind == VB_ACT_VOLUME && a.steps == -1, "notch down");
  a = vb_gesture_notch(&g, t + 20000, VB_DIR_RIGHT);
  CHECK(a.kind == VB_ACT_NEXT, "notch right");
  a = vb_gesture_notch(&g, t + 30000, VB_DIR_LEFT);
  CHECK(a.kind == VB_ACT_PREV, "notch left");
  /* Fractional smooth wheel events (high resolution wheels) never add steps
   * once notches are known. */
  for (int i = 0; i < 20; i++) {
    a = vb_gesture_scroll(&g, t + 40000 + i * 1000, 0, -0.5, false, VB_SRC_WHEEL);
    CHECK(a.kind == VB_ACT_NONE, "fractional wheel event used");
  }
  /* A notch in the middle of a touchpad gesture does not disturb it. */
  vb_gesture_init(&g, &cfg);
  int next = 0;
  for (int i = 0; i < 10; i++) {
    a = vb_gesture_scroll(&g, t + i * 7000, 0.6, 0, false, VB_SRC_FINGER);
    next += a.kind == VB_ACT_NEXT;
  }
  CHECK(next == 1, "touchpad next %d", next);

  /* X11: wheels send smooth events only; one unit = one notch. */
  vb_gesture_init(&g, &cfg);
  a = vb_gesture_scroll(&g, t, 0, -1.0, false, VB_SRC_WHEEL);
  CHECK(a.kind == VB_ACT_VOLUME && a.steps == 1, "x11 wheel up");
  a = vb_gesture_scroll(&g, t + 20000, 0, 0.5, false, VB_SRC_WHEEL);
  CHECK(a.kind == VB_ACT_NONE, "x11 half notch");
  a = vb_gesture_scroll(&g, t + 40000, 0, 0.5, false, VB_SRC_WHEEL);
  CHECK(a.kind == VB_ACT_VOLUME && a.steps == -1, "x11 two halves down");
  a = vb_gesture_scroll(&g, t + 60000, 1.0, 0, false, VB_SRC_WHEEL);
  CHECK(a.kind == VB_ACT_NEXT, "x11 tilt right");
  /* A half notch is forgotten after a pause. */
  a = vb_gesture_scroll(&g, t + 80000, 0, 0.5, false, VB_SRC_WHEEL);
  a = vb_gesture_scroll(&g, t + 2000000, 0, 0.5, false, VB_SRC_WHEEL);
  CHECK(a.kind == VB_ACT_NONE, "stale half notch was kept");

  /* swipe reverse swaps tilt too, not volume */
  cfg.reverse = true;
  vb_gesture_init(&g, &cfg);
  CHECK(vb_gesture_notch(&g, t, VB_DIR_RIGHT).kind == VB_ACT_PREV, "reverse tilt");
  a = vb_gesture_notch(&g, t, VB_DIR_UP);
  CHECK(a.kind == VB_ACT_VOLUME && a.steps == 1, "reverse keeps volume");
}

static void test_names(void) {
  CHECK(strcmp(vb_action_name(VB_ACT_NEXT), "next") == 0, "name");
  CHECK(strcmp(vb_action_name(VB_ACT_PREV), "prev") == 0, "name");
  CHECK(strcmp(vb_action_name(VB_ACT_VOLUME), "volume") == 0, "name");
  CHECK(strcmp(vb_action_name(VB_ACT_NONE), "none") == 0, "name");
}

int main(int argc, char **argv) {
  if (argc != 2) {
    fprintf(stderr, "usage: %s TRACE\n", argv[0]);
    return 2;
  }
  test_trace(argv[1], false);
  test_trace(argv[1], true);
  test_leftover_does_not_leak();
  test_one_action_per_swipe();
  test_missing_stop();
  test_diagonal();
  test_volume_steps();
  test_reverse();
  test_mouse_wheel();
  test_names();
  printf("%d checks, %d failed\n", checks, failures);
  return failures ? 1 : 0;
}
