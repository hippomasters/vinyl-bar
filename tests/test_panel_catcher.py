"""The click catcher must not cover a bar's exclusive zone (Waybar).

Layer mode only. The test runs a fake bar (tests/_fake_bar.py): a TOP-layer
layer-shell surface that reserves 48 px at the bottom or the top, like Waybar.
Then it opens the real panel (fake backend) and drives a virtual pointer
(tests/_vpointer.py) on headless sway:

- the catcher's GTK size is the output minus the bar's zone;
- a tap and a swipe (finger scroll) on the bar reach the bar while the panel
  is open (the catcher used to swallow them);
- a click on the free screen area still closes the panel.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from vinyl_bar.panel import closemark

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
sys.path.insert(0, str(TESTS))

from _vpointer import VirtualPointer  # noqa: E402
from test_panel_window_mode import _sway_env, swaymsg  # noqa: E402

GI = importlib.util.find_spec("gi") is not None
HAVE_DISPLAY = GI and bool(os.environ.get("WAYLAND_DISPLAY"))
BAR = 48


class Proc:
    """A child process whose stdout lines are collected on a thread."""

    def __init__(self, argv, env):
        self.p = subprocess.Popen(argv, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True)
        self.lines = []
        self.cond = threading.Condition()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in self.p.stdout:
            with self.cond:
                self.lines.append(line.rstrip("\n"))
                self.cond.notify_all()

    def text(self) -> str:
        with self.cond:
            return "\n".join(self.lines)

    def wait_line(self, prefix, timeout=10.0, after=0):
        """The first line from index `after` on that starts with `prefix`, or None."""
        end = time.monotonic() + timeout
        with self.cond:
            while True:
                for line in self.lines[after:]:
                    if line.startswith(prefix):
                        return line
                left = end - time.monotonic()
                if left <= 0 or (self.p.poll() is not None and not self.reader.is_alive()):
                    return None
                self.cond.wait(min(left, 0.1))

    def count(self, prefix) -> int:
        with self.cond:
            return sum(1 for line in self.lines if line.startswith(prefix))

    def stop(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait(timeout=5)
        self.reader.join(5)
        self.p.stdout.close()


@unittest.skipUnless(HAVE_DISPLAY, "needs a Wayland display and PyGObject")
class CatcherLeavesBarFreeTest(unittest.TestCase):
    def setUp(self):
        self.sway = _sway_env()
        if self.sway is None:
            self.skipTest("needs swaymsg and a sway socket")
        self.tmp = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, VINYL_BAR_FAKE="1", VINYL_TEST_REPORT_CATCHER="1",
                        SWAYSOCK=self.sway["SWAYSOCK"],
                        XDG_CONFIG_HOME=self.tmp.name, XDG_CACHE_HOME=self.tmp.name,
                        PYTHONPATH=os.pathsep.join(filter(None, [
                            os.environ.get("PYTHONPATH"), str(ROOT)])))
        self.procs = []
        closemark.just_closed(window=1e9)
        out = json.loads(swaymsg(self.sway, "-t", "get_outputs"))
        rect = next(o["rect"] for o in out if o.get("active"))
        self.width, self.height = rect["width"], rect["height"]

    def tearDown(self):
        for proc in self.procs:
            proc.stop()
        closemark.just_closed(window=1e9)
        self.tmp.cleanup()

    def start(self, *argv) -> Proc:
        proc = Proc([sys.executable, *argv], self.env)
        self.procs.append(proc)
        return proc

    def start_bar(self, edge) -> Proc:
        bar = self.start(str(TESTS / "_fake_bar.py"), edge, str(BAR))
        line = bar.wait_line("bar-")
        if line == "bar-no-layer-shell":
            self.skipTest("gtk4-layer-shell is not usable")
        self.assertEqual(line, "bar-ready", bar.text())
        return bar

    def open_panel(self) -> tuple[Proc, tuple[int, int]]:
        panel = self.start(str(TESTS / "_panel_run.py"), "--toggle")
        self.assertIsNotNone(panel.wait_line("panel-mapped"), panel.text())
        self.assertIsNotNone(panel.wait_line("catcher-size"), panel.text())
        time.sleep(0.4)  # let a later configure settle
        with panel.cond:
            last = [ln for ln in panel.lines if ln.startswith("catcher-size")][-1]
        w, h = map(int, last.split()[1:])
        return panel, (w, h)

    def check(self, edge):
        bar = self.start_bar(edge)
        panel, size = self.open_panel()

        bar_y = self.height - BAR // 2 if edge == "bottom" else BAR // 2
        free_y = 100 if edge == "bottom" else self.height - 100
        with VirtualPointer() as vp:
            vp.move(40, bar_y, self.width, self.height)
            time.sleep(0.2)
            vp.click()
            self.assertIsNotNone(bar.wait_line("bar-click", 3),
                                 "tap on the bar went to the catcher\n" + panel.text())
            vp.scroll(-15)
            self.assertIsNotNone(bar.wait_line("bar-scroll", 3),
                                 "swipe on the bar went to the catcher\n" + panel.text())
            time.sleep(0.3)
            self.assertIsNone(panel.p.poll(), "panel closed on a bar tap\n" + panel.text())

            # The free area is still the catcher: a click there closes the panel.
            vp.move(40, free_y, self.width, self.height)
            time.sleep(0.2)
            vp.click()
            try:
                panel.p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.fail("outside click did not close the panel\n" + panel.text())
        panel.reader.join(5)
        self.assertEqual(panel.p.returncode, 0, panel.text())
        self.assertNotIn("Traceback", panel.text())
        self.assertEqual(bar.count("bar-click"), 1, bar.text())
        # Waybar-like bars reserve their zone; the catcher stops at it.
        self.assertEqual(size, (self.width, self.height - BAR), panel.text())
        self.assertIsNotNone(panel.wait_line("catcher-zone 0", 0), panel.text())
        # The panel keeps measuring its margin from the screen edge.
        self.assertIsNotNone(panel.wait_line("panel-zone -1", 0), panel.text())

    def test_bottom_bar_stays_usable_while_panel_is_open(self):
        self.check("bottom")

    def test_top_bar_stays_usable_while_panel_is_open(self):
        self.check("top")


if __name__ == "__main__":
    unittest.main()
