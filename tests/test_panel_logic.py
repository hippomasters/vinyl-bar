import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from vinyl_bar import errors
from vinyl_bar.models import Image, PlaybackState, Track
from vinyl_bar.panel import logic
from vinyl_bar.panel.covers import CoverCache
from vinyl_bar.panel.tasks import Tasks


class FormatTest(unittest.TestCase):
    def test_time(self):
        self.assertEqual(logic.fmt_time(83000), "1:23")
        self.assertEqual(logic.fmt_time(0), "0:00")
        self.assertEqual(logic.fmt_time(-5), "0:00")
        self.assertEqual(logic.fmt_time(3723000), "1:02:03")

    def test_total(self):
        self.assertEqual(logic.fmt_total(6840000), "1 h 54 min")
        self.assertEqual(logic.fmt_total(45 * 60000 + 20000), "45 min")
        self.assertEqual(logic.fmt_total(2 * 3600000), "2 h")

    def test_count(self):
        self.assertEqual(logic.songs(1), "1 song")
        self.assertEqual(logic.songs(32), "32 songs")
        self.assertEqual(logic.songs(1248), "1,248 songs")


class ControlsTest(unittest.TestCase):
    def test_repeat_cycle(self):
        self.assertEqual(logic.next_repeat("off"), "context")
        self.assertEqual(logic.next_repeat("context"), "track")
        self.assertEqual(logic.next_repeat("track"), "off")

    def test_volume_step(self):
        self.assertEqual(logic.step_volume(72, +1), 77)
        self.assertEqual(logic.step_volume(98, +1), 100)
        self.assertEqual(logic.step_volume(3, -1), 0)

    def test_seek_by(self):
        self.assertEqual(logic.seek_by(5000, 225000, -10000), 0)
        self.assertEqual(logic.seek_by(220000, 225000, 10000), 225000)
        self.assertEqual(logic.seek_by(83000, 225000, 10000), 93000)

    def test_pick_image(self):
        imgs = (Image("a", 640, 640), Image("b", 300, 300), Image("c", 64, 64))
        self.assertEqual(logic.pick_image(imgs, 36), "c")
        self.assertEqual(logic.pick_image(imgs, 120), "b")
        self.assertEqual(logic.pick_image(imgs, 1000), "a")
        self.assertIsNone(logic.pick_image((), 36))
        self.assertEqual(logic.pick_image((Image("x"),), 36), "x")

    def test_open_url(self):
        self.assertEqual(logic.open_url("spotify:track:abc"), "https://open.spotify.com/track/abc")
        self.assertEqual(logic.open_url("spotify:user:me:collection"),
                         "https://open.spotify.com/collection/tracks")
        self.assertIsNone(logic.open_url(""))


def _tracks(n):
    return [Track(str(i), f"spotify:track:{i}", f"T{i}") for i in range(n)]


class QueueJumpTest(unittest.TestCase):
    def test_near_items_skip(self):
        self.assertEqual(logic.plan_queue_jump(_tracks(5), 0, None), ("skip", 1))
        self.assertEqual(logic.plan_queue_jump(_tracks(5), 3, None), ("skip", 4))

    def test_far_item_keeps_the_real_queue(self):
        q = _tracks(20)
        self.assertEqual(logic.plan_queue_jump(q, 12, "spotify:playlist:x"), ("skip", 13))
        self.assertEqual(logic.plan_queue_jump(q, 12, None), ("skip", 13))


