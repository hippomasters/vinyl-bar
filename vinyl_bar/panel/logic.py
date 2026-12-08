"""Small pure helpers for the panel (no GTK, easy to test)."""

from __future__ import annotations

from vinyl_bar import errors
from vinyl_bar.models import Image, PlaybackState, Track

# How many "next" calls we accept to jump to a queue item before playing it directly.
MAX_SKIPS = 10
SEEK_STEP_MS = 10_000
VOLUME_STEP = 5


def fmt_time(ms: int) -> str:
    s = max(0, int(ms)) // 1000
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_total(ms: int) -> str:
    minutes = round(max(0, int(ms)) / 60000)
    h, m = divmod(minutes, 60)
    if h and m:
        return f"{h} h {m} min"
    if h:
        return f"{h} h"
    return f"{m} min"


def songs(n: int) -> str:
    return f"{n:,} song" + ("" if n == 1 else "s")


def next_repeat(mode: str) -> str:
    return {"off": "context", "context": "track"}.get(mode, "off")


def step_volume(pct: int, direction: int) -> int:
    return max(0, min(100, int(pct) + VOLUME_STEP * (1 if direction > 0 else -1)))


def seek_by(progress_ms: int, duration_ms: int, delta_ms: int) -> int:
    return max(0, min(int(duration_ms), int(progress_ms) + int(delta_ms)))


def progress_now(state: PlaybackState, fetched_at: float, now: float) -> int:
    """Estimate the current position from the last fetched state."""
    p = state.progress_ms
    if state.is_playing:
        p += int((now - fetched_at) * 1000)
    dur = state.track.duration_ms if state.track else p
    return max(0, min(p, dur))


def pick_image(images: tuple[Image, ...], px: int) -> str | None:
    """Smallest image at least `px` wide (else the largest)."""
    if not images:
        return None
    sized = [i for i in images if i.width]
    if not sized:
        return images[0].url
    big_enough = sorted((i for i in sized if i.width >= px), key=lambda i: i.width)
    if big_enough:
        return big_enough[0].url
    return max(sized, key=lambda i: i.width).url


def open_url(uri: str | None) -> str | None:
    """spotify:track:ID -> https://open.spotify.com/track/ID"""
    if not uri or not uri.startswith("spotify:"):
        return None
    parts = uri.split(":")
    if parts[-1] == "collection":
        return "https://open.spotify.com/collection/tracks"
    if len(parts) >= 3:
        return f"https://open.spotify.com/{parts[-2]}/{parts[-1]}"
    return None


def plan_queue_jump(queue: list[Track], index: int, context_uri: str | None):
    """How to start queue[index].

    Spotify has no "jump to queue item" call. Near items: press Next
    index+1 times (keeps the queue intact). Far items: play from the list
    (context with offset, or the remaining songs as a list).
    """
    if index < MAX_SKIPS:
        return ("skip", index + 1)
    target = queue[index]
    if context_uri:
        return ("context", context_uri, target.uri)
    return ("uris", [t.uri for t in queue[index:]])


def error_kind(exc: Exception) -> str:
    """Which error view to show: 'login', 'player-off' or one 'line'."""
    if isinstance(exc, errors.NotLoggedIn):
        return "login"
    if isinstance(exc, errors.PlayerNotRunning):
        return "player-off"
    return "line"


def error_text(exc: Exception, elapsed: float = 0.0) -> str:
    if isinstance(exc, errors.RateLimited):
        default = f"Too many requests, try again in {exc.retry_after} s"
        if exc.user_message != default and str(exc) != default:
            return exc.user_message
        left = exc.retry_after - int(elapsed)
        if left <= 0:
            return "Too many requests, try again now"
        return f"Too many requests, try again in {left} s"
    if isinstance(exc, errors.VinylBarError):
        return exc.user_message
    return "Something went wrong"


def shortcut(key: str, ctrl: bool, typing: bool) -> str | None:
    """Map a key (Gdk key name) to an action name.

    `typing` is True while the search field has focus: then plain keys
    belong to the text field.
    """
    if key == "Escape":
        return "back"
    if ctrl:
        return {
            "Right": "next", "Left": "previous",
            "f": "search", "F": "search",
            "1": "tab-library", "2": "tab-search", "3": "tab-queue",
        }.get(key)
    if typing:
        return None
    return {
        "space": "play-pause",
        "Right": "seek-forward", "Left": "seek-back",
        "slash": "search",
    }.get(key)
