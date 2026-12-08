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

raise SystemExit(run(sys.argv[1:]))
