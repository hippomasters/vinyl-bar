"""Song-change notice must not let Spotify text act as markup."""

import unittest
from unittest import mock

from vinyl_bar.models import Album, Artist, Track


class NotifyEscapeTest(unittest.TestCase):
    def test_title_and_body_are_escaped(self):
        from vinyl_bar.panel import notify

        sent = {}

        class Bus:
            def call(self, _name, _path, _iface, _method, params, *rest):
                sent["params"] = params.unpack()

        track = Track("1", "spotify:track:1", '<b>Bold</b> & "x"',
                      (Artist("a", "spotify:artist:a", "A <i>B</i>"),),
                      Album("al", "spotify:album:al", "Al & <u>bum</u>"))
        with mock.patch.object(notify.Gio, "bus_get_sync", return_value=Bus()):
            notify.track_changed(track)
        summary, body = sent["params"][3], sent["params"][4]
        self.assertEqual(summary, "&lt;b&gt;Bold&lt;/b&gt; &amp; &quot;x&quot;")
        self.assertNotIn("<", body)
        self.assertIn("A &lt;i&gt;B&lt;/i&gt;", body)


if __name__ == "__main__":
    unittest.main()
