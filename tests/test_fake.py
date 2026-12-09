"""Tests for vinyl_bar.fake.FakeSpotify."""

import unittest

from vinyl_bar import errors, models
from vinyl_bar.fake import FakeSpotify


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeDataTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.sp = FakeSpotify(clock=self.clock)

    def test_playlists_and_liked(self):
        page = self.sp.my_playlists(0, 50)
        self.assertGreaterEqual(len(page.items), 3)
        names = [p.name for p in page.items]
        self.assertEqual(names[:4], ["Late Night Drive", "Focus Flow", "Sunday Kitchen", "Rainy Window"])
        liked = self.sp.saved_tracks(0, 50)
        self.assertEqual(liked.total, 248)
        self.assertEqual(len(liked.items), 50)
        self.assertTrue(liked.has_next)
        last = self.sp.saved_tracks(200, 50)
        self.assertEqual(len(last.items), 48)
        self.assertFalse(last.has_next)

    def test_late_night_drive_matches_mockup(self):
        pl = self.sp.my_playlists(0, 50).items[0]
        self.assertEqual(pl.total_tracks, 32)
        items = self.sp.playlist_items(pl.id, 0, 50)
        self.assertEqual(items.total, 32)
        self.assertEqual(items.items[0].name, "Neon Overpass")
        self.assertEqual(items.items[1].name, "Paper Lanterns")
        total_ms = sum(t.duration_ms for t in items.items)
        self.assertEqual(round(total_ms / 60000), 114)  # 1 h 54 min

    def test_short_playlist_has_six_songs(self):
        # The owner's case: a short list (6 songs) must scroll to its end.
        pl = next(p for p in self.sp.my_playlists(0, 50).items if p.name == "Short Walk")
        self.assertEqual(pl.total_tracks, 6)
        items = self.sp.playlist_items(pl.id, 0, 50)
        self.assertEqual((items.total, len(items.items), items.has_next), (6, 6, False))

    def test_deterministic(self):
        a = FakeSpotify(clock=self.clock).saved_tracks(0, 50)
        b = FakeSpotify(clock=self.clock).saved_tracks(0, 50)
        self.assertEqual(a, b)

    def test_followed_playlist_forbidden(self):
        followed = [p for p in self.sp.my_playlists(0, 50).items if p.owner_name != "Aditya"]
        self.assertTrue(followed)
        with self.assertRaises(errors.Forbidden):
            self.sp.playlist_items(followed[0].id, 0, 50)

    def test_search_groups_and_limit(self):
        res = self.sp.search("lantern")
        self.assertIsInstance(res, models.SearchResults)
        self.assertEqual([t.name for t in res.tracks.items],
                         ["Paper Lanterns", "Lanterns on the Water", "Lantern Light"])
        self.assertEqual([a.name for a in res.albums.items], ["Lantern Season", "Lanterns"])
        self.assertEqual([a.name for a in res.artists.items], ["The Lantern Club"])
        self.assertTrue(res.playlists.items)
        big = self.sp.search("a", types=("track",), limit=50)
        self.assertLessEqual(len(big.tracks.items), 10)  # capped like the real API
        self.assertEqual(big.albums.items, ())

    def test_search_paging(self):
        p1 = self.sp.search("e", types=("track",), limit=10, offset=0)
        p2 = self.sp.search("e", types=("track",), limit=10, offset=10)
        self.assertTrue(p1.tracks.has_next)
        self.assertFalse({t.id for t in p1.tracks.items} & {t.id for t in p2.tracks.items})

    def test_artist_and_album(self):
        res = self.sp.search("Echo Harbor", types=("artist",))
        artist = res.artists.items[0]
        self.assertEqual(self.sp.artist(artist.id), artist)
        albums = self.sp.artist_albums(artist.id, 0, 20)
        self.assertIn("Lantern Season", [a.name for a in albums.items])
        album = albums.items[0]
        self.assertEqual(self.sp.album(album.id), album)
        tracks = self.sp.album_tracks(album.id, 0, 50)
        self.assertTrue(tracks.items)
        self.assertTrue(all(t.album == album for t in tracks.items))


class FakePlaybackTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.sp = FakeSpotify(clock=self.clock)

    def test_initial_state_matches_mockup(self):
        st = self.sp.playback_state()
        self.assertTrue(st.is_playing)
        self.assertEqual(st.track.name, "Paper Lanterns")
        self.assertEqual(st.track.artists[0].name, "Juniper Vale")
        self.assertEqual(st.track.album.name, "Low Tide Hours")
        self.assertEqual(st.track.duration_ms, 225000)
        self.assertEqual(st.progress_ms, 83000)
        self.assertTrue(st.shuffle)
        self.assertEqual(st.repeat, "off")
        self.assertEqual(st.device.name, "Vinyl")
        self.assertTrue(self.sp.library_contains([st.track.uri])[0])

    def test_progress_advances_only_while_playing(self):
        self.clock.t += 2
        self.assertEqual(self.sp.playback_state().progress_ms, 85000)
        self.sp.pause()
        self.clock.t += 5
        self.assertEqual(self.sp.playback_state().progress_ms, 85000)
        self.sp.resume()
        self.clock.t += 1
        self.assertEqual(self.sp.playback_state().progress_ms, 86000)

    def test_seek_shuffle_repeat_volume(self):
        self.sp.seek(10000)
        self.assertEqual(self.sp.playback_state().progress_ms, 10000)
        self.sp.set_shuffle(False)
        self.sp.set_repeat("track")
        self.sp.set_volume(40)
        st = self.sp.playback_state()
        self.assertFalse(st.shuffle)
        self.assertEqual(st.repeat, "track")
        self.assertEqual(st.device.volume_percent, 40)
        with self.assertRaises(ValueError):
            self.sp.set_repeat("all")

    def test_next_uses_queue(self):
        current, queue = self.sp.queue()
        self.assertEqual(current.name, "Paper Lanterns")
        self.assertEqual([t.name for t in queue[:3]], ["Glasshouse", "Northbound Static", "Salt & Cedar"])
        self.sp.next()
        self.assertEqual(self.sp.playback_state().track.name, "Glasshouse")
        self.assertEqual(self.sp.playback_state().progress_ms, 0)
        self.sp.previous()
        self.assertEqual(self.sp.playback_state().track.name, "Paper Lanterns")

    def test_add_to_queue_goes_first(self):
        t = self.sp.saved_tracks(0, 5).items[3]
        self.sp.add_to_queue(t.uri)
        self.assertEqual(self.sp.queue()[1][0].uri, t.uri)

    def test_play_context_with_offset(self):
        pl = self.sp.my_playlists(0, 50).items[1]
        items = self.sp.playlist_items(pl.id, 0, 50).items
        self.sp.play(context_uri=pl.uri, offset_uri=items[2].uri)
        st = self.sp.playback_state()
        self.assertEqual(st.track.uri, items[2].uri)
        self.assertEqual(st.context_uri, pl.uri)
        self.assertEqual(self.sp.queue()[1][0].uri, items[3].uri)

    def test_play_uris_alone(self):
        t = self.sp.search("Lantern Light", types=("track",)).tracks.items[0]
        self.sp.play(uris=[t.uri])
        st = self.sp.playback_state()
        self.assertEqual(st.track.uri, t.uri)
        self.assertIsNone(st.context_uri)

    def test_track_lookup(self):
        t = self.sp.saved_tracks(0, 5).items[2]
        self.assertEqual(self.sp.track(t.id), t)
        with self.assertRaises(errors.ApiError):
            self.sp.track("nope")

    def test_play_tracks_on_a_normal_player_uses_uris(self):
        t = self.sp.saved_tracks(0, 5).items[2]
        self.assertEqual(self.sp.play_tracks([t.uri], device_id=self.sp.find_device("Vinyl").id), "uris")
        self.assertIsNone(self.sp.playback_state().context_uri)

    def test_stock_spotifyd_refuses_uris_and_falls_back_to_album(self):
        from vinyl_bar import api

        sp = FakeSpotify(uris_restricted=True)
        t = sp.saved_tracks(0, 5).items[2]
        dev = sp.find_device("Vinyl").id
        with self.assertRaises(api.RestrictionViolated):
            sp.play(device_id=dev, uris=[t.uri])
        self.assertEqual(sp.play_tracks([t.uri], device_id=dev), "album")
        st = sp.playback_state()
        self.assertEqual((st.track.uri, st.context_uri), (t.uri, t.album.uri))
        self.assertTrue(sp.uris_blocked(dev))
        sp.play(device_id=dev, context_uri=t.album.uri)  # context plays still work

    def test_stock_spotifyd_list_from_liked_uses_liked_context(self):
        sp = FakeSpotify(uris_restricted=True)
        items = sp.saved_tracks(0, 10).items
        how = sp.play_tracks([x.uri for x in items[3:]], device_id=sp.find_device("Vinyl").id,
                             context_uri=sp.liked_context_uri())
        self.assertEqual(how, "context")
        st = sp.playback_state()
        self.assertEqual((st.track.uri, st.context_uri), (items[3].uri, sp.liked_context_uri()))

    def test_stock_spotifyd_from_env(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"VINYL_BAR_FAKE_STOCK_SPOTIFYD": "1"}):
            self.assertTrue(FakeSpotify().uris_restricted)
        with mock.patch.dict(os.environ, {"VINYL_BAR_FAKE_STOCK_SPOTIFYD": ""}):
            self.assertFalse(FakeSpotify().uris_restricted)

    def test_like_unlike(self):
        uri = self.sp.playback_state().track.uri
        self.sp.library_remove([uri])
        self.assertEqual(self.sp.library_contains([uri]), [False])
        self.sp.library_save([uri])
        self.assertEqual(self.sp.library_contains([uri]), [True])

    def test_devices_and_transfer(self):
        devs = self.sp.devices()
        self.assertEqual([d.name for d in devs], ["Vinyl", "Aditya's Phone", "Living Room"])
        phone = devs[1]
        self.sp.transfer(phone.id, play=True)
        self.assertEqual(self.sp.playback_state().device.name, "Aditya's Phone")
        self.assertEqual(self.sp.find_device("Vinyl").name, "Vinyl")
        with self.assertRaises(errors.DeviceNotFound):
            self.sp.find_device("Nope")

    def test_saved_albums_can_be_added_and_removed(self):
        album = self.sp.search("Lantern Season", types=("album",)).albums.items[0]
        self.sp.library_save([album.uri])
        self.assertEqual(self.sp.library_contains([album.uri]), [True])
        self.assertIn(album, self.sp.saved_albums(0, 50).items)
        self.sp.library_remove([album.uri])
        self.assertEqual(self.sp.library_contains([album.uri]), [False])

    def test_recently_played(self):
        self.assertEqual(len(self.sp.recently_played(limit=20)), 20)


