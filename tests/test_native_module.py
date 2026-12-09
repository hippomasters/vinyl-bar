"""Integration tests for the native Waybar module (native/module.c).

A small GTK 3 host (native/tests/test-host.c) loads vinyl_bar_waybar.so the
way Waybar 0.16 does (dlopen, wbcffi_init with a root GtkEventBox that has
Waybar's own handlers on it) and feeds it real GdkEventScroll events: the
recorded touchpad trace in tests/data, clicks and wheel notches. The test
listens on a fake control socket and checks every message.

Needs a Wayland display and a meson build of native/. Set
VINYL_BAR_NATIVE_BUILD to the build folder (default: build/native). Without
them the tests skip, unless VINYL_BAR_NATIVE_REQUIRED=1 (CI), where they fail.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = Path(os.environ.get("VINYL_BAR_NATIVE_BUILD") or ROOT / "build" / "native")
MODULE = BUILD / "vinyl_bar_waybar.so"
HOST = BUILD / "vinyl-test-host"
TRACE = ROOT / "tests" / "data" / "touchpad-trace-elan.log"
REQUIRED = os.environ.get("VINYL_BAR_NATIVE_REQUIRED") == "1"

PLAY = "\U000F099A"
IDLE = "\U000F0960"


def _missing() -> str | None:
    if not (MODULE.is_file() and HOST.is_file()):
        return f"native module not built in {BUILD} (meson setup build/native native)"
    if not os.environ.get("WAYLAND_DISPLAY"):
        return "needs a Wayland display"
    return None


FAKE_VINYL_BAR = """#!{python}
import json, os, sys, time
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(" ".join(sys.argv[1:]) + " " + str(os.getpid()) + "\\n")
if sys.argv[1:] == ["status"]:
    line = {{"text": "\\U000F099A", "alt": "playing", "class": "playing",
             "tooltip": "<b>Paper Lanterns</b>\\nJuniper Vale"}}
    print(json.dumps(line, ensure_ascii=False), flush=True)
    if os.environ.get("FAKE_MODE") == "exit":
        sys.exit(3)
    while True:
        time.sleep(1)
