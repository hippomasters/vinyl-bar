"""XDG file locations."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

APP = "vinyl-bar"


def _xdg(var: str, default: str) -> Path:
    value = os.environ.get(var)
    return Path(value) if value and os.path.isabs(value) else Path.home() / default


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / APP


def cache_dir() -> Path:
    return _xdg("XDG_CACHE_HOME", ".cache") / APP


def runtime_dir() -> Path:
    value = os.environ.get("XDG_RUNTIME_DIR")
    if value and os.path.isabs(value):
        return Path(value)
    # Runtime locks/socket must survive logout's cache deletion. Callers
    # verify ownership and mode 0700 before using this predictable directory.
    return Path(tempfile.gettempdir()) / f"{APP}-{os.getuid()}"


def credentials_file() -> Path:
    return config_dir() / "credentials.json"


def settings_file() -> Path:
    return config_dir() / "settings.json"


def covers_dir() -> Path:
    return cache_dir() / "covers"


def control_socket() -> Path:
    return runtime_dir() / "vinyl-bar.sock"


def watchdog_file() -> Path:
    """When the player watchdog last restarted the player (read by the panel)."""
    return runtime_dir() / "player-watchdog.json"
