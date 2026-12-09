"""Player watchdog (vinyl_bar/watchdog.py): restart spotifyd when its process
is alive but it has lost its Spotify connection.

Everything is faked: the clock, the player (FakePlayer), the Web API device
list (FakeSpotify) and systemctl (FakeSystemctl). No real process is touched.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from itertools import pairwise
from unittest import mock

from vinyl_bar import errors, paths, watchdog
from vinyl_bar.fake import FakeSpotify
from vinyl_bar.fake_player import DEMO, FakePlayer
from vinyl_bar.models import LocalState
from vinyl_bar.settings import Settings

RESTART = ["systemctl", "--user", "restart", "spotifyd"]


class FakeClock:
    def __init__(self, t=10_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class FakeSystemctl:
    """Stands in for subprocess.run, for systemctl only (argv, no shell)."""

    def __init__(self, active=True, restart_rc=0):
        self.active = active
        self.restart_rc = restart_rc
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []

    def __call__(self, cmd, **kw):
        assert isinstance(cmd, list), "argv only"
        assert not kw.get("shell"), "never a shell"
        self.calls.append(list(cmd))
        self.kwargs.append(kw)
        if cmd[:2] != ["systemctl", "--user"]:
            raise FileNotFoundError(cmd[0])
        if cmd[2] == "is-active":
            return subprocess.CompletedProcess(cmd, 0 if self.active else 3, "", "")
        if cmd[2] == "restart":
            return subprocess.CompletedProcess(cmd, self.restart_rc, "", "")
        raise AssertionError(f"unexpected systemctl call: {cmd}")

    @property
    def restarts(self) -> int:
        return sum(1 for c in self.calls if c == RESTART)


def idle_spotifyd() -> FakePlayer:
    """spotifyd running but not the active device: no MPRIS player."""
    return FakePlayer(LocalState(status="Stopped"), running=True)


def without_device(client: FakeSpotify, name: str = "Vinyl") -> FakeSpotify:
    client._devices = [d for d in client._devices if d.name != name]
    return client


class Rig:
    """A watchdog wired to fakes. Every default is the incident setup."""

    def __init__(self, *, player=None, client=None, settings=None, logged_in=True,
                 active=True):
        self.clock = FakeClock()
        self.player = player or idle_spotifyd()
        self.client = client or without_device(FakeSpotify())
        self.settings = settings or Settings()
        self.systemctl = FakeSystemctl(active=active)
        self.lines: list[str] = []
        self.markers: list[float] = []
        self.logged_in = logged_in
        self.dog = watchdog.PlayerWatchdog(
            self.player, lambda: self.client,
            settings_loader=lambda: self.settings,
            run=self.systemctl, clock=self.clock, log=self.lines.append,
            logged_in=lambda: self.logged_in, on_restart=lambda: self.markers.append(self.clock()),
        )

    def device_checks(self) -> int:
        return sum(1 for c in self.client.calls if c[0] == "devices")

    def run_for(self, seconds: float, step: float = 1.0) -> None:
        """Call poll() whenever it asks to be called, for `seconds`."""
        end = self.clock() + seconds
        due = self.clock()
        while self.clock() < end:
            if self.clock() >= due:
                delay = self.dog.poll()
                self.assert_delay(delay)
                due = self.clock() + delay
            self.clock.advance(step)

    @staticmethod
    def assert_delay(delay):
        assert isinstance(delay, (int, float)) and 0 < delay <= watchdog.MAX_SLEEP_S, delay


class SustainedAbsenceTest(unittest.TestCase):
    def test_sustained_absence_restarts_exactly_once(self):
        rig = Rig()
        rig.run_for(5 * 60)
        self.assertEqual(rig.systemctl.restarts, 1, rig.lines)
        self.assertEqual(len(rig.markers), 1)
        # restarted with argv and a timeout, never through a shell
        i = rig.systemctl.calls.index(RESTART)
        self.assertIn("timeout", rig.systemctl.kwargs[i])
        self.assertTrue(any("restarting spotifyd" in ln for ln in rig.lines), rig.lines)

    def test_needs_60_s_and_two_checks(self):
        rig = Rig()
        rig.dog.poll()                      # first check: device missing
        self.assertEqual(rig.device_checks(), 1)
        rig.clock.advance(30)
        rig.dog.poll()                      # second check, only 30 s later
        self.assertEqual(rig.systemctl.restarts, 0)
        rig.clock.advance(29)
        rig.dog.poll()                      # 59 s: not yet due, no API call
        self.assertEqual(rig.systemctl.restarts, 0)
        rig.clock.advance(1)
        rig.dog.poll()                      # 60 s, third check: restart
        self.assertEqual(rig.systemctl.restarts, 1, rig.lines)

    def test_checks_the_device_list_at_most_every_30_s(self):
        rig = Rig()
        rig.run_for(10 * 60, step=0.5)
        times = [c for c in rig.client.calls if c[0] == "devices"]
        self.assertLessEqual(len(times), 10 * 60 // 30 + 1)
        rig2 = Rig()
        for _ in range(100):                # a caller that polls far too often
            rig2.dog.poll()
            rig2.clock.advance(0.1)
        self.assertEqual(rig2.device_checks(), 1)

    def test_device_name_match_ignores_case_and_spaces(self):
        client = FakeSpotify()
        rig = Rig(client=client, settings=Settings(device_name="  vinyl "))
        rig.run_for(5 * 60)
        self.assertEqual(rig.systemctl.restarts, 0)


class ShortBlipTest(unittest.TestCase):
    def test_device_back_before_60_s_no_restart(self):
        rig = Rig()
        full = FakeSpotify()._devices
        rig.dog.poll()                      # missing
        rig.clock.advance(30)
        rig.dog.poll()                      # missing, 30 s
        rig.client._devices = list(full)    # spotifyd reconnected by itself
        rig.clock.advance(30)
        rig.dog.poll()
        rig.client._devices = [d for d in full if d.name != "Vinyl"]
        rig.clock.advance(30)
        rig.dog.poll()                      # missing again: a new window starts
        rig.clock.advance(30)
        rig.dog.poll()
        self.assertEqual(rig.systemctl.restarts, 0, rig.lines)

    def test_mpris_appearing_resets_the_window(self):
        rig = Rig()
        rig.dog.poll()
        rig.clock.advance(30)
        rig.player.set_state(DEMO)          # MPRIS player back
        rig.dog.poll()
        rig.player.set_state(LocalState(status="Stopped"), running=True)
        rig.clock.advance(30)
        rig.dog.poll()
        rig.clock.advance(30)
        rig.dog.poll()
        self.assertEqual(rig.systemctl.restarts, 0, rig.lines)

    def test_long_gap_between_checks_starts_a_new_window(self):
        """After a suspend (CLOCK_BOOTTIME jumps) spotifyd gets its chance."""
        rig = Rig()
        rig.dog.poll()
        rig.clock.advance(3600)
        rig.dog.poll()
        self.assertEqual(rig.systemctl.restarts, 0, rig.lines)
        rig.clock.advance(30)
        rig.dog.poll()
        rig.clock.advance(30)
        rig.dog.poll()
        self.assertEqual(rig.systemctl.restarts, 1, rig.lines)


class RateLimitTest(unittest.TestCase):
    def test_at_most_one_restart_per_10_min(self):
        rig = Rig()                          # the restart does not help
        rig.run_for(watchdog.RESTART_MIN_GAP_S - 1)
        self.assertEqual(rig.systemctl.restarts, 1, rig.lines)
        rig.run_for(2 * 3600)
        gaps = [b - a for a, b in pairwise(rig.markers)]
        self.assertTrue(gaps)
        self.assertTrue(all(g >= watchdog.RESTART_MIN_GAP_S for g in gaps), gaps)

    def test_restarts_that_do_not_help_back_off(self):
        rig = Rig()
        rig.run_for(6 * 3600)
        gaps = [b - a for a, b in pairwise(rig.markers)]
        self.assertGreaterEqual(len(gaps), 2, rig.markers)
        self.assertGreater(gaps[1], gaps[0])
        self.assertTrue(all(g <= watchdog.RESTART_MAX_GAP_S + 60 for g in gaps), gaps)
        self.assertTrue(any("not restarting" in ln for ln in rig.lines), rig.lines)

    def test_a_restart_that_helped_resets_the_backoff(self):
        rig = Rig()
        full = FakeSpotify()._devices
        rig.run_for(3 * 60)
        self.assertEqual(rig.systemctl.restarts, 1)
        rig.client._devices = list(full)     # came back after the restart
        rig.run_for(2 * 3600)
        rig.client._devices = [d for d in full if d.name != "Vinyl"]
        first = rig.markers[0]
        rig.run_for(3 * 60)
        self.assertEqual(rig.systemctl.restarts, 2, rig.lines)
        self.assertGreaterEqual(rig.markers[1] - first, watchdog.RESTART_MIN_GAP_S)

    def test_failed_systemctl_still_counts(self):
        rig = Rig()
        rig.systemctl.restart_rc = 1
        rig.run_for(watchdog.RESTART_MIN_GAP_S - 1)
        self.assertEqual(rig.systemctl.restarts, 1)
        self.assertTrue(any("failed" in ln for ln in rig.lines), rig.lines)


class NeverRestartTest(unittest.TestCase):
    def assert_no_restart(self, rig, minutes=30):
        rig.run_for(minutes * 60)
        self.assertEqual(rig.systemctl.restarts, 0, rig.lines)
        self.assertEqual(rig.markers, [])

    def test_device_listed(self):
        rig = Rig(client=FakeSpotify())
        self.assert_no_restart(rig)

    def test_device_listed_costs_little(self):
        rig = Rig(client=FakeSpotify())
        rig.run_for(30 * 60)
        self.assertLessEqual(rig.device_checks(), 30 * 60 // watchdog.HEALTHY_EVERY_S + 1)

    def test_mpris_present(self):
        rig = Rig(player=FakePlayer(DEMO))
        self.assert_no_restart(rig)
        self.assertEqual(rig.device_checks(), 0)   # no API cost while MPRIS is there

    def test_offline(self):
        rig = Rig()
        rig.client.fail("devices", errors.NoConnection())
        self.assert_no_restart(rig)
        self.assertTrue(any("offline" in ln for ln in rig.lines), rig.lines)
        self.assertLessEqual(rig.device_checks(), 30 * 60 // watchdog.OFFLINE_RETRY_S + 1)

    def test_offline_between_checks_restarts_the_window(self):
        rig = Rig()
        rig.dog.poll()
        rig.clock.advance(30)
        rig.client.fail("devices", errors.NoConnection(), times=1)
        rig.dog.poll()
        rig.clock.advance(watchdog.OFFLINE_RETRY_S)
        rig.dog.poll()                      # back online: a new window starts here
        self.assertEqual(rig.systemctl.restarts, 0, rig.lines)
        rig.clock.advance(30)
        rig.dog.poll()
        self.assertEqual(rig.systemctl.restarts, 0, rig.lines)

    def test_not_spotifyd(self):
        player = idle_spotifyd()
        player.can_start = False             # official app, or no spotifyd unit
        rig = Rig(player=player)
        self.assert_no_restart(rig)
        self.assertEqual(rig.device_checks(), 0)

    def test_unit_not_active(self):
        rig = Rig(active=False)
        self.assert_no_restart(rig)
        self.assertEqual(rig.device_checks(), 0)

    def test_player_factory_reloads_on_target_change(self):
        rig = Rig()
        made = []

        def factory(current):
            made.append(current.mpris_bus_prefix)
            p = idle_spotifyd()
            p.can_start = current.mpris_bus_prefix == "auto"
            return p

        dog = watchdog.PlayerWatchdog(
            rig.player, lambda: rig.client, player_factory=factory,
            settings_loader=lambda: rig.settings, run=rig.systemctl,
            clock=rig.clock, log=rig.lines.append, logged_in=lambda: True,
            on_restart=lambda: None)
        dog.poll()
        rig.settings = Settings(mpris_bus_prefix="org.mpris.MediaPlayer2.spotify")
        rig.clock.advance(30)
        dog.poll()
        rig.settings = Settings()
        rig.clock.advance(30)
        dog.poll()
        self.assertEqual(made, ["auto", "org.mpris.MediaPlayer2.spotify", "auto"])
        self.assertEqual(rig.systemctl.restarts, 0)

    def test_setting_off(self):
        rig = Rig(settings=Settings(player_watchdog=False))
        self.assert_no_restart(rig)
        self.assertEqual(rig.device_checks(), 0)
        self.assertEqual(rig.systemctl.calls, [])

    def test_not_logged_in(self):
        rig = Rig(logged_in=False)
        self.assert_no_restart(rig)
        self.assertEqual(rig.device_checks(), 0)

    def test_mpris_back_right_before_the_restart(self):
        rig = Rig()
        rig.dog.poll()
        rig.clock.advance(30)
        rig.dog.poll()
        rig.clock.advance(30)
        real = rig.player.mpris_name
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            # absent for the first look of this poll, present at the re-check
            return None if calls["n"] == 1 else "org.mpris.MediaPlayer2.spotifyd.instance1"
        rig.player.mpris_name = flaky
        rig.dog.poll()
        rig.player.mpris_name = real
        self.assertEqual(rig.systemctl.restarts, 0, rig.lines)

    def test_unit_stopped_right_before_the_restart(self):
        rig = Rig()
        rig.dog.poll()
        rig.clock.advance(30)
        rig.dog.poll()
        rig.clock.advance(30)
        real = rig.systemctl.__call__
        seen = {"n": 0}

        def run(cmd, **kw):
            if cmd[2] == "is-active":
                seen["n"] += 1
                rig.systemctl.active = seen["n"] == 1
            return real(cmd, **kw)
        rig.dog._run = run
        rig.dog.poll()
        self.assertEqual(rig.systemctl.restarts, 0, rig.lines)

    def test_broken_player_or_settings_never_crash(self):
        rig = Rig()
        rig.player.fail["mpris_name"] = RuntimeError("D-Bus is gone")
        rig.run_for(5 * 60)
        self.assertEqual(rig.systemctl.restarts, 0)
        rig = Rig()
        rig.dog._settings_loader = lambda: (_ for _ in ()).throw(ValueError("bad"))
        rig.run_for(5 * 60)                  # unknown settings: never restart
        self.assertEqual(rig.systemctl.restarts, 0)
        self.assertEqual(rig.device_checks(), 0)
        self.assertTrue(any("settings" in ln for ln in rig.lines), rig.lines)

    def test_repeated_decisions_are_logged_once(self):
        rig = Rig(player=FakePlayer(DEMO))
        rig.run_for(30 * 60)
        self.assertEqual(rig.lines, ["not restarting: MPRIS player is present"])


class ApiErrorsTest(unittest.TestCase):
    def test_rate_limited_backs_off_for_retry_after(self):
        rig = Rig()
        rig.client.fail("devices", errors.RateLimited(300), times=1)
        rig.dog.poll()
        self.assertEqual(rig.device_checks(), 1)
        rig.run_for(299)
        self.assertEqual(rig.device_checks(), 1, rig.lines)
        rig.run_for(2)
        self.assertEqual(rig.device_checks(), 2)
        self.assertTrue(any("429" in ln or "rate" in ln.lower() for ln in rig.lines), rig.lines)

    def test_other_errors_back_off_exponentially(self):
        rig = Rig()
        rig.client.fail("devices", errors.ApiError(503, "down"))
        rig.run_for(60 * 60)
        checks = [c for c in rig.client.calls if c[0] == "devices"]
        self.assertLess(len(checks), 15)
        self.assertEqual(rig.systemctl.restarts, 0)

    def test_errors_are_not_evidence(self):
        rig = Rig()
        rig.client.fail("devices", errors.ApiError(500, "x"), times=3)
        rig.run_for(watchdog.SUSTAIN_S + 30)
        # three failed checks prove nothing about the device
        self.assertEqual(rig.systemctl.restarts, 0, rig.lines)


class TriggerTest(unittest.TestCase):
    def test_request_check_runs_a_check_now(self):
        rig = Rig(client=FakeSpotify())
        rig.dog.poll()                       # healthy; next check in 60 s
        rig.client._devices = [d for d in rig.client._devices if d.name != "Vinyl"]
        rig.clock.advance(31)
        rig.dog.request_check()
        rig.dog.poll()
        self.assertEqual(rig.device_checks(), 2)

    def test_request_check_keeps_the_30_s_floor(self):
        rig = Rig()
        rig.dog.poll()
        rig.clock.advance(5)
        rig.dog.request_check()
        delay = rig.dog.poll()
        self.assertEqual(rig.device_checks(), 1)
        self.assertAlmostEqual(delay, 25, delta=0.01)

    def test_request_check_respects_rate_limit_back_off(self):
        rig = Rig()
        rig.client.fail("devices", errors.RateLimited(600), times=1)
        rig.dog.poll()
        rig.clock.advance(100)
        rig.dog.request_check()
        rig.dog.poll()
        self.assertEqual(rig.device_checks(), 1)


class LogTest(unittest.TestCase):
    def test_every_decision_is_logged(self):
        rig = Rig()
        rig.run_for(3 * 60)
        text = "\n".join(rig.lines)
        self.assertIn('"Vinyl" is not in the Spotify device list', text)
        self.assertIn("restarting spotifyd", text)


class MarkerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = os.path.join(tmp.name, "run")
        os.mkdir(run, 0o700)
        patch = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": run})
        patch.start()
        self.addCleanup(patch.stop)

    def test_marker_round_trip(self):
        self.assertFalse(watchdog.restarted_recently(now=1000.0))
        watchdog.write_restart_marker(now=1000.0)
        path = paths.watchdog_file()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(path.read_text())["restarted_at"], 1000.0)
        self.assertTrue(watchdog.restarted_recently(now=1000.0 + watchdog.RECONNECT_INFO_S - 1))
        self.assertFalse(watchdog.restarted_recently(now=1000.0 + watchdog.RECONNECT_INFO_S + 1))
        self.assertFalse(watchdog.restarted_recently(now=900.0))   # clock went back

    def test_bad_marker_is_ignored(self):
        path = paths.watchdog_file()
        for text in ("", "nope", "[]", '{"restarted_at": "x"}', '{"restarted_at": true}'):
            path.write_text(text)
            self.assertFalse(watchdog.restarted_recently(now=1000.0), text)

    def test_marker_is_not_followed_through_a_symlink(self):
        path = paths.watchdog_file()
        target = path.with_name("elsewhere")
        target.write_text("keep")
        path.symlink_to(target)
        watchdog.write_restart_marker(now=5.0)   # logged and skipped, never raises
        self.assertEqual(target.read_text(), "keep")


class SystemctlHelpersTest(unittest.TestCase):
    def test_unit_active(self):
        self.assertTrue(watchdog.unit_active(FakeSystemctl(active=True)))
        self.assertFalse(watchdog.unit_active(FakeSystemctl(active=False)))

        def broken(cmd, **kw):
            raise FileNotFoundError("systemctl")
        self.assertFalse(watchdog.unit_active(broken))

        def slow(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 5)
        self.assertFalse(watchdog.unit_active(slow))

    def test_restart_unit(self):
        run = FakeSystemctl()
        self.assertTrue(watchdog.restart_unit(run))
        self.assertEqual(run.calls, [RESTART])
        self.assertFalse(watchdog.restart_unit(FakeSystemctl(restart_rc=1)))

    def test_device_listed(self):
        devs = FakeSpotify().devices()
        self.assertTrue(watchdog.device_listed(devs, "vinyl"))
        self.assertFalse(watchdog.device_listed(devs, "Kitchen"))
        self.assertFalse(watchdog.device_listed([], "Vinyl"))


class ThreadTest(unittest.TestCase):
    def test_thread_polls_and_stops(self):
        polled = threading.Event()

        class Dog:
            n = 0

            def poll(self):
                Dog.n += 1
                polled.set()
                return 30.0

            def request_check(self):
                pass

        t = watchdog.WatchdogThread(Dog())
        t.start()
        self.assertTrue(polled.wait(2))
        polled.clear()
        t.wake()                              # a wake runs poll() again at once
        self.assertTrue(polled.wait(2))
        t.stop(timeout=2)
        self.assertFalse(t.is_alive())

    def test_poll_exception_does_not_kill_the_thread(self):
        calls = []

        class Dog:
            def poll(self):
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError("boom")
                return 30.0

            def request_check(self):
                calls.append("check")

        lines = []
        t = watchdog.WatchdogThread(Dog(), log=lines.append, error_delay=0.01)
        t.start()
        deadline = time.monotonic() + 2
        while len([c for c in calls if c == 1]) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        t.request_check()
        t.stop(timeout=2)
        self.assertGreaterEqual(calls.count(1), 2)
        self.assertIn("check", calls)
        self.assertTrue(any("boom" in ln for ln in lines))


if __name__ == "__main__":
    unittest.main()
