"""Tests for vinyl_bar.api. HTTP is faked at the requests.Session level."""

from __future__ import annotations

import json
import unittest
import urllib.parse

import requests

from vinyl_bar import api, errors, models
from vinyl_bar.settings import Settings

BASE = "https://api.spotify.com/v1"


def make_response(status: int, body=None, headers: dict | None = None) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status
    resp.headers.update(headers or {})
    if body is None:
        resp._content = b""
    elif isinstance(body, (bytes, str)):
        resp._content = body.encode() if isinstance(body, str) else body
    else:
        resp._content = json.dumps(body).encode()
        resp.headers.setdefault("Content-Type", "application/json")
    return resp


class FakeHTTP(requests.Session):
    def __init__(self, responses=()):
        super().__init__()
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError(f"unexpected request {method} {url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeSession:
    def __init__(self, http):
        self.http = http
        self.token = "tok-1"
        self.refreshes = 0

    def access_token(self):
        return self.token

    def refresh(self):
        self.refreshes += 1
        self.token = f"tok-{self.refreshes + 1}"


# ----------------------------------------------------------------- sample JSON

ARTIST = {"id": "ar1", "uri": "spotify:artist:ar1", "name": "Artist One", "type": "artist"}
IMAGES = [{"url": "https://i/640", "width": 640, "height": 640}, {"url": "https://i/64", "width": 64, "height": 64}]
ALBUM = {
    "id": "al1",
    "uri": "spotify:album:al1",
    "name": "Album One",
    "artists": [ARTIST],
    "images": IMAGES,
    "release_date": "2020-01-02",
    "type": "album",
}


def track(n=1, album=ALBUM):
    t = {
        "id": f"t{n}",
        "uri": f"spotify:track:t{n}",
        "name": f"Song {n}",
        "artists": [ARTIST],
        "duration_ms": 200000 + n,
        "explicit": n % 2 == 0,
        "type": "track",
    }
    if album is not None:
        t["album"] = album
    return t


DEVICE_VINYL = {"id": "dv", "name": "Vinyl", "type": "Computer", "is_active": False, "volume_percent": 40}
DEVICE_PHONE = {"id": "dp", "name": "Phone", "type": "Smartphone", "is_active": True, "volume_percent": None}


def paging(items, total=None, offset=0, limit=20, nxt=None):
    return {
        "items": items,
        "total": len(items) if total is None else total,
        "offset": offset,
        "limit": limit,
        "next": nxt,
    }


class Base(unittest.TestCase):
    def client(self, *responses):
        self.http = FakeHTTP(responses)
        self.session = FakeSession(self.http)
        return api.SpotifyClient(self.session)

    def call(self, i=0):
        method, url, kw = self.http.calls[i]
        parts = urllib.parse.urlsplit(url)
        path = parts.path[len("/v1"):] if parts.path.startswith("/v1") else parts.path
        params = dict(kw.get("params") or {})
        params.update(dict(urllib.parse.parse_qsl(parts.query)))
        return method, path, params, kw


# ----------------------------------------------------------------- transport


class TransportTests(Base):
    def test_wrong_json_root_is_api_error_not_attribute_error(self):
        for body in (["unexpected"], "42", '"unexpected"'):
            with self.subTest(body=body):
                c = self.client(make_response(200, body))
                with self.assertRaises(errors.ApiError):
                    c.devices()

    def test_wrong_nested_shapes_are_api_errors(self):
        cases = (("album", ("al1",), ALBUM | {"images": 42}),
                 ("album", ("al1",), ALBUM | {"artists": 42}),
                 ("my_playlists", (), paging([{"id": "p", "owner": [1]}])),
                 ("saved_tracks", (), {"items": 42}),
                 ("devices", (), {"devices": 42}),
                 ("queue", (), {"queue": 42}),
                 ("recently_played", (), {"items": 42}))
        for method, args, body in cases:
            with self.subTest(method=method, body=body):
                c = self.client(make_response(200, body))
                with self.assertRaises(errors.ApiError):
                    getattr(c, method)(*args)

    def test_library_contains_rejects_non_boolean_values(self):
        c = self.client(make_response(200, ["false"]))
        with self.assertRaises(errors.ApiError):
            c.library_contains(["spotify:track:t1"])

    def test_sends_bearer_and_timeout(self):
        c = self.client(make_response(200, {"devices": []}))
        c.devices()
        method, url, kw = self.http.calls[0]
        self.assertEqual(method, "GET")
        self.assertEqual(url, BASE + "/me/player/devices")
        self.assertEqual(kw["headers"]["Authorization"], "Bearer tok-1")
        self.assertTrue(0 < kw["timeout"] <= 15)

    def test_401_refreshes_once_and_retries(self):
        c = self.client(make_response(401, {"error": {"status": 401, "message": "expired"}}),
                        make_response(200, {"devices": []}))
        self.assertEqual(c.devices(), [])
        self.assertEqual(self.session.refreshes, 1)
        self.assertEqual(self.http.calls[1][2]["headers"]["Authorization"], "Bearer tok-2")

    def test_401_twice_is_not_logged_in(self):
        c = self.client(make_response(401, {}), make_response(401, {}))
        with self.assertRaises(errors.NotLoggedIn):
            c.devices()
        self.assertEqual(len(self.http.calls), 2)

    def test_403_premium_required(self):
        body = {"error": {"status": 403, "message": "Player command failed: Premium required",
                          "reason": "PREMIUM_REQUIRED"}}
        c = self.client(make_response(403, body))
        with self.assertRaises(errors.PremiumRequired):
            c.pause()

    def test_403_other_is_forbidden(self):
        c = self.client(make_response(403, {"error": {"status": 403, "message": "Forbidden"}}))
        with self.assertRaises(errors.Forbidden):
            c.playlist_items("p1")

    def test_404_on_player_is_device_not_found(self):
        body = {"error": {"status": 404, "message": "Player command failed: No active device found",
                          "reason": "NO_ACTIVE_DEVICE"}}
        c = self.client(make_response(404, body))
        with self.assertRaises(errors.DeviceNotFound):
            c.next()

    def test_404_elsewhere_is_api_error(self):
        c = self.client(make_response(404, {"error": {"status": 404, "message": "Not found"}}))
        with self.assertRaises(errors.ApiError) as cm:
            c.album("nope")
        self.assertEqual(cm.exception.status, 404)

    def test_429_rate_limited(self):
        c = self.client(make_response(429, "", {"Retry-After": "12"}))
        with self.assertRaises(errors.RateLimited) as cm:
            c.devices()
        self.assertEqual(cm.exception.retry_after, 12)

    def test_429_quota_exceeded_has_own_message(self):
        body = {"error": {"status": 429, "message": "Quota exceeded", "reason": "QUOTA_EXCEEDED"}}
        c = self.client(make_response(429, body, {"Retry-After": "3600"}))
        with self.assertRaises(errors.RateLimited) as cm:
            c.devices()
        self.assertEqual(cm.exception.retry_after, 3600)
        self.assertIn("limit", cm.exception.user_message.lower())

    def test_429_without_header(self):
        c = self.client(make_response(429, ""))
        with self.assertRaises(errors.RateLimited) as cm:
            c.devices()
        self.assertGreaterEqual(cm.exception.retry_after, 1)

    def test_connection_error_and_timeout(self):
        for exc in (requests.ConnectionError("x"), requests.Timeout("x"), requests.exceptions.SSLError("x")):
            with self.subTest(exc=type(exc).__name__):
                c = self.client(exc)
                with self.assertRaises(errors.NoConnection):
                    c.devices()

    def test_server_error_is_api_error(self):
        c = self.client(make_response(502, "bad gateway"), make_response(502, "bad gateway"))
        c._sleep = lambda s: None
        with self.assertRaises(errors.ApiError) as cm:
            c.devices()
        self.assertEqual(cm.exception.status, 502)

    def test_bad_json_is_api_error(self):
        c = self.client(make_response(200, "not json"))
        with self.assertRaises(errors.ApiError):
            c.devices()

    def test_session_errors_pass_through(self):
        class Broken:
            http = FakeHTTP()

            def access_token(self):
                raise errors.NotLoggedIn()

        with self.assertRaises(errors.NotLoggedIn):
            api.SpotifyClient(Broken()).devices()

    def test_session_provider_callable_is_lazy_and_retried(self):
        calls = []
        http = FakeHTTP([make_response(200, {"devices": []})])

        def provider():
            calls.append(1)
            if len(calls) == 1:
                raise errors.NotLoggedIn()
            return FakeSession(http)

        c = api.SpotifyClient(provider)
        self.assertEqual(calls, [])
        with self.assertRaises(errors.NotLoggedIn):
            c.devices()
        self.assertEqual(c.devices(), [])
        self.assertEqual(len(calls), 2)


# ----------------------------------------------------------------- reads


class ReadTests(Base):
    def test_playback_state_none_on_204(self):
        c = self.client(make_response(204))
        self.assertIsNone(c.playback_state())

    def test_playback_state_maps(self):
        body = {
            "device": DEVICE_VINYL | {"is_active": True},
            "shuffle_state": True,
            "repeat_state": "context",
            "progress_ms": 1234,
            "is_playing": True,
            "item": track(1),
            "context": {"uri": "spotify:playlist:p1", "type": "playlist"},
            "currently_playing_type": "track",
        }
        c = self.client(make_response(200, body))
        st = c.playback_state()
        self.assertEqual(
            st,
            models.PlaybackState(
                is_playing=True,
                track=models.Track(
                    id="t1",
                    uri="spotify:track:t1",
                    name="Song 1",
                    artists=(models.Artist("ar1", "spotify:artist:ar1", "Artist One"),),
                    album=models.Album(
                        id="al1",
                        uri="spotify:album:al1",
                        name="Album One",
                        artists=(models.Artist("ar1", "spotify:artist:ar1", "Artist One"),),
                        images=(models.Image("https://i/640", 640, 640), models.Image("https://i/64", 64, 64)),
                        release_date="2020-01-02",
                    ),
                    duration_ms=200001,
                    explicit=False,
                ),
                progress_ms=1234,
                shuffle=True,
                repeat="context",
                device=models.Device("dv", "Vinyl", "Computer", True, 40),
                context_uri="spotify:playlist:p1",
            ),
        )

    def test_playback_state_with_episode_has_no_track(self):
        body = {"is_playing": False, "item": {"type": "episode", "id": "e", "uri": "spotify:episode:e", "name": "Ep"},
                "progress_ms": None, "device": None, "context": None, "repeat_state": "weird"}
        st = self.client(make_response(200, body)).playback_state()
        self.assertIsNone(st.track)
        self.assertEqual(st.progress_ms, 0)
        self.assertEqual(st.repeat, "off")
        self.assertIsNone(st.context_uri)

    def test_devices_and_find_device(self):
        c = self.client(make_response(200, {"devices": [DEVICE_PHONE, DEVICE_VINYL]}),
                        make_response(200, {"devices": [DEVICE_PHONE, DEVICE_VINYL]}),
                        make_response(200, {"devices": [DEVICE_PHONE]}))
        self.assertEqual([d.name for d in c.devices()], ["Phone", "Vinyl"])
        self.assertEqual(c.find_device("vinyl").id, "dv")
        with self.assertRaises(errors.DeviceNotFound):
            c.find_device("Vinyl")

    def test_device_without_id_is_skipped(self):
        c = self.client(make_response(200, {"devices": [DEVICE_VINYL | {"id": None}]}))
        self.assertEqual(c.devices(), [])

    def test_queue(self):
        c = self.client(make_response(200, {"currently_playing": track(1), "queue": [track(2), None, {"type": "episode"}, track(3)]}))
        current, nxt = c.queue()
        self.assertEqual(current.id, "t1")
        self.assertEqual([t.id for t in nxt], ["t2", "t3"])

    def test_queue_empty(self):
        c = self.client(make_response(200, {"currently_playing": None, "queue": []}))
        self.assertEqual(c.queue(), (None, []))

    def test_recently_played(self):
        c = self.client(make_response(200, {"items": [{"track": track(1), "played_at": "x"}, {"track": track(2)}], "next": None}))
        self.assertEqual([t.id for t in c.recently_played(limit=99)], ["t1", "t2"])
        _, path, params, _ = self.call()
        self.assertEqual(path, "/me/player/recently-played")
        self.assertEqual(params["limit"], 50)

    def test_saved_tracks_page(self):
        body = paging([{"added_at": "x", "track": track(1)}, {"added_at": "y", "track": track(2)}],
                      total=120, offset=50, limit=50, nxt=BASE + "/me/tracks?offset=100")
        c = self.client(make_response(200, body))
        page = c.saved_tracks(offset=50, limit=50)
        self.assertEqual(page.total, 120)
        self.assertEqual(page.offset, 50)
        self.assertEqual(page.limit, 50)
        self.assertTrue(page.has_next)
        self.assertEqual([t.id for t in page.items], ["t1", "t2"])
        _, path, params, _ = self.call()
        self.assertEqual((path, params["offset"], params["limit"]), ("/me/tracks", 50, 50))

    def test_limits_are_clamped(self):
        c = self.client(make_response(200, paging([])), make_response(200, paging([])))
        c.saved_tracks(offset=-5, limit=500)
        c.artist_albums("ar1", 0, 50)
        _, _, p0, _ = self.call(0)
        _, _, p1, _ = self.call(1)
        self.assertEqual((p0["offset"], p0["limit"]), (0, 50))
        self.assertEqual(p1["limit"], 10)

    def test_saved_albums(self):
        c = self.client(make_response(200, paging([{"added_at": "x", "album": ALBUM}])))
        page = c.saved_albums(0, 20)
        self.assertEqual(page.items[0].name, "Album One")
        self.assertFalse(page.has_next)
        self.assertEqual(self.call()[1], "/me/albums")

    def test_my_playlists_new_and_old_field_names(self):
        new = {"id": "p1", "uri": "spotify:playlist:p1", "name": "Mine", "owner": {"display_name": "Aditya", "id": "u"},
               "images": IMAGES, "items": {"total": 12, "href": "x"}}
        old = {"id": "p2", "uri": "spotify:playlist:p2", "name": "Old", "owner": {"id": "u2"},
               "images": None, "tracks": {"total": 3}}
        c = self.client(make_response(200, paging([new, None, old])))
        page = c.my_playlists(0, 20)
        self.assertEqual(page.items[0], models.Playlist("p1", "spotify:playlist:p1", "Mine", "Aditya",
                                                         (models.Image("https://i/640", 640, 640), models.Image("https://i/64", 64, 64)), 12))
        self.assertEqual(page.items[1].owner_name, "u2")
        self.assertEqual(page.items[1].total_tracks, 3)
        self.assertEqual(page.items[1].images, ())

    def test_playlist_items_new_shape_skips_non_tracks(self):
        body = paging([{"item": track(1)}, {"item": {"type": "episode", "id": "e"}}, {"item": None},
                       {"track": track(2)}, {"item": track(3) | {"id": None, "is_local": True}}], total=5)
        c = self.client(make_response(200, body))
        page = c.playlist_items("p1", 0, 50)
        self.assertEqual([t.id for t in page.items], ["t1", "t2"])
        self.assertEqual(page.total, 5)
        self.assertEqual(self.call()[1], "/playlists/p1/items")

    def test_playlist_items_forbidden_message(self):
        c = self.client(make_response(403, {"error": {"status": 403, "message": "Forbidden"}}))
        with self.assertRaises(errors.Forbidden) as cm:
            c.playlist_items("p1")
        self.assertIn("own", cm.exception.user_message)

    def test_album_and_album_tracks(self):
        c = self.client(make_response(200, ALBUM | {"tracks": paging([track(1, album=None)])}),
                        make_response(200, paging([track(1, album=None), track(2, album=None)], total=2)))
        al = c.album("al1")
        self.assertEqual(al.id, "al1")
        page = c.album_tracks("al1", 0, 50)
        self.assertEqual([t.id for t in page.items], ["t1", "t2"])
        self.assertIsNone(page.items[0].album)
        self.assertEqual(self.call(1)[1], "/albums/al1/tracks")

    def test_artist_and_albums(self):
        c = self.client(make_response(200, ARTIST | {"images": IMAGES}), make_response(200, paging([ALBUM], limit=10)))
        self.assertEqual(c.artist("ar1"), models.Artist("ar1", "spotify:artist:ar1", "Artist One"))
        page = c.artist_albums("ar1", 0, 10)
        self.assertEqual(page.items[0].id, "al1")
        _, path, params, _ = self.call(1)
        self.assertEqual(path, "/artists/ar1/albums")
        self.assertEqual(params["include_groups"], "album,single")

    def test_ids_are_url_quoted(self):
        c = self.client(make_response(200, ALBUM))
        c.album("a/b?c")
        self.assertIn("/albums/a%2Fb%3Fc", self.http.calls[0][1])

    def test_search(self):
        body = {
            "tracks": paging([track(1)], total=100, limit=5, nxt="n"),
            "albums": paging([ALBUM, None], limit=5),
            "artists": paging([ARTIST], limit=5),
            "playlists": paging([None, {"id": "p", "uri": "spotify:playlist:p", "name": "PL",
                                        "owner": {"display_name": "X"}, "images": [], "items": {"total": 1}}], limit=5),
        }
        c = self.client(make_response(200, body))
        res = c.search("hello world")
        self.assertIsInstance(res, models.SearchResults)
        self.assertEqual(res.tracks.items[0].id, "t1")
        self.assertTrue(res.tracks.has_next)
        self.assertEqual(len(res.albums.items), 1)
        self.assertEqual(res.artists.items[0].name, "Artist One")
        self.assertEqual(res.playlists.items[0].name, "PL")
        _, path, params, _ = self.call()
        self.assertEqual(path, "/search")
        self.assertEqual(params["q"], "hello world")
        self.assertEqual(params["type"], "track,album,artist,playlist")
        self.assertEqual(params["limit"], 5)

    def test_search_limit_capped_at_10_and_types(self):
        c = self.client(make_response(200, {"tracks": paging([])}))
        res = c.search("x", types=("track",), limit=20, offset=10)
        _, _, params, _ = self.call()
        self.assertEqual((params["limit"], params["offset"], params["type"]), (10, 10, "track"))
        self.assertEqual(res.albums, models.Page())

    def test_search_empty_query_makes_no_request(self):
        c = self.client()
        self.assertEqual(c.search("   "), models.SearchResults())

    def test_search_bad_type(self):
        c = self.client()
        with self.assertRaises(ValueError):
            c.search("x", types=("show",))

    def test_library_contains_chunks_by_40(self):
        uris = [f"spotify:track:{i}" for i in range(45)]
        c = self.client(make_response(200, [True] * 40), make_response(200, [False] * 5))
        res = c.library_contains(uris)
        self.assertEqual(res, [True] * 40 + [False] * 5)
        _, path, params, _ = self.call(0)
        self.assertEqual(path, "/me/library/contains")
        self.assertEqual(params["uris"], ",".join(uris[:40]))
        self.assertEqual(self.call(1)[2]["uris"], ",".join(uris[40:]))

    def test_library_contains_empty(self):
        self.assertEqual(self.client().library_contains([]), [])


# ----------------------------------------------------------------- pagination


class PaginationTests(Base):
    def test_iter_pages_follows_has_next(self):
        c = self.client(
            make_response(200, paging([{"track": track(1)}, {"track": track(2)}], total=3, offset=0, limit=2, nxt="n")),
            make_response(200, paging([{"track": track(3)}], total=3, offset=2, limit=2)),
        )
        got = list(api.iter_all(c.saved_tracks, limit=2))
        self.assertEqual([t.id for t in got], ["t1", "t2", "t3"])
        self.assertEqual(self.call(1)[2]["offset"], 2)

    def test_iter_all_with_args_and_max_items(self):
        c = self.client(make_response(200, paging([track(1), track(2)], total=10, limit=2, nxt="n")))
        got = list(api.iter_all(c.album_tracks, "al1", limit=2, max_items=2))
        self.assertEqual(len(got), 2)
        self.assertEqual(len(self.http.calls), 1)


# ----------------------------------------------------------------- writes


class WriteTests(Base):
    def ok(self):
        return make_response(204)

    def test_transfer(self):
        c = self.client(self.ok())
        c.transfer("dv", play=True)
        method, path, _, kw = self.call()
        self.assertEqual((method, path), ("PUT", "/me/player"))
        self.assertEqual(kw["json"], {"device_ids": ["dv"], "play": True})

    def test_play_uris(self):
        c = self.client(self.ok())
        c.play(device_id="dv", uris=["spotify:track:t1"])
        method, path, params, kw = self.call()
        self.assertEqual((method, path, params["device_id"]), ("PUT", "/me/player/play", "dv"))
        self.assertEqual(kw["json"], {"uris": ["spotify:track:t1"], "position_ms": 0})

    def test_play_context_with_offset_uri(self):
        c = self.client(self.ok())
        c.play(context_uri="spotify:album:al1", offset_uri="spotify:track:t2", position_ms=5)
        _, _, params, kw = self.call()
        self.assertNotIn("device_id", params)
        self.assertEqual(kw["json"], {"context_uri": "spotify:album:al1",
                                      "offset": {"uri": "spotify:track:t2"}, "position_ms": 5})

    def test_play_context_with_offset_position(self):
        c = self.client(self.ok())
        c.play(context_uri="spotify:playlist:p", offset_position=3)
        self.assertEqual(self.call()[3]["json"]["offset"], {"position": 3})

    def test_play_without_target_resumes_without_body(self):
        c = self.client(self.ok())
        c.play(device_id="dv")
        _, _, params, kw = self.call()
        self.assertEqual(params["device_id"], "dv")
        self.assertIsNone(kw.get("json"))

    def test_play_rejects_both_context_and_uris(self):
        with self.assertRaises(ValueError):
            self.client().play(context_uri="spotify:album:a", uris=["spotify:track:t"])

    def test_simple_commands(self):
        cases = [
            (lambda c: c.pause(), "PUT", "/me/player/pause", {}),
            (lambda c: c.resume(), "PUT", "/me/player/play", {}),
            (lambda c: c.next(), "POST", "/me/player/next", {}),
            (lambda c: c.previous(), "POST", "/me/player/previous", {}),
            (lambda c: c.seek(-5), "PUT", "/me/player/seek", {"position_ms": 0}),
            (lambda c: c.seek(61000), "PUT", "/me/player/seek", {"position_ms": 61000}),
            (lambda c: c.set_shuffle(True), "PUT", "/me/player/shuffle", {"state": "true"}),
            (lambda c: c.set_shuffle(False), "PUT", "/me/player/shuffle", {"state": "false"}),
            (lambda c: c.set_repeat("track"), "PUT", "/me/player/repeat", {"state": "track"}),
            (lambda c: c.set_volume(105), "PUT", "/me/player/volume", {"volume_percent": 100}),
            (lambda c: c.set_volume(-3), "PUT", "/me/player/volume", {"volume_percent": 0}),
            (lambda c: c.set_volume(40, device_id="dv"), "PUT", "/me/player/volume",
             {"volume_percent": 40, "device_id": "dv"}),
            (lambda c: c.next(device_id="dv"), "POST", "/me/player/next", {"device_id": "dv"}),
            (lambda c: c.add_to_queue("spotify:track:t1"), "POST", "/me/player/queue", {"uri": "spotify:track:t1"}),
        ]
        for fn, method, path, params in cases:
            with self.subTest(path=path, params=params):
                c = self.client(self.ok())
                fn(c)
                m, p, prm, _ = self.call()
                self.assertEqual((m, p), (method, path))
                self.assertEqual({k: str(v) for k, v in prm.items()}, {k: str(v) for k, v in params.items()})

    def test_bad_repeat_mode(self):
        with self.assertRaises(ValueError):
            self.client().set_repeat("all")

    def test_command_200_with_body_is_ok(self):
        c = self.client(make_response(200, "spotify returned text"))
        c.next()

    def test_library_save_and_remove_chunked(self):
        uris = [f"spotify:track:{i}" for i in range(41)]
        c = self.client(make_response(200, ""), make_response(200, ""), make_response(200, ""))
        c.library_save(uris)
        c.library_remove(["spotify:album:al1"])
        self.assertEqual(self.call(0)[:2], ("PUT", "/me/library"))
        self.assertEqual(self.call(0)[2]["uris"], ",".join(uris[:40]))
        self.assertEqual(self.call(1)[2]["uris"], uris[40])
        self.assertEqual(self.call(2)[:3], ("DELETE", "/me/library", {"uris": "spotify:album:al1"}))


# ----------------------------------------------------------------- vinyl device


class EnsureDeviceTests(Base):
    def test_transfers_when_not_active(self):
        c = self.client(make_response(200, {"devices": [DEVICE_PHONE, DEVICE_VINYL]}), make_response(204))
        dev = c.ensure_vinyl_device(Settings())
        self.assertEqual(dev.id, "dv")
        self.assertTrue(dev.is_active)
        self.assertEqual(self.call(1)[3]["json"], {"device_ids": ["dv"], "play": False})

    def test_no_transfer_when_active(self):
        c = self.client(make_response(200, {"devices": [DEVICE_VINYL | {"is_active": True}]}))
        self.assertTrue(c.ensure_vinyl_device(Settings()).is_active)
        self.assertEqual(len(self.http.calls), 1)

    def test_custom_name_and_missing(self):
        c = self.client(make_response(200, {"devices": [DEVICE_VINYL]}))
        with self.assertRaises(errors.DeviceNotFound):
            c.ensure_vinyl_device(Settings(device_name="Kitchen"))


# ----------------------------------------------------------------- stock spotifyd fallback

# Exactly what stock spotifyd 0.4.2 returns for a `uris` play (measured).
RESTRICTED = {"error": {"status": 403, "message": "Player command failed: Restriction violated",
                        "reason": "UNKNOWN"}}


def restricted():
    return make_response(403, RESTRICTED)


class FallbackTests(Base):
    def test_restriction_is_its_own_forbidden_error(self):
        c = self.client(restricted())
        with self.assertRaises(api.RestrictionViolated) as cm:
            c.play(device_id="dv", uris=["spotify:track:t1"])
        self.assertIsInstance(cm.exception, errors.Forbidden)

    def test_other_403_is_not_a_restriction(self):
        c = self.client(make_response(403, {"error": {"message": "Not allowed", "reason": "UNKNOWN"}}))
        with self.assertRaises(errors.Forbidden) as cm:
            c.play(device_id="dv", uris=["spotify:track:t1"])
        self.assertNotIsInstance(cm.exception, api.RestrictionViolated)

    def test_track_lookup(self):
        c = self.client(make_response(200, track(3)))
        t = c.track("t3")
        self.assertEqual((t.uri, t.album.uri), ("spotify:track:t3", "spotify:album:al1"))
        self.assertEqual(self.call()[:2], ("GET", "/tracks/t3"))

    def test_uris_play_that_works_is_used_as_is(self):
        c = self.client(make_response(204))
        how = c.play_tracks(["spotify:track:t1"], device_id="dv")
        self.assertEqual(how, "uris")
        self.assertEqual(len(self.http.calls), 1)
        self.assertEqual(self.call()[3]["json"]["uris"], ["spotify:track:t1"])

    def test_single_song_falls_back_to_its_album(self):
        c = self.client(restricted(), make_response(200, track(1)), make_response(204))
        how = c.play_tracks(["spotify:track:t1"], device_id="dv")
        self.assertEqual(how, "album")
        self.assertEqual(self.call(1)[:2], ("GET", "/tracks/t1"))
        method, path, params, kw = self.call(2)
        self.assertEqual((method, path, params["device_id"]), ("PUT", "/me/player/play", "dv"))
        self.assertEqual(kw["json"], {"context_uri": "spotify:album:al1",
                                      "offset": {"uri": "spotify:track:t1"}, "position_ms": 0})

    def test_list_starts_album_at_the_chosen_song(self):
        c = self.client(restricted(), make_response(200, track(2)), make_response(204))
        how = c.play_tracks(["spotify:track:t1", "spotify:track:t2", "spotify:track:t3"],
                            offset_uri="spotify:track:t2", device_id="dv")
        self.assertEqual(how, "album")
        self.assertEqual(self.call(1)[1], "/tracks/t2")
        self.assertEqual(self.call(2)[3]["json"]["offset"], {"uri": "spotify:track:t2"})

    def test_list_from_known_context_uses_that_context(self):
        c = self.client(restricted(), make_response(204))
        how = c.play_tracks(["spotify:track:t1", "spotify:track:t2"], device_id="dv",
                            context_uri="spotify:user:me:collection")
        self.assertEqual(how, "context")
        self.assertEqual(len(self.http.calls), 2)
        self.assertEqual(self.call(1)[3]["json"], {"context_uri": "spotify:user:me:collection",
                                                   "offset": {"uri": "spotify:track:t1"},
                                                   "position_ms": 0})

    def test_device_is_remembered_and_next_play_skips_uris(self):
        c = self.client(restricted(), make_response(200, track(1)), make_response(204),
                        make_response(200, track(2)), make_response(204))
        c.play_tracks(["spotify:track:t1"], device_id="dv")
        self.assertTrue(c.uris_blocked("dv"))
        self.assertFalse(c.uris_blocked("other"))
        how = c.play_tracks(["spotify:track:t2"], device_id="dv")
        self.assertEqual(how, "album")
        self.assertEqual([self.call(i)[1] for i in range(3, 5)], ["/tracks/t2", "/me/player/play"])
        self.assertEqual(len(self.http.calls), 5)

    def test_other_device_still_tries_uris(self):
        c = self.client(restricted(), make_response(200, track(1)), make_response(204),
                        make_response(204))
        c.play_tracks(["spotify:track:t1"], device_id="dv")
        self.assertEqual(c.play_tracks(["spotify:track:t1"], device_id="phone"), "uris")
        self.assertEqual(self.call(3)[3]["json"]["uris"], ["spotify:track:t1"])

    def test_failed_retry_is_reported_not_success(self):
        c = self.client(restricted(), make_response(200, track(1)), restricted())
        with self.assertRaises(errors.Forbidden):
            c.play_tracks(["spotify:track:t1"], device_id="dv")
        c = self.client(restricted(), make_response(200, track(1)),
                        make_response(404, {"error": {"message": "Device not found"}}))
        with self.assertRaises(errors.DeviceNotFound):
            c.play_tracks(["spotify:track:t1"], device_id="dv")

    def test_song_without_album_reports_the_restriction(self):
        c = self.client(restricted(), make_response(200, track(1, album=None)))
        with self.assertRaises(api.RestrictionViolated):
            c.play_tracks(["spotify:track:t1"], device_id="dv")
        self.assertEqual(len(self.http.calls), 2)

    def test_non_track_uri_reports_the_restriction(self):
        c = self.client(restricted())
        with self.assertRaises(api.RestrictionViolated):
            c.play_tracks(["spotify:episode:e1"], device_id="dv")
        self.assertEqual(len(self.http.calls), 1)

    def test_track_lookup_failure_reports_that_error(self):
        c = self.client(restricted(), requests.ConnectionError("down"))
        with self.assertRaises(errors.NoConnection):
            c.play_tracks(["spotify:track:t1"], device_id="dv")

    def test_other_errors_are_not_retried(self):
        for resp, exc in ((make_response(403, {"error": {"message": "x", "reason": "PREMIUM_REQUIRED"}}),
                           errors.PremiumRequired),
                          (make_response(404, {"error": {"message": "no"}}), errors.DeviceNotFound),
                          (make_response(500, {}), errors.ApiError)):
            with self.subTest(exc=exc):
                c = self.client(resp)
                with self.assertRaises(exc):
                    c.play_tracks(["spotify:track:t1"], device_id="dv")
                self.assertEqual(len(self.http.calls), 1)
                self.assertFalse(c.uris_blocked("dv"))

    def test_empty_list_is_rejected(self):
        with self.assertRaises(ValueError):
            self.client().play_tracks([], device_id="dv")


# ----------------------------------------------------------------- 5xx: Spotify not answering

GATEWAY_HTML = "<html><body><h1>502 Bad Gateway</h1></body></html>"


def bad_gateway(status=502):
    return make_response(status, GATEWAY_HTML if status == 502 else {"error": {"status": status,
                                                                            "message": "Bad gateway"}})


class ServerErrorTests(Base):
    def client(self, *responses):
        c = super().client(*responses)
        self.sleeps = []
        c._sleep = self.sleeps.append
        return c

    def test_friendly_error_for_each_5xx(self):
        for status in (500, 502, 503, 504):
            with self.subTest(status=status):
                c = self.client(bad_gateway(status), bad_gateway(status))
                with self.assertRaises(api.ServerUnavailable) as cm:
                    c.devices()
                self.assertIsInstance(cm.exception, errors.ApiError)
                self.assertEqual(cm.exception.status, status)
                self.assertEqual(cm.exception.user_message,
                                 "Spotify is not answering. Try again in a moment.")

    def test_read_is_retried_once_after_a_second(self):
        c = self.client(bad_gateway(), make_response(200, {"devices": [DEVICE_VINYL]}))
        self.assertEqual([d.id for d in c.devices()], ["dv"])
        self.assertEqual(len(self.http.calls), 2)
        self.assertEqual(self.sleeps, [api.SERVER_RETRY_DELAY_S])
        self.assertAlmostEqual(api.SERVER_RETRY_DELAY_S, 1.0, delta=0.5)

    def test_read_gives_up_after_one_retry(self):
        c = self.client(bad_gateway(), bad_gateway(), make_response(200, {}))
        with self.assertRaises(api.ServerUnavailable):
            c.playback_state()
        self.assertEqual(len(self.http.calls), 2)

    def test_safe_commands_are_retried_once(self):
        cases = [
            (lambda c: c.pause(device_id="dv"), "/me/player/pause"),
            (lambda c: c.resume(device_id="dv"), "/me/player/play"),
            (lambda c: c.seek(1000, device_id="dv"), "/me/player/seek"),
            (lambda c: c.set_volume(30, device_id="dv"), "/me/player/volume"),
        ]
        for fn, path in cases:
            with self.subTest(path=path):
                c = self.client(bad_gateway(503), make_response(204))
                fn(c)
                self.assertEqual([self.call(i)[1] for i in range(2)], [path, path])
                self.assertEqual(self.sleeps, [api.SERVER_RETRY_DELAY_S])

    def test_next_and_previous_are_never_retried(self):
        # A 5xx may come after Spotify already skipped; a retry would skip twice.
        for fn, path in ((lambda c: c.next(device_id="dv"), "/me/player/next"),
                         (lambda c: c.previous(device_id="dv"), "/me/player/previous")):
            with self.subTest(path=path):
                c = self.client(bad_gateway(502), make_response(204))
                with self.assertRaises(api.ServerUnavailable):
                    fn(c)
                self.assertEqual(len(self.http.calls), 1)
                self.assertEqual(self.sleeps, [])

    def test_play_and_queue_are_never_retried(self):
        cases = [
            lambda c: c.play(device_id="dv", uris=["spotify:track:t1"]),
            lambda c: c.play(device_id="dv", context_uri="spotify:album:al1"),
            lambda c: c.add_to_queue("spotify:track:t1", device_id="dv"),
        ]
        for fn in cases:
            with self.subTest(fn=fn):
                c = self.client(bad_gateway(), make_response(204))
                with self.assertRaises(api.ServerUnavailable):
                    fn(c)
                self.assertEqual(len(self.http.calls), 1)
                self.assertEqual(self.sleeps, [])

    def test_other_writes_are_not_retried(self):
        for fn in (lambda c: c.transfer("dv"), lambda c: c.set_shuffle(True),
                   lambda c: c.set_repeat("off"), lambda c: c.library_save(["spotify:track:t1"])):
            with self.subTest(fn=fn):
                c = self.client(bad_gateway(), make_response(204))
                with self.assertRaises(api.ServerUnavailable):
                    fn(c)
                self.assertEqual(len(self.http.calls), 1)

    def test_retry_after_401_refresh_still_works(self):
        c = self.client(make_response(401, {}), bad_gateway(),
                        make_response(200, {"devices": [DEVICE_VINYL]}))
        self.assertEqual(len(c.devices()), 1)
        self.assertEqual(self.session.refreshes, 1)

    def test_connection_drop_on_retry_is_no_connection(self):
        c = self.client(bad_gateway(), requests.ConnectionError("down"))
        with self.assertRaises(errors.NoConnection):
            c.devices()

    def test_other_errors_are_not_retried(self):
        for status in (400, 404, 429, 501):
            with self.subTest(status=status):
                c = self.client(make_response(status, {"error": {"message": "x"}}), make_response(200, {}))
                with self.assertRaises(errors.VinylBarError):
                    c.devices()
                self.assertEqual(len(self.http.calls), 1)


if __name__ == "__main__":
    unittest.main()
