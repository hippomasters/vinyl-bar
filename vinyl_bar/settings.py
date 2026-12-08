"""User settings stored as JSON."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass

from vinyl_bar import paths
from vinyl_bar.private_fs import ensure_private_dir


@dataclass
class Settings:
    device_name: str = "Vinyl"
    notify_on_track_change: bool = False
    swipe_reverse: bool = False
    cover_cache_mb: int = 50
    vinyl_env_path: str | None = None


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
        if name == "vinyl_env_path":
            ok = value is None or isinstance(value, str)
        else:
            ok = type(value) is type(default)
        if name == "device_name":
            ok = ok and bool(value.strip())
        elif name == "cover_cache_mb":
            ok = ok and value > 0
        if ok:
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
