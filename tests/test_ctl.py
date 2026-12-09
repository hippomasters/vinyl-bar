import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from vinyl_bar import ctl, errors
from vinyl_bar.fake_player import FakePlayer
from vinyl_bar.models import LocalState
from vinyl_bar.settings import Settings

ROOT = Path(__file__).resolve().parent.parent
PLAYING = LocalState(status="Playing", title="T", artist="A", album="B",
                     length_us=200_000_000, position_us=1_000_000, volume=0.5)


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class DebouncerTest(unittest.TestCase):
    def test_first_track_change_accepted_then_locked_for_one_second(self):
        d = ctl.Debouncer()
        self.assertTrue(d.accept("next", 10.0))
        self.assertFalse(d.accept("next", 10.5))
        self.assertFalse(d.accept("prev", 10.99))
        self.assertTrue(d.accept("prev", 11.0))

    def test_lock_counts_from_last_accepted_not_last_event(self):
        d = ctl.Debouncer()
        self.assertTrue(d.accept("next", 0.0))
        for i in range(1, 10):  # events every 0.1 s do not extend the lock
            self.assertFalse(d.accept("next", i * 0.1))
        self.assertTrue(d.accept("next", 1.0))

    def test_volume_ignored_for_half_second_after_track_change(self):
        d = ctl.Debouncer()
        self.assertTrue(d.accept("vol-up", 0.0))
        self.assertTrue(d.accept("vol-up", 0.01))  # no lock between volume steps
        self.assertTrue(d.accept("next", 1.0))
        self.assertFalse(d.accept("vol-down", 1.2))
        self.assertFalse(d.accept("vol-up", 1.49))
        self.assertTrue(d.accept("vol-up", 1.5))

    def test_play_pause_is_never_debounced(self):
        d = ctl.Debouncer()
        d.accept("next", 0.0)
        self.assertTrue(d.accept("play-pause", 0.1))
        self.assertTrue(d.accept("toggle", 0.2))

    def test_clock_going_backwards_does_not_block_forever(self):
        d = ctl.Debouncer.from_dict({"last_track": 5000.0})
        self.assertTrue(d.accept("next", 3.0))

    def test_round_trip_dict(self):
        d = ctl.Debouncer()
        d.accept("next", 42.0)
        d2 = ctl.Debouncer.from_dict(json.loads(json.dumps(d.to_dict())))
        self.assertFalse(d2.accept("prev", 42.5))
        self.assertTrue(d2.accept("prev", 43.0))

    def test_bad_dict_is_ignored(self):
        d = ctl.Debouncer.from_dict({"last_track": "x"})
        self.assertTrue(d.accept("next", 1.0))


