"""`vinyl-bar ctl <command>`: the client side of the bar controls.

Waybar starts a new process for every click or scroll step, so this must be
cheap. It sends one word to the running status helper over a UNIX datagram
socket and exits. The helper owns the debounce locks.

If no helper is running (no socket, or a stale one), ctl does the action
itself through player.Player. The same debounce rules then apply, kept in a
small state file under a file lock, so a burst of separate ctl processes
still gives at most one song change. The Hyprland gesture relies on this when
Waybar is not running.

Keep the fast path light: no gi, json or typing imports at module level.
"""

from __future__ import annotations

import errno
import os
import socket
import sys
import time
from collections.abc import Callable
from pathlib import Path

from vinyl_bar import paths

COMMANDS = ("next", "prev", "toggle", "play-pause", "vol-up", "vol-down")
TRACK_COMMANDS = ("next", "prev")
VOLUME_COMMANDS = ("vol-up", "vol-down")
# Sent over the socket by the native Waybar module (native/module.c), one per
# recognized gesture. Not `vinyl-bar ctl` words, and not debounced: the module
# already sends exactly one song change per swipe. "g-vol" takes a signed
# percent: "g-vol +10", "g-vol -5".
GESTURE_COMMANDS = ("g-next", "g-prev", "g-vol")
GESTURE_TRACK_COMMANDS = ("g-next", "g-prev")
GESTURE_VOLUME_MAX_PCT = 100
# Sent over the socket by the panel when a command failed with "player not
# found": the status helper's player watchdog then checks the connection now.
WATCHDOG_CHECK = "watchdog-check"

TRACK_LOCK_S = 1.0          # at most one song change per second
VOLUME_AFTER_TRACK_S = 0.5  # ignore volume steps right after a song change
VOLUME_STEP_PCT = 5

USAGE = "usage: vinyl-bar ctl next|prev|toggle|play-pause|vol-up|vol-down"


def parse_message(text: str) -> tuple[str, int | None] | None:
    """A socket message -> (word, argument), or None if it is not valid.

    "next" -> ("next", None); "g-vol -5" -> ("g-vol", -5).
    """
    if text in COMMANDS or text in GESTURE_TRACK_COMMANDS or text == WATCHDOG_CHECK:
        return (text, None)
    word, sep, arg = text.partition(" ")
    if word != "g-vol" or not sep:
        return None
    digits = arg[1:] if arg[:1] in ("+", "-") else arg
    if not (digits.isascii() and digits.isdigit()) or len(digits) > 3:
        return None
    pct = int(arg)
    if pct == 0 or abs(pct) > GESTURE_VOLUME_MAX_PCT:
        return None
    return ("g-vol", pct)


class Debouncer:
    """Decides which commands to keep. Times come from a monotonic clock."""

    def __init__(self, track_lock_s: float = TRACK_LOCK_S,
                 volume_after_track_s: float = VOLUME_AFTER_TRACK_S):
        self.track_lock_s = track_lock_s
        self.volume_after_track_s = volume_after_track_s
        self.last_track: float | None = None

    def _since_track(self, now: float) -> float:
        if self.last_track is None or now < self.last_track:
            # never, or the clock restarted (reboot with a kept state file)
            return float("inf")
        return now - self.last_track

    def allows(self, cmd: str, now: float) -> bool:
        if cmd in TRACK_COMMANDS:
            return self._since_track(now) >= self.track_lock_s
        if cmd in VOLUME_COMMANDS:
            return self._since_track(now) >= self.volume_after_track_s
        return True  # gesture words, play/pause

    def commit(self, cmd: str, now: float) -> None:
        if cmd in TRACK_COMMANDS or cmd in GESTURE_TRACK_COMMANDS:
            self.last_track = now

    def accept(self, cmd: str, now: float) -> bool:
        if not self.allows(cmd, now):
            return False
        self.commit(cmd, now)
        return True

    def to_dict(self) -> dict:
        return {"last_track": self.last_track}

    @classmethod
    def from_dict(cls, data) -> "Debouncer":
        d = cls()
        value = data.get("last_track") if isinstance(data, dict) else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            d.last_track = float(value)
        return d


