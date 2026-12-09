/* Unit tests for gesture.c and coalesce.c. Usage: test-gesture <touchpad trace file>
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

#include "coalesce.h"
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
  int next, prev, vol_up, vol_down; /* vol_* in percent */
  int volume_actions;
  int wrong_direction_steps; /* volume change against the finger direction */
  int flaps;                 /* volume reversed after less than 2 x hysteresis of travel */
  int after_stop;            /* actions on an is_stop event */
  int64_t first_action_us;   /* event time of the first action - gesture start */
  int net_volume;
} result;

static result replay(vb_gesture *g, const trace *tr, span s) {
  result r = {0};
  r.first_action_us = -1;
  double p = 0, last_p = 0; /* finger position (up = +) at the last volume change */
  int last_sign = 0;
  for (size_t i = s.first; i <= s.last; i++) {
    const event *e = &tr->ev[i];
    p -= e->dy;
    vb_action a = vb_gesture_scroll(g, e->t_us, e->dx, e->dy, e->is_stop, VB_SRC_FINGER);
    if (a.kind == VB_ACT_NONE) continue;
    if (r.first_action_us < 0) r.first_action_us = e->t_us - tr->ev[s.first].t_us;
    if (e->is_stop) r.after_stop++;
    if (a.kind == VB_ACT_NEXT) r.next++;
    if (a.kind == VB_ACT_PREV) r.prev++;
    if (a.kind == VB_ACT_VOLUME) {
      r.volume_actions++;
      if (a.pct > 0) r.vol_up += a.pct;
      if (a.pct < 0) r.vol_down -= a.pct;
      r.net_volume += a.pct;
      /* fingers up (dy < 0) must give volume up, and the other way round */
      if ((a.pct > 0 && !(e->dy < 0)) || (a.pct < 0 && !(e->dy > 0))) r.wrong_direction_steps++;
      int sign = a.pct > 0 ? 1 : -1;
      if (last_sign && sign != last_sign && fabs(p - last_p) < 2 * g->cfg.volume_hysteresis)
        r.flaps++;
      last_sign = sign;
      last_p = p;
    }
  }
  return r;
}

static int same_result(const result *a, const result *b) {
  return a->next == b->next && a->prev == b->prev && a->vol_up == b->vol_up &&
         a->vol_down == b->vol_down && a->volume_actions == b->volume_actions &&
         a->wrong_direction_steps == b->wrong_direction_steps && a->after_stop == b->after_stop &&
         a->first_action_us == b->first_action_us && a->net_volume == b->net_volume &&
         a->flaps == b->flaps;
}

/* The old rule (0.2.x and 0.3 before this change), for comparison only:
 * first 5 % step at decide_travel, then one per 5 units. */
static int old_total_pct(double p) {
  double a = fabs(p);
  if (a < 1.5) return 0;
  int n = 1 + (int)floor((a - 1.5) / 5.0);
  return 5 * (p > 0 ? n : -n);
}

/* ------------------------------------------------ module simulation
 * The recognizer plus the coalescer, driven the way module.c drives them:
 * clock = event time; a timer fires at vb_coalescer_deadline(); is_stop
 * flushes. Every message is recorded. */

#define MIN_GAP_US 30000
#define MAX_MSGS 4096

typedef struct {
  int64_t t_us;
  int pct;
  bool at_stop; /* the flush at is_stop */
} msg;

typedef struct {
  vb_gesture g;
  vb_coalescer c;
  msg m[MAX_MSGS];
  size_t n;
} modsim;

static void modsim_init(modsim *s, const vb_gesture_config *cfg) {
  vb_gesture_init(&s->g, cfg);
  vb_coalescer_init(&s->c, MIN_GAP_US);
  s->n = 0;
}

static void modsim_out(modsim *s, int64_t t, int pct, bool at_stop) {
  if (pct == 0 || s->n == MAX_MSGS) return;
  s->m[s->n].t_us = t;
  s->m[s->n].pct = pct;
  s->m[s->n].at_stop = at_stop;
  s->n++;
}

/* Let the timer run up to time t. */
static void modsim_until(modsim *s, int64_t t) {
  for (;;) {
    int64_t due = vb_coalescer_deadline(&s->c);
    if (due < 0 || due > t) return;
    modsim_out(s, due, vb_coalescer_poll(&s->c, due), false);
  }
}

static vb_action modsim_event(modsim *s, int64_t t, double dx, double dy, bool stop) {
  modsim_until(s, t);
  vb_action a = vb_gesture_scroll(&s->g, t, dx, dy, stop, VB_SRC_FINGER);
  if (a.kind == VB_ACT_VOLUME) modsim_out(s, t, vb_coalescer_add(&s->c, t, a.pct), false);
  if (a.kind == VB_ACT_NEXT || a.kind == VB_ACT_PREV) modsim_out(s, t, vb_coalescer_flush(&s->c, t), false);
  if (stop) modsim_out(s, t, vb_coalescer_flush(&s->c, t), true);
  return a;
}

static int modsim_sum(const modsim *s, size_t from) {
  int sum = 0;
  for (size_t i = from; i < s->n; i++) sum += s->m[i].pct;
  return sum;
}

/* Messages from index `from` on: no two closer than MIN_GAP_US, except a
 * flush at is_stop. Returns the number of violations. */
static int modsim_rate_violations(const modsim *s, size_t from) {
  int bad = 0;
  for (size_t i = from + 1; i < s->n; i++)
    if (!s->m[i].at_stop && s->m[i].t_us - s->m[i - 1].t_us < MIN_GAP_US) bad++;
  return bad;
}