class ActionTest(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(ctl.action_for("next"), ("next",))
        self.assertEqual(ctl.action_for("prev"), ("previous",))
        self.assertEqual(ctl.action_for("vol-up"), ("volume_step", 5))
        self.assertEqual(ctl.action_for("vol-down"), ("volume_step", -5))
        self.assertEqual(ctl.action_for("play-pause"), ("play_pause",))
        self.assertEqual(ctl.action_for("toggle"), ("play_pause",))

    def test_swipe_reverse_swaps_only_track_commands(self):
        self.assertEqual(ctl.action_for("next", reverse=True), ("previous",))
        self.assertEqual(ctl.action_for("prev", reverse=True), ("next",))
        self.assertEqual(ctl.action_for("vol-up", reverse=True), ("volume_step", 5))

    def test_perform(self):
        p = FakePlayer(PLAYING)
        ctl.perform(p, ("volume_step", -5))
        ctl.perform(p, ("previous",))
        self.assertEqual(p.calls, [("volume_step", -5), ("previous",)])


class GestureMessageTest(unittest.TestCase):
    """Words the native Waybar module sends (one per recognized gesture)."""

    def test_parse(self):
        self.assertEqual(ctl.parse_message("g-next"), ("g-next", None))
        self.assertEqual(ctl.parse_message("g-prev"), ("g-prev", None))
        self.assertEqual(ctl.parse_message("g-vol +10"), ("g-vol", 10))
        self.assertEqual(ctl.parse_message("g-vol -5"), ("g-vol", -5))
        self.assertEqual(ctl.parse_message("g-vol 100"), ("g-vol", 100))
        self.assertEqual(ctl.parse_message("g-vol -100"), ("g-vol", -100))
        # the old words still parse, without an argument
        for word in ctl.COMMANDS:
            self.assertEqual(ctl.parse_message(word), (word, None))

    def test_parse_rejects(self):
        for bad in ("", "g-vol", "g-vol x", "g-vol 0", "g-vol +101", "g-vol -101", "g-vol 1.5",
                    "g-vol +5 6", "g-next 1", "next 1", "g-vol  5", " g-next", "g-next\n",
                    "g-vol ٥", "g-vol +-5", "G-NEXT", "rm -rf"):
            self.assertIsNone(ctl.parse_message(bad), repr(bad))

    def test_actions(self):
        self.assertEqual(ctl.action_for("g-next"), ("next",))
        self.assertEqual(ctl.action_for("g-prev"), ("previous",))
        self.assertEqual(ctl.action_for("g-next", reverse=True), ("previous",))
        self.assertEqual(ctl.action_for("g-prev", reverse=True), ("next",))
        self.assertEqual(ctl.action_for("g-vol", arg=15), ("volume_step", 15))
        self.assertEqual(ctl.action_for("g-vol", reverse=True, arg=-5), ("volume_step", -5))

    def test_gesture_words_are_not_debounced(self):
        d = ctl.Debouncer()
        self.assertTrue(d.accept("g-next", 0.0))
        self.assertTrue(d.accept("g-prev", 0.1))   # a second swipe right after: kept
        self.assertTrue(d.accept("g-vol", 0.15))   # volume right after a song change: kept
        self.assertTrue(d.accept("next", 1.1))
        self.assertTrue(d.accept("g-next", 1.2))   # an old-style burst does not block a swipe

    def test_gesture_song_change_still_locks_old_words(self):
        # A Hyprland four-finger swipe (old word) right after a bar swipe is
        # the same intent; keep the old one-per-second rule for old words.
        d = ctl.Debouncer()
        self.assertTrue(d.accept("g-next", 0.0))
        self.assertFalse(d.accept("next", 0.5))
        self.assertFalse(d.accept("vol-up", 0.2))

    def test_cli_does_not_take_gesture_words(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(ctl.run(["g-next"]), 2)
            self.assertEqual(ctl.run(["g-vol", "+5"]), 2)
        self.assertIn("usage", err.getvalue())


class TempRuntime(unittest.TestCase):
    """Points XDG_RUNTIME_DIR at a short temp dir (AF_UNIX path limit)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="vb", dir="/tmp")
        self.dir = Path(self._tmp.name)
        env = {"XDG_RUNTIME_DIR": str(self.dir), "XDG_CONFIG_HOME": str(self.dir / "cfg"),
               "XDG_CACHE_HOME": str(self.dir / "cache")}
        self._env = mock.patch.dict(os.environ, env)
        self._env.start()
        self.sock_path = self.dir / "vinyl-bar.sock"

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()


class SendTest(TempRuntime):
    def test_send_to_listening_socket(self):
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        server.bind(str(self.sock_path))
        self.addCleanup(server.close)
        self.assertTrue(ctl.send("next"))
        server.settimeout(1)
        self.assertEqual(server.recv(64), b"next")

    def test_send_without_socket_file(self):
        self.assertFalse(ctl.send("next"))

    def test_send_to_stale_socket(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        s.bind(str(self.sock_path))
        s.close()  # file stays, nobody listens
        self.assertTrue(self.sock_path.exists())
        self.assertFalse(ctl.send("next"))

    def test_full_queue_drops_quietly(self):
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        server.bind(str(self.sock_path))
        self.addCleanup(server.close)
        start = time.monotonic()
        results = [ctl.send("vol-up") for _ in range(3000)]  # never read
        self.assertLess(time.monotonic() - start, 2.0)
        self.assertTrue(all(results))  # helper is alive: no fallback


class RunTest(TempRuntime):
    def run_ctl(self, argv, player=None, clock=None, reverse=False):
        err = io.StringIO()
        factory = (lambda: player) if player is not None else None
        with redirect_stderr(err):
            code = ctl.run(argv, player_factory=factory, clock=clock or FakeClock(),
                           settings_loader=lambda: Settings(swipe_reverse=reverse))
        return code, err.getvalue()

    def test_direct_state_temp_symlink_cannot_overwrite_another_file(self):
        victim = self.dir / "victim"
        victim.write_text("keep")
        (self.dir / "vinyl-bar-ctl.tmp").symlink_to(victim)
        p = FakePlayer(PLAYING)
        code, err = self.run_ctl(["next"], player=p)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(victim.read_text(), "keep")
        self.assertEqual((self.dir / "vinyl-bar-ctl.json").stat().st_mode & 0o777, 0o600)

    def test_direct_refuses_symlink_lock_before_player_action(self):
        victim = self.dir / "victim"
        victim.write_text("keep")
        (self.dir / "vinyl-bar-ctl.lock").symlink_to(victim)
        p = FakePlayer(PLAYING)
        code, err = self.run_ctl(["next"], player=p)
        self.assertEqual(code, 1)
        self.assertIn("vinyl-bar:", err)
        self.assertEqual(p.calls, [])

    def test_direct_refuses_shared_runtime_directory(self):
        self.dir.chmod(0o777)
        p = FakePlayer(PLAYING)
        code, err = self.run_ctl(["next"], player=p)
        self.assertEqual(code, 1)
        self.assertEqual(p.calls, [])
        self.assertEqual(self.dir.stat().st_mode & 0o777, 0o777)

    def test_usage_errors(self):
        self.assertEqual(self.run_ctl([])[0], 2)
        code, err = self.run_ctl(["bogus"])
        self.assertEqual(code, 2)
        self.assertIn("next", err)
        self.assertEqual(self.run_ctl(["next", "extra"])[0], 2)

    def test_uses_helper_when_running(self):
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        server.bind(str(self.sock_path))
        self.addCleanup(server.close)
        p = FakePlayer(PLAYING)
        code, _ = self.run_ctl(["vol-down"], player=p)
        self.assertEqual(code, 0)
        server.settimeout(1)
        self.assertEqual(server.recv(64), b"vol-down")
        self.assertEqual(p.calls, [])  # not done directly

    def test_helper_absent_performs_directly(self):
        p = FakePlayer(PLAYING)
        code, err = self.run_ctl(["next"], player=p)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(p.calls, [("next",)])

    def test_helper_absent_respects_lock_across_processes(self):
        clock = FakeClock()
        p = FakePlayer(PLAYING)
        for _ in range(40):  # 40 separate ctl runs within 0.3 s
            self.assertEqual(self.run_ctl(["next"], player=p, clock=clock)[0], 0)
            clock.advance(0.3 / 40)
        self.assertEqual(p.count("next"), 1)
        clock.advance(1.0)
        self.run_ctl(["prev"], player=p, clock=clock)
        self.assertEqual(p.count("previous"), 1)

    def test_helper_absent_volume_after_track(self):
        clock = FakeClock()
        p = FakePlayer(PLAYING)
        self.run_ctl(["next"], player=p, clock=clock)
        clock.advance(0.2)
        self.run_ctl(["vol-up"], player=p, clock=clock)
        clock.advance(0.4)
        self.run_ctl(["vol-up"], player=p, clock=clock)
        self.assertEqual(p.calls, [("next",), ("volume_step", 5)])

    def test_helper_absent_swipe_reverse(self):
        p = FakePlayer(PLAYING)
        self.run_ctl(["next"], player=p, reverse=True)
        self.assertEqual(p.calls, [("previous",)])

    def test_busy_lock_drops_event(self):
        import fcntl
        p = FakePlayer(PLAYING)
        lock = open(self.dir / "vinyl-bar-ctl.lock", "w")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, _ = self.run_ctl(["next"], player=p)
        self.assertEqual(code, 0)
        self.assertEqual(p.calls, [])

    def test_player_error_is_short_message_exit_1(self):
        p = FakePlayer()  # off
        code, err = self.run_ctl(["next"], player=p)
        self.assertEqual(code, 1)
        self.assertEqual(err.strip(), "vinyl-bar: Player is not running")

    def test_failed_action_does_not_take_the_lock(self):
        clock = FakeClock()
        p = FakePlayer(PLAYING)
        p.fail["next"] = errors.NoConnection()
        self.assertEqual(self.run_ctl(["next"], player=p, clock=clock)[0], 1)
        del p.fail["next"]
        clock.advance(0.1)
        self.assertEqual(self.run_ctl(["next"], player=p, clock=clock)[0], 0)
        self.assertEqual(p.count("next"), 2)

    def test_unexpected_error_is_reported(self):
        p = FakePlayer(PLAYING)
        p.fail["play_pause"] = RuntimeError("boom")
        code, err = self.run_ctl(["play-pause"], player=p)
        self.assertEqual(code, 1)
        self.assertIn("boom", err)

    def test_corrupt_state_file_is_ignored(self):
        (self.dir / "vinyl-bar-ctl.json").write_text("{not json")
        p = FakePlayer(PLAYING)
        self.assertEqual(self.run_ctl(["next"], player=p)[0], 0)
        self.assertEqual(p.calls, [("next",)])


class SpeedTest(TempRuntime):
    def test_ctl_process_is_fast_and_does_not_load_gi(self):
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        server.bind(str(self.sock_path))
        self.addCleanup(server.close)
        code = ("import sys, time; t0=time.perf_counter(); from vinyl_bar import ctl; "
                "t1=time.perf_counter(); r=ctl.run(['next']); t2=time.perf_counter(); "
                "print(r, 'gi' in sys.modules, 'json' in sys.modules, t1-t0, t2-t1)")
        best_wall, best_import, best_run = 9.0, 9.0, 9.0
        for _ in range(5):
            start = time.perf_counter()
            out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=os.environ,
                                 capture_output=True, text=True, timeout=10)
            best_wall = min(best_wall, time.perf_counter() - start)
            ret, gi_loaded, json_loaded, imp, run = out.stdout.split()
            self.assertEqual((ret, gi_loaded, json_loaded), ("0", "False", "False"), out.stderr)
            best_import, best_run = min(best_import, float(imp)), min(best_run, float(run))
        print(f"\n  ctl best of 5: import {best_import * 1000:.1f} ms, send {best_run * 1000:.2f} ms,"
              f" whole process {best_wall * 1000:.1f} ms (incl. Python start)", file=sys.stderr)
        self.assertLess(best_import + best_run, 0.05)
        self.assertLess(best_wall, 1.0)  # sandbox Python start is slow and noisy


if __name__ == "__main__":
    unittest.main()
