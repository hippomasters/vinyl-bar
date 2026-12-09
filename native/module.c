/* Vinyl Bar: native Waybar module (Waybar CFFI, ABI version 2).
 *
 * Waybar config:  "cffi/vinyl": { "module_path": ".../vinyl_bar_waybar.so" }
 * Optional keys:  "command" (default "vinyl-bar"), "min-width" (px, default
 *                 36), "swipe-reverse" (bool), "tooltip" (bool, default true),
 *                 "debug" (bool; VINYL_BAR_DEBUG=1 does the same).
 *
 * What it does, all on Waybar's GTK main loop and never blocking it:
 * - Starts ONE `vinyl-bar status` child per bar (argv, no shell) and reads its
 *   JSON lines asynchronously. Each line sets the icon (label "vinyl"), its
 *   CSS class (playing / paused / off) and the tooltip. If the child exits it
 *   is started again after 1, 2, 4 ... 30 s.
 * - Scroll events go to the gesture recognizer (gesture.c). Each decision is
 *   one datagram to the helper's control socket ($XDG_RUNTIME_DIR/
 *   vinyl-bar.sock): "g-next", "g-prev" or "g-vol <+-pct>". Touchpad volume
 *   changes (1 % each) are added up by the coalescer (coalesce.c): at most
 *   one "g-vol" per 30 ms, the rest sent at the end of the gesture. The
 *   socket is non-blocking; if the helper is busy or absent the message is
 *   dropped and logged.
 * - Tap (button 1 release) runs `vinyl-bar toggle`; right click sends
 *   "play-pause"; middle click does nothing.
 *
 * The module adds its own GtkEventBox inside Waybar's module box. It takes
 * every click and scroll on the module, so Waybar's own handlers (and its
 * smooth-scrolling-threshold logic) never see them.
 */
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>

#include <gio/gio.h>
#include <gio/gunixsocketaddress.h>
#include <gtk/gtk.h>

#include "coalesce.h"
#include "gesture.h"
#include "json.h"

/* ---------------------------------------------------------------- Waybar ABI
 * Declared here from Waybar 0.16's resources/custom_modules/cffi_example/
 * waybar_cffi_module.h (ABI version 2). Only these symbols are exported. */
#define VB_EXPORT __attribute__((visibility("default")))

typedef struct wbcffi_module wbcffi_module;

typedef struct {
  wbcffi_module *obj;
  const char *waybar_version;
  GtkContainer *(*get_root_widget)(wbcffi_module *obj);
  void (*queue_update)(wbcffi_module *obj);
} wbcffi_init_info;

typedef struct {
  const char *key;
  const char *value; /* ABI 2: always the JSON text of the value */
} wbcffi_config_entry;

VB_EXPORT extern const size_t wbcffi_version;
VB_EXPORT void *wbcffi_init(const wbcffi_init_info *init_info,
                            const wbcffi_config_entry *config_entries, size_t config_entries_len);
VB_EXPORT void wbcffi_deinit(void *instance);

const size_t wbcffi_version = 2;

/* ------------------------------------------------------------------ module */

#define GLYPH_IDLE "\xf3\xb0\xa5\xa0" /* U+F0960 md-disc_player */
#define VOLUME_MIN_GAP_US 30000       /* at most one "g-vol" per 30 ms (coalesce.c) */
#define BACKOFF_MAX_S 30
#define BACKOFF_RESET_US (10 * G_USEC_PER_SEC) /* a child that ran this long was fine */
#define LOG_REPEAT_US (60 * G_USEC_PER_SEC)
#define MAX_CLASS_LEN 32
#define LOG_KEYS 8

typedef struct Vinyl Vinyl;

/* One running `vinyl-bar status`. Async callbacks hold a reference, so a
 * child outlives its Vinyl if a read is still pending; owner is then NULL. */
typedef struct {
  gint refs;
  Vinyl *owner;
  GSubprocess *proc;
  GDataInputStream *in;
  GCancellable *cancel;
} Child;