static int modsim_max_abs(const modsim *s, size_t from) {
  int mx = 0;
  for (size_t i = from; i < s->n; i++) mx = abs(s->m[i].pct) > mx ? abs(s->m[i].pct) : mx;
  return mx;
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
      /* up/down: only volume, every change in the direction the fingers move */
      CHECK(r.next == 0 && r.prev == 0, "vertical gesture %zu changed the song", i);
      CHECK(r.wrong_direction_steps == 0, "vertical gesture %zu: %d changes against the fingers",
            i, r.wrong_direction_steps);
      CHECK(r.flaps == 0, "vertical gesture %zu: %d flaps", i, r.flaps);
      /* 1 % per unit: the net change is the net travel, +-1 % */
      CHECK(fabs(r.net_volume - (-y) * cfg.volume_pct_per_unit) <= 1.0,
            "vertical gesture %zu: net %d %%, travel %.2f", i, r.net_volume, -y);
      /* fine resolution: one action per percent (no jumps of 2 % or more
       * after the decision, which gives round(1.5..) = 1-2 %) */
      CHECK(r.volume_actions >= r.vol_up + r.vol_down - 1,
            "vertical gesture %zu: %d actions for %d %% of change", i, r.volume_actions,
            r.vol_up + r.vol_down);
      printf("vertical %zu: travel %+6.2f -> up %d %% down %d %% (net %+d %%, old rule %+d %%), "
             "first change after %.1f ms\n",
             i, -y, r.vol_up, r.vol_down, r.net_volume, old_total_pct(-y),
             r.first_action_us / 1000.0);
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

  /* The single clean up swipe (gesture 1: 13.73 units up) gives 13 %
   * (round(13.73 - hysteresis)), in 1 % changes after the first. */
  vb_gesture_init(&g, &cfg);
  result r1 = replay(&g, &tr, s[1]);
  CHECK(r1.vol_up == 13 && r1.vol_down == 0, "gesture 1: up %d down %d, want 13 up", r1.vol_up,
        r1.vol_down);
  CHECK(r1.volume_actions >= 12, "gesture 1: %d actions", r1.volume_actions);

  /* The module's view: recognizer + coalescer over the whole trace. */
  static modsim ms;
  modsim_init(&ms, &cfg);
  for (size_t i = 0; i < n; i++) {
    size_t from = ms.n;
    int64_t stop_t = -1;
    double y = 0;
    for (size_t k = s[i].first; k <= s[i].last; k++) {
      const event *e = &tr.ev[k];
      y += e->dy;
      modsim_event(&ms, e->t_us, e->dx, e->dy, e->is_stop);
      if (e->is_stop) stop_t = e->t_us;
    }
    /* no is_stop (one gesture in the trace): the timer sends the rest */
    int64_t end_t = tr.ev[s[i].last].t_us;
    if (i + 1 < n) modsim_until(&ms, tr.ev[s[i + 1].first].t_us - 1);
    int sum = modsim_sum(&ms, from);
    size_t count = ms.n - from;
    for (size_t k = from; k < ms.n; k++) {
      CHECK(stop_t < 0 || ms.m[k].t_us <= stop_t, "gesture %zu: message %.1f ms after is_stop", i,
            (ms.m[k].t_us - stop_t) / 1000.0);
      CHECK(stop_t >= 0 || ms.m[k].t_us <= end_t + MIN_GAP_US,
            "gesture %zu: message %.1f ms after the last event", i, (ms.m[k].t_us - end_t) / 1000.0);
    }
    CHECK(vb_coalescer_deadline(&ms.c) < 0, "gesture %zu: volume still pending at its end", i);
    CHECK(modsim_rate_violations(&ms, from) == 0, "gesture %zu: messages closer than 30 ms", i);
    if (i < 6) {
      vb_gesture solo;
      vb_gesture_init(&solo, &cfg);
      result r = replay(&solo, &tr, s[i]);
      CHECK(sum == r.net_volume, "gesture %zu: messages sum %d, recognizer %d", i, sum,
            r.net_volume);
      CHECK(abs(sum - (int)lround(-y)) <= 1, "gesture %zu: sent %d %% for %.2f units", i, sum, -y);
      int64_t dur = end_t - tr.ev[s[i].first].t_us;
      CHECK(count <= (size_t)(dur / MIN_GAP_US) + 2, "gesture %zu: %zu messages in %.0f ms", i,
            count, dur / 1000.0);
      printf("vertical %zu: %zu messages in %.0f ms, sum %+d %%, largest %d %%, ends with %s\n", i,
             count, dur / 1000.0, sum, modsim_max_abs(&ms, from),
             stop_t >= 0 ? "is_stop" : "quiet gap");
    } else {
      CHECK(count == 0, "sideways gesture %zu sent %zu volume messages", i, count);
    }
  }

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
  if (a.kind == VB_ACT_VOLUME) s->vol += a.pct;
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
  /* 1 % per unit: 15 and 20 units up give 15 and 20 %. */
  sim_init(&s, false);
  sim_move(&s, 30, 0, -0.5);
  sim_stop(&s);
  CHECK(s.vol == 15, "15 units up: %d %%", s.vol);
  sim_init(&s, false);
  sim_move(&s, 40, 0, -0.5);
  sim_stop(&s);
  CHECK(s.vol == 20, "20 units up: %d %%", s.vol);
  sim_init(&s, false);
  sim_move(&s, 40, 0, 0.5);
  sim_stop(&s);
  CHECK(s.vol == -20, "20 units down: %d %%", s.vol);

  /* The first change comes at the decision (fast feedback): round(1.5). */
  sim_init(&s, false);
  sim_move(&s, 3, 0, -0.5);
  CHECK(s.vol == 2, "1.5 units up: %d %%", s.vol);

  /* Every later change is 1 % while the finger moves less than 1 unit per
   * event: the volume moves in 1 % changes, not 5 % jumps. */
  sim_init(&s, false);
  int64_t t = 1000000;
  vb_action a;
  int big = 0, count = 0;
  for (int i = 0; i < 80; i++) {
    t += 7000;
    a = vb_gesture_scroll(&s.g, t, 0, -0.25, false, VB_SRC_FINGER);
    if (a.kind == VB_ACT_VOLUME) {
      count++;
      if (count > 1 && abs(a.pct) != 1) big++;
    }
  }
  CHECK(big == 0 && count == 19, "20 units in 0.25 steps: %d changes, %d not 1 %%", count, big);

  /* Back and forth: the volume goes back too, and ends where the fingers end. */
  sim_init(&s, false);
  sim_move(&s, 40, 0, -0.5); /* +20 */
  sim_move(&s, 40, 0, 0.5);  /* back to 0 */
  sim_stop(&s);
  CHECK(s.vol == 0, "up and back: net %d", s.vol);

  /* Jitter around a boundary does not flip the volume up and down. Up to
   * 7.0 units (7 %), back to the 6.5 boundary, then +-0.25 around it. */
  sim_init(&s, false);
  t = 1000000;
  int changes = 0, vol = 0;
  for (int i = 0; i < 28; i++) {
    t += 7000;
    a = vb_gesture_scroll(&s.g, t, 0, -0.25, false, VB_SRC_FINGER);
    vol += a.pct;
  }
  CHECK(vol == 7, "7 units: %d %%", vol);
  t += 7000;
  a = vb_gesture_scroll(&s.g, t, 0, 0.5, false, VB_SRC_FINGER); /* back to 6.5 */
  changes += a.kind == VB_ACT_VOLUME;
  for (int i = 0; i < 40; i++) {
    t += 7000;
    /* dy > 0 is down: 6.25, 6.75, 6.25, ... */
    double d = i == 0 ? 0.25 : (i % 2) ? -0.5 : 0.5;
    a = vb_gesture_scroll(&s.g, t, 0, d, false, VB_SRC_FINGER);
    changes += a.kind == VB_ACT_VOLUME;
  }
  CHECK(changes == 0, "jitter of +-0.25 units made %d changes", changes);
  /* a real move back (1 unit) still turns the volume down */
  t += 7000;
  a = vb_gesture_scroll(&s.g, t, 0, 1.0, false, VB_SRC_FINGER);
  CHECK(a.kind == VB_ACT_VOLUME && a.pct < 0, "move back: %d", a.pct);

  /* Nothing at all after the fingers stop. */
  sim_init(&s, false);
  sim_move(&s, 20, 0, -0.5);
  int before = s.vol;
  sim_stop(&s);
  sim_wait(&s, 1000);
  CHECK(s.vol == before, "steps after stop");
}

