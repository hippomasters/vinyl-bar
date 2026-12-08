"""Cover art cache on disk: paths.covers_dir(), size-limited, oldest out first.

get() blocks (network), so call it from a worker thread.
"""

from __future__ import annotations

import hashlib
import os
import threading
import tempfile
import stat
import time
import urllib.error
import urllib.request
from pathlib import Path

from vinyl_bar import errors
from vinyl_bar.private_fs import ensure_private_dir

MAX_IMAGE_BYTES = 5 * 1024 * 1024


class HTTPSOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            fp.close()  # refused: do not leave the response to the garbage collector
            raise errors.VinylBarError("Bad cover redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def default_fetch(url: str) -> bytes:
    if url.startswith("fake://"):
        from vinyl_bar import fake

        return fake.render_cover(url, 300)
    if not url.startswith("https://"):
        raise errors.VinylBarError("Bad cover URL")
    try:
        opener = urllib.request.build_opener(HTTPSOnlyRedirect())
        with opener.open(url, timeout=10) as resp:
            data = resp.read(MAX_IMAGE_BYTES + 1)
    except urllib.error.HTTPError as e:
        e.close()
        raise errors.ApiError(e.code, "cover") from None
    except (urllib.error.URLError, OSError, TimeoutError):
        raise errors.NoConnection() from None
    if len(data) > MAX_IMAGE_BYTES:
        raise errors.VinylBarError("Cover image too large")
    return data


class CoverCache:
    def __init__(self, directory: Path, max_bytes: int, fetch=default_fetch):
        self.dir = Path(directory)
        self.max_bytes = int(max_bytes)
        self._fetch = fetch
        self._lock = threading.Lock()
        self._closed = False

    def path_for(self, url: str) -> Path:
        return self.dir / (hashlib.sha1(url.encode()).hexdigest() + ".img")

    def cached(self, url: str) -> Path | None:
        path = self.path_for(url)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        return path if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() else None

    def get(self, url: str) -> Path:
        with self._lock:
            if self._closed:
                raise errors.VinylBarError("Cover cache is closed")
            # Serialize directory preparation with close(): logout must not
            # delete the cache and then have this worker recreate its directory.
            ensure_private_dir(self.dir)
            path = self.path_for(url)
            if self.cached(url) is not None:
                now = time.time()
                try:
                    os.utime(path, (now, now))  # mark as recently used
                except OSError:
                    pass
                return path
        data = self._fetch(url)
        with self._lock:
            if self._closed:
                raise errors.VinylBarError("Cover cache is closed")
            ensure_private_dir(self.dir)
            fd, temporary = tempfile.mkstemp(prefix=".cover-", dir=self.dir)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                os.replace(temporary, path)
            finally:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
        self.prune()
        return path

    def _files(self):
        out = []
        try:
            entries = list(os.scandir(self.dir))
        except FileNotFoundError:
            return out
        for e in entries:
            if e.is_file(follow_symlinks=False) and e.name.endswith(".img"):
                st = e.stat(follow_symlinks=False)
                out.append((st.st_mtime, st.st_size, Path(e.path)))
        return out

    def size(self) -> int:
        return sum(s for _, s, _ in self._files())

    def prune(self) -> None:
        with self._lock:
            files = sorted(self._files())
            total = sum(s for _, s, _ in files)
            for _, s, p in files:
                if total <= self.max_bytes:
                    break
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass
                total -= s

    def close(self) -> None:
        """Block future writes, including downloads already in flight (logout)."""
        with self._lock:
            self._closed = True

    def clear(self) -> None:
        with self._lock:
            for _, _, p in self._files():
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass
