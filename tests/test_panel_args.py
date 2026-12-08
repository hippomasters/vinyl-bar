"""App argument handling (no GTK import needed)."""

import unittest

from vinyl_bar.panel import normalize_args


class ArgsTest(unittest.TestCase):
    def test_cli_toggle_flag(self):
        self.assertEqual(normalize_args(["--toggle"]), ["toggle"])
        self.assertEqual(normalize_args(["toggle"]), ["toggle"])
        self.assertEqual(normalize_args([]), ["panel"])
        self.assertEqual(normalize_args(["panel"]), ["panel"])


if __name__ == "__main__":
    unittest.main()