static void test_coalescer(void) {
  vb_coalescer c;
  vb_coalescer_init(&c, 30000);
  CHECK(vb_coalescer_deadline(&c) == -1, "empty deadline");
  CHECK(vb_coalescer_add(&c, 0, 1) == 1, "first change is sent at once");
  CHECK(vb_coalescer_add(&c, 7000, 1) == 0, "second change waits");
  CHECK(vb_coalescer_add(&c, 14000, 1) == 0, "third change waits");
  CHECK(vb_coalescer_deadline(&c) == 30000, "deadline %lld", (long long)vb_coalescer_deadline(&c));
  CHECK(vb_coalescer_poll(&c, 29999) == 0, "early poll");
  CHECK(vb_coalescer_poll(&c, 30000) == 2, "due poll sends the sum");
  CHECK(vb_coalescer_deadline(&c) == -1, "nothing pending");
  /* up and back down inside one window: nothing to send */
  CHECK(vb_coalescer_add(&c, 40000, 1) == 0, "waits");
  CHECK(vb_coalescer_add(&c, 45000, -1) == 0, "waits");
  CHECK(vb_coalescer_deadline(&c) == -1, "a zero sum is not pending");
  CHECK(vb_coalescer_poll(&c, 90000) == 0, "zero sum sent");
  /* a pause longer than the gap: sent at once again */
  CHECK(vb_coalescer_add(&c, 100000, -1) == -1, "after a pause");
  /* flush sends at once and restarts the gap */
  CHECK(vb_coalescer_add(&c, 110000, 3) == 0, "waits");
  CHECK(vb_coalescer_flush(&c, 111000) == 3, "flush");
  CHECK(vb_coalescer_flush(&c, 112000) == 0, "empty flush");
  CHECK(vb_coalescer_add(&c, 120000, 1) == 0, "gap counts from the flush");
  CHECK(vb_coalescer_deadline(&c) == 141000, "deadline after flush");
  /* one message is at most 100 % */
  vb_coalescer_init(&c, 30000);
  CHECK(vb_coalescer_add(&c, 0, 250) == 100, "clamped to 100");
  CHECK(vb_coalescer_poll(&c, 30000) == 100, "rest, 100");
  CHECK(vb_coalescer_poll(&c, 60000) == 50, "rest, 50");
  CHECK(vb_coalescer_add(&c, 61000, -100000) == 0 && vb_coalescer_flush(&c, 61000) == -100,
        "huge negative clamped");
}

