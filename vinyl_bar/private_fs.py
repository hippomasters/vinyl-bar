"""Private local directories and regular files (Linux, no symlink leaves).

XDG ancestors are user-selected and may be symlinks. The app directory and
its lock/data files must be owned by this user and not be symlink leaves.
"""

import os
import stat
from pathlib import Path


def ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if os.fstat(fd).st_uid != os.getuid():
            raise PermissionError("Directory belongs to another user")
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


def check_runtime_dir(path: Path) -> None:
    """Create a private runtime dir, but never chmod a supplied shared dir."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise PermissionError("Runtime directory must be owned by you with mode 0700")
    finally:
        os.close(fd)


def open_private_file(path: Path, flags: int) -> int:
    # NONBLOCK also prevents a planted FIFO from hanging the caller before
    # fstat can reject it. Check ownership/link count before changing modes.
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise PermissionError("Unsafe private file")
        os.fchmod(fd, 0o600)
        return fd
    except BaseException:
        os.close(fd)
        raise
