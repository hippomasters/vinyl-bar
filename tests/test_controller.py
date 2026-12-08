"""Controller (panel/controller.py) without a display: playback fallback and
the player-off hint. Tasks run at once on the calling thread."""

import unittest
from dataclasses import replace
from unittest.mock import patch

from vinyl_bar import errors
from vinyl_bar.fake import FakeSpotify
from vinyl_bar.fake_player import DEMO, FakePlayer
from vinyl_bar.models import LocalState
from vinyl_bar.panel.controller import FALLBACK_ALBUM_INFO, FALLBACK_LIST_INFO, Controller
from vinyl_bar.settings import Settings

DEMO_LOCAL = DEMO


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


class LocalFirstTest(unittest.TestCase):
    """Field bug: Web API 502 during an internet drop blocked pause, while MPRIS worked."""

    def setUp(self):
        p = patch.object(Controller, "refresh_soon")
        p.start()
        self.addCleanup(p.stop)

    def make(self, local=True, scenario="playing"):
        from vinyl_bar.api import ServerUnavailable

        sp = FakeSpotify(scenario=scenario)
        player = FakePlayer(DEMO_LOCAL)
        player.local_mpris = local
        ctl, sp, infos, problems = make(sp, player)
        for m in ("pause", "resume", "next", "previous", "seek", "set_volume", "find_device"):
            sp.fail(m, ServerUnavailable(502, "Bad gateway"))
        return ctl, sp, player, problems

    def web_calls(self, sp):
        return [c[0] for c in sp.calls if c[0] in ("pause", "resume", "next", "previous", "seek",
                                                   "set_volume", "find_device")]

    def local_calls(self, player):
        return [c[1] for c in player.calls if c[0] == "local"]

    def test_pause_resume_next_previous_use_mpris_during_outage(self):
        ctl, sp, player, problems = self.make()
        ctl.play_pause()
        ctl.state = replace(ctl.state, is_playing=False)
        ctl.play_pause()
        ctl.next()
        ctl.previous()
        self.assertEqual(problems, [])
        self.assertEqual(self.local_calls(player), ["Pause", "Play", "Next", "Previous"])
        self.assertEqual(self.web_calls(sp), [])

    def test_seek_and_volume_use_mpris(self):
        ctl, sp, player, problems = self.make()
        ctl.seek(30_000)
        ctl._vol_pending = 40
        ctl._send_volume()
        self.assertEqual(problems, [])
        self.assertEqual(self.local_calls(player), ["seek", "volume"])
        self.assertEqual(self.web_calls(sp), [])

    def test_ignored_local_pause_is_sent_over_the_web_api_too(self):
        # Seen once on real spotifyd: MPRIS Pause returned OK but audio kept
        # playing. The controller checks the local status and falls back.
        from vinyl_bar.panel import controller as ctl_mod

        sp = FakeSpotify(scenario="playing")
        player = FakePlayer(DEMO_LOCAL)
        player.local_mpris = True
        ctl, sp, infos, problems = make(sp, player)
        real_local = player.local_command

        def ignored(method, expect_track=None):
            ok = real_local(method, expect_track=expect_track)
            player.set_state(replace(player.state(), status="Playing"), notify=False)
            return ok

        player.local_command = ignored
        with patch.object(ctl_mod, "LOCAL_VERIFY_S", 0.2):
            ctl.play_pause()
        self.assertEqual(problems, [])
        self.assertIn("pause", [c[0] for c in sp.calls])
        self.assertFalse(sp.playback_state().is_playing)

    def test_honoured_local_pause_does_not_call_the_web_api(self):
        ctl, sp, player, problems = self.make()
        ctl.play_pause()
        self.assertEqual(self.local_calls(player), ["Pause"])
        self.assertEqual(self.web_calls(sp), [])

    def test_no_mpris_falls_back_to_web_and_shows_friendly_error(self):
        ctl, sp, player, problems = self.make(local=False)
        ctl.play_pause()
        self.assertIn("find_device", self.web_calls(sp))
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0].user_message, "Spotify is not answering. Try again in a moment.")

    def test_mpris_failure_falls_back_to_web(self):
        ctl, sp, player, problems = self.make()
        sp.clear_failures()
        player.fail["local_command"] = RuntimeError("bus gone")
        ctl.play_pause()
        self.assertEqual(problems, [])
        self.assertIn("pause", self.web_calls(sp))
        self.assertFalse(sp.playback_state().is_playing)

    def test_other_active_device_uses_web_api_only(self):
        ctl, sp, player, problems = self.make(scenario="phone")
        sp.clear_failures()
        phone = ctl.state.device
        self.assertNotEqual(phone.name, "Vinyl")
        ctl.play_pause()
        self.assertEqual(self.local_calls(player), [])
        pauses = [c for c in sp.calls if c[0] == "pause"]
        self.assertEqual(pauses[-1][2]["device_id"], phone.id)

    def test_inactive_configured_device_uses_web_api(self):
        ctl, sp, player, problems = self.make()
        sp.clear_failures()
        ctl.state = replace(ctl.state, device=replace(ctl.state.device, is_active=False))
        ctl.next()
        self.assertEqual(self.local_calls(player), [])
        self.assertIn("next", self.web_calls(sp))

    def test_player_without_local_commands_uses_web_api(self):
        sp = FakeSpotify()
        ctl, sp, _, problems = make(sp, player=object())
        ctl.next()
        self.assertEqual(problems, [])
        self.assertIn("next", [c[0] for c in sp.calls])

    def test_local_commands_name_the_song_shown_for_the_device(self):
        # The player checks that its MPRIS player plays this song (item: a
        # non-spotifyd MPRIS player must match the active device).
        ctl, sp, player, problems = self.make()
        uri = ctl.state.track.uri
        with patch.object(player, "local_command", wraps=player.local_command) as cmd, \
                patch.object(player, "local_seek", wraps=player.local_seek) as seek, \
                patch.object(player, "local_set_volume", wraps=player.local_set_volume) as vol:
            ctl.play_pause()
            ctl.seek(10_000)
            ctl._vol_pending = 40
            ctl._send_volume()
        self.assertEqual(cmd.call_args.kwargs.get("expect_track"), uri)
        self.assertEqual(seek.call_args.kwargs.get("expect_track"), uri)
        self.assertEqual(vol.call_args.kwargs.get("expect_track"), uri)
        self.assertEqual(problems, [])

    def test_shuffle_repeat_and_play_still_use_web_api(self):
        ctl, sp, player, problems = self.make()
        sp.clear_failures()
        ctl.toggle_shuffle()
        ctl.cycle_repeat()
        ctl.play_uris([sp.saved_tracks(0, 1).items[0].uri])
        self.assertEqual(self.local_calls(player), [])
        names = [c[0] for c in sp.calls]
        for m in ("set_shuffle", "set_repeat", "play_tracks"):
            self.assertIn(m, names)


