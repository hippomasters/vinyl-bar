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


if __name__ == "__main__":
    unittest.main()
