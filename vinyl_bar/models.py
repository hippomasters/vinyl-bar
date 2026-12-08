"""Plain data types shared by all parts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Generic, Literal, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class Image:
    url: str
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class Artist:
    id: str
    uri: str
    name: str


@dataclass(frozen=True)
class Album:
    id: str
    uri: str
    name: str
    artists: tuple[Artist, ...] = ()
    images: tuple[Image, ...] = ()
    release_date: str | None = None


@dataclass(frozen=True)
class Track:
    id: str
    uri: str
    name: str
    artists: tuple[Artist, ...] = ()
    album: Album | None = None
    duration_ms: int = 0
    explicit: bool = False


@dataclass(frozen=True)
class Playlist:
    id: str
    uri: str
    name: str
    owner_name: str = ""
    images: tuple[Image, ...] = ()
    total_tracks: int = 0


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    type: str = "Computer"
    is_active: bool = False
    volume_percent: int | None = None


Repeat = Literal["off", "context", "track"]


@dataclass(frozen=True)
class PlaybackState:
    is_playing: bool
    track: Track | None = None
    progress_ms: int = 0
    shuffle: bool = False
    repeat: Repeat = "off"
    device: Device | None = None
    context_uri: str | None = None


@dataclass(frozen=True)
class Page(Generic[T]):
    items: tuple[T, ...] = ()
    total: int = 0
    offset: int = 0
    limit: int = 0
    has_next: bool = False


@dataclass(frozen=True)
class SearchResults:
    tracks: Page[Track] = field(default_factory=Page)
    albums: Page[Album] = field(default_factory=Page)
    artists: Page[Artist] = field(default_factory=Page)
    playlists: Page[Playlist] = field(default_factory=Page)


LocalStatus = Literal["Playing", "Paused", "Stopped", "Off"]


@dataclass(frozen=True)
class LocalState:
    """What the local player (spotifyd over MPRIS) reports."""

    status: LocalStatus = "Off"
    title: str = ""
    artist: str = ""
    album: str = ""
    length_us: int = 0
    position_us: int = 0
    art_url: str = ""
    volume: float | None = None