"""


class Listener:
    """The helper's end of the control socket, recording every datagram."""

    def __init__(self, path: Path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(str(path))
        self.sock.settimeout(0.2)
        self.messages: list[str] = []
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop:
            try:
                data = self.sock.recv(64)
            except socket.timeout:
                continue
            except OSError:
                return
            self.messages.append(data.decode("ascii", "replace"))

    def close(self):
        self._stop = True
        self._thread.join(2)
        self.sock.close()


class NativeCase(unittest.TestCase):
    def setUp(self):
        why = _missing()
        if why:
            if REQUIRED:
                self.fail(why)
            self.skipTest(why)
        # Not /tmp: it may be mounted noexec, and the fake vinyl-bar must run.
        self._tmp = tempfile.TemporaryDirectory(prefix="vbn")
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.runtime = self.dir / "rt"
        self.runtime.mkdir(mode=0o700)
        self.log = self.dir / "calls.log"
        self.fake = self.dir / "vinyl-bar"
        self.fake.write_text(FAKE_VINYL_BAR.format(python=sys.executable))
        self.fake.chmod(0o755)

    def host(self, steps: str, *config: str, mode: str = "ok", command: str | None = None,
             env: dict | None = None, timeout: float = 60):
        script = self.dir / "script.txt"
        script.write_text(steps)
        run_env = dict(os.environ, XDG_RUNTIME_DIR=str(self.runtime), FAKE_LOG=str(self.log),
                       FAKE_MODE=mode, GDK_BACKEND="wayland")
        run_env.update(env or {})
        # The compositor socket lives in the caller's runtime dir.
        display = os.environ["WAYLAND_DISPLAY"]
        if not os.path.isabs(display):
            run_env["WAYLAND_DISPLAY"] = str(Path(os.environ["XDG_RUNTIME_DIR"]) / display)
        cmd = json.dumps(command or str(self.fake))
        proc = subprocess.run([str(HOST), str(MODULE), str(script), f"command={cmd}", *config],
                              capture_output=True, text=True, env=run_env, timeout=timeout)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = [json.loads(x) for x in proc.stdout.splitlines() if x.startswith("{")]
        return reports, proc.stderr

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [line.split() for line in self.log.read_text().splitlines()]

    @staticmethod
    def alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        try:  # a zombie is not alive
            with open(f"/proc/{pid}/stat") as f:
                return f.read().split(") ", 1)[1][0] != "Z"
        except OSError:
            return False


class NativeModuleTest(NativeCase):
    def test_trace_clicks_and_wheel(self):
        listener = Listener(self.runtime / "vinyl-bar.sock")
        self.addCleanup(listener.close)
        steps = "\n".join([
            "wait-class playing 5000",
            "report",
            f"trace {TRACE} 2000",
            "wait 300",
            "click 1",
            "click 3",
            "click 2",
            "notch up 900000000",
            "scroll wheel 0 -1.0 0 900000000",   # GTK's smooth twin of the notch
            "notch right 900100000",
            "wait 300",
            "report",
            "deinit",
            "wait 500",
        ]) + "\n"
        reports, err = self.host(steps)
        time.sleep(0.3)
        first, last = reports

        # Same icon, classes and tooltip as the old custom module.
        self.assertEqual(first["name"], "vinyl")
        self.assertEqual(first["text"], PLAY)
        self.assertTrue(first["playing"])
        self.assertFalse(first["paused"] or first["off"])
        self.assertTrue(first["module"])
        self.assertEqual(first["tooltip"], "<b>Paper Lanterns</b>\nJuniper Vale")
        # Hit area: at least 36 px wide and the full height of the module box.
        self.assertGreaterEqual(first["box_w"], 36)
        self.assertEqual(first["box_h"], first["root_h"])
        self.assertEqual(first["box_w"], first["root_w"])
        # Waybar's own handlers never saw a click or a scroll.
        self.assertEqual(last["root_events"], 0)

        msgs = listener.messages
        songs = [m for m in msgs if m in ("g-next", "g-prev")]
        # The trace: 6 up/down swipes, then 5 right, 5 left. The wheel notch
        # right at the end adds one g-next.
        self.assertEqual(songs, ["g-next"] * 5 + ["g-prev"] * 5 + ["g-next"], msgs)
        before_first_song = msgs[:msgs.index("g-next")]
        self.assertTrue(before_first_song and all(m.startswith("g-vol ") for m in before_first_song))
        touchpad_vol = [int(m.split()[1]) for m in before_first_song]
        for pct in touchpad_vol:
            # 1 % changes, a few added up per 30 ms (the replay runs 3.5x
            # faster than the recording, so a few more per message here)
            self.assertTrue(pct != 0 and abs(pct) <= 15, touchpad_vol)
        self.assertGreater(len(touchpad_vol), 30)       # many small changes, not 5 % jumps
        self.assertIn("play-pause", msgs)
        self.assertEqual(msgs.count("play-pause"), 1)     # right click; middle does nothing
        self.assertEqual(msgs[-3:], ["play-pause", "g-vol +5", "g-next"])  # notch: 5 %, twin dropped
        self.assertNotIn("next", msgs)                    # never the debounced old words
        self.assertNotIn("vol-up", msgs)

        calls = self.calls()
        self.assertEqual([c[0] for c in calls], ["status", "toggle"], err)  # one status child, one tap
        status_pid = int(calls[0][1])
        self.assertFalse(self.alive(status_pid), "status child still runs after deinit")

    def test_trace_volume_is_smooth(self):
        """The recorded swipes at their real speed: many small "g-vol"
        changes, at most one per 30 ms, adding up to the finger travel, and
        nothing after the fingers stop."""
        listener = Listener(self.runtime / "vinyl-bar.sock")
        self.addCleanup(listener.close)
        steps = f"wait-class playing 5000\ntrace {TRACE} real\nwait 300\nreport\ndeinit\n"
        reports, err = self.host(steps, "debug=true", timeout=120)
        time.sleep(0.3)

        # the trace's gestures, split as in native/tests/test-gesture.c
        events = []
        for line in TRACE.read_text().splitlines():
            if line and not line.startswith("#"):
                p = line.split()
                events.append((int(p[0]), float(p[3]), float(p[4]), p[5] == "1"))
        gesture_of, travel, g = [], [], 0
        for i, (t, _dx, dy, stop) in enumerate(events):
            if len(travel) <= g:
                travel.append(0.0)
            gesture_of.append(g)
            travel[g] -= dy  # fingers up = volume up
            if stop or i + 1 == len(events) or events[i + 1][0] - t > 400_000:
                g += 1
        self.assertEqual(len(travel), 16)

        # the module's debug log, in order: scroll events and sent messages
        sent = []  # (gesture, pct, time, gesture_end)
        scroll_i, after_stop = -1, False
        for line in err.splitlines():
            if "vinyl-bar module: scroll finger" in line:
                scroll_i += 1
                after_stop = " stop=1 " in line
            elif 'sent "g-vol ' in line:
                pct = int(line.split('"')[1].split()[1])
                at = float(line.split(" at ")[1].split()[0])
                end = line.endswith("(gesture end)")
                self.assertFalse(after_stop and not end, f"sent after is_stop: {line}")
                sent.append((gesture_of[scroll_i], pct, at, end))
        self.assertEqual(scroll_i + 1, len(events))
        # nothing dropped: the helper's socket got every message, in order
        self.assertEqual([m for m in listener.messages if m.startswith("g-vol ")],
                         [f"g-vol {pct:+d}" for _, pct, _, _ in sent])

        for g in range(6):  # the 6 up/down swipes
            mine = [s for s in sent if s[0] == g]
            total = sum(pct for _, pct, _, _ in mine)
            self.assertLessEqual(abs(total - travel[g]), 1.0, (g, total, travel[g]))
            self.assertTrue(all(abs(pct) <= 5 for _, pct, _, _ in mine), mine)
        self.assertGreater(len(sent), 100)
        self.assertFalse([s for s in sent if s[0] >= 6], "sideways swipes changed the volume")
        # rate: at most one message per 30 ms, except the flush at is_stop
        for prev, cur in zip(sent, sent[1:], strict=False):
            if not cur[3]:
                self.assertGreaterEqual(cur[2] - prev[2], 0.0295, (prev, cur))

    def test_status_child_restarts_with_backoff(self):
        steps = "wait 6000\nreport\ndeinit\n"
        reports, err = self.host(steps, mode="exit")
        starts = [c for c in self.calls() if c[0] == "status"]
        # exits at once: started again after 1 s, then 2 s (the next would be at 7 s)
        self.assertEqual(len(starts), 3, err)
        self.assertIn("starting it again in 1 s", err)
        self.assertIn("starting it again in 2 s", err)

    def test_missing_command(self):
        steps = "wait 300\nreport\ndeinit\n"
        reports, err = self.host(steps, command="/nonexistent/vinyl-bar")
        self.assertTrue(reports[0]["off"])
        self.assertEqual(reports[0]["text"], IDLE)
        self.assertIn("not found", reports[0]["tooltip"])
        self.assertIn("not found", err)

    def test_helper_absent_does_not_block(self):
        # no listener: every message is dropped and logged, nothing waits
        steps = "wait-class playing 5000\n" + "".join(
            f"scroll finger 0.8 0 0 {1_000_000 + i * 7000}\n" for i in range(10)) + "report\n"
        start = time.monotonic()
        reports, err = self.host(steps)
        self.assertLess(time.monotonic() - start, 20)
        self.assertIn("helper is not running", err)

    def test_config_keys(self):
        listener = Listener(self.runtime / "vinyl-bar.sock")
        self.addCleanup(listener.close)
        steps = "wait-class playing 5000\n" + "".join(
            f"scroll finger 0.8 0 0 {1_000_000 + i * 7000}\n" for i in range(5)) + "wait 200\nreport\n"
        reports, err = self.host(steps, "swipe-reverse=true", "min-width=60", "debug=true",
                                 "tooltip=false")
        self.assertEqual(listener.messages, ["g-prev"])
        self.assertGreaterEqual(reports[0]["box_w"], 60)
        self.assertEqual(reports[0]["tooltip"], "")
        self.assertIn("sent \"g-prev\"", err)

    def test_hover_reaches_the_label(self):
        # #vinyl:hover in the user's CSS: the label must get :hover
        reports, err = self.host("wait-class playing 5000\nenter\nreport\nleave\nreport\n")
        self.assertEqual([r["hover"] for r in reports], [True, False])

    def test_bad_config_values_fall_back(self):
        reports, err = self.host("wait-class playing 5000\nreport\n", "min-width=\"wide\"",
                                 "swipe-reverse=1")
        self.assertGreaterEqual(reports[0]["box_w"], 36)
        self.assertIn("\"min-width\" must be a number", err)
        self.assertIn("\"swipe-reverse\" must be true or false", err)


class NativeWithRealHelperTest(NativeCase):
    """The module with the real `vinyl-bar status` (fake player)."""

    def test_end_to_end(self):
        launcher = self.dir / "vinyl-bar-real"
        launcher.symlink_to(ROOT / "bin" / "vinyl-bar")
        env = {"VINYL_BAR_FAKE": "1", "VINYL_BAR_DEBUG": "1", "VINYL_BAR_PYTHON": sys.executable,
               "XDG_CONFIG_HOME": str(self.dir / "cfg"), "XDG_CACHE_HOME": str(self.dir / "cache")}
        steps = "wait-class playing 15000\nwait 1500\n" + "".join(
            f"scroll finger 0.8 0 0 {1_000_000 + i * 7000}\n" for i in range(6)) + \
            "scroll finger 0 0 1 1042000\nwait 600\nreport\ndeinit\nwait 1000\n"
        reports, err = self.host(steps, command=str(launcher), env=env, timeout=90)
        self.assertEqual(reports[0]["text"], PLAY)
        self.assertIn("Paper Lanterns", reports[0]["tooltip"])
        self.assertIn("vinyl-bar status: g-next accepted", err)
        self.assertFalse((self.runtime / "vinyl-bar.sock").exists(), "helper did not exit")


if __name__ == "__main__":
    unittest.main()