typedef struct {
  char key[48];
  gint64 last_us;
} LogSlot;

struct Vinyl {
  GtkWidget *box;   /* GtkEventBox: the hit area, full bar height */
  GtkWidget *label; /* name "vinyl", classes playing / paused / off */
  vb_gesture gesture;
  vb_coalescer volume; /* touchpad volume changes not sent yet */
  guint volume_timer;
  char *command;
  int min_width;
  bool debug;
  bool tooltip;
  /* status child */
  Child *child;
  guint restart_id;
  guint backoff_s;
  gint64 child_started_us;
  char klass[MAX_CLASS_LEN + 1];
  /* control socket */
  GSocket *sock;
  GSocketAddress *sock_addr;
  char *sock_path;
  /* clicks */
  bool pressed[6];
  /* event time (ms, 32 bit) -> microseconds */
  bool have_time;
  guint32 last_ms;
  gint64 time_us;
  LogSlot logs[LOG_KEYS];
};

static void start_child(Vinyl *v);

/* ------------------------------------------------------------------ logging */

static void vlog(Vinyl *v, const char *key, const char *fmt, ...) G_GNUC_PRINTF(3, 4);

/* stderr goes to Waybar's log. The same key is logged at most once a minute
 * (key NULL: always). */
static void vlog(Vinyl *v, const char *key, const char *fmt, ...) {
  if (key && v) {
    gint64 now = g_get_monotonic_time();
    LogSlot *slot = NULL, *oldest = &v->logs[0];
    for (int i = 0; i < LOG_KEYS; i++) {
      if (strcmp(v->logs[i].key, key) == 0) slot = &v->logs[i];
      if (v->logs[i].last_us < oldest->last_us) oldest = &v->logs[i];
    }
    if (slot && slot->last_us && now - slot->last_us < LOG_REPEAT_US) return;
    if (!slot) {
      slot = oldest;
      g_strlcpy(slot->key, key, sizeof slot->key);
    }
    slot->last_us = now;
  }
  va_list ap;
  va_start(ap, fmt);
  char *msg = g_strdup_vprintf(fmt, ap);
  va_end(ap);
  g_printerr("vinyl-bar module: %s\n", msg);
  g_free(msg);
}

/* ---------------------------------------------------------------- display */

static bool valid_class(const char *c) {
  size_t n = strlen(c);
  if (n == 0 || n > MAX_CLASS_LEN) return false;
  for (size_t i = 0; i < n; i++) {
    char ch = c[i];
    if (!g_ascii_isalnum(ch) && ch != '-' && ch != '_') return false;
  }
  return true;
}

static void set_class(Vinyl *v, const char *klass) {
  if (!valid_class(klass) || strcmp(v->klass, klass) == 0) return;
  GtkStyleContext *ctx = gtk_widget_get_style_context(v->label);
  if (v->klass[0]) gtk_style_context_remove_class(ctx, v->klass);
  gtk_style_context_add_class(ctx, klass);
  g_strlcpy(v->klass, klass, sizeof v->klass);
}

static void set_tooltip(Vinyl *v, const char *markup) {
  if (!v->tooltip) return;
  if (!markup || !*markup) {
    gtk_widget_set_has_tooltip(v->box, FALSE);
    return;
  }
  if (pango_parse_markup(markup, -1, 0, NULL, NULL, NULL, NULL))
    gtk_widget_set_tooltip_markup(v->box, markup);
  else
    gtk_widget_set_tooltip_text(v->box, markup);
}

static void show_state(Vinyl *v, const char *glyph, const char *klass, const char *tooltip) {
  gtk_label_set_text(GTK_LABEL(v->label), glyph);
  set_class(v, klass);
  set_tooltip(v, tooltip);
}

