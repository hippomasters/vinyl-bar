"""FakePlayer: an in-memory stand-in for player.Player.

Used by tests and by UI work (VINYL_BAR_FAKE=1). It has the same public
methods as player.Player, keeps a settable models.LocalState, records every
call in .calls, and can be told to raise any error per method via .fail.
"""

from __future__ import annotations

import dataclasses
import threading
from typing import Callable

from vinyl_bar import errors
from vinyl_bar.models import LocalState

MPRIS_NAME = "org.mpris.MediaPlayer2.spotifyd.instance4242"

# Same invented song as the mock-ups.
DEMO = LocalState(status="Playing", title="Paper Lanterns", artist="Juniper Vale",
                  album="Low Tide Hours", length_us=225_000_000, position_us=83_000_000,
                  volume=0.6)


class FakePlayer:
    def __init__(self, state: LocalState | None = None, running: bool | None = None):
        self._state = state or LocalState()
        self._running = (self._state.status != "Off") if running is None else running
        self._subscribers: list[Callable[..., None]] = []
        self._lock = threading.Lock()
        self.calls: list[tuple] = []
        # method name -> exception to raise, e.g. fail["next"] = PlayerNotRunning()
        self.fail: dict[str, BaseException] = {}
        # Whether `systemctl --user start spotifyd` can start the player.
        self.can_start = True

    @classmethod
    def from_env(cls, env=None) -> "FakePlayer":
        """Demo player for VINYL_BAR_FAKE=1. VINYL_BAR_FAKE_STATE picks
        playing (default), paused, stopped or off."""
        import os
        env = env if env is not None else os.environ
        name = env.get("VINYL_BAR_FAKE_STATE", "playing")
        # VINYL_BAR_FAKE_PLAYER=other: a player that systemd cannot start
        # (e.g. the official Spotify app), so the panel shows no start button.
        can_start = env.get("VINYL_BAR_FAKE_PLAYER", "spotifyd") != "other"
        if name == "off":
            p = cls(LocalState(status="Off"))
        elif name == "stopped":
            p = cls(LocalState(status="Stopped", volume=0.6))
        else:
            p = cls(dataclasses.replace(DEMO, status="Paused" if name == "paused" else "Playing"))
        p.can_start = can_start
        return p

    # --- test helpers -------------------------------------------------
    def set_state(self, state: LocalState, running: bool | None = None, notify: bool = True) -> None:
        with self._lock:
            self._state = state
            self._running = (state.status != "Off") if running is None else running
        if notify:
            self.emit()

    def emit(self) -> None:
        """Call every subscriber, like an MPRIS PropertiesChanged signal."""
        for callback in list(self._subscribers):
            callback()

    def count(self, name: str) -> int:
        return sum(1 for c in self.calls if c[0] == name)

    def _check(self, name: str) -> None:
        exc = self.fail.get(name)
        if exc is not None:
            raise exc

    def _record(self, *call) -> None:
        with self._lock:
            self.calls.append(call)

    def _need_player(self) -> None:
        if not self._running:
            raise errors.PlayerNotRunning()

    def _update(self, **changes) -> None:
        with self._lock:
            self._state = dataclasses.replace(self._state, **changes)
        self.emit()

    # --- Player interface -----------------------------------------------
    def spotifyd_running(self) -> bool:
        self._check("spotifyd_running")
        return self._running

    def player_running(self) -> bool:
        return self.spotifyd_running()

    def can_start_player(self) -> bool:
        self._check("can_start_player")
        return self.can_start

    def mpris_name(self) -> str | None:
        self._check("mpris_name")
        if self._running and self._state.status in ("Playing", "Paused"):
            return MPRIS_NAME
        return None

    def state(self) -> LocalState:
        self._check("state")
        return self._state

    def play_pause(self) -> None:
        self._record("play_pause")
        self._check("play_pause")
        self._need_player()
        status = self._state.status
        if status == "Playing":
            self._update(status="Paused")
        elif status in ("Paused", "Stopped"):
            self._update(status="Playing")

    def next(self) -> None:
        self._record("next")
        self._check("next")
        self._need_player()

    def previous(self) -> None:
        self._record("previous")
        self._check("previous")
        self._need_player()

    def volume_step(self, delta_pct: int) -> None:
        self._record("volume_step", delta_pct)
        self._check("volume_step")
        self._need_player()
        current = self._state.volume if self._state.volume is not None else 1.0
        self._update(volume=round(min(1.0, max(0.0, current + delta_pct / 100)), 4))

    def subscribe(self, callback: Callable[..., None]) -> None:
        self._check("subscribe")
        self._subscribers.append(callback)

    def start_spotifyd(self) -> None:
        self._record("start_spotifyd")
        self._check("start_spotifyd")
        if not self._running:
            self.set_state(dataclasses.replace(self._state, status="Stopped"), running=True)