class FakeErrorTest(unittest.TestCase):
    def test_fail_all(self):
        sp = FakeSpotify()
        sp.fail("*", errors.NotLoggedIn())
        with self.assertRaises(errors.NotLoggedIn):
            sp.playback_state()
        with self.assertRaises(errors.NotLoggedIn):
            sp.search("x")
        sp.clear_failures()
        sp.playback_state()

    def test_fail_one_method_n_times(self):
        sp = FakeSpotify()
        sp.fail("next", errors.RateLimited(12), times=1)
        with self.assertRaises(errors.RateLimited) as cm:
            sp.next()
        self.assertEqual(cm.exception.retry_after, 12)
        sp.next()  # second call works
        sp.playback_state()

    def test_calls_are_recorded(self):
        sp = FakeSpotify()
        sp.set_volume(30)
        self.assertEqual(sp.calls[-1], ("set_volume", (30,), {}))

    def test_nothing_playing(self):
        sp = FakeSpotify(scenario="idle")
        self.assertIsNone(sp.playback_state())

    def test_cover_png(self):
        from vinyl_bar import fake
        sp = FakeSpotify()
        url = sp.playback_state().track.album.images[0].url
        self.assertTrue(url.startswith("fake://cover/"))
        try:
            data = fake.render_cover(url, 64)
        except ImportError:
            self.skipTest("pycairo not installed")
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")


if __name__ == "__main__":
    unittest.main()
