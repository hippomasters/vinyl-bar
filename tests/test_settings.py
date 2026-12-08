"""Settings must tolerate corrupt data without breaking CLI/player controls."""

import json
import os
import tempfile
import unittest
from pathlib import Path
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

    def test_save_does_not_follow_predictable_temp_symlink(self):
        victim = paths.config_dir() / "victim"
        victim.write_text("keep")
        paths.settings_file().with_suffix(".tmp").symlink_to(victim)
        settings.save(settings.Settings())
        self.assertEqual(victim.read_text(), "keep")
        self.assertEqual(settings.load(), settings.Settings())
        self.assertEqual(paths.settings_file().stat().st_mode & 0o777, 0o600)
