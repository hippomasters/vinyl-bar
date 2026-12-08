"""'Open in Spotify' must open the link and close the panel, or say why not."""

import unittest
from unittest import mock

from gi.repository import GLib

from vinyl_bar.panel import window


class _App:
    def __init__(self):
        self.closed = False

    def close_panel(self):
        self.closed = True


class _Win:
    def __init__(self):
        self.app = _App()
        self.lines = []

    def get_application(self):
        return self.app

    def _show_line(self, text, info=False, seconds=None):
        self.lines.append(text)


def _launcher(result, seen=None):
    class L:
        def launch(self, parent, cancellable, callback):
            if seen is not None:
                seen.append(parent)
            callback(self, None)

        def launch_finish(self, res):
            if isinstance(result, Exception):
                raise result
            return result

    return L()


class OpenInSpotifyTest(unittest.TestCase):
    def run_with(self, result):
        win = _Win()
        with mock.patch.object(window.Gtk.UriLauncher, "new", return_value=_launcher(result)):
            window.PanelWindow.open_in_spotify(win, "spotify:track:abc")
        return win

    def test_success_closes_panel_so_the_page_is_visible(self):
        win = self.run_with(True)
        self.assertTrue(win.app.closed)
        self.assertEqual(win.lines, [])

    def test_never_passes_the_layer_surface_as_parent(self):
        # Real bug on Hyprland: a layer-shell parent causes Wayland protocol
        # error 71, which kills the panel before the browser opens.
        seen = []
        win = _Win()
        with mock.patch.object(window.Gtk.UriLauncher, "new", return_value=_launcher(True, seen)):
            window.PanelWindow.open_in_spotify(win, "spotify:track:abc")
        self.assertEqual(seen, [None])

    def test_failure_keeps_panel_and_explains(self):
        win = self.run_with(GLib.Error("no handler"))
        self.assertFalse(win.app.closed)
        self.assertEqual(win.lines, ["Could not open the link. Set a default web browser."])

    def test_unknown_uri_does_nothing(self):
        win = _Win()
        window.PanelWindow.open_in_spotify(win, "not-a-spotify-uri")
        self.assertFalse(win.app.closed)
        self.assertEqual(win.lines, [])


if __name__ == "__main__":
    unittest.main()
