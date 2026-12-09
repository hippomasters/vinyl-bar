/* A small stand-in for Waybar's CFFI loader, for tests/test_native_module.py.
 *
 * Like Waybar 0.16 (src/modules/cffi.cpp, src/AModule.cpp) it dlopen()s the
 * module, checks wbcffi_version == 2, gives wbcffi_init() a GtkEventBox as
 * the root widget (with Waybar's own scroll and button handlers on it, which
 * return TRUE) and passes every config value as JSON text.
 *
 * Usage: vinyl-test-host MODULE.so SCRIPT [key=json ...]
 *
 * SCRIPT is a text file, one step per line:
 *   wait-class CLASS MS     wait until the label has CSS class CLASS
 *   wait MS                 run the main loop for MS milliseconds
 *   scroll SRC DX DY STOP T_US   smooth scroll event (SRC finger|wheel)
 *   trace FILE PACE_US      every event of a touchpad trace file, one per
 *                           PACE_US of real time, with the trace's own times;
 *                           PACE_US "real": the trace's own spacing
 *   notch DIR T_US          wheel notch (DIR up|down|left|right)
 *   click BUTTON            press and release
 *   enter / leave           pointer crossing into / out of the module
 *   report                  print the widget state as one JSON line
 *   deinit                  call wbcffi_deinit
 * Exit code 0 when every step ran.
 */
#include <dlfcn.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <gtk/gtk.h>

typedef struct wbcffi_module wbcffi_module;
typedef struct {
  wbcffi_module *obj;
  const char *waybar_version;
  GtkContainer *(*get_root_widget)(wbcffi_module *obj);
  void (*queue_update)(wbcffi_module *obj);
} wbcffi_init_info;
typedef struct {
  const char *key;
  const char *value;
} wbcffi_config_entry;
typedef void *(*init_fn)(const wbcffi_init_info *, const wbcffi_config_entry *, size_t);
typedef void (*deinit_fn)(void *);

static GtkWidget *root_box;
static int root_events;
static int updates;

static GtkContainer *get_root(wbcffi_module *obj) {
  (void)obj;
  return GTK_CONTAINER(root_box);
}

static void queue_update(wbcffi_module *obj) {
  (void)obj;
  updates++;
}

/* Waybar's AModule handlers: they return TRUE and would run on-scroll-* or
 * on-click commands. The module must keep every event from them. */
static gboolean root_handler(GtkWidget *w, GdkEvent *e, gpointer data) {
  (void)w;
  (void)e;
  (void)data;
  root_events++;
  return TRUE;
}

static void pump(void) {
  while (gtk_events_pending()) gtk_main_iteration_do(FALSE);
}

/* Run the main loop (events, timers) until the monotonic time end_us. */
static void run_until(gint64 end_us) {
  pump();
  for (gint64 now = g_get_monotonic_time(); now < end_us; now = g_get_monotonic_time()) {
    g_usleep((gulong)MIN(500, end_us - now));
    pump();
  }
}

static void run_for(int ms) { run_until(g_get_monotonic_time() + (gint64)ms * 1000); }

static GtkWidget *module_box(void) { return gtk_bin_get_child(GTK_BIN(root_box)); }

static GtkWidget *module_label(void) {
  GtkWidget *box = module_box();
  return box ? gtk_bin_get_child(GTK_BIN(box)) : NULL;
}

static GdkDevice *pointer;
static GdkDevice *touchpad;

/* A touchpad source device like GTK's own "Wayland Finger Scrolling" one
 * (gdk/wayland/gdkdevice-wayland.c get_scroll_device), so the module sees
 * GDK_SOURCE_TOUCHPAD exactly as under a real compositor. */
static void make_devices(void) {
  GdkSeat *seat = gdk_display_get_default_seat(gdk_display_get_default());
  pointer = gdk_seat_get_pointer(seat);
  touchpad = g_object_new(G_OBJECT_TYPE(pointer), "name", "Test Finger Scrolling", "type",
                          GDK_DEVICE_TYPE_SLAVE, "input-source", GDK_SOURCE_TOUCHPAD,
                          "input-mode", GDK_MODE_SCREEN, "has-cursor", TRUE, "display",
                          gdk_display_get_default(), "seat", seat, NULL);
}

