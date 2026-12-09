"""Conservative recovery for a live spotifyd that vanished from Connect.

Owned by the status helper's control-socket owner, on a separate thread with
its own Player and SpotifyClient. Never run network/systemctl work on GLib.
No MPRIS is normal for an idle spotifyd: only successful device-list reads
can establish loss of connection. API errors reset the evidence, not restart
it. See docs/dev/player-watchdog.md for upstream research and tradeoffs.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable

from vinyl_bar import errors, paths, settings
from vinyl_bar.private_fs import check_runtime_dir, open_private_file

CHECK_EVERY_S = 30.0
HEALTHY_EVERY_S = 60.0
SUSTAIN_S = 60.0
MAX_EVIDENCE_GAP_S = 90.0
OFFLINE_RETRY_S = 120.0
ERROR_MAX_RETRY_S = 900.0
RESTART_MIN_GAP_S = 600.0
RESTART_MAX_GAP_S = 3600.0
RECONNECT_INFO_S = 60.0
MAX_SLEEP_S = 30.0
RECONNECT_INFO = "Reconnecting the player…"


def clock() -> float:
    """Include suspend time on Linux: a sleep breaks the evidence window."""
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


def log(message: str) -> None:
    try:
        print(f"vinyl-bar watchdog: {message}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def unit_active(run=subprocess.run) -> bool:
    try:
        result = run(["systemctl", "--user", "is-active", "--quiet", "spotifyd"],
                     capture_output=True, timeout=5)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def restart_unit(run=subprocess.run) -> bool:
    try:
        result = run(["systemctl", "--user", "restart", "spotifyd"],
                     capture_output=True, timeout=20)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def device_listed(devices, name: str) -> bool:
    wanted = name.strip().casefold()
    return any(d.name.strip().casefold() == wanted for d in devices)


def write_restart_marker(*, now: float | None = None) -> None:
    """A private, no-follow runtime hint, not evidence of a disconnect."""
    try:
        path = paths.watchdog_file()
        check_runtime_dir(path.parent)
        fd = open_private_file(path, os.O_WRONLY | os.O_CREAT)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.seek(0)
            stream.truncate()
            json.dump({"restarted_at": clock() if now is None else now}, stream)
    except OSError as exc:
        log(f"cannot write reconnect hint: {exc}")


def restarted_recently(*, now: float | None = None) -> bool:
    try:
        path = paths.watchdog_file()
        check_runtime_dir(path.parent)
        fd = open_private_file(path, os.O_RDONLY)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            data = json.loads(stream.read(1024))
        at = data.get("restarted_at") if isinstance(data, dict) else None
        if type(at) not in (int, float) or not math.isfinite(at):
            return False
        elapsed = (clock() if now is None else now) - at
        return 0 <= elapsed < RECONNECT_INFO_S
    except (OSError, ValueError):
        return False


class PlayerWatchdog:
    """Single-threaded state machine; request_check is thread-safe.

    poll returns a bounded sleep delay. A command may bring a healthy check
    forward, but never bypass the 30 s floor or any error/429 cooldown.
    """

    def __init__(self, player, client_factory: Callable, *, settings_loader=settings.load,
                 run=subprocess.run, clock: Callable = clock, log: Callable = log,
                 logged_in: Callable = lambda: paths.credentials_file().exists(),
                 on_restart: Callable = write_restart_marker, player_factory: Callable | None = None):
        self.player = player
        self._player_factory = player_factory
        self._client_factory = client_factory
        self._client = None
        self._settings_loader = settings_loader
        self._run = run
        self._clock = clock
        self._sink = log
        self._last_log: str | None = None
        self._logged_in = logged_in
        self._on_restart = on_restart
        self._requested = threading.Event()
        self._next_check = 0.0
        self._not_before = 0.0
        self._last_missing: float | None = None
        self._missing_since: float | None = None
        self._missing_count = 0
        self._last_restart: float | None = None
        self._restart_gap = RESTART_MIN_GAP_S
        self._unrecovered = False
        self._error_delay = CHECK_EVERY_S
        self._target = None

    def request_check(self) -> None:
        self._requested.set()

    def _log(self, message: str) -> None:
        """Log each decision, but a repeated one only once: a healthy or
        ineligible helper checks every 30 s and must not flood the log."""
        if message != self._last_log:
            self._last_log = message
            self._sink(message)

    def _reset_evidence(self) -> None:
        self._missing_since = self._last_missing = None
        self._missing_count = 0

    def _healthy(self) -> None:
        self._reset_evidence()
        self._restart_gap = RESTART_MIN_GAP_S
        self._unrecovered = False

    def _settings(self):
        """Live settings, or None when they cannot be read. Unknown settings
        (which device name?) must never lead to a restart."""
        try:
            return self._settings_loader()
        except Exception:  # noqa: BLE001 - a bad settings file is "unknown"
            return None

    def _eligible(self, current) -> bool:
        return (current is not None and current.player_watchdog and self._logged_in()
                and self.player.can_start_player())

    def _delay(self, now: float) -> float:
        return min(MAX_SLEEP_S, max(0.01, self._next_check - now))

    def poll(self) -> float:
        now = self._clock()
        if self._requested.is_set():
            self._requested.clear()
            self._next_check = min(self._next_check, max(now, self._not_before))
        if now < self._next_check:
            return self._delay(now)
        self._next_check = now + CHECK_EVERY_S
        try:
            return self._check(now)
        except Exception as exc:  # noqa: BLE001 - unknown is not disconnected
            self._reset_evidence()
            self._error_delay = min(ERROR_MAX_RETRY_S, max(60.0, self._error_delay * 2))
            self._not_before = self._next_check = self._clock() + self._error_delay
            self._log(f"not restarting: check failed ({exc}); retry in {self._error_delay:g} s")
            return self._delay(self._clock())

    def _check(self, now: float) -> float:
        current = self._settings()
        if current is None:
            self._reset_evidence()
            self._log("not restarting: cannot read the settings")
            return self._delay(now)
        target = (current.device_name, current.mpris_bus_prefix)
        if self._target != target:
            self._reset_evidence()
            if self._player_factory is not None:
                self.player = self._player_factory(current)
            self._target = target
        if not self._eligible(current):
            self._reset_evidence()
            self._log("not restarting: watchdog disabled, not logged in, or not a systemd spotifyd player")
            return self._delay(now)
        # D-Bus errors must not look like absence (Player.mpris_name is a
        # best-effort UI method); real Player supplies a strict probe.
        probe = getattr(self.player, "watchdog_mpris_name", self.player.mpris_name)
        if probe():
            self._healthy()
            self._log("not restarting: MPRIS player is present")
            return self._delay(now)
        if not unit_active(self._run):
            self._reset_evidence()
            self._log("not restarting: spotifyd user unit is not active")
            return self._delay(now)
        if self._client is None:
            self._client = self._client_factory()
        # Player settings are a per-instance snapshot; rebuild the watchdog's
        # own instance in status when settings change (no shared action client).
        try:
            devices = self._client.devices()
        except errors.NoConnection:
            self._reset_evidence()
            self._not_before = self._next_check = self._clock() + OFFLINE_RETRY_S
            self._log(f"not restarting: offline; retry in {OFFLINE_RETRY_S:g} s")
            return self._delay(self._clock())
        except errors.RateLimited as exc:
            self._reset_evidence()
            delay = max(60.0, exc.retry_after)
            self._not_before = self._next_check = self._clock() + delay
            self._log(f"not restarting: Spotify rate limited (429); retry in {delay:g} s")
            return self._delay(self._clock())
        now = self._clock()   # slow network calls do not consume the confirmation window
        self._error_delay = CHECK_EVERY_S
        self._not_before = self._next_check = now + CHECK_EVERY_S
        if device_listed(devices, current.device_name):
            self._healthy()
            self._next_check = now + HEALTHY_EVERY_S
            self._log(f'not restarting: "{current.device_name}" is listed on Spotify')
            return self._delay(now)
        if (self._last_missing is None or now - self._last_missing > MAX_EVIDENCE_GAP_S):
            self._reset_evidence()
        if self._missing_since is None:
            self._missing_since = now
        self._last_missing = now
        self._missing_count += 1
        elapsed = now - self._missing_since
        self._log(f'"{current.device_name}" is not in the Spotify device list '
                  f'({self._missing_count} checks, {elapsed:g} s)')
        if elapsed < SUSTAIN_S or self._missing_count < 2:
            self._log("not restarting: waiting for sustained absence")
            return self._delay(now)
        if self._last_restart is not None and now - self._last_restart < self._restart_gap:
            remaining = self._restart_gap - (now - self._last_restart)
            self._log(f"not restarting: restart cooldown ({remaining:g} s left)")
            return self._delay(now)
        # Recheck the local signals and live settings after the HTTP call.
        # A stopped service must never be started by this watchdog.
        latest = self._settings()
        if (not self._eligible(latest)
                or (latest.device_name, latest.mpris_bus_prefix) != self._target
                or probe() or not unit_active(self._run)):
            self._reset_evidence()
            self._log("not restarting: player, unit or settings changed during check")
            return self._delay(now)
        # Claim the interval before systemctl: failure still consumes the slot.
        self._last_restart = now
        if self._unrecovered:
            self._restart_gap = min(RESTART_MAX_GAP_S, self._restart_gap * 2)
        self._unrecovered = True
        self._reset_evidence()
        self._log("restarting spotifyd: active unit, no MPRIS and sustained absence from Spotify")
        if restart_unit(self._run):
            self._on_restart()
            self._log("restarted spotifyd; waiting for its Spotify connection")
        else:
            self._log("spotifyd restart failed; restart cooldown still applies")
        self._not_before = self._next_check = self._clock() + CHECK_EVERY_S
        return self._delay(self._clock())


class WatchdogThread(threading.Thread):
    """One daemon owned by status; never queues work on the action worker."""

    def __init__(self, dog, *, log: Callable = log, error_delay=MAX_SLEEP_S):
        super().__init__(name="vinyl-bar-watchdog", daemon=True)
        self.dog = dog
        self._halt = threading.Event()
        self._wake = threading.Event()
        self._log = log
        self._error_delay = error_delay

    def wake(self) -> None:
        self._wake.set()

    def request_check(self) -> None:
        self.dog.request_check()
        self.wake()

    def stop(self, timeout=2.0) -> None:
        self._halt.set()
        self.wake()
        self.join(timeout)

    def run(self) -> None:
        while not self._halt.is_set():
            self._wake.clear()
            try:
                delay = self.dog.poll()
            except Exception as exc:  # noqa: BLE001 - don't silently lose recovery
                self._log(f"watchdog check failed: {exc}")
                delay = self._error_delay
            self._wake.wait(delay)
