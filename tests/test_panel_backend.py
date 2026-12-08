"""Panel backend helpers (no GTK needed)."""

import subprocess
import sys
import unittest
from unittest.mock import patch

from vinyl_bar import errors
from vinyl_bar.panel.backend import logout_account


class LogoutTest(unittest.TestCase):
    def test_uses_the_public_logout_command(self):
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run:
            logout_account()
        args, kwargs = run.call_args
        self.assertEqual(args[0], [sys.executable, "-m", "vinyl_bar", "logout"])
        self.assertFalse(kwargs["check"])
        self.assertNotIn("shell", kwargs)

    def test_failed_command_is_a_plain_error(self):
        with (
            patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1)),
            self.assertRaises(errors.VinylBarError) as cm,
        ):
            logout_account()
        self.assertEqual(cm.exception.user_message, "Could not log out")

    def test_timeout_is_a_plain_error(self):
        with (
            patch("subprocess.run", side_effect=subprocess.TimeoutExpired([], 10)),
            self.assertRaises(errors.VinylBarError),
        ):
            logout_account()


class FakeBackendTest(unittest.TestCase):
    def test_fake_player_kind_comes_from_the_environment(self):
        from vinyl_bar.panel import backend

        with patch.dict("os.environ", {"VINYL_BAR_FAKE_PLAYER": "other"}):
            _client, player = backend.make_fakes("off")
        self.assertFalse(player.spotifyd_running())
        self.assertFalse(player.can_start_player())
        with patch.dict("os.environ", {"VINYL_BAR_FAKE_PLAYER": "spotifyd"}):
            _client, player = backend.make_fakes("off")
        self.assertTrue(player.can_start_player())


if __name__ == "__main__":
    unittest.main()
