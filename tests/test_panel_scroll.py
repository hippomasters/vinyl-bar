"""Scrolling in the panel lists: every row reachable, no compact/full loop.

The compact Now Playing strip gives the list about 200 px more room. A list
that only overflows by less than that used to loop: scroll -> compact -> the
list fits -> GTK clamps the scroll value to 0 -> full again -> ... The bottom
rows of a 5 to 8 song playlist could not be reached and the panel jittered.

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
    from vinyl_bar.models import Page
    from vinyl_bar.panel.backend import StubPlayer
    from vinyl_bar.panel.controller import Controller
    from vinyl_bar.panel.tasks import Tasks
    from vinyl_bar.panel.window import PanelWindow

LENGTHS = range(1, 13)  # 5..8 songs looped before the fix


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
class PanelScrollTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(application_id="io.github.hippomasters.VinylBar.ScrollTests")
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
        self.tasks = Tasks(GLib.idle_add)
        self.covers = Tasks(GLib.idle_add)
        self.settings = settings.Settings()
        self.ctl = Controller(self.api, StubPlayer(True), self.settings, self.tasks)
        self.win = PanelWindow(self.app, self.ctl, self.tasks, self.covers,
                               self.settings, None, None)
        self.win.present()
        self.ctl.start()
        self.assertTrue(pump(lambda: self.ctl.state is not None and self.ctl.liked is not None))
        self.assertTrue(pump(lambda: bool(self.win.playlists)))
        self.switches = 0
        self.win.head.connect("notify::visible-child-name", self._switched)

    def _switched(self, *_):
        self.switches += 1

    def tearDown(self):
        self.ctl.stop()
        self.win.destroy()
        pump(lambda: self.tasks.idle() and self.covers.idle())
        self.tasks.shutdown()
        self.covers.shutdown()
        self.env.stop()
        self.temp.cleanup()

    # ------------------------------------------------------------ helpers
    def _settle(self):
        pump(lambda: self.tasks.idle() and self.covers.idle())
        pump(timeout=0.3)

    def _open_playlist(self, n):
        pl = self.win.playlists[0]
        if not hasattr(self, "_songs"):
            self._songs = self.api.playlist_items(pl.id, 0, 50).items
        songs = self._songs[:n]
        self.api.playlist_items = lambda _id, offset=0, limit=50: Page(
            tuple(songs[offset:offset + limit]), n, offset, limit, False)
        self.win.open_playlist(pl)
        page = self.win.navs["library"].top()
        self.assertTrue(pump(lambda: len(page.tracks) == n))
        self._settle()
        return page

    @staticmethod
    def _rows(page):
        rows, stack = [], [page.body]
        while stack:  # depth-first, in order
            w = stack.pop(0)
            if isinstance(w, Gtk.ListBoxRow):
                rows.append(w)
                continue
            kids, c = [], w.get_first_child()
            while c is not None:
                kids.append(c)
                c = c.get_next_sibling()
            stack[0:0] = kids
        return [r for r in rows if r.get_visible()]

    def _visible(self, page, row):
        ok, b = row.compute_bounds(page.scroller)
        self.assertTrue(ok)
        top, bottom = b.get_y(), b.get_y() + b.get_height()
        return top >= -0.5 and bottom <= page.scroller.get_height() + 0.5

    def _wheel_to_end(self, page, step=40, ticks=30):
        """Scroll down like a mouse wheel: small steps, each one handled."""
        adj = page.scroller.get_vadjustment()
        for _ in range(ticks):
            adj.set_value(adj.get_value() + step)
            pump(timeout=0.02)
        self._settle()
        return adj

    def _assert_end_reachable(self, page, what):
        adj = self._wheel_to_end(page)
        last = self._rows(page)[-1]
        mode = self.win.head.get_visible_child_name()
        self.assertTrue(self._visible(page, last),
                        f"{what}: last row hidden (value {adj.get_value()}, "
                        f"max {adj.get_upper() - adj.get_page_size()}, {mode})")
        self.assertAlmostEqual(adj.get_value(), adj.get_upper() - adj.get_page_size(), delta=1,
                               msg=f"{what}: not at the end ({mode})")
        # Stable: nothing moves any more once the user stops scrolling.
        value, switches = adj.get_value(), self.switches
        pump(timeout=0.3)
        self.assertEqual((adj.get_value(), self.switches), (value, switches), what)
        self.assertLessEqual(self.switches, 1, f"{what}: Now Playing switched {self.switches} times")
        return adj

    # ------------------------------------------------------------ tests
    def test_every_playlist_length_scrolls_to_the_last_song(self):
        for n in LENGTHS:
            with self.subTest(songs=n):
                self.switches = 0
                page = self._open_playlist(n)
                self._assert_end_reachable(page, f"{n} songs")
                self.win.back()
                self._settle()

    def test_fake_six_song_playlist(self):
        pl = next(p for p in self.win.playlists if p.name == "Short Walk")
        self.win.open_playlist(pl)
        page = self.win.navs["library"].top()
        self.assertTrue(pump(lambda: len(page.tracks) == 6))
        self._settle()
        self._assert_end_reachable(page, "Short Walk")

    def test_long_list_compacts_and_expands_once(self):
        page = self._open_playlist(32)
        adj = self._assert_end_reachable(page, "32 songs")
        self.assertEqual(self.win.head.get_visible_child_name(), "compact")
        self.assertEqual(self.switches, 1)
        # Back to the top by the user: full Now Playing again, and it stays.
        for _ in range(60):
            adj.set_value(adj.get_value() - 40)
            pump(timeout=0.02)
        self._settle()
        self.assertEqual(adj.get_value(), 0)
        self.assertEqual(self.win.head.get_visible_child_name(), "full")
        self.assertEqual(self.switches, 2)

    def test_compact_list_shrinking_to_fit_does_not_loop(self):
        page = self._open_playlist(32)
        self._wheel_to_end(page)
        self.assertEqual(self.win.head.get_visible_child_name(), "compact")
        while len(self._rows(page)) > 6:  # the list gets short while compact
            page.list.remove(self._rows(page)[-1])
        self._settle()
        self.assertLessEqual(self.switches, 2)
        self.switches = 0
        self._assert_end_reachable(page, "shrunk list")

    def test_keyboard_reaches_the_last_song(self):
        for n in (6, 8, 32):
            with self.subTest(songs=n):
                page = self._open_playlist(n)
                rows = self._rows(page)
                rows[0].grab_focus()
                pump(timeout=0.1)
                for _ in range(2 * n):  # Down, until the last song
                    if self.win.get_focus() is rows[-1]:
                        break
                    page.list.emit("move-cursor", Gtk.MovementStep.DISPLAY_LINES, 1, False, False)
                    pump(timeout=0.03)
                self._settle()
                self.assertIs(self.win.get_focus(), rows[-1])
                self.assertTrue(self._visible(page, rows[-1]), f"{n}: last row hidden")
                rows[0].grab_focus()
                self._settle()
                page.list.emit("move-cursor", Gtk.MovementStep.PAGES, 1, False, False)  # PageDown
                self._settle()
                focus = self.win.get_focus()
                self.assertIn(focus, rows)
                self.assertTrue(self._visible(page, focus), f"{n}: PageDown row hidden")
                page.list.emit("move-cursor", Gtk.MovementStep.BUFFER_ENDS, 1, False, False)  # End
                self._settle()
                self.assertIs(self.win.get_focus(), rows[-1])
                self.assertTrue(self._visible(page, rows[-1]), f"{n}: End row hidden")
                # 32: compact going down, full at the top, compact again; never more.
                self.assertLessEqual(self.switches, 3 if n == 32 else 0)
                self.win.back()
                self._settle()
                self.switches = 0

    def test_search_results_scroll_to_the_end(self):
        self.win.show_tab("search")
        root = self.win.navs["search"].top()
        root.text.set_text("lantern")
        self.assertTrue(pump(lambda: len(self._rows(root)) > 3))
        self._settle()
        self._rows(root)[0].grab_focus()  # out of the field, like a click on a row
        self._settle()
        self.switches = 0
        self._assert_end_reachable(root, "search")

    def test_queue_every_length_scrolls_to_the_end(self):
        current = self.ctl.state.track
        songs = self.api.saved_tracks(0, 50).items
        for n in (0, 4, 5, 6, 7, 8, 20):
            with self.subTest(next_up=n):
                self.ctl.client.queue = lambda n=n: (current, list(songs[:n]))
                self.win.show_tab("queue")
                page = self.win.navs["queue"].top() if "queue" in self.win.navs \
                    else self.win.content.get_child_by_name("queue")
                page.refresh()
                self.assertTrue(pump(lambda p=page, k=n + 1: len(self._rows(p)) == k))
                self._settle()
                self.switches = 0
                adj = self._assert_end_reachable(page, f"queue {n}")
                adj.set_value(0)
                self._settle()
                self.win.show_tab("library")
                self._settle()

    def test_artist_page_every_length_scrolls_to_the_end(self):
        liked = [t for o in range(0, 250, 50) for t in self.api.saved_tracks(o, 50).items]
        albums = tuple({t.album.id: t.album for t in liked}.values())
        self.assertTrue(len(albums) >= 12, len(albums))
        artist = albums[0].artists[0]
        for n in (3, 5, 6, 7, 8, 12):
            with self.subTest(albums=n):
                self.ctl.client.artist_albums = lambda _id, offset=0, limit=20, n=n: Page(
                    albums[offset:min(n, offset + limit)], n, offset, limit, offset + limit < n)
                self.win.open_artist(artist)
                page = self.win.navs["library"].top()
                self.assertTrue(pump(lambda p=page, k=n: len(self._rows(p)) == k))
                self._settle()
                self.switches = 0
                self._assert_end_reachable(page, f"artist {n}")
                self.win.back()
                self._settle()

    def test_row_heights_do_not_change_when_covers_load(self):
        page = self._open_playlist(12)
        rows = self._rows(page)
        heights = [r.get_height() for r in rows]
        self.assertEqual(len(set(heights)), 1, heights)
        width = rows[0].get_width()
        pic = rows[0].get_child().get_first_child().pic
        self.assertIsNotNone(pic.get_paintable(), "the fake cover did not load")
        loaded = rows[0].measure(Gtk.Orientation.VERTICAL, width)[:2]
        pic.set_paintable(None)  # as before the cover arrives
        self.assertEqual(rows[0].measure(Gtk.Orientation.VERTICAL, width)[:2], loaded)


if __name__ == "__main__":
    unittest.main()
