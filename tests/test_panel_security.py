"""Local-only security regressions; no accounts or outbound HTTP."""
import os
import tempfile
import threading
import unittest
from pathlib import Path

from vinyl_bar.panel.covers import CoverCache


class CoverFileSafetyTest(unittest.TestCase):
    def test_predictable_temporary_symlink_cannot_overwrite_another_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / 'keep'
            victim.write_bytes(b'keep')
            directory = root / 'covers'
            directory.mkdir()
            cache = CoverCache(directory, 1000, fetch=lambda _: b'image')
            path = cache.path_for('https://img/1')
            planted = path.with_suffix(f'.tmp{threading.get_ident()}')
            planted.symlink_to(victim)
            cache.get('https://img/1')
            self.assertEqual(victim.read_bytes(), b'keep')

    def test_cached_symlink_is_not_an_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / 'keep'
            victim.write_bytes(b'keep')
            cache = CoverCache(root / 'covers', 1000, fetch=lambda _: b'image')
            cache.dir.mkdir()
            cache.path_for('https://img/1').symlink_to(victim)
            self.assertIsNone(cache.cached('https://img/1'))

    def test_symlink_cache_directory_is_rejected_without_chmod(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / 'outside'
            outside.mkdir(mode=0o755)
            directory = root / 'covers'
            directory.symlink_to(outside, target_is_directory=True)
            cache = CoverCache(directory, 1000, fetch=lambda _: b'image')
            with self.assertRaises(OSError):
                cache.get('https://img/1')
            self.assertEqual(outside.stat().st_mode & 0o777, 0o755)
            self.assertEqual(list(outside.iterdir()), [])