class InactiveDeviceSettingsTest(unittest.TestCase):
    """Field bug: right after spotifyd starts, its device is listed but not
    active, and PUT /me/player/shuffle with its device_id returned HTTP 502.
    Shuffle, repeat and volume on a device that is not active are not sent;
    the panel says "Start a song first" instead of "Spotify is not answering"."""

    def setUp(self):
        p = patch.object(Controller, "refresh_soon")
        p.start()
        self.addCleanup(p.stop)
        self.sp = FakeSpotify()
        self.ctl, self.sp, self.infos, self.problems = make(self.sp)
        self.ctl._confirmed_state = self.ctl.state  # as after a poll
        from vinyl_bar.api import ServerUnavailable
        for m in ("set_shuffle", "set_repeat", "set_volume"):
            self.sp.fail(m, ServerUnavailable(502, "Bad gateway"), times=99)

    def sent(self):
        return [c[0] for c in self.sp.calls if c[0] in ("set_shuffle", "set_repeat", "set_volume")]

    def shown_inactive(self):
        st = self.ctl.state
        self.ctl.state = replace(st, device=replace(st.device, is_active=False))
        return self.ctl.state

    def server_inactive(self):
        self.sp._devices = [replace(d, is_active=False) for d in self.sp._devices]

    def check_told(self, before):
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.problems, [])
        self.assertEqual(self.infos, ["Start a song first"])
        self.assertEqual((self.ctl.state.shuffle, self.ctl.state.repeat), before)

    def test_displayed_inactive_device(self):
        st = self.shown_inactive()
        before = (st.shuffle, st.repeat)
        self.ctl.toggle_shuffle()
        self.ctl.cycle_repeat()
        self.ctl.set_volume(20)
        self.ctl._send_volume()
        self.assertEqual(self.ctl.volume(), st.device.volume_percent)
        self.infos[:] = self.infos[:1]  # told each time; one is enough to check
        self.check_told(before)

    def test_device_went_inactive_on_the_server(self):
        st = self.ctl.state
        before = (st.shuffle, st.repeat)
        self.server_inactive()
        self.ctl.toggle_shuffle()
        self.check_told(before)
        self.infos.clear()
        self.ctl.cycle_repeat()
        self.check_told(before)

    def test_volume_when_server_says_inactive(self):
        self.server_inactive()
        self.ctl.set_volume(20)
        self.ctl._send_volume()
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.problems, [])
        self.assertEqual(self.infos, ["Start a song first"])

    def test_active_device_still_sends(self):
        self.sp.clear_failures()
        self.ctl.toggle_shuffle()
        self.assertEqual(self.sent(), ["set_shuffle"])
        self.assertEqual(self.infos, [])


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
