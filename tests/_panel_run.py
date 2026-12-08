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

raise SystemExit(run(sys.argv[1:]))
