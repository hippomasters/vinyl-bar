"""Watchdog integration: status/socket ownership, panel hints and doctor."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vinyl_bar import ctl, errors, status, watchdog
from vinyl_bar.fake import FakeSpotify
from vinyl_bar.fake_player import FakePlayer
from vinyl_bar.models import LocalState
from vinyl_bar.panel.controller import Controller
from vinyl_bar.settings import Settings
from test_controller import ImmediateTasks
from test_doctor import make, report


class StatusIntegrationTest(unittest.TestCase):
    def helper(self, player=None, **kwargs):
        return status.StatusHelper(lambda: player or FakePlayer(), io.StringIO(),
                                   logged_in=lambda: True, **kwargs)

    def test_only_explicit_owner_starts_the_watchdog_once(self):
        thread = mock.Mock()
        factory = mock.Mock(return_value=thread)
        h = self.helper(watchdog_factory=factory)
        h.start()
        self.assertEqual(factory.call_count, 0)  # socket not acquired yet
        h.start_watchdog()
        h.start_watchdog()
        factory.assert_called_once_with()
        thread.start.assert_called_once_with()
        h.stop_watchdog()
        thread.stop.assert_called_once_with()

    def test_default_factory(self):
        with mock.patch.dict("os.environ", {"VINYL_BAR_FAKE": "1"}):
            self.assertIsNone(status._watchdog_factory())
        with mock.patch.dict("os.environ", {"VINYL_BAR_FAKE": "0"}), \
                mock.patch.object(status, "_load_settings", return_value=Settings()):
            thread = status._watchdog_factory()
        self.assertIsInstance(thread, watchdog.WatchdogThread)
        self.assertFalse(thread.is_alive())        # start_watchdog starts it

    def test_a_failing_factory_does_not_stop_the_helper(self):
        h = self.helper(watchdog_factory=mock.Mock(side_effect=RuntimeError("no")))
        h.start_watchdog()
        h.request_watchdog_check()                 # no thread: a no-op
        h.stop_watchdog()

    def test_device_not_found_requests_a_check_now(self):
        p = FakePlayer(LocalState(status="Stopped"))
        p.fail["next"] = errors.DeviceNotFound()
        h = self.helper(p)
        h.start()
        h.request_watchdog_check = mock.Mock()
        h.perform_action(("next",))
        h.request_watchdog_check.assert_called_once_with()
        p.fail["next"] = errors.NoConnection()
        h.perform_action(("next",))
        self.assertEqual(h.request_watchdog_check.call_count, 1)

    def test_panel_request_is_not_a_player_action(self):
        actions = []
        h = self.helper(run_action=actions.append)
        h.request_watchdog_check = mock.Mock()
        self.assertTrue(h.handle_command("watchdog-check"))
        h.request_watchdog_check.assert_called_once_with()
        self.assertEqual(actions, [])

    def test_control_server_accepts_watchdog_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = status.ControlServer(Path(tmp) / "control.sock")
            try:
                self.assertTrue(server.acquire())
                self.assertTrue(ctl.send("watchdog-check", server.path))
                self.assertEqual(server.recv_commands(), ["watchdog-check"])
            finally:
                server.close()


class PanelHintTest(unittest.TestCase):
    def make(self):
        c = Controller(FakeSpotify(), FakePlayer(), Settings(), ImmediateTasks())
        events = []
        c.on("info", lambda s: events.append(("info", s)))
        c.on("error", lambda e: events.append(("error", e)))
        return c, events

    def test_device_not_found_requests_check_and_shows_reconnecting_only_after_restart(self):
        c, events = self.make()
        e = errors.DeviceNotFound()
        with mock.patch("vinyl_bar.ctl.send") as send, \
                mock.patch.object(watchdog, "restarted_recently", return_value=False):
            c.handle_error(e)
        send.assert_called_once_with("watchdog-check")
        self.assertEqual(events, [("error", e)])
        events.clear()
        with mock.patch("vinyl_bar.ctl.send"), \
                mock.patch.object(watchdog, "restarted_recently", return_value=True):
            c.handle_error(e)
        self.assertEqual(events, [("info", "Reconnecting the player…")])

    def test_reconnect_hint_does_not_hide_offline_errors(self):
        c, events = self.make()
        e = errors.NoConnection()
        with mock.patch.object(watchdog, "restarted_recently", return_value=True):
            c.handle_error(e)
        self.assertEqual(events, [("error", e)])

    def test_reconnect_hint_respects_setting_off(self):
        c, events = self.make()
        c.settings.player_watchdog = False
        e = errors.DeviceNotFound()
        with mock.patch("vinyl_bar.ctl.send") as send, \
                mock.patch.object(watchdog, "restarted_recently", return_value=True):
            c.handle_error(e)
        send.assert_not_called()
        self.assertEqual(events, [("error", e)])


class DoctorConnectionTest(unittest.TestCase):
    def test_active_unit_missing_both_signals_has_a_restart_fix(self):
        p = FakePlayer(LocalState(status="Stopped"), running=True)
        sp = FakeSpotify()
        sp._devices = []
        doc, _, _ = make(player=p, client=sp)
        with mock.patch.object(watchdog, "unit_active", return_value=True):
            code, text = report(doc)
        self.assertEqual(code, 0)
        self.assertIn("✗ spotifyd active but not connected to Spotify", text)
        self.assertIn("systemctl --user restart spotifyd", text)

    def test_offline_and_non_spotifyd_are_not_diagnosed_as_disconnected(self):
        for offline, can_start in ((True, True), (False, False)):
            p = FakePlayer(LocalState(status="Stopped"), running=True)
            p.can_start = can_start
            sp = FakeSpotify()
            sp._devices = []
            if offline:
                sp.fail("devices", errors.NoConnection())
            doc, _, _ = make(player=p, client=sp)
            with mock.patch.object(watchdog, "unit_active", return_value=True):
                _, text = report(doc)
            self.assertNotIn("✗ spotifyd active but not connected to Spotify", text)

    def test_mpris_or_listed_device_never_gets_the_disconnected_diagnosis(self):
        for mpris in (True, False):
            p = FakePlayer(LocalState(status="Playing" if mpris else "Stopped"), running=True)
            sp = FakeSpotify()
            if mpris:
                sp._devices = []
            doc, _, _ = make(player=p, client=sp)
            with mock.patch.object(watchdog, "unit_active", return_value=True):
                _, text = report(doc)
            self.assertNotIn("✗ spotifyd active but not connected to Spotify", text)