static void apply_status_line(Vinyl *v, const char *line) {
  vb_status st = {0};
  if (!vb_status_parse(line, &st)) {
    vlog(v, "bad-line", "ignored a status line that is not JSON");
    return;
  }
  if (st.text) gtk_label_set_text(GTK_LABEL(v->label), st.text);
  if (st.klass) set_class(v, st.klass);
  if (st.tooltip) set_tooltip(v, st.tooltip);
  vb_status_clear(&st);
}

/* ---------------------------------------------------------- status child */

static Child *child_ref(Child *c) {
  g_atomic_int_inc(&c->refs);
  return c;
}

static void child_unref(Child *c) {
  if (!g_atomic_int_dec_and_test(&c->refs)) return;
  g_clear_object(&c->in);
  g_clear_object(&c->proc);
  g_clear_object(&c->cancel);
  g_free(c);
}

/* Detach the child from its Vinyl, stop reading and end the process. */
static void child_stop(Child *c) {
  c->owner = NULL;
  g_cancellable_cancel(c->cancel);
  if (c->proc) g_subprocess_send_signal(c->proc, SIGTERM);
  child_unref(c);
}

static gboolean restart_cb(gpointer data) {
  Vinyl *v = data;
  v->restart_id = 0;
  start_child(v);
  return G_SOURCE_REMOVE;
}

static void schedule_restart(Vinyl *v) {
  if (v->restart_id) return;
  if (v->child_started_us && g_get_monotonic_time() - v->child_started_us >= BACKOFF_RESET_US)
    v->backoff_s = 1;
  guint delay = v->backoff_s ? v->backoff_s : 1;
  v->backoff_s = MIN(delay * 2, BACKOFF_MAX_S);
  v->restart_id = g_timeout_add_seconds(delay, restart_cb, v);
  vlog(v, NULL, "status helper stopped; starting it again in %u s", delay);
}

static void child_finished(Child *c) {
  Vinyl *v = c->owner;
  if (!v || v->child != c) return;
  v->child = NULL;
  child_stop(c); /* SIGTERM in case it closed stdout but still runs */
  show_state(v, GLYPH_IDLE, "off", "Vinyl Bar helper stopped. Restarting.");
  schedule_restart(v);
}

static void on_line(GObject *src, GAsyncResult *res, gpointer data) {
  Child *c = data;
  GError *err = NULL;
  gsize len = 0;
  char *line = g_data_input_stream_read_line_finish(G_DATA_INPUT_STREAM(src), res, &len, &err);
  if (g_cancellable_is_cancelled(c->cancel) || !c->owner) {
    g_free(line);
    g_clear_error(&err);
    child_unref(c);
    return;
  }
  if (!line) {
    if (err) vlog(c->owner, "read", "reading the status helper failed: %s", err->message);
    g_clear_error(&err);
    child_finished(c);
    child_unref(c);
    return;
  }
  if (!g_utf8_validate(line, (gssize)len, NULL) || strlen(line) != len) {
    vlog(c->owner, "utf8", "ignored a status line that is not UTF-8 text");
  } else {
    apply_status_line(c->owner, line);
  }
  g_free(line);
  g_data_input_stream_read_line_async(c->in, G_PRIORITY_DEFAULT, c->cancel, on_line, c);
  /* the reference moves on to the next read */
}

static void start_child(Vinyl *v) {
  GError *err = NULL;
  const char *argv[] = {v->command, "status", NULL};
  GSubprocess *proc = g_subprocess_newv(argv, G_SUBPROCESS_FLAGS_STDOUT_PIPE, &err);
  v->child_started_us = g_get_monotonic_time();
  if (!proc) {
    if (g_error_matches(err, G_SPAWN_ERROR, G_SPAWN_ERROR_NOENT)) {
      show_state(v, GLYPH_IDLE, "off",
                 "vinyl-bar was not found. Set \"command\" in the Waybar config.");
      vlog(v, "spawn", "cannot start %s: not found (set \"command\" to its full path)",
           v->command);
    } else {
      show_state(v, GLYPH_IDLE, "off", "Vinyl Bar helper cannot start.");
      vlog(v, "spawn", "cannot start %s status: %s", v->command, err->message);
    }
    g_clear_error(&err);
    v->child_started_us = 0;
    schedule_restart(v);
    return;
  }
  Child *c = g_new0(Child, 1);
  c->refs = 1; /* owned by v->child */
  c->owner = v;
  c->proc = proc;
  c->cancel = g_cancellable_new();
  c->in = g_data_input_stream_new(g_subprocess_get_stdout_pipe(proc));
  g_data_input_stream_set_newline_type(c->in, G_DATA_STREAM_NEWLINE_TYPE_LF);
  v->child = c;
  g_data_input_stream_read_line_async(c->in, G_PRIORITY_DEFAULT, c->cancel, on_line,
                                      child_ref(c));
}

