"""Settings must tolerate corrupt data without breaking CLI/player controls."""

import json
import os
import tempfile
import unittest
from unittest import mock

from vinyl_bar import paths, settings


class SettingsReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        paths.config_dir().mkdir(mode=0o700)

    def test_non_object_json_uses_defaults(self):
        for value in ([], None, 42, "oops"):
            with self.subTest(value=value):
                paths.settings_file().write_text(json.dumps(value))
                self.assertEqual(settings.load(), settings.Settings())

    def test_invalid_field_types_use_defaults_without_losing_valid_fields(self):
        paths.settings_file().write_text(json.dumps({
            "device_name": ["Phone"], "swipe_reverse": "false",
            "notify_on_track_change": 1, "cover_cache_mb": -1,
            "vinyl_env_path": 23, "unknown": "ignored",
        }))
        self.assertEqual(settings.load(), settings.Settings())
        paths.settings_file().write_text('{"device_name":"Office", "swipe_reverse":true}')
        self.assertEqual(settings.load(), settings.Settings(device_name="Office", swipe_reverse=True))

    def test_new_v02_defaults(self):
        s = settings.Settings()
        self.assertEqual(s.device_name, "Vinyl")
        self.assertEqual(s.mpris_bus_prefix, "auto")
        self.assertEqual(s.panel_anchor, "auto")
        self.assertEqual(s.panel_margin, 56)
        self.assertEqual(s.panel_mode, "auto")

    def test_valid_new_values_load(self):
        for anchor in ("auto", "bottom-right", "bottom-left", "top-right", "top-left",
                       "bottom-center", "top-center"):
            for mode in ("auto", "layer", "window"):
                with self.subTest(anchor=anchor, mode=mode):
                    paths.settings_file().write_text(json.dumps({
                        "panel_anchor": anchor, "panel_mode": mode, "panel_margin": 0,
                        "mpris_bus_prefix": "org.mpris.MediaPlayer2.spotify"}))
                    s = settings.load()
                    self.assertEqual((s.panel_anchor, s.panel_mode, s.panel_margin, s.mpris_bus_prefix),
                                     (anchor, mode, 0, "org.mpris.MediaPlayer2.spotify"))

    def test_invalid_new_values_use_defaults(self):
        bad = [
            {"panel_anchor": "middle"}, {"panel_anchor": "Bottom-Right"}, {"panel_anchor": 3},
            {"panel_mode": "floating"}, {"panel_mode": None},
            {"panel_margin": -1}, {"panel_margin": 5000}, {"panel_margin": 5.5},
            {"panel_margin": True}, {"panel_margin": "56"},
            {"mpris_bus_prefix": ""}, {"mpris_bus_prefix": "spotify"},
            {"mpris_bus_prefix": "org.mpris.MediaPlayer2."}, {"mpris_bus_prefix": 1},
            {"mpris_bus_prefix": "org.mpris.MediaPlayer2.a b"},
        ]
        for data in bad:
            with self.subTest(data=data):
                paths.settings_file().write_text(json.dumps(data))
                self.assertEqual(settings.load(), settings.Settings())

    def test_new_fields_round_trip(self):
        s = settings.Settings(panel_anchor="top-center", panel_margin=12, panel_mode="window",
                              mpris_bus_prefix="org.mpris.MediaPlayer2.ncspot")
        settings.save(s)
        self.assertEqual(settings.load(), s)

    def test_save_does_not_follow_predictable_temp_symlink(self):
        victim = paths.config_dir() / "victim"
        victim.write_text("keep")
        paths.settings_file().with_suffix(".tmp").symlink_to(victim)
        settings.save(settings.Settings())
        self.assertEqual(victim.read_text(), "keep")
        self.assertEqual(settings.load(), settings.Settings())
        self.assertEqual(paths.settings_file().stat().st_mode & 0o777, 0o600)


class PlayerWatchdogSettingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        paths.config_dir().mkdir(mode=0o700)

    def test_default_on(self):
        self.assertIs(settings.Settings().player_watchdog, True)

    def test_load_and_bad_values(self):
        paths.settings_file().write_text('{"player_watchdog": false}')
        self.assertIs(settings.load().player_watchdog, False)
        for bad in ('"no"', "0", "null", "[]"):
            paths.settings_file().write_text('{"player_watchdog": %s}' % bad)
            self.assertIs(settings.load().player_watchdog, True, bad)
