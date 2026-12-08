"""Cover art cache on disk: paths.covers_dir(), size-limited, oldest out first.

get() blocks (network), so call it from a worker thread.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from vinyl_bar import errors

MAX_IMAGE_BYTES = 5 * 1024 * 1024


def default_fetch(url: str) -> bytes:
    if url.startswith("fake://"):
        from vinyl_bar import fake

        return fake.render_cover(url, 300)
    if not url.startswith("https://"):
        raise errors.VinylBarError("Bad cover URL")
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = resp.read(MAX_IMAGE_BYTES + 1)
    except urllib.error.HTTPError as e:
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
        return path if path.exists() else None

    def get(self, url: str) -> Path:
        with self._lock:
            if self._closed:
                raise errors.VinylBarError("Cover cache is closed")
        path = self.path_for(url)
        if path.exists():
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
            self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = path.with_suffix(f".tmp{threading.get_ident()}")
            tmp.write_bytes(data)
            os.replace(tmp, path)
        self.prune()
        return path

    def _files(self):
        out = []
        try:
            entries = list(os.scandir(self.dir))
        except FileNotFoundError:
            return out
        for e in entries:
            if e.is_file() and e.name.endswith(".img"):
                st = e.stat()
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