/* --------------------------------------------------------- control socket */

static char *socket_path(void) {
  const char *rt = g_getenv("XDG_RUNTIME_DIR");
  if (rt && g_path_is_absolute(rt)) return g_build_filename(rt, "vinyl-bar.sock", NULL);
  /* same fallback as vinyl_bar/paths.py runtime_dir() */
  char *dir = g_strdup_printf("vinyl-bar-%u", (unsigned)getuid());
  char *path = g_build_filename(g_get_tmp_dir(), dir, "vinyl-bar.sock", NULL);
  g_free(dir);
  return path;
}

static void send_message_note(Vinyl *v, const char *msg, const char *note) {
  GError *err = NULL;
  if (!v->sock) {
    v->sock = g_socket_new(G_SOCKET_FAMILY_UNIX, G_SOCKET_TYPE_DATAGRAM, G_SOCKET_PROTOCOL_DEFAULT,
                           &err);
    if (!v->sock) {
      vlog(v, "socket", "cannot make a socket: %s", err->message);
      g_clear_error(&err);
      return;
    }
    g_socket_set_blocking(v->sock, FALSE);
  }
  gssize n = g_socket_send_to(v->sock, v->sock_addr, msg, strlen(msg), NULL, &err);
  if (n >= 0) {
    if (v->debug)
      vlog(v, NULL, "sent \"%s\" at %.3f%s%s%s", msg, g_get_monotonic_time() / 1e6,
           note ? " (" : "", note ? note : "", note ? ")" : "");
    return;
  }
  if (g_error_matches(err, G_IO_ERROR, G_IO_ERROR_WOULD_BLOCK))
    vlog(v, "busy", "helper is busy; dropped \"%s\"", msg);
  else if (g_error_matches(err, G_IO_ERROR, G_IO_ERROR_NOT_FOUND) ||
           g_error_matches(err, G_IO_ERROR, G_IO_ERROR_CONNECTION_REFUSED))
    vlog(v, "absent", "helper is not running; dropped \"%s\"", msg);
  else
    vlog(v, "send", "cannot send \"%s\" to %s: %s", msg, v->sock_path, err->message);
  g_clear_error(&err);
}

static void send_message(Vinyl *v, const char *msg) { send_message_note(v, msg, NULL); }

/* -------------------------------------------------------- volume changes */

static void send_volume(Vinyl *v, int pct, const char *note) {
  if (pct == 0) return;
  char msg[32];
  g_snprintf(msg, sizeof msg, "g-vol %+d", CLAMP(pct, -VB_COALESCE_MAX_PCT, VB_COALESCE_MAX_PCT));
  send_message_note(v, msg, note);
}

static void schedule_volume(Vinyl *v);

static gboolean volume_timer_cb(gpointer data) {
  Vinyl *v = data;
  v->volume_timer = 0;
  send_volume(v, vb_coalescer_poll(&v->volume, g_get_monotonic_time()), NULL);
  schedule_volume(v); /* woke up early, or more than 100 % pending */
  return G_SOURCE_REMOVE;
}

