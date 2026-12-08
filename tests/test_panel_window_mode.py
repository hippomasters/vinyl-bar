"""Window mode (no layer-shell) and the focus-loss close mark.

The process tests need a Wayland display (headless sway works). They run the
real panel process with fake data and act as if layer-shell is missing.
"""

import glob
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from vinyl_bar.panel import closemark, position

ROOT = Path(__file__).resolve().parents[1]
RUNNER = str(ROOT / "tests" / "_panel_run.py")
GI = importlib.util.find_spec("gi") is not None
HAVE_DISPLAY = GI and bool(os.environ.get("WAYLAND_DISPLAY"))


class CloseMarkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.path = Path(self.tmp.name) / closemark.NAME

    def tearDown(self):
        self.tmp.cleanup()

    def test_recent_close_is_seen_once(self):
        closemark.mark_closed(self.path, now=1000.0)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(closemark.just_closed(self.path, now=1000.3))
        self.assertFalse(closemark.just_closed(self.path, now=1000.4))  # used up

    def test_old_close_is_ignored(self):
        closemark.mark_closed(self.path, now=1000.0)
        self.assertFalse(closemark.just_closed(self.path, now=1001.0))
        self.assertFalse(closemark.just_closed(self.path, now=999.0))  # clock went back

    def test_no_mark(self):
        self.assertFalse(closemark.just_closed(self.path, now=1.0))

    def test_symlink_is_not_followed(self):
        target = Path(self.tmp.name) / "target"
        target.write_text("keep")
        os.symlink(target, self.path)
        closemark.mark_closed(self.path, now=5.0)  # refused quietly
        self.assertEqual(target.read_text(), "keep")
        self.assertNotEqual(target.stat().st_mtime, 5.0)

    def test_shared_runtime_dir_is_refused(self):
        os.chmod(self.tmp.name, 0o777)
        closemark.mark_closed(self.path, now=5.0)
        self.assertFalse(self.path.exists())
        os.chmod(self.tmp.name, 0o700)


class LayerEdgesTest(unittest.TestCase):
    L = SimpleNamespace(Edge=SimpleNamespace(TOP="T", BOTTOM="B", LEFT="L", RIGHT="R"))

    def test_bottom_right_matches_v01_calls(self):
        pl = position.Placement("eDP-1", 320, 56)
        self.assertEqual(position.layer_edges(self.L, pl), [("B", 56), ("R", 320)])
        self.assertEqual(position.layer_edges(self.L, None), [("B", 56), ("R", 15)])

    def test_every_anchor(self):
        want = {
            "bottom-right": [("B", 56), ("R", 15)],
            "bottom-left": [("B", 56), ("L", 15)],
            "top-right": [("T", 40), ("R", 15)],
            "top-left": [("T", 40), ("L", 15)],
            "bottom-center": [("B", 40)],
            "top-center": [("T", 40)],
        }
        for anchor, edges in want.items():
            with self.subTest(anchor=anchor):
                margin = 56 if anchor.startswith("bottom-") and "center" not in anchor else 40
                pl = position.fixed_placement(anchor, None, margin)
                self.assertEqual(position.layer_edges(self.L, pl), edges)


def _sway_env():
    env = dict(os.environ)
    if not env.get("SWAYSOCK"):
        socks = glob.glob(os.path.join(env.get("XDG_RUNTIME_DIR", "/nonexistent"), "sway*.sock"))
        if socks:
            env["SWAYSOCK"] = socks[0]
    return env if env.get("SWAYSOCK") and shutil.which("swaymsg") else None


@unittest.skipUnless(HAVE_DISPLAY, "needs a Wayland display and PyGObject")
class WindowModeProcessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, VINYL_BAR_FAKE="1", VINYL_TEST_NO_LAYER="1",
                        VINYL_TEST_REPORT_ACTIVE="1",
                        XDG_CONFIG_HOME=self.tmp.name, XDG_CACHE_HOME=self.tmp.name,
                        PYTHONPATH=os.pathsep.join(filter(None, [
                            os.environ.get("PYTHONPATH"), str(ROOT)])))
        self.env.pop("SWAYSOCK", None)  # placement must not need it in window mode
        self.procs = []
        closemark.just_closed(window=1e9)  # clear a stale mark
        # GTK reports window focus only when the seat has a keyboard. Headless
        # sway has none, so keep a virtual keyboard (wtype) on the seat.
        self.keyboard = None
        if shutil.which("wtype"):
            self.keyboard = subprocess.Popen(["wtype", "-s", "60000"], env=self.env,
                                             stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
            time.sleep(0.3)

    def tearDown(self):
        for p in self.procs + ([self.keyboard] if self.keyboard else []):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
            reader = getattr(p, "reader", None)
            if reader is not None:
                reader.join(5)
                p.stdout.close()
        closemark.just_closed(window=1e9)
        self.tmp.cleanup()

    def start(self, *args, env=None):
        p = subprocess.Popen([sys.executable, RUNNER, *args], cwd=ROOT, env=env or self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        # Read the output on a thread, so a test can wait for "panel-active".
        p.lines, p.active = [], threading.Event()

        def read():
            for line in p.stdout:
                p.lines.append(line)
                if line.strip() == "panel-active":
                    p.active.set()

        p.reader = threading.Thread(target=read, daemon=True)
        p.reader.start()
        self.procs.append(p)
        return p

    def output(self, p) -> str:
        return "".join(p.lines)

    def wait_window(self, p, sway, timeout=8.0):
        """Wait until the panel window is mapped (and focused when sway is known)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if p.poll() is not None:
                p.reader.join(5)
                self.fail("panel exited: " + self.output(p))
            if sway is None:
                time.sleep(1.5)
                return None
            node = find_node(sway, "Vinyl Bar")
            if node and node.get("focused"):
                time.sleep(0.5)  # let GTK see the keyboard focus
                return node
            time.sleep(0.1)
        self.fail("panel window did not appear")

    def ended(self, p, timeout=5):
        try:
            p.wait(timeout=timeout)
        finally:
            p.reader.join(5)
        out = self.output(p)
        self.assertEqual(p.returncode, 0, out)
        self.assertNotIn("Traceback", out)
        return out

    def test_window_opens_and_second_toggle_closes(self):
        sway = _sway_env()
        p = self.start("--toggle")
        node = self.wait_window(p, sway)
        if node is not None:
            self.assertEqual((node["rect"]["width"], node["rect"]["height"]), (420, 600))
            self.assertEqual(node["name"], "Vinyl Bar")
        r = subprocess.run([sys.executable, RUNNER, "--toggle"], cwd=ROOT, env=self.env,
                           capture_output=True, text=True, timeout=8)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.ended(p)

    def test_panel_mode_window_setting_without_simulation(self):
        env = dict(self.env, VINYL_TEST_MODE="window")
        env.pop("VINYL_TEST_NO_LAYER")
        sway = _sway_env()
        p = self.start("--toggle", env=env)
        self.wait_window(p, sway)
        if sway is not None:
            tree = json.loads(swaymsg(sway, "-t", "get_tree"))
            self.assertIsNotNone(find_node(tree, "Vinyl Bar"))
        subprocess.run([sys.executable, RUNNER, "--toggle"], cwd=ROOT, env=env,
                       capture_output=True, timeout=8, check=True)
        self.ended(p)

    @unittest.skipUnless(shutil.which("wtype"), "needs wtype")
    def test_escape_closes(self):
        p = self.start("--toggle")
        self.wait_window(p, _sway_env())
        self.assertTrue(p.active.wait(10), "GTK never saw the window active")
        subprocess.run(["wtype", "-k", "Escape"], env=self.env, check=True, timeout=5)
        self.ended(p)

    def test_focus_loss_closes_and_swallows_the_next_toggle(self):
        sway = _sway_env()
        if sway is None or self.keyboard is None:
            self.skipTest("needs swaymsg, a sway socket and wtype")
        p = self.start("--toggle")
        self.wait_window(p, sway)
        # Move focus away only after GTK has seen the window active.
        self.assertTrue(p.active.wait(10), "GTK never saw the window active")
        swaymsg(sway, "workspace", "vinyl-test-away")
        try:
            self.ended(p)
            # The tap on the bar icon that caused the focus loss arrives now.
            r = subprocess.run([sys.executable, RUNNER, "--toggle"], cwd=ROOT, env=self.env,
                               capture_output=True, text=True, timeout=8)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        finally:
            swaymsg(sway, "workspace", "1")
        # A later tap opens the panel again.
        time.sleep(closemark.WINDOW_S + 0.1)
        p = self.start("--toggle")
        self.wait_window(p, sway)
        subprocess.run([sys.executable, RUNNER, "--toggle"], cwd=ROOT, env=self.env,
                       capture_output=True, timeout=8, check=True)
        self.ended(p)


def swaymsg(env, *args):
    return subprocess.run(["swaymsg", *args], env=env, capture_output=True, text=True,
                          timeout=5, check=True).stdout


def find_node(sway_or_tree, name):
    tree = sway_or_tree
    if not isinstance(tree, dict) or "nodes" not in tree:
        tree = json.loads(swaymsg(sway_or_tree, "-t", "get_tree"))
    stack = [tree]
    while stack:
        n = stack.pop()
        if n.get("name") == name and n.get("type") in ("con", "floating_con"):
            return n
        stack.extend(n.get("nodes", []))
        stack.extend(n.get("floating_nodes", []))
    return None


if __name__ == "__main__":
    unittest.main()
