"""Pick the real Spotify client and player, or the fakes (VINYL_BAR_FAKE=1)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading

from vinyl_bar import errors
from vinyl_bar.models import LocalState


def logout_account() -> None:
    """Use the public CLI, so the panel does not depend on auth internals."""
    try:
        res = subprocess.run([sys.executable, "-m", "vinyl_bar", "logout"],
                             capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        raise errors.VinylBarError("Could not log out") from None
    if res.returncode != 0:
        raise errors.VinylBarError("Could not log out")


def fake_mode() -> bool:
    return os.environ.get("VINYL_BAR_FAKE") == "1"


class StubPlayer:
    """Minimal Player stand-in, used when fake_player.FakePlayer is missing."""

    def __init__(self, running: bool = True):
        self._running = running
        self.calls: list[str] = []

    def spotifyd_running(self) -> bool:
        return self._running

    def mpris_name(self):
        return "org.mpris.MediaPlayer2.spotifyd" if self._running else None

    def state(self) -> LocalState:
        return LocalState(status="Playing" if self._running else "Off")

    def play_pause(self):
        self.calls.append("play_pause")

    def next(self):
        self.calls.append("next")

    def previous(self):
        self.calls.append("previous")

    def volume_step(self, delta_pct: int):
        self.calls.append(f"volume_step {delta_pct}")

    def subscribe(self, callback):
        return lambda: None

    def start_spotifyd(self):
        self.calls.append("start_spotifyd")
        threading.Timer(1.2, lambda: setattr(self, "_running", True)).start()


def _fake_player(state: str):
    try:
        from vinyl_bar.fake_player import FakePlayer
    except ImportError:
        return StubPlayer(running=state != "off")
    return FakePlayer.from_env({**os.environ, "VINYL_BAR_FAKE_STATE": state})


def make_fakes(state: str | None = None):
    """Fake client + player. `state` (VINYL_BAR_FAKE_STATE): playing, paused,
    stopped, off, idle, phone, login, noconn, ratelimit, premium, forbidden."""
    from vinyl_bar.fake import FakeSpotify

    state = state or os.environ.get("VINYL_BAR_FAKE_STATE", "playing")
    delay = float(os.environ.get("VINYL_BAR_FAKE_DELAY", "0.03"))
    scenario = {"paused": "paused", "off": "idle", "idle": "idle", "stopped": "idle",
                "phone": "phone"}.get(state, "playing")
    client = FakeSpotify(scenario=scenario, delay=delay)
    if state == "login":
        client.fail("*", errors.NotLoggedIn())
    elif state == "noconn":
        client.fail("*", errors.NoConnection())
    elif state == "ratelimit":
        client.fail("*", errors.RateLimited(12), times=3)
    elif state == "premium":
        for m in ("pause", "resume", "next", "previous", "play", "seek", "set_volume",
                  "set_shuffle", "set_repeat", "transfer", "add_to_queue"):
            client.fail(m, errors.PremiumRequired())
    player_state = {"off": "off", "paused": "paused", "stopped": "stopped"}.get(state, "playing")
    return client, _fake_player(player_state)


def make_real(settings):
    from vinyl_bar import api, player

    client = api.SpotifyClient()
    return client, player.Player(client=client, settings=settings)


def make(settings):
    return make_fakes() if fake_mode() else make_real(settings)