/* A timer for the pending touchpad volume change, if there is one. */
static void schedule_volume(Vinyl *v) {
  gint64 due = vb_coalescer_deadline(&v->volume);
  if (due < 0) {
    if (v->volume_timer) g_source_remove(v->volume_timer);
    v->volume_timer = 0;
    return;
  }
  if (v->volume_timer) return;
  gint64 wait = due - g_get_monotonic_time();
  guint ms = wait <= 0 ? 0 : (guint)((wait + 999) / 1000);
  v->volume_timer = g_timeout_add(ms, volume_timer_cb, v);
}

/* Send the pending touchpad volume change now: at the end of a gesture, and
 * before any other message so the helper gets them in order. */
static void flush_volume(Vinyl *v, const char *note) {
  send_volume(v, vb_coalescer_flush(&v->volume, g_get_monotonic_time()), note);
  schedule_volume(v);
}

static void dispatch(Vinyl *v, vb_action a, bool finger, bool stop) {
  switch (a.kind) {
    case VB_ACT_NEXT:
      flush_volume(v, NULL);
      send_message(v, "g-next");
      break;
    case VB_ACT_PREV:
      flush_volume(v, NULL);
      send_message(v, "g-prev");
      break;
    case VB_ACT_VOLUME:
      if (finger) {
        send_volume(v, vb_coalescer_add(&v->volume, g_get_monotonic_time(), a.pct), NULL);
        schedule_volume(v);
      } else { /* wheel notch: one message each, as before */
        flush_volume(v, NULL);
        send_volume(v, a.pct, NULL);
      }
      break;
    case VB_ACT_NONE:
    default:
      break;
  }
  if (finger && stop) flush_volume(v, "gesture end");
}

/* ----------------------------------------------------------------- events */

/* GDK event times are 32-bit milliseconds from the compositor. They keep
 * the real spacing of the events even when Waybar's main loop is late. */
static gint64 event_time_us(Vinyl *v, guint32 ms) {
  if (ms == 0) return g_get_monotonic_time(); /* synthetic event */
  if (!v->have_time) {
    v->have_time = true;
    v->last_ms = ms;
    v->time_us = (gint64)ms * 1000;
    return v->time_us;
  }
  guint32 d = ms - v->last_ms; /* wraps every 49 days */
  if (d < 0x80000000u) {       /* else an older event: keep the time */
    v->time_us += (gint64)d * 1000;
    v->last_ms = ms;
  }
  return v->time_us;
}

static gboolean on_scroll(GtkWidget *w, GdkEventScroll *e, gpointer data) {
  (void)w;
  Vinyl *v = data;
  gint64 t = event_time_us(v, e->time);
  vb_action a = {VB_ACT_NONE, 0};
  bool finger = false, stop = false;
  if (e->direction == GDK_SCROLL_SMOOTH) {
    GdkDevice *dev = gdk_event_get_source_device((GdkEvent *)e);
    bool wheel = dev && gdk_device_get_source(dev) == GDK_SOURCE_MOUSE;
    finger = !wheel;
    stop = gdk_event_is_scroll_stop_event((GdkEvent *)e);
    a = vb_gesture_scroll(&v->gesture, t, e->delta_x, e->delta_y, stop,
                          wheel ? VB_SRC_WHEEL : VB_SRC_FINGER);
    if (v->debug)
      vlog(v, NULL, "scroll %s t=%.3f dx=%.4f dy=%.4f stop=%d -> %s %d",
           wheel ? "wheel" : "finger", t / 1e6, e->delta_x, e->delta_y, stop,
           vb_action_name(a.kind), a.pct);
  } else {
    vb_dir dir = e->direction == GDK_SCROLL_UP     ? VB_DIR_UP
                 : e->direction == GDK_SCROLL_DOWN ? VB_DIR_DOWN
                 : e->direction == GDK_SCROLL_LEFT ? VB_DIR_LEFT
                                                   : VB_DIR_RIGHT;
    a = vb_gesture_notch(&v->gesture, t, dir);
    if (v->debug)
      vlog(v, NULL, "notch %d t=%.3f -> %s %d", (int)e->direction, t / 1e6,
           vb_action_name(a.kind), a.pct);
  }
  dispatch(v, a, finger, stop);
  return TRUE;
}