def action_for(cmd: str, reverse: bool = False, arg: int | None = None) -> tuple:
    """Map a command word to a Player call: (method, *args)."""
    if cmd in TRACK_COMMANDS or cmd in GESTURE_TRACK_COMMANDS:
        forward = (cmd in ("next", "g-next")) != reverse
        return ("next",) if forward else ("previous",)
    if cmd == "g-vol":
        if not isinstance(arg, int) or isinstance(arg, bool):
            raise ValueError(cmd)
        return ("volume_step", arg)
    if cmd == "vol-up":
        return ("volume_step", VOLUME_STEP_PCT)
    if cmd == "vol-down":
        return ("volume_step", -VOLUME_STEP_PCT)
    if cmd in ("toggle", "play-pause"):
        return ("play_pause",)
    raise ValueError(cmd)


def perform(player, action: tuple) -> None:
    getattr(player, action[0])(*action[1:])


def send(cmd: str, path: Path | None = None) -> bool:
    """Send cmd to the helper. False if no helper is listening."""
    target = str(path or paths.control_socket())
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC)
    try:
        sock.setblocking(False)
        sock.sendto(cmd.encode("ascii"), target)
        return True
    except (FileNotFoundError, ConnectionRefusedError, NotADirectoryError):
        return False
    except BlockingIOError:
        return True  # helper alive but busy: drop this one step
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.ENOBUFS):
            return True
        return False
    finally:
        sock.close()


def _state_files() -> tuple[Path, Path]:
    base = paths.runtime_dir()
    return base / "vinyl-bar-ctl.lock", base / "vinyl-bar-ctl.json"


def _default_player():
    from vinyl_bar.player import Player  # core; imported only on the slow path
    return Player()


def _default_settings():
    from vinyl_bar import settings
    return settings.load()


def run_direct(cmd: str, player_factory: Callable | None = None,
               clock: Callable[[], float] = time.monotonic,
               settings_loader: Callable | None = None) -> int:
    """Do cmd without the helper, under a file lock with the same debounce."""
    import fcntl  # slow path only
    import json
    import tempfile
    from vinyl_bar.private_fs import check_runtime_dir, open_private_file

    lock_path, state_path = _state_files()
    check_runtime_dir(lock_path.parent)
    fd = open_private_file(lock_path, os.O_RDWR | os.O_CREAT)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # another ctl is doing an action right now: part of a burst
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        debouncer = Debouncer.from_dict(data)
        now = clock()
        if not debouncer.allows(cmd, now):
            return 0
        reverse = bool(getattr((settings_loader or _default_settings)(), "swipe_reverse", False))
        try:
            player = (player_factory or _default_player)()
            perform(player, action_for(cmd, reverse))
        except Exception as exc:  # noqa: BLE001 - report any failure in one line
            print(f"vinyl-bar: {getattr(exc, 'user_message', None) or exc}", file=sys.stderr)
            return 1
        debouncer.commit(cmd, now)
        tmp_fd, tmp = tempfile.mkstemp(prefix=".vinyl-bar-ctl-", dir=state_path.parent)
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as stream:
                json.dump(debouncer.to_dict(), stream)
            os.replace(tmp, state_path)
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
        return 0
    finally:
        os.close(fd)


def run(argv: list[str], player_factory: Callable | None = None,
        clock: Callable[[], float] = time.monotonic,
        settings_loader: Callable | None = None) -> int:
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(USAGE, file=sys.stderr)
        return 2
    cmd = argv[0]
    if send(cmd):
        return 0
    try:
        return run_direct(cmd, player_factory, clock, settings_loader)
    except OSError:
        print("vinyl-bar: Cannot use private control files in the runtime directory", file=sys.stderr)
        return 1


main = run

if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