static GdkWindow *target_window(void) {
  GtkWidget *box = module_box();
  /* an input-only event box keeps its event window private; find the
   * window that GDK would deliver to: the child window over the box */
  GdkWindow *parent = gtk_widget_get_window(box);
  GList *children = gdk_window_get_children(parent);
  GdkWindow *found = parent;
  for (GList *l = children; l; l = l->next) {
    gpointer user = NULL;
    gdk_window_get_user_data(l->data, &user);
    if (user == box) found = l->data;
  }
  g_list_free(children);
  return found;
}

static void send_scroll(GdkScrollDirection dir, double dx, double dy, bool stop, gint64 t_us,
                        GdkDevice *source) {
  GdkEvent *e = gdk_event_new(GDK_SCROLL);
  e->scroll.window = g_object_ref(target_window());
  e->scroll.send_event = FALSE;
  e->scroll.time = (guint32)(t_us / 1000);
  e->scroll.direction = dir;
  e->scroll.delta_x = dx;
  e->scroll.delta_y = dy;
  e->scroll.is_stop = stop;
  e->scroll.x = 10;
  e->scroll.y = 10;
  gdk_event_set_device(e, pointer);
  gdk_event_set_source_device(e, source);
  gtk_main_do_event(e);
  gdk_event_free(e);
}

static void send_button(GdkEventType type, guint button) {
  GdkEvent *e = gdk_event_new(type);
  e->button.window = g_object_ref(target_window());
  e->button.send_event = FALSE;
  e->button.time = (guint32)(g_get_monotonic_time() / 1000);
  e->button.button = button;
  e->button.x = 10;
  e->button.y = 10;
  gdk_event_set_device(e, pointer);
  gtk_main_do_event(e);
  gdk_event_free(e);
}

static void send_crossing(GdkEventType type) {
  GdkEvent *e = gdk_event_new(type);
  e->crossing.window = g_object_ref(target_window());
  e->crossing.send_event = FALSE;
  e->crossing.time = (guint32)(g_get_monotonic_time() / 1000);
  e->crossing.mode = GDK_CROSSING_NORMAL;
  e->crossing.detail = GDK_NOTIFY_ANCESTOR;
  gdk_event_set_device(e, pointer);
  gtk_main_do_event(e);
  gdk_event_free(e);
}

static bool has_class(GtkWidget *w, const char *klass) {
  return gtk_style_context_has_class(gtk_widget_get_style_context(w), klass);
}

/* JSON string body: UTF-8 kept, quotes, backslashes and controls escaped. */
static char *json_escape(const char *s) {
  GString *out = g_string_new(NULL);
  for (const unsigned char *p = (const unsigned char *)(s ? s : ""); *p; p++) {
    if (*p == '"' || *p == '\\')
      g_string_append_printf(out, "\\%c", *p);
    else if (*p < 0x20)
      g_string_append_printf(out, "\\u%04x", *p);
    else
      g_string_append_c(out, (char)*p);
  }
  return g_string_free(out, FALSE);
}

static void report(void) {
  GtkWidget *box = module_box(), *label = module_label();
  GtkAllocation bal, lal, ral;
  gtk_widget_get_allocation(box, &bal);
  gtk_widget_get_allocation(label, &lal);
  gtk_widget_get_allocation(root_box, &ral);
  char *tip = gtk_widget_get_tooltip_markup(box);
  char *tip_json = json_escape(tip);
  char *text_json = json_escape(gtk_label_get_text(GTK_LABEL(label)));
  printf("{\"name\": \"%s\", \"text\": \"%s\", \"playing\": %s, \"paused\": %s, \"off\": %s, "
         "\"module\": %s, \"tooltip\": \"%s\", \"box_w\": %d, \"box_h\": %d, \"root_w\": %d, "
         "\"root_h\": %d, \"label_w\": %d, \"root_events\": %d, \"hover\": %s}\n",
         gtk_widget_get_name(label), text_json, has_class(label, "playing") ? "true" : "false",
         has_class(label, "paused") ? "true" : "false", has_class(label, "off") ? "true" : "false",
         has_class(label, "module") ? "true" : "false", tip_json, bal.width, bal.height, ral.width,
         ral.height, lal.width, root_events,
         (gtk_widget_get_state_flags(label) & GTK_STATE_FLAG_PRELIGHT) ? "true" : "false");
  fflush(stdout);
  g_free(tip);
  g_free(tip_json);
  g_free(text_json);
}

