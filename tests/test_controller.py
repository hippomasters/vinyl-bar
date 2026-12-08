"""Controller (panel/controller.py) without a display: playback fallback and
the player-off hint. Tasks run at once on the calling thread."""

import unittest
from unittest.mock import patch

from vinyl_bar import errors
from vinyl_bar.fake import FakeSpotify
from vinyl_bar.fake_player import FakePlayer
from vinyl_bar.models import LocalState
from vinyl_bar.panel.controller import FALLBACK_ALBUM_INFO, FALLBACK_LIST_INFO, Controller
from vinyl_bar.settings import Settings


class ImmediateTasks:
    def run(self, fn, *args, done=None, fail=None, **kwargs):
        kwargs.pop("key", None)
        try:
            result = fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            if fail:
                fail(e)
            else:
                raise
        else:
            if done:
                done(result)


def make(client=None, player=None):
    client = client or FakeSpotify()
    player = player or FakePlayer(LocalState(status="Playing"))
    ctl = Controller(client, player, Settings(), ImmediateTasks())
    ctl.mode = "normal"
    ctl.state = client.playback_state()
    infos, problems = [], []
    ctl.on("info", infos.append)
    ctl.on("error", problems.append)
    return ctl, client, infos, problems


class FallbackTest(unittest.TestCase):
    def setUp(self):
        p = patch.object(Controller, "refresh_soon")
        p.start()
        self.addCleanup(p.stop)

    def test_info_texts(self):
        self.assertEqual(FALLBACK_ALBUM_INFO,
                         "This player can't start single songs; playing from the album instead.")
        self.assertIn("can't start single songs", FALLBACK_LIST_INFO)

    def test_normal_player_plays_the_song_without_a_message(self):
        ctl, sp, infos, problems = make()
        t = sp.saved_tracks(0, 5).items[2]
        ctl.play_uris([t.uri])
        self.assertEqual((problems, infos), ([], []))
        st = sp.playback_state()
        self.assertEqual((st.track.uri, st.context_uri), (t.uri, None))

    def test_stock_spotifyd_plays_album_and_tells_once(self):
        ctl, sp, infos, problems = make(FakeSpotify(uris_restricted=True))
        a, b = sp.saved_tracks(0, 5).items[1:3]
        ctl.play_uris([a.uri])
        self.assertEqual(problems, [])
        self.assertEqual(infos, [FALLBACK_ALBUM_INFO])
        st = sp.playback_state()
        self.assertEqual((st.track.uri, st.context_uri), (a.uri, a.album.uri))
        ctl.play_uris([b.uri])
        self.assertEqual(infos, [FALLBACK_ALBUM_INFO])  # only the first time
        self.assertEqual(sp.playback_state().track.uri, b.uri)
        plays = [c for c in sp.calls if c[0] == "play"]
        self.assertIn("uris", plays[0][2])
        self.assertTrue(all("uris" not in c[2] or c[2]["uris"] is None for c in plays[1:]))

    def test_known_context_is_used_for_a_list(self):
        ctl, sp, infos, problems = make(FakeSpotify(uris_restricted=True))
        items = sp.saved_tracks(0, 10).items
        ctl.play_uris([t.uri for t in items], offset_uri=items[4].uri,
                      context_uri=sp.liked_context_uri())
        self.assertEqual(problems, [])
        self.assertEqual(infos, [FALLBACK_LIST_INFO])
        st = sp.playback_state()
        self.assertEqual((st.track.uri, st.context_uri), (items[4].uri, sp.liked_context_uri()))

    def test_failed_retry_is_an_error_not_success(self):
        sp = FakeSpotify(uris_restricted=True)
        ctl, sp, infos, problems = make(sp)
        sp.fail("track", errors.NoConnection())
        ctl.play_uris([sp.saved_tracks(0, 5).items[0].uri])
        self.assertEqual(infos, [])
        self.assertEqual(len(problems), 1)
        self.assertIsInstance(problems[0], errors.NoConnection)

    def test_client_without_play_tracks_still_plays_uris(self):
        class Old:
            def __init__(self):
                self.calls = []

            def find_device(self, name):
                from vinyl_bar.models import Device
                return Device("d", name)

            def play(self, **kw):
                self.calls.append(kw)

        old = Old()
        ctl = Controller(old, None, Settings(), ImmediateTasks())
        ctl.play_uris(["spotify:track:x"])
        self.assertEqual(old.calls, [{"device_id": "d", "uris": ["spotify:track:x"]}])


class OffHintTest(unittest.TestCase):
    def poll(self, player):
        ctl = Controller(FakeSpotify(scenario="idle"), player, Settings(), ImmediateTasks())
        hints = []
        ctl.on("player-hint", lambda *a: hints.append(a))
        ctl.poll()
        return ctl, hints

    def test_spotifyd_unit_present_offers_start_button(self):
        p = FakePlayer(LocalState(status="Off"))
        p.can_start = True
        ctl, hints = self.poll(p)
        self.assertEqual(ctl.mode, "off")
        self.assertEqual(ctl.off_hint(), ("spotifyd is stopped.", True))
        self.assertEqual(hints[-1], ("spotifyd is stopped.", True))

    def test_other_player_says_start_your_player(self):
        p = FakePlayer(LocalState(status="Off"))
        p.can_start = False
        ctl, hints = self.poll(p)
        self.assertEqual(ctl.off_hint(), ("Start your Spotify player.", False))
        self.assertEqual(hints[-1], ("Start your Spotify player.", False))

    def test_player_without_check_keeps_old_behaviour(self):
        class Bare:
            def spotifyd_running(self):
                return False

        ctl, _ = self.poll(Bare())
        self.assertEqual(ctl.off_hint(), ("spotifyd is stopped.", True))

    def test_hint_is_emitted_only_on_change(self):
        p = FakePlayer(LocalState(status="Off"))
        p.can_start = False
        ctl, hints = self.poll(p)
        ctl.poll()
        self.assertEqual(len(hints), 1)


if __name__ == "__main__":
    unittest.main()
