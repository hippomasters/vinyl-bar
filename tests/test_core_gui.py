"""Core features seen through the real panel window (GTK + a display).

Skipped without GTK or a display. Uses fakes only.
"""

import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

GI = importlib.util.find_spec("gi") is not None
READY = False
if GI:
    from vinyl_bar.panel import layer
    layer.preload()
    import gi
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, GLib, Gtk
        Gtk.init()
        READY = Gdk.Display.get_default() is not None
    except (ValueError, ImportError):
        pass

if READY:
    from vinyl_bar import settings
    from vinyl_bar.fake import FakeSpotify
    from vinyl_bar.fake_player import DEMO, FakePlayer
    from vinyl_bar.panel.controller import FALLBACK_ALBUM_INFO, FALLBACK_LIST_INFO, Controller
    from vinyl_bar.panel.tasks import Tasks
    from vinyl_bar.panel.window import PanelWindow


def pump(until=None, timeout=3):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        if until is not None and until():
            return True
        time.sleep(0.005)
    return until is None or until()


@unittest.skipUnless(READY, "GTK4/libadwaita and a display are required")
class StockSpotifydPanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(application_id="io.github.hippomasters.VinylBar.CoreTests")
        cls.app.register(None)
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).resolve().parents[1] / "vinyl_bar/panel/style.css"))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, 601)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"XDG_CACHE_HOME": self.temp.name,
                                          "XDG_CONFIG_HOME": self.temp.name,
                                          "VINYL_BAR_FAKE": "1"})
        self.env.start()
        self.api = FakeSpotify(delay=0, uris_restricted=True)
        self.tasks = Tasks(GLib.idle_add)
        self.covers = Tasks(GLib.idle_add)
        self.settings = settings.Settings()
        self.ctl = Controller(self.api, FakePlayer(DEMO), self.settings, self.tasks)
        self.win = PanelWindow(self.app, self.ctl, self.tasks, self.covers,
                               self.settings, None, None)
        self.win.present()
        self.ctl.start()
        self.assertTrue(pump(lambda: self.ctl.state is not None))

    def tearDown(self):
        self.ctl.stop()
        self.win.destroy()
        pump(lambda: self.tasks.idle() and self.covers.idle())
        self.tasks.shutdown()
        self.covers.shutdown()
        self.env.stop()
        self.temp.cleanup()

    def test_single_song_plays_from_album_and_says_so(self):
        song = self.api.saved_tracks(0, 5).items[3]
        self.ctl.play_uris([song.uri])
        self.assertTrue(pump(lambda: self.win.line_rev.get_reveal_child()))
        self.assertEqual(self.win.line_text.get_text(), FALLBACK_ALBUM_INFO)
        self.assertTrue(self.win.line.has_css_class("info"))
        self.assertTrue(pump(lambda: self.ctl.state is not None and self.ctl.state.track is not None
                             and self.ctl.state.track.uri == song.uri, timeout=4))
        self.assertEqual(self.ctl.state.context_uri, song.album.uri)

    def _play_from_page(self, open_page, index):
        open_page()
        page = self.win.navs["library"].top()
        self.assertTrue(pump(lambda: len(page.tracks) > index))
        self.assertTrue(pump(lambda: self.tasks.idle()))
        before = len(self.api.calls)
        page.play_at(index)
        self.assertTrue(pump(lambda: any(c[0] == "play" for c in self.api.calls[before:])))
        pump(lambda: self.tasks.idle())
        plays = [c[2] for c in self.api.calls[before:] if c[0] == "play"]
        return page.tracks[index], plays

    def test_liked_list_song_plays_liked_context_on_stock_spotifyd(self):
        from vinyl_bar.fake import LIKED_CONTEXT
        song, plays = self._play_from_page(self.win.open_liked, 3)
        self.assertTrue(all(p.get("uris") is None for p in plays), plays)
        self.assertEqual(plays[-1]["context_uri"], LIKED_CONTEXT)
        self.assertEqual(plays[-1]["offset_uri"], song.uri)
        self.assertTrue(pump(lambda: self.ctl.state.track.uri == song.uri, timeout=4))
        self.assertEqual(self.ctl.state.context_uri, LIKED_CONTEXT)
        self.assertNotEqual(self.win.line_text.get_text(), FALLBACK_ALBUM_INFO)

    def test_playlist_list_song_plays_playlist_context_on_stock_spotifyd(self):
        self.assertTrue(pump(lambda: bool(self.win.playlists)))
        pl = self.win.playlists[0]
        song, plays = self._play_from_page(lambda: self.win.open_playlist(pl), 2)
        self.assertTrue(all(p.get("uris") is None for p in plays), plays)
        self.assertEqual(plays[-1]["context_uri"], pl.uri)
        self.assertEqual(plays[-1]["offset_uri"], song.uri)
        self.assertTrue(pump(lambda: self.ctl.state.track.uri == song.uri, timeout=4))
        self.assertEqual(self.ctl.state.context_uri, pl.uri)

    def test_song_list_without_one_context_passes_none_and_uses_album(self):
        # Recently played mixes lists: there is no single context to fall back to.
        page_tracks = self.api.recently_played(limit=50)
        self.assertTrue(page_tracks)
        with patch.object(self.ctl, "play_uris", wraps=self.ctl.play_uris) as spy:
            self.win.navs["library"].top().chips["recent"].set_active(True)
            lib = self.win.navs["library"].top()
            self.assertTrue(pump(lambda: lib.list.get_row_at_index(1) is not None
                                 and hasattr(lib.list.get_row_at_index(1), "track")))
            lib.list.get_row_at_index(1).on_activate()
            self.assertTrue(pump(lambda: spy.called))
        self.assertIsNone(spy.call_args.kwargs.get("context_uri"))

    def _settled_layout(self):
        # Wait until the revealed line has its real width (420 px panel).
        lay = self.win.line_text.get_layout
        pump(lambda: self.win.line_text.get_width() > 0 and lay().get_width() > 0, timeout=2)
        pump(timeout=0.3)
        return lay()

    def test_fallback_info_line_is_not_cut_off(self):
        for text in (FALLBACK_ALBUM_INFO, FALLBACK_LIST_INFO):
            self.ctl.emit("info", text)
            self.assertTrue(pump(lambda: self.win.line_rev.get_child_revealed()))
            layout = self._settled_layout()
            self.assertFalse(layout.is_ellipsized(), text)
            self.assertLessEqual(layout.get_line_count(), 2, text)
            self.assertEqual(self.win.line_text.get_text(), text)

    def test_short_error_line_stays_one_line(self):
        from vinyl_bar import errors
        self.ctl.handle_error(errors.NoConnection())
        self.assertTrue(pump(lambda: self.win.line_rev.get_child_revealed()))
        self.assertEqual(self._settled_layout().get_line_count(), 1)