/* pace_us > 0: one event per pace_us of real time. pace_us == 0 ("real"):
 * the trace's own timing, with pauses longer than REAL_GAP_CAP_US cut to
 * that (they are between gestures). The main loop runs while waiting, so
 * the module's timers fire as they would in Waybar. */
#define REAL_GAP_CAP_US 600000

static int replay_trace(const char *path, int pace_us) {
  FILE *f = fopen(path, "r");
  if (!f) {
    perror(path);
    return 0;
  }
  char line[256];
  int n = 0;
  long long prev_t = -1;
  gint64 at = g_get_monotonic_time();
  while (fgets(line, sizeof line, f)) {
    if (line[0] == '#' || line[0] == '\n') continue;
    long long t;
    char src[32], dir[32];
    double dx, dy, x, y;
    int stop;
    if (sscanf(line, "%lld %31s %31s %lf %lf %d %lf %lf", &t, src, dir, &dx, &dy, &stop, &x, &y) !=
        8)
      continue;
    if (pace_us > 0)
      at += pace_us;
    else if (prev_t >= 0)
      at += MIN(MAX(t - prev_t, 0), REAL_GAP_CAP_US);
    prev_t = t;
    run_until(at);
    send_scroll(GDK_SCROLL_SMOOTH, dx, dy, stop, t, touchpad);
    n++;
  }
  fclose(f);
  pump();
  return n;
}

