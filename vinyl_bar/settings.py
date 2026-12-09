"""User settings stored as JSON."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass

from vinyl_bar import paths
from vinyl_bar.private_fs import ensure_private_dir

PANEL_ANCHORS = ("auto", "bottom-right", "bottom-left", "top-right", "top-left",
                 "bottom-center", "top-center")
PANEL_MODES = ("auto", "layer", "window")
PANEL_MARGIN_MAX = 1000
MPRIS_BASE = "org.mpris.MediaPlayer2."
# "auto", or a full MPRIS bus name prefix such as org.mpris.MediaPlayer2.spotify
_MPRIS_PREFIX_RE = re.compile(r"org\.mpris\.MediaPlayer2(\.[A-Za-z0-9_-]+)+")


@dataclass
class Settings:
    device_name: str = "Vinyl"
    notify_on_track_change: bool = False
    swipe_reverse: bool = False
    cover_cache_mb: int = 50
    vinyl_env_path: str | None = None
    # Which local player to watch over MPRIS. "auto": spotifyd, then the
    # official Spotify app, then any MPRIS player named like Spotify.
    mpris_bus_prefix: str = "auto"
    # Panel placement (used by the panel).
    panel_anchor: str = "auto"
    panel_margin: int = 56  # Waybar 38 + gap 10 + 8
    panel_mode: str = "auto"
    # `vinyl-bar status` restarts spotifyd (systemd user unit) when it runs but
    # has lost its Spotify connection. See vinyl_bar/watchdog.py.
    player_watchdog: bool = True


def valid_mpris_prefix(value) -> bool:
    return isinstance(value, str) and (value == "auto" or bool(_MPRIS_PREFIX_RE.fullmatch(value)))


def _valid(name: str, value, default) -> bool:
    if name == "vinyl_env_path":
        return value is None or isinstance(value, str)
    if type(value) is not type(default):
        return False
    if name == "device_name":
        return bool(value.strip())
    if name == "cover_cache_mb":
        return value > 0
    if name == "mpris_bus_prefix":
        return valid_mpris_prefix(value)
    if name == "panel_anchor":
        return value in PANEL_ANCHORS
    if name == "panel_mode":
        return value in PANEL_MODES
    if name == "panel_margin":
        return 0 <= value <= PANEL_MARGIN_MAX
    return True


def load() -> Settings:
    path = paths.settings_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    if not isinstance(data, dict):
        return Settings()
    valid = {}
    for name, default in asdict(Settings()).items():
        value = data.get(name, default)
        if _valid(name, value, default):
            valid[name] = value
    return Settings(**valid)


def save(settings: Settings) -> None:
    path = paths.settings_file()
    ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(asdict(settings), stream, indent=2)
            stream.write("\n")
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