static void spawn_toggle(Vinyl *v) {
  GError *err = NULL;
  char *argv[] = {v->command, (char *)"toggle", NULL};
  /* Without G_SPAWN_DO_NOT_REAP_CHILD GLib reaps the child itself. */
  if (!g_spawn_async(NULL, argv, NULL, G_SPAWN_SEARCH_PATH | G_SPAWN_STDOUT_TO_DEV_NULL, NULL,
                     NULL, NULL, &err)) {
    vlog(v, "toggle", "cannot run %s toggle: %s", v->command, err->message);
    g_clear_error(&err);
  } else if (v->debug) {
    vlog(v, NULL, "ran %s toggle at %.3f", v->command, g_get_monotonic_time() / 1e6);
  }
}

static gboolean on_press(GtkWidget *w, GdkEventButton *e, gpointer data) {
  (void)w;
  Vinyl *v = data;
  if (e->type == GDK_BUTTON_PRESS && e->button < G_N_ELEMENTS(v->pressed))
    v->pressed[e->button] = true;
  return TRUE; /* double / triple click events too: nothing for Waybar */
}

static gboolean on_release(GtkWidget *w, GdkEventButton *e, gpointer data) {
  Vinyl *v = data;
  if (e->button >= G_N_ELEMENTS(v->pressed) || !v->pressed[e->button]) return TRUE;
  v->pressed[e->button] = false;
  GtkAllocation al;
  gtk_widget_get_allocation(w, &al);
  if (e->x < 0 || e->y < 0 || e->x >= al.width || e->y >= al.height) return TRUE; /* dragged off */
  if (e->button == GDK_BUTTON_PRIMARY)
    spawn_toggle(v);
  else if (e->button == GDK_BUTTON_SECONDARY) {
    flush_volume(v, NULL);
    send_message(v, "play-pause");
  }
  return TRUE;
}

/* Waybar puts :hover on the module's child (this box); the label is what
 * the user's CSS styles, so pass it on. */
static gboolean on_enter(GtkWidget *w, GdkEventCrossing *e, gpointer data) {
  (void)w;
  (void)e;
  Vinyl *v = data;
  gtk_widget_set_state_flags(v->label, GTK_STATE_FLAG_PRELIGHT, FALSE);
  return FALSE;
}

static gboolean on_leave(GtkWidget *w, GdkEventCrossing *e, gpointer data) {
  (void)w;
  Vinyl *v = data;
  if (e->detail != GDK_NOTIFY_INFERIOR) {
    gtk_widget_unset_state_flags(v->label, GTK_STATE_FLAG_PRELIGHT);
    memset(v->pressed, 0, sizeof v->pressed);
  }
  return FALSE;
}

/* ----------------------------------------------------------------- config */

static void read_config(Vinyl *v, vb_gesture_config *gcfg, const wbcffi_config_entry *e,
                        size_t n) {
  for (size_t i = 0; i < n; i++) {
    const char *key = e[i].key, *val = e[i].value;
    if (!key || !val) continue;
    bool b;
    double d;
    char *s = NULL;
    if (strcmp(key, "command") == 0) {
      if (vb_json_string(val, &s) && s[0]) {
        g_free(v->command);
        v->command = g_strdup(s);
      } else {
        vlog(v, NULL, "\"command\" must be a non-empty string; using vinyl-bar");
      }
      free(s);
    } else if (strcmp(key, "min-width") == 0) {
      if (vb_json_number(val, &d) && d >= 0 && d <= 1000)
        v->min_width = (int)d;
      else
        vlog(v, NULL, "\"min-width\" must be a number from 0 to 1000; using %d", v->min_width);
    } else if (strcmp(key, "swipe-reverse") == 0) {
      if (vb_json_bool(val, &b))
        gcfg->reverse = b;
      else
        vlog(v, NULL, "\"swipe-reverse\" must be true or false");
    } else if (strcmp(key, "debug") == 0) {
      if (vb_json_bool(val, &b)) v->debug = v->debug || b;
    } else if (strcmp(key, "tooltip") == 0) {
      if (vb_json_bool(val, &b)) v->tooltip = b;
    }
  }
}

