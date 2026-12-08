"""Integration regressions: use the actual core surface, never Spotify login."""
import inspect
import unittest
from unittest.mock import patch

from vinyl_bar.api import SpotifyClient
from vinyl_bar.panel.backend import make_real
from vinyl_bar.settings import Settings
from vinyl_bar.models import Device, PlaybackState, Track
from vinyl_bar.panel.controller import Controller
from test_api import FakeHTTP, FakeSession, make_response


class ImmediateTasks:
    def run(self, fn, *args, done=None, fail=None, **kwargs):
        kwargs.pop('key', None)
        try:
            result = fn(*args, **kwargs)
        except Exception as e:
            if fail:
                fail(e)
            else:
                raise
        else:
            if done:
                done(result)


class DeviceIntegrationTest(unittest.TestCase):
    def test_every_panel_playback_write_pins_the_displayed_device(self):
        actions = (
            ('pause', lambda c: c.play_pause()),
            ('resume', lambda c: (setattr(c, 'state', PlaybackState(False, c.state.track, device=c.state.device)), c.play_pause())),
            ('next', lambda c: c.next()),
            ('previous', lambda c: c.previous()),
            ('seek', lambda c: c.seek(10)),
            ('shuffle', lambda c: c.toggle_shuffle()),
            ('repeat', lambda c: c.cycle_repeat()),
            ('volume', lambda c: (setattr(c, '_vol_pending', 30), c._send_volume())),
            ('queue', lambda c: c.add_to_queue('spotify:track:t')),
            ('play', lambda c: c.play_uris(['spotify:track:t'])),
        )
        for name, action in actions:
            with self.subTest(name=name):
                http = FakeHTTP([make_response(200, {'devices': [
                    {'id': 'fresh-vinyl', 'name': 'Vinyl', 'is_active': True}]}), make_response(204)])
                ctl = Controller(SpotifyClient(FakeSession(http)), None, Settings(), ImmediateTasks())
                ctl.mode = 'normal'
                ctl.state = PlaybackState(True, Track('t', 'spotify:track:t', 'T', duration_ms=1000),
                                          device=Device('old-id', 'Vinyl'))
                ctl._track_uri = ctl.state.track.uri
                problems = []
                ctl.on('error', problems.append)
                with patch.object(ctl, 'refresh_soon'):
                    action(ctl)
                self.assertEqual(problems, [])
                self.assertEqual((http.calls[-1][2].get('params') or {}).get('device_id'), 'fresh-vinyl')


class FakeDeviceIntegrationTest(unittest.TestCase):
    def test_fake_playback_writes_accept_and_validate_explicit_devices(self):
        from vinyl_bar import errors
        from vinyl_bar.fake import FakeSpotify

        actions = (
            ('pause', ()), ('resume', ()), ('next', ()), ('previous', ()),
            ('seek', (10,)), ('set_shuffle', (True,)), ('set_repeat', ('track',)),
            ('set_volume', (30,)), ('add_to_queue', (None,)),
        )
        for name, args in actions:
            with self.subTest(name=name):
                client = FakeSpotify(delay=0)
                device = client.find_device('Vinyl')
                if name == 'add_to_queue':
                    args = (client.playback_state().track.uri,)
                fn = getattr(client, name)
                fn(*args, device_id=device.id)
                with self.assertRaises(errors.DeviceNotFound):
                    fn(*args, device_id='missing')


class BackendIntegrationTest(unittest.TestCase):
    def test_real_backend_constructs_without_login_or_network(self):
        with patch('vinyl_bar.player.Player') as player:
            client, local = make_real(Settings())
        self.assertIsInstance(client, SpotifyClient)
        self.assertIs(local, player.return_value)

    def test_core_write_signatures_are_explicit(self):
        for name in ('pause', 'resume', 'next', 'previous', 'seek',
                     'set_shuffle', 'set_repeat', 'set_volume', 'add_to_queue'):
            with self.subTest(name=name):
                self.assertIn('device_id', inspect.signature(getattr(SpotifyClient, name)).parameters)
