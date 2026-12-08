"""GTK behaviour/structure tests. Skipped without GTK or a display.

With headless sway: GDK_BACKEND=wayland WAYLAND_DISPLAY=wayland-1
XDG_RUNTIME_DIR=/tmp/xdg-rt /usr/bin/python3 -m unittest discover -s tests -v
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
    from vinyl_bar import errors, settings
    from vinyl_bar.fake import FakeSpotify
    from vinyl_bar.panel import menu, views
    from vinyl_bar.panel.backend import StubPlayer
    from vinyl_bar.panel.controller import Controller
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
class PanelGtkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(application_id="io.github.hippomasters.VinylBar.Tests")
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
        self.api = FakeSpotify(delay=0)
        self.player = StubPlayer(True)
        self.settings = settings.Settings()
        self.tasks = Tasks(GLib.idle_add)
        self.covers = Tasks(GLib.idle_add)
        self.ctl = Controller(self.api, self.player, self.settings, self.tasks)
        self.win = PanelWindow(self.app, self.ctl, self.tasks, self.covers,
                               self.settings, None, None)
        self.win.present()
        self.ctl.start()
        self.assertTrue(pump(lambda: self.ctl.state is not None and self.ctl.liked is not None))

    def tearDown(self):
        self.ctl.stop()
        self.win.destroy()
        pump(lambda: self.tasks.idle() and self.covers.idle())
        self.tasks.shutdown()
        self.covers.shutdown()
        self.env.stop()
        self.temp.cleanup()

    def test_initial_structure(self):
        self.assertEqual(self.win.np.title.get_text(), "Paper Lanterns")
        self.assertEqual(self.win.np.artist.get_child().get_text(), "Juniper Vale")
        self.assertEqual(self.win.np.album.get_child().get_text(), "Low Tide Hours")
        self.assertEqual(self.win.current_key(), "library")
        self.assertEqual(set(self.win.navs), {"library"})  # lazy tabs
        self.assertTrue(pump(lambda: bool(self.win.playlists)))
        lib = self.win.navs["library"].top()

        def cover_width(i):
            row = lib.list.get_row_at_index(i)
            return row.get_child().get_first_child().get_width() if row is not None else -1

        # New rows get their size on a later layout pass: wait for it. Every
        # cover must then be exactly 36 px (a stretched one never settles).
        self.assertTrue(pump(lambda: cover_width(0) == 36 and cover_width(1) == 36),
                        (cover_width(0), cover_width(1)))

    def test_library_pages_beyond_first_fifty(self):
        from vinyl_bar.models import Page, Playlist
        lib = self.win.navs["library"].top()
        items = [Playlist(str(i), f"spotify:playlist:{i}", f"Playlist {i}") for i in range(123)]
        calls = []

        def pages(offset=0, limit=50):
            calls.append(offset)
            return Page(tuple(items[offset:offset + limit]), len(items), offset, limit,
                        offset + limit < len(items))

        self.api.my_playlists = pages
        pump(lambda: self.tasks.idle())
        lib.reload()
        self.assertTrue(pump(lambda: bool(calls)))
        pump(lambda: self.tasks.idle())
        lib.load_more()
        self.assertTrue(pump(lambda: 50 in calls))
        pump(lambda: self.tasks.idle())
        lib.load_more()
        self.assertTrue(pump(lambda: 100 in calls))
        pump(lambda: self.tasks.idle())
        self.assertEqual(len(lib.cache["playlists"]), 123)

    def test_compact_search(self):
        self.win.show_tab("search")
        self.assertTrue(pump(lambda: self.win._compact))
        self.assertEqual(self.win.head.get_visible_child_name(), "compact")
        self.win.expand()
        pump(timeout=0.2)
        self.assertEqual(self.win.head.get_visible_child_name(), "full")

    def test_escape_closes_search_even_while_typing(self):
        self.win.show_tab("search")
        self.assertTrue(pump(lambda: self.win._compact))
        with patch.object(self.app, "quit") as quit_app:
            self.win._key(None, Gdk.KEY_Escape, 0, Gdk.ModifierType(0))
            quit_app.assert_called_once()

    def test_search_only_plays_the_picked_song(self):
        self.win.show_tab("search")
        root = self.win.navs["search"].top()
        root.text.set_text("lantern")
        self.assertTrue(pump(lambda: root.results.get_first_child() is not None and
                             isinstance(root.results.get_first_child().get_next_sibling(), Gtk.ListBox)))
        songlist = root.results.get_first_child().get_next_sibling()
        row = songlist.get_row_at_index(1)
        row.on_activate()
        self.assertTrue(pump(lambda: any(c[0] == "play" for c in self.api.calls)))
        calls = [c for c in self.api.calls if c[0] == "play"]
        self.assertEqual(calls[-1][2], {"uris": [row.track.uri],
                                            "device_id": self.api.find_device("Vinyl").id})

    def test_search_debounce_and_latest_results(self):
        self.win.show_tab("search")
        root = self.win.navs["search"].top()
        root.text.set_text("lan")
        root.text.set_text("lant")
        root.text.set_text("lantern")
        self.assertTrue(pump(lambda: any(c[0] == "search" for c in self.api.calls)))
        calls = [c for c in self.api.calls if c[0] == "search"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1][0], "lantern")

    def test_search_can_return_to_a_cancelled_query(self):
        import threading
        entered, release = threading.Event(), threading.Event()
        original = self.api.search
        calls = []

        def slow(q, **kwargs):
            calls.append(q)
            if len(calls) == 1:
                entered.set()
                release.wait(2)
            return original(q, **kwargs)

        self.api.search = slow
        self.win.show_tab("search")
        root = self.win.navs["search"].top()
        root.text.set_text("lantern")
        self.assertTrue(pump(entered.is_set))
        root.text.set_text("lanterns")
        root.text.set_text("lantern")
        release.set()
        self.assertTrue(pump(lambda: len(calls) == 2))

    def test_playlist_context_and_back(self):
        self.assertTrue(pump(lambda: bool(self.win.playlists)))
        pl = self.win.playlists[0]
        self.win.open_playlist(pl)
        page = self.win.navs["library"].top()
        self.assertTrue(pump(lambda: len(page.tracks) == 32))
        self.assertEqual(page.head.sub.get_text(), "32 songs · 1 h 54 min")
        page.play_at(2)
        self.assertTrue(pump(lambda: any(c[0] == "play" for c in self.api.calls)))
        c = [c for c in self.api.calls if c[0] == "play"][-1]
        self.assertEqual(c[2]["context_uri"], pl.uri)
        self.assertEqual(c[2]["offset_uri"], page.tracks[2].uri)
        self.assertTrue(self.win.back())
        self.assertFalse(self.win.back())

    def test_liked_songs_play_uses_whole_liked_context(self):
        from vinyl_bar.fake import LIKED_CONTEXT

        self.win.open_liked()
        page = self.win.navs["library"].top()
        self.assertTrue(pump(lambda: bool(page.tracks)))
        page.play_at(0)
        self.assertTrue(pump(lambda: any(c[0] == "play" for c in self.api.calls)))
        c = [c for c in self.api.calls if c[0] == "play"][-1]
        # The whole Liked Songs context plays (all 248 fake songs), from the click.
        self.assertEqual(c[2]["context_uri"], LIKED_CONTEXT)
        self.assertEqual(c[2]["offset_uri"], page.tracks[0].uri)
        self.assertEqual(len(self.api._order), 248)

    def test_liked_list_pages_use_server_offsets_after_filtered_tracks(self):
        from vinyl_bar.models import Page

        self.assertTrue(pump(lambda: self.tasks.idle()))
        track = self.ctl.state.track
        offsets = []

        def saved(offset=0, limit=50):
            offsets.append(offset)
            return Page((track,), 51, offset, 50, offset == 0)

        self.api.saved_tracks = saved
        self.win.open_liked()
        page = self.win.navs['library'].top()
        self.assertTrue(pump(lambda: len(page.tracks) == 1))
        page.load_more()
        self.assertTrue(pump(lambda: len(page.tracks) == 2))
        self.assertEqual(offsets, [0, 50])

    def test_liked_song_click_plays_liked_context_without_loading_all_pages(self):
        from vinyl_bar.fake import LIKED_CONTEXT

        self.win.open_liked()
        page = self.win.navs['library'].top()
        self.assertTrue(pump(lambda: bool(page.tracks)))
        self.assertTrue(pump(lambda: self.tasks.idle()))
        track = page.tracks[3]
        offsets = []
        real_saved = self.api.saved_tracks

        def saved(offset=0, limit=50):
            offsets.append(offset)
            return real_saved(offset, limit)

        self.api.saved_tracks = saved
        page.play_at(3)
        self.assertTrue(pump(lambda: any(c[0] == 'play' for c in self.api.calls)))
        call = [c for c in self.api.calls if c[0] == 'play'][-1][2]
        self.assertEqual(call['context_uri'], LIKED_CONTEXT)
        self.assertEqual(call['offset_uri'], track.uri)
        self.assertNotIn('uris', {k for k, v in call.items() if v is not None})
        self.assertEqual(offsets, [])  # no page-by-page scan before playing

    def test_followed_playlist_has_clear_notice_and_play_button(self):
        self.assertTrue(pump(lambda: bool(self.win.playlists)))
        pl = next(p for p in self.win.playlists if p.owner_name != "Aditya")
        self.win.open_playlist(pl)
        page = self.win.navs["library"].top()
        self.assertTrue(pump(lambda: page.forbidden))
        self.assertTrue(page.head.play.get_sensitive())
        self.assertEqual(page.tracks, [])

    def test_song_menu_actions(self):
        self.assertTrue(pump(lambda: bool(self.win.playlists)))
        self.win.open_playlist(self.win.playlists[0])
        page = self.win.navs["library"].top()
        self.assertTrue(pump(lambda: len(page.tracks) == 32))
        row = page.list.get_row_at_index(2)
        m = menu.song_menu(self.win, row, 150, 20, row.track)
        pump(timeout=0.1)
        self.assertEqual(m.items, ["Play next", "Add to queue", "-", "Like", "-",
                                  "Go to album", "Go to artist", "-", "Open in Spotify"])
        play_next = m.box.get_first_child()
        self.assertFalse(play_next.get_sensitive())
        self.assertIn("cannot insert", play_next.get_tooltip_text())
        play_next.get_next_sibling().emit("clicked")
        self.assertTrue(pump(lambda: any(c[0] == "add_to_queue" for c in self.api.calls)))

    def test_control_actions(self):
        self.win.np.play.emit("clicked")
        self.assertFalse(self.ctl.state.is_playing)
        self.assertTrue(pump(lambda: any(c[0] == "pause" for c in self.api.calls)))
        self.win.np.repeat.emit("clicked")
        self.assertEqual(self.ctl.state.repeat, "context")
        self.win.np.repeat.emit("clicked")
        self.assertEqual(self.ctl.state.repeat, "track")
        self.ctl.seek(90000)
        self.assertTrue(pump(lambda: any(c[0] == "seek" and c[1] == (90000,) for c in self.api.calls)))
        self.ctl.step_volume(+1)
        self.assertEqual(self.ctl.volume(), 77)
        self.assertTrue(pump(lambda: any(c[0] == "set_volume" for c in self.api.calls)))

    def test_failed_playback_write_restores_confirmed_state(self):
        # Check the UI at the moment the error arrives: a later successful
        # poll may rightly clear a "No connection" line again.
        seen = []
        self.ctl.on("error", lambda e: seen.append(
            (e, self.ctl.state.is_playing, self.win.line_rev.get_reveal_child(),
             self.win.line_text.get_text())))
        self.api.fail("pause", errors.NoConnection())
        self.ctl.play_pause()
        self.assertFalse(self.ctl.state.is_playing)  # immediate UI response
        self.assertTrue(pump(lambda: bool(seen)))
        err, playing, revealed, text = seen[0]
        self.assertIsInstance(err, errors.NoConnection)
        self.assertTrue(playing)   # failed write must not change playback
        self.assertTrue(revealed)
        self.assertEqual(text, "No connection")
        self.assertTrue(self.ctl.state.is_playing)

    def test_like_unlike(self):
        self.assertTrue(self.ctl.liked)
        self.win.np.heart.emit("clicked")
        self.assertFalse(self.ctl.liked)
        self.assertTrue(pump(lambda: any(c[0] == "library_remove" for c in self.api.calls)))

    def test_error_modes(self):
        self.ctl.handle_error(errors.NoConnection())
        self.assertEqual(self.win.line_text.get_text(), "No connection")
        self.assertTrue(self.win.line_rev.get_reveal_child())
        self.ctl.handle_error(errors.NotLoggedIn())
        self.assertEqual(self.win.body.get_visible_child_name(), "login")
        self.assertFalse(self.win.np.controls.get_visible())
        self.assertEqual(self.win.np.title.get_text(), "Not logged in")

    def test_premium_and_rate_limit(self):
        self.ctl.handle_error(errors.PremiumRequired())
        self.assertEqual(self.win.line_text.get_text(), "Spotify Premium is required")
        self.ctl.handle_error(errors.RateLimited(12))
        self.assertEqual(self.win.line_text.get_text(), "Too many requests, try again in 12 s")
        self.assertGreater(self.ctl._paused_until, time.monotonic() + 10)

    def test_settings_save(self):
        self.win.open_settings()
        page = self.win.content.get_visible_child()
        page._save(notify_on_track_change=True, swipe_reverse=True, cover_cache_mb=100)
        saved = settings.load()
        self.assertTrue(saved.notify_on_track_change)
        self.assertTrue(saved.swipe_reverse)
        self.assertEqual(saved.cover_cache_mb, 100)
        self.assertTrue(self.win.back())

    def test_queue_jump(self):
        self.win.show_tab("queue")
        page = self.win.navs["queue"].top()
        self.assertTrue(pump(lambda: bool(page.queue)))
        page.next_list.get_row_at_index(1).on_activate()
        self.assertTrue(pump(lambda: len([c for c in self.api.calls if c[0] == "next"]) == 2))

    def test_artist_page_has_albums_not_top_tracks(self):
        artist = self.ctl.state.track.artists[0]
        self.win.open_artist(artist)
        page = self.win.navs["library"].top()
        self.assertTrue(pump(lambda: page.count > 0))
        self.assertIsInstance(page, views.ArtistPage)
        self.assertFalse(any(c[0] == "artist_top_tracks" for c in self.api.calls))

    def test_cover_request_from_previous_track_is_ignored(self):
        callbacks = []
        # The first cover loads on a worker thread: wait for it.
        self.assertTrue(pump(lambda: self.win.np.disc.cover is not None))
        tex = self.win.np.disc.cover
        tracks = self.api.saved_tracks(0, 5).items
        with patch.object(self.win.covers, "request", side_effect=lambda url, cb: callbacks.append(cb)):
            self.win.np._on_track(tracks[0])
            self.win.np._on_track(tracks[1])
        callbacks[0](tex)
        self.assertIsNone(self.win.np.disc.cover)
        callbacks[1](tex)
        self.assertIs(self.win.np.disc.cover, tex)

    def test_disc_snapshot_includes_cover(self):
        self.assertTrue(pump(lambda: self.win.np.disc.cover is not None))
        snap = Gtk.Snapshot()
        self.win.np.disc.do_snapshot(snap)
        node = snap.to_node()
        from gi.repository import Gsk
        # Texture-only means the rounded label clips were lost (GI struct lifetime bug).
        self.assertEqual(node.get_node_type(), Gsk.RenderNodeType.CONTAINER_NODE)
        self.assertGreaterEqual(node.get_n_children(), 4)


if __name__ == "__main__":
    unittest.main()