/* ------------------------------------------------------------- Waybar ABI */

void *wbcffi_init(const wbcffi_init_info *info, const wbcffi_config_entry *entries, size_t n) {
  if (!info || !info->get_root_widget) return NULL;
  GtkContainer *root = info->get_root_widget(info->obj);
  if (!root) return NULL;

  Vinyl *v = g_new0(Vinyl, 1);
  v->command = g_strdup("vinyl-bar");
  v->min_width = 36;
  v->tooltip = true;
  v->debug = g_strcmp0(g_getenv("VINYL_BAR_DEBUG"), "1") == 0;
  vb_gesture_config gcfg;
  vb_gesture_config_default(&gcfg);
  read_config(v, &gcfg, entries, n);
  vb_gesture_init(&v->gesture, &gcfg);
  vb_coalescer_init(&v->volume, VOLUME_MIN_GAP_US);
  v->sock_path = socket_path();
  v->sock_addr = g_unix_socket_address_new(v->sock_path);

  v->box = gtk_event_box_new();
  gtk_event_box_set_visible_window(GTK_EVENT_BOX(v->box), FALSE);
  gtk_widget_add_events(v->box, GDK_SCROLL_MASK | GDK_SMOOTH_SCROLL_MASK | GDK_BUTTON_PRESS_MASK |
                                    GDK_BUTTON_RELEASE_MASK | GDK_ENTER_NOTIFY_MASK |
                                    GDK_LEAVE_NOTIFY_MASK);
  gtk_widget_set_size_request(v->box, v->min_width, -1);
  gtk_widget_set_valign(v->box, GTK_ALIGN_FILL);
  v->label = gtk_label_new(GLYPH_IDLE);
  gtk_widget_set_name(v->label, "vinyl");
  gtk_style_context_add_class(gtk_widget_get_style_context(v->label), "module");
  gtk_widget_set_halign(v->label, GTK_ALIGN_CENTER);
  gtk_container_add(GTK_CONTAINER(v->box), v->label);
  gtk_container_add(root, v->box);
  g_signal_connect(v->box, "scroll-event", G_CALLBACK(on_scroll), v);
  g_signal_connect(v->box, "button-press-event", G_CALLBACK(on_press), v);
  g_signal_connect(v->box, "button-release-event", G_CALLBACK(on_release), v);
  g_signal_connect(v->box, "enter-notify-event", G_CALLBACK(on_enter), v);
  g_signal_connect(v->box, "leave-notify-event", G_CALLBACK(on_leave), v);
  gtk_widget_show_all(v->box);

  show_state(v, GLYPH_IDLE, "off", "Vinyl Bar is starting");
  start_child(v);
  if (v->debug)
    vlog(v, NULL, "ready: command %s, socket %s, min-width %d, swipe-reverse %d", v->command,
         v->sock_path, v->min_width, gcfg.reverse);
  return v;
}

void wbcffi_deinit(void *instance) {
  Vinyl *v = instance;
  if (!v) return;
  if (v->restart_id) g_source_remove(v->restart_id);
  if (v->volume_timer) g_source_remove(v->volume_timer);
  v->volume_timer = 0;
  /* a change still pending is sent, not lost */
  send_volume(v, vb_coalescer_flush(&v->volume, g_get_monotonic_time()), NULL);
  if (v->child) {
    child_stop(v->child);
    v->child = NULL;
  }
  g_signal_handlers_disconnect_by_data(v->box, v);
  gtk_widget_destroy(v->box);
  g_clear_object(&v->sock);
  g_clear_object(&v->sock_addr);
  g_free(v->sock_path);
  g_free(v->command);
  g_free(v);
}
