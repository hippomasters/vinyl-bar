/* Vinyl Bar: volume change coalescer (no GTK; unit-tested on its own).
 *
 * The gesture recognizer gives many small volume changes (1 % each, up to
 * one per touchpad event, ~7 ms apart). Each change sent to the helper is a
 * datagram on its control socket (the kernel queues at most ~10) and an
 * MPRIS write in the player. The coalescer adds the changes up and lets
 * the module send at most one message per min_gap_us:
 *
 *   - A change when nothing was sent for min_gap_us goes out at once (the
 *     first change of a swipe is never delayed).
 *   - Otherwise it waits; the module sends the sum of everything pending at
 *     vb_coalescer_deadline() (a timer). A sum of 0 (up and back down within
 *     one window) sends nothing.
 *   - vb_coalescer_flush() sends what is pending now. The module calls it at
 *     the end of a gesture (is_stop), so nothing trails after the fingers
 *     stop, and before any other message, so the order of actions is kept.
 *     This is the one case where two messages can be less than min_gap_us
 *     apart.
 *
 * Times are in microseconds and only need to be monotonic.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Largest change in one message ("g-vol" accepts -100..+100). */
#define VB_COALESCE_MAX_PCT 100

typedef struct {
  int64_t min_gap_us;
  int pending;  /* percent not sent yet */
  bool sent;    /* something was sent (last_us is valid) */
  int64_t last_us;
} vb_coalescer;

void vb_coalescer_init(vb_coalescer *c, int64_t min_gap_us);

/* Add a change. Returns the percent to send now (0: nothing now). */
int vb_coalescer_add(vb_coalescer *c, int64_t now_us, int pct);

/* When the pending change is due, or -1 if nothing is pending. */
int64_t vb_coalescer_deadline(const vb_coalescer *c);

/* Timer: returns the percent to send now if it is due (else 0). */
int vb_coalescer_poll(vb_coalescer *c, int64_t now_us);

/* Returns everything pending, to send now (0: nothing pending). */
int vb_coalescer_flush(vb_coalescer *c, int64_t now_us);

#ifdef __cplusplus
}
#endif
