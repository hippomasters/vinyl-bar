"""Run the panel with test overrides (used by test_panel_window_mode.py).

  VINYL_TEST_NO_LAYER=1   act as if gtk4-layer-shell is not usable
  VINYL_TEST_MODE=window  panel_mode setting (also before settings.py has it)
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from vinyl_bar.panel import layer, run  # noqa: E402

if os.environ.get("VINYL_TEST_NO_LAYER") == "1":
    layer.module = lambda: None
if os.environ.get("VINYL_TEST_MODE"):
    from vinyl_bar import settings

    _load = settings.load

    def _load_with_mode():
        s = _load()
        s.panel_mode = os.environ["VINYL_TEST_MODE"]
        return s

    settings.load = _load_with_mode

if os.environ.get("VINYL_TEST_REPORT_ACTIVE") == "1":
    # Tell the test when GTK itself sees the window as active (window mode),
    # so a focus-loss test never moves focus away before GTK saw it arrive.
    from vinyl_bar.panel import app as _app

    _active_changed = _app.App._active_changed

    def _report_active(self, win, pspec):
        if win.is_active():
            print("panel-active", flush=True)
        return _active_changed(self, win, pspec)

    _app.App._active_changed = _report_active

if os.environ.get("VINYL_TEST_REPORT_CATCHER") == "1":
    # Print the click catcher's size as GTK allocates it ("catcher-size W H"),
    # and "panel-mapped" when the panel is on screen (layer mode).
    layer.preload()  # before `gi`, as run() does
    import gi

    gi.require_version("Gdk", "4.0")
    gi.require_version("Gtk", "4.0")
    from gi.repository import GLib

    from vinyl_bar.panel import window as _window

    _catcher_init = _window.Catcher.__init__
    _panel_init = _window.PanelWindow.__init__

    def _report_catcher(self, app, L, *a, **kw):
        _catcher_init(self, app, L, *a, **kw)
        print("catcher-zone %d" % L.get_exclusive_zone(self), flush=True)
        last = [None]

        def poll():
            size = (self.get_width(), self.get_height())
            if self.get_mapped() and size != last[0]:
                last[0] = size
                print("catcher-size %d %d" % size, flush=True)
            return GLib.SOURCE_CONTINUE

        GLib.timeout_add(50, poll)

    def _report_panel(self, *a, **kw):
        _panel_init(self, *a, **kw)
        L = layer.module()
        if L is not None and L.is_layer_window(self):
            print("panel-zone %d" % L.get_exclusive_zone(self), flush=True)
        self.connect("map", lambda *_: GLib.timeout_add(
            300, lambda: print("panel-mapped", flush=True)))

    _window.Catcher.__init__ = _report_catcher
    _window.PanelWindow.__init__ = _report_panel

raise SystemExit(run(sys.argv[1:]))