/* The module's view of synthetic gestures: recognizer + coalescer. */
static modsim ss;
static int64_t ss_t;

static void ss_init(void) {
  vb_gesture_config cfg;
  vb_gesture_config_default(&cfg);
  modsim_init(&ss, &cfg);
  ss_t = 1000000;
}

static void ss_move(int n, double dy) {
  for (int i = 0; i < n; i++) {
    ss_t += 7000;
    modsim_event(&ss, ss_t, 0, dy, false);
  }
}

static void ss_stop(void) {
  ss_t += 7000;
  modsim_event(&ss, ss_t, 0, 0, true);
}

static void test_smooth_volume(void) {
  /* slow drag: 20 units in 2.8 s -> 1 % changes, each its own message */
  ss_init();
  ss_move(400, -0.05);
  ss_stop();
  int64_t end = ss_t;
  modsim_until(&ss, end + 1000000);
  CHECK(modsim_sum(&ss, 0) == 20, "slow drag: %d %%", modsim_sum(&ss, 0));
  CHECK(modsim_max_abs(&ss, 0) <= 2, "slow drag: a %d %% jump", modsim_max_abs(&ss, 0));
  CHECK(ss.n >= 18, "slow drag: only %zu messages", ss.n);
  CHECK(modsim_rate_violations(&ss, 0) == 0, "slow drag: rate");
  CHECK(ss.m[ss.n - 1].t_us <= end, "slow drag: message after the stop");

  /* fast flick: 20 units in 140 ms -> a few messages of a few percent */
  ss_init();
  int64_t start = ss_t;
  ss_move(20, -1.0);
  ss_stop();
  end = ss_t;
  modsim_until(&ss, end + 1000000);
  CHECK(modsim_sum(&ss, 0) == 20, "flick: %d %%", modsim_sum(&ss, 0));
  CHECK(ss.n <= (size_t)((end - start) / MIN_GAP_US) + 2, "flick: %zu messages", ss.n);
  CHECK(modsim_max_abs(&ss, 0) <= 5, "flick: a %d %% message", modsim_max_abs(&ss, 0));
  CHECK(modsim_rate_violations(&ss, 0) == 0, "flick: rate");
  CHECK(ss.m[ss.n - 1].t_us <= end, "flick: message after the stop");
  printf("flick: %zu messages, largest %d %%\n", ss.n, modsim_max_abs(&ss, 0));

  /* up then down inside one gesture: +20 then -30 -> net -10, both ways */
  ss_init();
  ss_move(40, -0.5);
  ss_move(60, 0.5);
  ss_stop();
  end = ss_t;
  modsim_until(&ss, end + 1000000);
  int ups = 0, downs = 0;
  for (size_t i = 0; i < ss.n; i++) {
    ups += ss.m[i].pct > 0;
    downs += ss.m[i].pct < 0;
  }
  CHECK(modsim_sum(&ss, 0) == -10, "up then down: %d %%", modsim_sum(&ss, 0));
  CHECK(ups > 0 && downs > 0, "up then down: %d up, %d down messages", ups, downs);
  /* every up message comes before every down message */
  size_t last_up = 0, first_down = ss.n;
  for (size_t i = 0; i < ss.n; i++) {
    if (ss.m[i].pct > 0) last_up = i;
    if (ss.m[i].pct < 0 && first_down == ss.n) first_down = i;
  }
  CHECK(last_up < first_down, "up then down: directions interleaved");
  CHECK(modsim_rate_violations(&ss, 0) == 0, "up then down: rate");

  /* jitter at a boundary: no messages while the finger shakes */
  ss_init();
  ss_move(28, -0.25); /* 7 units: 7 % */
  ss_move(1, 0.5);    /* back to the 6.5 boundary */
  modsim_until(&ss, ss_t + 100000);
  ss_t += 100000;
  size_t before = ss.n;
  for (int i = 0; i < 60; i++) ss_move(1, i == 0 ? 0.25 : (i % 2) ? -0.5 : 0.5); /* 6.25 <-> 6.75 */
  modsim_until(&ss, ss_t + 100000);
  CHECK(ss.n == before, "jitter: %zu messages", ss.n - before);

  /* missing is_stop: the rest goes out within 30 ms, then nothing */
  ss_init();
  ss_move(30, -0.5);
  end = ss_t;
  modsim_until(&ss, end + 1000000);
  CHECK(modsim_sum(&ss, 0) == 15, "no stop: %d %%", modsim_sum(&ss, 0));
  CHECK(ss.m[ss.n - 1].t_us <= end + MIN_GAP_US, "no stop: last message %.1f ms after the end",
        (ss.m[ss.n - 1].t_us - end) / 1000.0);
  CHECK(vb_coalescer_deadline(&ss.c) < 0, "no stop: still pending");
  /* the next gesture starts from zero after the quiet gap */
  size_t mark = ss.n;
  ss_t = end + 300000;
  ss_move(10, 0.5);
  ss_stop();
  CHECK(modsim_sum(&ss, mark) == -5, "after no stop: %d %%", modsim_sum(&ss, mark));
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
  CHECK(a.kind == VB_ACT_VOLUME && a.pct == 5, "notch up: 5 %%");
  /* GTK 3 on Wayland sends a smooth event with every notch: dropped. */
  a = vb_gesture_scroll(&g, t, 0, -1.0, false, VB_SRC_WHEEL);
  CHECK(a.kind == VB_ACT_NONE, "smooth twin of a notch was used");
  a = vb_gesture_notch(&g, t + 10000, VB_DIR_DOWN);
  CHECK(a.kind == VB_ACT_VOLUME && a.pct == -5, "notch down: -5 %%");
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
  CHECK(a.kind == VB_ACT_VOLUME && a.pct == 5, "x11 wheel up");
  a = vb_gesture_scroll(&g, t + 20000, 0, 0.5, false, VB_SRC_WHEEL);
  CHECK(a.kind == VB_ACT_NONE, "x11 half notch");
  a = vb_gesture_scroll(&g, t + 40000, 0, 0.5, false, VB_SRC_WHEEL);
  CHECK(a.kind == VB_ACT_VOLUME && a.pct == -5, "x11 two halves down");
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
  CHECK(a.kind == VB_ACT_VOLUME && a.pct == 5, "reverse keeps volume");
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
  test_coalescer();
  test_smooth_volume();
  test_reverse();
  test_mouse_wheel();
  test_names();
  printf("%d checks, %d failed\n", checks, failures);
  return failures ? 1 : 0;
}
