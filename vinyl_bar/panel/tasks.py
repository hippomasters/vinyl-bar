"""Run blocking calls off the GTK main thread.

Results come back through `post` (GLib.idle_add in the app), so callbacks
always run on the main thread. A `key` makes a request replace any older
request with the same key: the older result is dropped (e.g. a search that
was typed over).
"""

from __future__ import annotations

import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

from vinyl_bar import errors


class Tasks:
    def __init__(self, post, workers: int = 4):
        self._post = post
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vinyl")
        self._gen: dict[str, int] = {}
        self._lock = threading.Lock()
        self._pending = 0

    def idle(self) -> bool:
        with self._lock:
            return self._pending == 0

    def cancel(self, key: str) -> None:
        with self._lock:
            self._gen[key] = self._gen.get(key, 0) + 1

    def run(self, fn, *args, done=None, fail=None, key: str | None = None, **kwargs) -> None:
        with self._lock:
            gen = None
            if key is not None:
                gen = self._gen.get(key, 0) + 1
                self._gen[key] = gen
            self._pending += 1

        def current() -> bool:
            if key is None:
                return True
            with self._lock:
                return self._gen.get(key) == gen

        def deliver(cb, value):
            if cb is not None and current():
                cb(value)
            return False  # for GLib.idle_add: run once

        def work():
            try:
                if not current():
                    return
                try:
                    result = fn(*args, **kwargs)
                except errors.VinylBarError as e:
                    self._post(deliver, fail, e)
                    return
                except Exception as e:  # a bug, not a Spotify error: log it
                    traceback.print_exception(e, file=sys.stderr)
                    self._post(deliver, fail, errors.VinylBarError())
                    return
                self._post(deliver, done, result)
            finally:
                with self._lock:
                    self._pending -= 1

        self._pool.submit(work)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
