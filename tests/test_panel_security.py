"""Local-only security regressions; no accounts or outbound HTTP."""
import tempfile
import threading
import unittest
from pathlib import Path

from vinyl_bar.panel.covers import CoverCache


class CoverDownloadSafetyTest(unittest.TestCase):
    def test_https_redirect_cannot_downgrade_to_http(self):
        import io
        import urllib.request
        import urllib.response
        from email.message import Message
        from unittest.mock import patch
        from vinyl_bar import errors
        from vinyl_bar.panel.covers import default_fetch

        headers = Message()
        headers['Location'] = 'http://images.example/cover'
        redirect = urllib.response.addinfourl(io.BytesIO(), headers,
                                              'https://images.example/cover', 302)
        redirect.msg = 'Found'
        image = urllib.response.addinfourl(io.BytesIO(b'image'), Message(),
                                           'http://images.example/cover', 200)
        image.msg = 'OK'
        self.addCleanup(image.close)  # never fetched: the downgrade is refused first
        with patch.object(urllib.request.HTTPSHandler, 'https_open', return_value=redirect), \
                patch.object(urllib.request.HTTPHandler, 'http_open', return_value=image) as plain:
            with self.assertRaises(errors.VinylBarError):
                default_fetch('https://images.example/cover')
            plain.assert_not_called()
        # The refused redirect response is closed, not left to the garbage collector.
        self.assertTrue(redirect.fp.closed)


class CoverFileSafetyTest(unittest.TestCase):
    def test_close_waits_for_directory_preparation_before_logout_deletes_it(self):
        from unittest.mock import patch
        from vinyl_bar import errors
        from vinyl_bar.private_fs import ensure_private_dir

        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        problems = []
        with tempfile.TemporaryDirectory() as tmp:
            cache = CoverCache(Path(tmp) / 'covers', 1000, fetch=lambda _: b'image')

            def prepare(directory):
                entered.set()
                release.wait(2)
                ensure_private_dir(directory)

            def download():
                try:
                    cache.get('https://img/1')
                except errors.VinylBarError:
                    pass  # closing is allowed to cancel the download
                except Exception as e:  # noqa: BLE001 - the test records any failure
                    problems.append(e)

            def close():
                cache.close()
                closed.set()

            with patch('vinyl_bar.panel.covers.ensure_private_dir', side_effect=prepare):
                worker = threading.Thread(target=download)
                worker.start()
                self.assertTrue(entered.wait(2))
                closer = threading.Thread(target=close)
                closer.start()
                try:
                    self.assertFalse(closed.wait(0.1), 'close returned before directory preparation finished')
                finally:
                    release.set()
                    worker.join(3)
                    closer.join(3)
            self.assertFalse(worker.is_alive())
            self.assertFalse(closer.is_alive())
            self.assertEqual(problems, [])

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