@unittest.skipUnless(READY, "GTK4/libadwaita and a display are required")
class PlayerOffHintTest(unittest.TestCase):
    """The "Player is not running" state names the right player and only
    offers Start when systemd can start spotifyd."""

    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(application_id="io.github.hippomasters.VinylBar.OffHintTests")
        cls.app.register(None)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"XDG_CACHE_HOME": self.temp.name,
                                          "XDG_CONFIG_HOME": self.temp.name,
                                          "VINYL_BAR_FAKE": "1"})
        self.env.start()
        self.tasks = Tasks(GLib.idle_add)
        self.covers = Tasks(GLib.idle_add)
        self.win = self.ctl = None

    def open(self, can_start: bool):
        self.player = FakePlayer(running=False)
        self.player.can_start = can_start
        self.ctl = Controller(FakeSpotify(delay=0, scenario="idle"), self.player,
                              settings.Settings(), self.tasks)
        self.win = PanelWindow(self.app, self.ctl, self.tasks, self.covers,
                               settings.Settings(), None, None)
        self.win.present()
        self.ctl.start()
        self.assertTrue(pump(lambda: self.ctl.mode == "off"))

    def tearDown(self):
        if self.ctl is not None:
            self.ctl.stop()
        if self.win is not None:
            self.win.destroy()
        pump(lambda: self.tasks.idle() and self.covers.idle())
        self.tasks.shutdown()
        self.covers.shutdown()
        self.env.stop()
        self.temp.cleanup()

    def test_other_player_says_start_your_player_without_button(self):
        self.open(can_start=False)
        self.assertEqual(self.win.np.title.get_text(), "Player is not running")
        self.assertEqual(self.win.np.sub.get_text(), "Start your Spotify player.")
        self.assertFalse(self.win.np.start_btn.get_visible())

    def test_spotifyd_with_user_unit_offers_start(self):
        self.open(can_start=True)
        self.assertEqual(self.win.np.sub.get_text(), "spotifyd is stopped.")
        self.assertTrue(self.win.np.start_btn.get_visible())

    def test_hint_change_while_off_updates_the_text(self):
        self.open(can_start=True)
        self.player.can_start = False
        self.ctl.poll()
        self.assertTrue(pump(lambda: self.win.np.sub.get_text() == "Start your Spotify player."))
        self.assertFalse(self.win.np.start_btn.get_visible())


if __name__ == "__main__":
    unittest.main()