class ErrorViewTest(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(logic.error_kind(errors.NotLoggedIn()), "login")
        self.assertEqual(logic.error_kind(errors.PlayerNotRunning()), "player-off")
        for e in (errors.NoConnection(), errors.RateLimited(3), errors.PremiumRequired(),
                  errors.DeviceNotFound(), errors.Forbidden(), errors.ApiError(500)):
            self.assertEqual(logic.error_kind(e), "line")

    def test_rate_limit_text_counts_down(self):
        e = errors.RateLimited(12)
        self.assertEqual(logic.error_text(e, elapsed=0), "Too many requests, try again in 12 s")
        self.assertEqual(logic.error_text(e, elapsed=5.2), "Too many requests, try again in 7 s")
        self.assertEqual(logic.error_text(e, elapsed=30), "Too many requests, try again now")

    def test_quota_text(self):
        e = errors.RateLimited(0, "Spotify app quota used up for today")
        self.assertEqual(logic.error_text(e, 0), "Spotify app quota used up for today")

    def test_plain(self):
        self.assertEqual(logic.error_text(errors.NoConnection(), 0), "No connection")


class ShortcutTest(unittest.TestCase):
    def test_space_and_arrows(self):
        self.assertEqual(logic.shortcut("space", ctrl=False, typing=False), "play-pause")
        self.assertIsNone(logic.shortcut("space", ctrl=False, typing=True))
        self.assertEqual(logic.shortcut("Right", ctrl=True, typing=False), "next")
        self.assertEqual(logic.shortcut("Left", ctrl=True, typing=True), "previous")
        self.assertEqual(logic.shortcut("Right", ctrl=False, typing=False), "seek-forward")
        self.assertIsNone(logic.shortcut("Left", ctrl=False, typing=True))

    def test_tabs_and_search(self):
        self.assertEqual(logic.shortcut("1", ctrl=True, typing=True), "tab-library")
        self.assertEqual(logic.shortcut("2", ctrl=True, typing=False), "tab-search")
        self.assertEqual(logic.shortcut("3", ctrl=True, typing=False), "tab-queue")
        self.assertEqual(logic.shortcut("f", ctrl=True, typing=False), "search")
        self.assertEqual(logic.shortcut("slash", ctrl=False, typing=False), "search")
        self.assertIsNone(logic.shortcut("slash", ctrl=False, typing=True))
        self.assertEqual(logic.shortcut("Escape", ctrl=False, typing=True), "back")


class StateTest(unittest.TestCase):
    def test_progress_estimate(self):
        t = Track("1", "spotify:track:1", "x", duration_ms=10000)
        st = PlaybackState(True, t, 2000)
        self.assertEqual(logic.progress_now(st, fetched_at=100.0, now=101.5), 3500)
        self.assertEqual(logic.progress_now(st, fetched_at=100.0, now=200), 10000)
        paused = PlaybackState(False, t, 2000)
        self.assertEqual(logic.progress_now(paused, fetched_at=100.0, now=150), 2000)


class CoverCacheTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.fetched = []

        def fetch(url):
            self.fetched.append(url)
            return b"x" * 400

        self.cache = CoverCache(self.dir, max_bytes=1000, fetch=fetch)

    def test_fetch_once(self):
        a = self.cache.get("http://img/1")
        b = self.cache.get("http://img/1")
        self.assertEqual(a, b)
        self.assertEqual(self.fetched, ["http://img/1"])
        self.assertEqual(a.read_bytes(), b"x" * 400)

    def test_prune_oldest_first(self):
        p1 = self.cache.get("http://img/1")
        os.utime(p1, (time.time() - 100, time.time() - 100))
        p2 = self.cache.get("http://img/2")
        os.utime(p2, (time.time() - 50, time.time() - 50))
        self.cache.get("http://img/1")  # use again: now newest
        self.cache.get("http://img/3")  # 3 x 400 > 1000: drop the oldest (2)
        self.assertTrue(p1.exists())
        self.assertFalse(p2.exists())

    def test_fetch_error_is_vinyl_error(self):
        def bad(url):
            raise errors.NoConnection()

        cache = CoverCache(self.dir, 1000, fetch=bad)
        with self.assertRaises(errors.NoConnection):
            cache.get("http://img/9")

    def test_close_prevents_a_late_download_from_recreating_cache(self):
        ready, release = threading.Event(), threading.Event()

        def slow(url):
            ready.set()
            release.wait(2)
            return b"x" * 100

        c = CoverCache(self.dir, 1000, fetch=slow)
        errors_seen = []

        def get():
            try:
                c.get("https://img/late")
            except errors.VinylBarError as e:
                errors_seen.append(e)

        t = threading.Thread(target=get)
        t.start()
        self.assertTrue(ready.wait(1))
        c.close()
        c.clear()
        release.set()
        t.join(2)
        self.assertTrue(errors_seen)
        self.assertEqual(c.size(), 0)

    def test_clear_and_size(self):
        self.cache.get("http://img/1")
        self.assertEqual(self.cache.size(), 400)
        self.cache.clear()
        self.assertEqual(self.cache.size(), 0)

    def test_fake_url(self):
        cache = CoverCache(self.dir, 10 ** 7)
        try:
            import cairo  # noqa: F401
        except ImportError:
            self.skipTest("pycairo not installed")
        path = cache.get("fake://cover/sunset/abc")
        self.assertEqual(path.read_bytes()[:4], b"\x89PNG")


class TasksTest(unittest.TestCase):
    def setUp(self):
        self.posted = []
        self.tasks = Tasks(post=lambda fn, *a: self.posted.append((fn, a)))

    def drain(self, timeout=2.0):
        end = time.time() + timeout
        while time.time() < end:
            while self.posted:
                fn, a = self.posted.pop(0)
                fn(*a)
            if self.tasks.idle():
                while self.posted:
                    fn, a = self.posted.pop(0)
                    fn(*a)
                return
            time.sleep(0.01)
        self.fail("tasks did not finish")

    def test_result_delivered_on_post(self):
        got = []
        self.tasks.run(lambda: 42, done=got.append)
        self.drain()
        self.assertEqual(got, [42])

    def test_error_delivered(self):
        got = []

        def boom():
            raise errors.NoConnection()

        self.tasks.run(boom, done=lambda r: got.append(("ok", r)), fail=lambda e: got.append(e))
        self.drain()
        self.assertIsInstance(got[0], errors.NoConnection)

    def test_unexpected_error_wrapped(self):
        got = []
        with patch("vinyl_bar.panel.tasks.traceback.print_exception") as logged:
            self.tasks.run(lambda: 1 / 0, fail=got.append)
            self.drain()
            logged.assert_called_once()
        self.assertIsInstance(got[0], errors.VinylBarError)

    def test_stale_result_dropped(self):
        got = []
        gate = threading.Event()

        def slow():
            gate.wait(2)
            return "old"

        self.tasks.run(slow, done=got.append, key="search")
        self.tasks.run(lambda: "new", done=got.append, key="search")
        gate.set()
        self.drain()
        self.assertEqual(got, ["new"])

    def test_shutdown_drops_queued_results_and_ignores_new_work(self):
        got = []
        self.tasks.run(lambda: 1, done=got.append)
        time.sleep(0.03)
        self.tasks.shutdown()
        self.tasks.run(lambda: 2, done=got.append)
        self.drain()
        self.assertEqual(got, [])

    def test_cancel(self):
        got = []
        self.tasks.run(lambda: 1, done=got.append, key="k")
        self.tasks.cancel("k")
        self.drain()
        self.assertEqual(got, [])


if __name__ == "__main__":
    unittest.main()