int main(int argc, char **argv) {
  if (argc < 3) {
    fprintf(stderr, "usage: %s MODULE.so SCRIPT [key=json ...]\n", argv[0]);
    return 2;
  }
  gtk_init(&argc, &argv);
  void *handle = dlopen(argv[1], RTLD_LAZY);
  if (!handle) {
    fprintf(stderr, "dlopen: %s\n", dlerror());
    return 1;
  }
  const size_t *version = dlsym(handle, "wbcffi_version");
  init_fn init = (init_fn)dlsym(handle, "wbcffi_init");
  deinit_fn deinit = (deinit_fn)dlsym(handle, "wbcffi_deinit");
  if (!version || *version != 2 || !init || !deinit) {
    fprintf(stderr, "not a Waybar CFFI ABI 2 module\n");
    return 1;
  }

  GtkWidget *win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
  gtk_window_set_default_size(GTK_WINDOW(win), 400, 30);
  GtkWidget *bar = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_container_add(GTK_CONTAINER(win), bar);
  root_box = gtk_event_box_new();
  gtk_widget_add_events(root_box, GDK_SCROLL_MASK | GDK_SMOOTH_SCROLL_MASK | GDK_BUTTON_PRESS_MASK |
                                      GDK_BUTTON_RELEASE_MASK);
  g_signal_connect(root_box, "scroll-event", G_CALLBACK(root_handler), NULL);
  g_signal_connect(root_box, "button-press-event", G_CALLBACK(root_handler), NULL);
  g_signal_connect(root_box, "button-release-event", G_CALLBACK(root_handler), NULL);
  gtk_box_pack_start(GTK_BOX(bar), root_box, FALSE, FALSE, 0);

  /* config: module_path like Waybar, then key=json pairs; values as JSON
   * text with Waybar's trailing newline (Json::Value::toStyledString) */
  int n = argc - 3 + 1;
  wbcffi_config_entry *entries = calloc((size_t)n, sizeof *entries);
  char **owned = calloc((size_t)n * 2, sizeof *owned);
  owned[0] = g_strdup("module_path");
  owned[1] = g_strdup_printf("\"%s\"\n", argv[1]);
  entries[0].key = owned[0];
  entries[0].value = owned[1];
  for (int i = 3; i < argc; i++) {
    char *eq = strchr(argv[i], '=');
    if (!eq) return 2;
    int k = i - 2;
    owned[2 * k] = g_strndup(argv[i], (gsize)(eq - argv[i]));
    owned[2 * k + 1] = g_strdup_printf("%s\n", eq + 1);
    entries[k].key = owned[2 * k];
    entries[k].value = owned[2 * k + 1];
  }
  wbcffi_init_info info = {NULL, "0.16.0-test-host", get_root, queue_update};
  void *inst = init(&info, entries, (size_t)n);
  for (int i = 0; i < 2 * n; i++) g_free(owned[i]);
  free(owned);
  free(entries);
  if (!inst) {
    fprintf(stderr, "wbcffi_init failed\n");
    return 1;
  }
  gtk_widget_show_all(win);
  run_for(300);
  make_devices();

  FILE *script = fopen(argv[2], "r");
  if (!script) {
    perror(argv[2]);
    return 2;
  }
  char line[1024];
  int rc = 0;
  while (fgets(line, sizeof line, script) && rc == 0) {
    char cmd[32] = "", a[512] = "", b[64] = "", c[64] = "", d[64] = "", e[64] = "";
    int got = sscanf(line, "%31s %511s %63s %63s %63s %63s", cmd, a, b, c, d, e);
    if (got <= 0 || cmd[0] == '#') continue;
    if (strcmp(cmd, "wait") == 0) {
      run_for(atoi(a));
    } else if (strcmp(cmd, "wait-class") == 0) {
      gint64 end = g_get_monotonic_time() + (gint64)atoi(b) * 1000;
      while (!has_class(module_label(), a) && g_get_monotonic_time() < end) run_for(10);
      if (!has_class(module_label(), a)) {
        fprintf(stderr, "timeout waiting for class %s\n", a);
        rc = 1;
      }
    } else if (strcmp(cmd, "scroll") == 0) {
      send_scroll(GDK_SCROLL_SMOOTH, atof(b), atof(c), atoi(d), g_ascii_strtoll(e, NULL, 10),
                  strcmp(a, "wheel") == 0 ? pointer : touchpad);
      run_for(2);
    } else if (strcmp(cmd, "trace") == 0) {
      int sent = replay_trace(a, strcmp(b, "real") == 0 ? 0 : MAX(atoi(b), 1));
      fprintf(stderr, "replayed %d trace events\n", sent);
      if (sent == 0) rc = 1;
    } else if (strcmp(cmd, "notch") == 0) {
      GdkScrollDirection dir = strcmp(a, "up") == 0     ? GDK_SCROLL_UP
                               : strcmp(a, "down") == 0 ? GDK_SCROLL_DOWN
                               : strcmp(a, "left") == 0 ? GDK_SCROLL_LEFT
                                                        : GDK_SCROLL_RIGHT;
      send_scroll(dir, 0, 0, FALSE, g_ascii_strtoll(b, NULL, 10), pointer);
      run_for(2);
    } else if (strcmp(cmd, "click") == 0) {
      send_button(GDK_BUTTON_PRESS, (guint)atoi(a));
      send_button(GDK_BUTTON_RELEASE, (guint)atoi(a));
      run_for(20);
    } else if (strcmp(cmd, "enter") == 0 || strcmp(cmd, "leave") == 0) {
      send_crossing(cmd[0] == 'e' ? GDK_ENTER_NOTIFY : GDK_LEAVE_NOTIFY);
      run_for(20);
    } else if (strcmp(cmd, "report") == 0) {
      report();
    } else if (strcmp(cmd, "deinit") == 0) {
      deinit(inst);
      inst = NULL;
      run_for(100);
    } else {
      fprintf(stderr, "unknown step: %s\n", cmd);
      rc = 2;
    }
  }
  fclose(script);
  if (inst) deinit(inst);
  return rc;
}
