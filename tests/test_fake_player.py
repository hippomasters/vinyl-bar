import unittest

from vinyl_bar import errors
from vinyl_bar.fake_player import FakePlayer
from vinyl_bar.models import LocalState

SONG = LocalState(status="Playing", title="Paper Lanterns", artist="Juniper Vale",
                  album="Low Tide Hours", length_us=225_000_000, position_us=83_000_000,
                  volume=0.5)


class FakePlayerTest(unittest.TestCase):
    def test_defaults_to_off(self):
        p = FakePlayer()
        self.assertEqual(p.state().status, "Off")
        self.assertFalse(p.spotifyd_running())
        self.assertIsNone(p.mpris_name())

    def test_settable_state_and_running(self):
        p = FakePlayer(SONG)
        self.assertEqual(p.state(), SONG)
        self.assertTrue(p.spotifyd_running())
        self.assertTrue(p.mpris_name().startswith("org.mpris.MediaPlayer2.spotifyd"))

    def test_records_calls(self):
        p = FakePlayer(SONG)
        p.next()
        p.previous()
        p.volume_step(5)
        p.play_pause()
        self.assertEqual(p.calls, [("next",), ("previous",), ("volume_step", 5), ("play_pause",)])
        self.assertEqual(p.count("next"), 1)

    def test_play_pause_toggles_and_notifies(self):
        p = FakePlayer(SONG)
        seen = []
        p.subscribe(lambda *a: seen.append(p.state().status))
        p.play_pause()
        self.assertEqual(p.state().status, "Paused")
        p.play_pause()
        self.assertEqual(p.state().status, "Playing")
        self.assertEqual(seen, ["Paused", "Playing"])

    def test_volume_clamped(self):
        p = FakePlayer(SONG)
        for _ in range(20):
            p.volume_step(5)
        self.assertEqual(p.state().volume, 1.0)
        for _ in range(30):
            p.volume_step(-5)
        self.assertEqual(p.state().volume, 0.0)

    def test_set_state_notifies_subscribers(self):
        p = FakePlayer()
        seen = []
        p.subscribe(lambda *a: seen.append(1))
        p.set_state(SONG)
        self.assertEqual(seen, [1])
        self.assertEqual(p.state(), SONG)

    def test_fail_raises_once_per_setting(self):
        p = FakePlayer(SONG)
        p.fail["next"] = errors.PlayerNotRunning()
        with self.assertRaises(errors.PlayerNotRunning):
            p.next()
        p.fail["state"] = RuntimeError("dbus gone")
        with self.assertRaises(RuntimeError):
            p.state()
        del p.fail["state"]
        self.assertEqual(p.state(), SONG)

    def test_off_player_raises_on_actions(self):
        p = FakePlayer()
        with self.assertRaises(errors.PlayerNotRunning):
            p.next()

    def test_from_env(self):
        self.assertEqual(FakePlayer.from_env({}).state().status, "Playing")
        self.assertEqual(FakePlayer.from_env({}).state().title, "Paper Lanterns")
        for name, status in (("paused", "Paused"), ("stopped", "Stopped"), ("off", "Off")):
            p = FakePlayer.from_env({"VINYL_BAR_FAKE_STATE": name})
            self.assertEqual(p.state().status, status)
        self.assertFalse(FakePlayer.from_env({"VINYL_BAR_FAKE_STATE": "off"}).spotifyd_running())

    def test_start_spotifyd(self):
        p = FakePlayer()
        p.start_spotifyd()
        self.assertTrue(p.spotifyd_running())
        self.assertEqual(p.state().status, "Stopped")

    def test_can_start_player_and_running_alias(self):
        p = FakePlayer()
        self.assertTrue(p.can_start_player())
        p.can_start = False
        self.assertFalse(p.can_start_player())
        self.assertFalse(p.player_running())
        self.assertTrue(FakePlayer(SONG).player_running())

    def test_other_player_from_env(self):
        p = FakePlayer.from_env({"VINYL_BAR_FAKE_STATE": "off", "VINYL_BAR_FAKE_PLAYER": "other"})
        self.assertFalse(p.can_start_player())
        p = FakePlayer.from_env({"VINYL_BAR_FAKE_STATE": "off"})
        self.assertTrue(p.can_start_player())

    def test_local_commands_off_by_default(self):
        p = FakePlayer(SONG)
        self.assertFalse(p.local_command("Pause"))
        self.assertFalse(p.local_seek(10))
        self.assertFalse(p.local_set_volume(10))
        self.assertEqual(p.state().status, "Playing")

    def test_local_commands_when_enabled(self):
        p = FakePlayer(SONG)
        p.local_mpris = True
        self.assertTrue(p.local_command("Pause"))
        self.assertEqual(p.state().status, "Paused")
        self.assertTrue(p.local_command("Play"))
        self.assertEqual(p.state().status, "Playing")
        self.assertTrue(p.local_seek(10_000))
        self.assertEqual(p.state().position_us, 10_000_000)
        self.assertTrue(p.local_set_volume(30))
        self.assertEqual(p.state().volume, 0.3)
        self.assertTrue(p.local_command("Next"))
        self.assertEqual([c[1] for c in p.calls if c[0] == "local"],
                         ["Pause", "Play", "seek", "volume", "Next"])
        p.fail["local_command"] = RuntimeError("bus gone")
        self.assertFalse(p.local_command("Pause"))
        p.set_state(LocalState(status="Off"))
        del p.fail["local_command"]
        self.assertFalse(p.local_command("Pause"))


if __name__ == "__main__":
    unittest.main()
