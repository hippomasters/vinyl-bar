/* Vinyl Bar: volume change coalescer. See coalesce.h for the contract.
 *
 * min_gap_us is 30 ms in the module (VOLUME_MIN_GAP_US in module.c):
 *   - the owner's player hears a volume change 35-45 ms after the MPRIS
 *     write (spotifyd softvol, 30 ms audio buffer), so changes closer than
 *     30 ms cannot be heard apart anyway;
 *   - it caps the module at ~33 datagrams per second, far under the ~10
 *     datagrams the kernel queues per socket, even if the helper is a few
 *     hundred ms late;
 *   - a fast flick in the trace moves at most a few units per 30 ms, so one
 *     message carries a few percent: still small steps.
 */
#include "coalesce.h"

void vb_coalescer_init(vb_coalescer *c, int64_t min_gap_us) {
  c->min_gap_us = min_gap_us > 0 ? min_gap_us : 0;
  c->pending = 0;
  c->sent = false;
  c->last_us = 0;
}

/* Take up to VB_COALESCE_MAX_PCT of the pending change as sent at now. */
static int take(vb_coalescer *c, int64_t now_us) {
  int out = c->pending;
  if (out > VB_COALESCE_MAX_PCT) out = VB_COALESCE_MAX_PCT;
  if (out < -VB_COALESCE_MAX_PCT) out = -VB_COALESCE_MAX_PCT;
  c->pending -= out;
  if (out != 0) {
    c->sent = true;
    c->last_us = now_us;
  }
  return out;
}

static bool due(const vb_coalescer *c, int64_t now_us) {
  return !c->sent || now_us - c->last_us >= c->min_gap_us;
}

int vb_coalescer_add(vb_coalescer *c, int64_t now_us, int pct) {
  /* keep pending in a sane range: far more than 0..100 % is meaningless */
  int64_t sum = (int64_t)c->pending + pct;
  if (sum > 1000) sum = 1000;
  if (sum < -1000) sum = -1000;
  c->pending = (int)sum;
  if (c->pending == 0 || !due(c, now_us)) return 0;
  return take(c, now_us);
}

int64_t vb_coalescer_deadline(const vb_coalescer *c) {
  if (c->pending == 0) return -1;
  if (!c->sent) return 0; /* due at once */
  return c->last_us + c->min_gap_us;
}

int vb_coalescer_poll(vb_coalescer *c, int64_t now_us) {
  if (c->pending == 0 || !due(c, now_us)) return 0;
  return take(c, now_us);
}

int vb_coalescer_flush(vb_coalescer *c, int64_t now_us) {
  if (c->pending == 0) return 0;
  return take(c, now_us);
}
