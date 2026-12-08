"""Window mode: remember that the panel just closed on focus loss.

A click on the bar icon first takes focus from the panel window (so it
closes), then Waybar runs `vinyl-bar toggle`. Without this mark the toggle
would open the panel again. The mark is an empty file in the runtime dir;
only its time matters. No GTK here.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from vinyl_bar import paths
from vinyl_bar.private_fs import check_runtime_dir, open_private_file

NAME = "vinyl-bar-panel.closed"
WINDOW_S = 0.8


def mark_path() -> Path:
    return paths.runtime_dir() / NAME


def mark_closed(path: Path | None = None, now: float | None = None) -> None:
    path = mark_path() if path is None else path
    try:
        check_runtime_dir(path.parent)
        fd = open_private_file(path, os.O_WRONLY | os.O_CREAT)
        try:
            t = time.time() if now is None else now
            os.utime(fd, (t, t))
        finally:
            os.close(fd)
    except OSError:
        pass  # only a convenience; never stop the panel from closing


def just_closed(path: Path | None = None, now: float | None = None,
                window: float = WINDOW_S) -> bool:
    """True once if the panel closed less than `window` seconds ago."""
    path = mark_path() if path is None else path
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    now = time.time() if now is None else now
    recent = 0 <= now - info.st_mtime < window
    if recent:
        try:
            os.unlink(path)  # one swallowed tap per close
        except OSError:
            pass
    return recent
