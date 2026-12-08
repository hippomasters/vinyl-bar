"""User settings stored as JSON."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields

from vinyl_bar import paths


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
    except (FileNotFoundError, ValueError):
        return Settings()
    known = {f.name for f in fields(Settings)}
    return Settings(**{k: v for k, v in data.items() if k in known})


def save(settings: Settings) -> None:
    path = paths.settings_file()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
