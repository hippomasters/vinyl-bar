"""Spotify Web API client.

Every method raises vinyl_bar.errors.* and never raw `requests` errors.
The only automatic retry is one token refresh after a 401.

Built for Development Mode rules (Feb 2026): search and artist albums
return at most 10 items per request, playlist contents come from
/playlists/{id}/items (field `item`), likes use /me/library, and artist
top tracks are not available.
"""

from __future__ import annotations

import time
import urllib.parse
from dataclasses import replace
from typing import Any, Callable, Iterable, Iterator

import requests

from vinyl_bar import errors
from vinyl_bar.models import (
    Album,
    Artist,
    Device,
    Image,
    Page,
    PlaybackState,
    Playlist,
    SearchResults,
    Track,
)

API_BASE = "https://api.spotify.com/v1"
TIMEOUT_S = 10
MAX_LIMIT = 50
SEARCH_MAX_LIMIT = 10
ARTIST_ALBUMS_MAX_LIMIT = 10
LIBRARY_BATCH = 40
SEARCH_TYPES = ("track", "album", "artist", "playlist")
REPEAT_MODES = ("off", "context", "track")


class RestrictionViolated(errors.Forbidden):
    """Spotify said "Restriction violated" for a player command.

    Stock spotifyd 0.4.2 (librespot) answers every `uris` play with this
    (librespot PR #1870 fixes it). Context plays still work there.
    """

    user_message = "Spotify rejected this playback command: restriction violated"


class ServerUnavailable(errors.ApiError):
    """Spotify answered 500/502/503/504 (e.g. during a short internet drop)."""

    def __init__(self, status: int, reason: str = ""):
        super().__init__(status, reason)
        self.user_message = "Spotify is not answering. Try again in a moment."


SERVER_ERRORS = (500, 502, 503, 504)
SERVER_RETRY_DELAY_S = 1.0


_FORBIDDEN_PLAYLIST = (
    "Spotify only shows songs of playlists you own or collaborate on. You can still play it"
)


# ----------------------------------------------------------------- JSON -> models


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _int(value: Any, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _list(value: Any) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise errors.ApiError(200, "bad response from Spotify")
    return value


def _images(data: Any) -> tuple[Image, ...]:
    out = []
    for img in _list(data):
        if isinstance(img, dict) and img.get("url"):
            out.append(Image(img["url"], img.get("width"), img.get("height")))
    return tuple(out)


def _artist(d: dict) -> Artist:
    return Artist(id=_str(d.get("id")), uri=_str(d.get("uri")), name=_str(d.get("name")))


def _artists(data: Any) -> tuple[Artist, ...]:
    return tuple(_artist(a) for a in _list(data) if isinstance(a, dict))


def _album(d: dict) -> Album:
    return Album(
        id=_str(d.get("id")),
        uri=_str(d.get("uri")),
        name=_str(d.get("name")),
        artists=_artists(d.get("artists")),
        images=_images(d.get("images")),
        release_date=d.get("release_date") or None,
    )


def _track(d: Any) -> Track | None:
    """Map a track object. Returns None for episodes, local files and nulls."""
    if not isinstance(d, dict) or d.get("type", "track") != "track" or not d.get("id"):
        return None
    album = d.get("album")
    return Track(
        id=d["id"],
        uri=_str(d.get("uri")),
        name=_str(d.get("name")),
        artists=_artists(d.get("artists")),
        album=_album(album) if isinstance(album, dict) else None,
        duration_ms=_int(d.get("duration_ms")),
        explicit=bool(d.get("explicit", False)),
    )


def _playlist(d: dict) -> Playlist:
    owner = d.get("owner") or {}
    if not isinstance(owner, dict):
        raise errors.ApiError(200, "bad response from Spotify")
    count = d.get("items") or d.get("tracks") or {}
    return Playlist(
        id=_str(d.get("id")),
        uri=_str(d.get("uri")),
        name=_str(d.get("name")),
        owner_name=_str(owner.get("display_name")) or _str(owner.get("id")),
        images=_images(d.get("images")),
        total_tracks=_int(count.get("total")) if isinstance(count, dict) else 0,
    )


def _device(d: dict) -> Device | None:
    if not isinstance(d, dict) or not d.get("id"):
        return None
    vol = d.get("volume_percent")
    return Device(
        id=d["id"],
        name=_str(d.get("name")),
        type=_str(d.get("type")) or "Computer",
        is_active=bool(d.get("is_active", False)),
        volume_percent=vol if isinstance(vol, int) else None,
    )


def _page(data: Any, mapper: Callable[[Any], Any]) -> Page:
    if not isinstance(data, dict):
        return Page()
    items = []
    for raw in _list(data.get("items")):
        item = mapper(raw)
        if item is not None:
            items.append(item)
    return Page(
        items=tuple(items),
        total=_int(data.get("total")),
        offset=_int(data.get("offset")),
        limit=_int(data.get("limit")),
        has_next=bool(data.get("next")),
    )


def _maybe(mapper):
    return lambda d: mapper(d) if isinstance(d, dict) and d.get("id") else None


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(int(value), high))


def _q(id_: str) -> str:
    return urllib.parse.quote(str(id_), safe="")


def iter_all(fetch: Callable[..., Page], *args, limit: int = MAX_LIMIT,
             max_items: int | None = None) -> Iterator:
    """Yield items from every page of a paged method, e.g. iter_all(c.saved_tracks)."""
    offset = 0
    count = 0
    while True:
        page = fetch(*args, offset=offset, limit=limit)
        for item in page.items:
            yield item
            count += 1
            if max_items is not None and count >= max_items:
                return
        if not page.has_next or not page.limit:
            return
        offset = page.offset + page.limit


def _track_id(uri: str) -> str | None:
    parts = uri.split(":") if isinstance(uri, str) else []
    if len(parts) == 3 and parts[0] == "spotify" and parts[1] == "track" and parts[2]:
        return parts[2]
    return None


def play_tracks_with_fallback(client, uris: list[str], offset_uri: str | None = None,
                              device_id: str | None = None,
                              context_uri: str | None = None) -> str:
    """Play songs on a device; work around players that refuse `uris` plays.

    First a normal `uris` play. If the device answers "Restriction
    violated" (stock spotifyd), retry once as a context play starting at
    the chosen song: `context_uri` when the songs come from a known list
    (playlist, album, Liked Songs), otherwise the song's own album. The
    device is remembered for the life of `client`, so later plays go
    straight to the context play.

    Returns "uris", "context" or "album" (how it played). Raises the error
    of the play that failed; it never returns after a failed retry.
    `client` needs play(), track() and may hold a `_uris_blocked` set.
    """
    uris = list(uris or [])
    if not uris:
        raise ValueError("no songs to play")
    start = offset_uri or uris[0]
    blocked = client.__dict__.setdefault("_uris_blocked", set())
    first_error: Exception | None = None
    if device_id not in blocked:
        try:
            if offset_uri:
                client.play(device_id=device_id, uris=uris, offset_uri=offset_uri)
            else:
                client.play(device_id=device_id, uris=uris)
            return "uris"
        except RestrictionViolated as exc:
            blocked.add(device_id)
            first_error = exc
    if context_uri:
        client.play(device_id=device_id, context_uri=context_uri, offset_uri=start)
        return "context"
    tid = _track_id(start)
    if tid is None:
        raise first_error or RestrictionViolated()
    album = client.track(tid).album
    if album is None or not album.uri:
        raise first_error or RestrictionViolated()
    client.play(device_id=device_id, context_uri=album.uri, offset_uri=start)
    return "album"


# ----------------------------------------------------------------- client


class SpotifyClient:
    """Spotify Web API client.

    `session_provider` is an auth.Session-like object (with access_token(),
    optional refresh() and .http), or a callable returning one. It is loaded
    lazily, so a client can be made before the user logs in. Default:
    auth.load_session.
    """

    def __init__(self, session_provider=None, *, timeout: float = TIMEOUT_S):
        if session_provider is None:
            from vinyl_bar import auth

            session_provider = auth.load_session
        if hasattr(session_provider, "access_token"):
            self._session = session_provider
            self._provider = None
        else:
            self._session = None
            self._provider = session_provider
        self._timeout = timeout
        self._sleep = time.sleep

    # -- transport -----------------------------------------------------

    def _get_session(self):
        if self._session is None:
            self._session = self._provider()
        return self._session

    def _send(self, session, method, url, params, json_body):
        http = getattr(session, "http", None)
        if http is None:
            http = session.http = requests.Session()
        headers = {"Authorization": f"Bearer {session.access_token()}"}
        kwargs: dict[str, Any] = {"params": params, "headers": headers, "timeout": self._timeout}
        if json_body is not None:
            kwargs["json"] = json_body
        try:
            return http.request(method, url, **kwargs)
        except (requests.ConnectionError, requests.Timeout):
            raise errors.NoConnection() from None
        except requests.RequestException:
            raise errors.NoConnection() from None

    def _request(self, method: str, path: str, params: dict | None = None,
                 json_body: Any = None, *, expect_json: bool = True,
                 forbidden_message: str | None = None, retry: bool | None = None) -> Any:
        """One API call. On 500/502/503/504 it is sent once more after
        SERVER_RETRY_DELAY_S when `retry` is true (default: only for GET)."""
        session = self._get_session()
        url = API_BASE + path
        params = {k: v for k, v in (params or {}).items() if v is not None} or None
        if retry is None:
            retry = method == "GET"
        resp = self._send(session, method, url, params, json_body)
        if resp.status_code == 401:
            refresh = getattr(session, "refresh", None)
            if refresh is None:
                raise errors.NotLoggedIn()
            refresh()
            resp = self._send(session, method, url, params, json_body)
            if resp.status_code == 401:
                raise errors.NotLoggedIn()
        if retry and resp.status_code in SERVER_ERRORS:
            self._sleep(SERVER_RETRY_DELAY_S)
            resp = self._send(session, method, url, params, json_body)
        self._raise_for_status(resp, path, forbidden_message)
        if resp.status_code in (202, 204) or not resp.content:
            return None
        if not expect_json:
            return None
        try:
            body = resp.json()
        except ValueError:
            raise errors.ApiError(resp.status_code, "bad response from Spotify") from None
        expected = list if path == "/me/library/contains" else dict
        if not isinstance(body, expected):
            raise errors.ApiError(resp.status_code, "bad response from Spotify")
        return body

    @staticmethod
    def _raise_for_status(resp: requests.Response, path: str, forbidden_message: str | None):
        status = resp.status_code
        if 200 <= status < 300:
            return
        message = reason = ""
        try:
            body = resp.json()
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                message = _str(err.get("message"))
                reason = _str(err.get("reason"))
            elif isinstance(err, str):
                message = err
        except ValueError:
            pass
        if status == 429:
            try:
                retry = max(1, int(resp.headers.get("Retry-After", "1")))
            except ValueError:
                retry = 1
            if reason == "QUOTA_EXCEEDED":
                raise errors.RateLimited(
                    retry, f"Spotify app usage limit reached, try again in {retry} s"
                )
            raise errors.RateLimited(retry)
        if status == 403:
            if reason == "PREMIUM_REQUIRED" or "premium" in message.lower():
                raise errors.PremiumRequired()
            if path.startswith("/me/player") and (reason == "RESTRICTION_VIOLATED"
                    or "restriction violated" in message.lower()):
                raise RestrictionViolated()
            raise errors.Forbidden(forbidden_message)
        if status == 404 and path.startswith("/me/player"):
            raise errors.DeviceNotFound()
        if status in SERVER_ERRORS:
            raise ServerUnavailable(status, reason or message)
        raise errors.ApiError(status, reason or message)

    def _command(self, method: str, path: str, params: dict | None = None,
                 json_body: Any = None, *, retry: bool = False) -> None:
        """A write. `retry=True` only for commands that are safe to send twice."""
        self._request(method, path, params, json_body, expect_json=False, retry=retry)

    # -- reads ---------------------------------------------------------

    def playback_state(self) -> PlaybackState | None:
        data = self._request("GET", "/me/player")
        if not isinstance(data, dict):
            return None
        repeat = data.get("repeat_state")
        context = data.get("context") or {}
        return PlaybackState(
            is_playing=bool(data.get("is_playing")),
            track=_track(data.get("item")),
            progress_ms=_int(data.get("progress_ms")),
            shuffle=bool(data.get("shuffle_state")),
            repeat=repeat if repeat in REPEAT_MODES else "off",
            device=_device(data.get("device")),
            context_uri=context.get("uri") if isinstance(context, dict) and context.get("uri") else None,
        )

    def devices(self) -> list[Device]:
        data = self._request("GET", "/me/player/devices") or {}
        return [d for d in (_device(x) for x in _list(data.get("devices"))) if d is not None]

    def find_device(self, name: str) -> Device:
        wanted = name.strip().casefold()
        for dev in self.devices():
            if dev.name.strip().casefold() == wanted:
                return dev
        raise errors.DeviceNotFound()

    def user_id(self) -> str:
        """Spotify user ID of the logged-in account (cached)."""
        cached = getattr(self, "_user_id", None)
        if cached:
            return cached
        data = self._request("GET", "/me") or {}
        uid = data.get("id") if isinstance(data, dict) else None
        if not isinstance(uid, str) or not uid:
            raise errors.ApiError(500, "Spotify did not return a user ID")
        self._user_id = uid
        return uid

    def liked_context_uri(self) -> str:
        """Context URI of Liked Songs, as the Spotify app plays it."""
        return f"spotify:user:{self.user_id()}:collection"

    def queue(self) -> tuple[Track | None, list[Track]]:
        data = self._request("GET", "/me/player/queue") or {}
        current = _track(data.get("currently_playing"))
        upcoming = [t for t in (_track(x) for x in _list(data.get("queue"))) if t is not None]
        return current, upcoming

    def recently_played(self, limit: int = 20) -> list[Track]:
        data = self._request("GET", "/me/player/recently-played",
                             {"limit": _clamp(limit, 1, MAX_LIMIT)}) or {}
        out = []
        for item in _list(data.get("items")):
            t = _track(item.get("track")) if isinstance(item, dict) else None
            if t is not None:
                out.append(t)
        return out

    def _paged(self, path: str, offset: int, limit: int, mapper, max_limit: int = MAX_LIMIT,
               extra: dict | None = None, forbidden_message: str | None = None) -> Page:
        params = {"offset": max(0, int(offset)), "limit": _clamp(limit, 1, max_limit)}
        params.update(extra or {})
        data = self._request("GET", path, params, forbidden_message=forbidden_message)
        return _page(data, mapper)

    def saved_tracks(self, offset: int = 0, limit: int = 50) -> Page[Track]:
        return self._paged("/me/tracks", offset, limit,
                           lambda i: _track(i.get("track")) if isinstance(i, dict) else None)

    def saved_albums(self, offset: int = 0, limit: int = 50) -> Page[Album]:
        return self._paged("/me/albums", offset, limit,
                           lambda i: _maybe(_album)(i.get("album")) if isinstance(i, dict) else None)

    def my_playlists(self, offset: int = 0, limit: int = 50) -> Page[Playlist]:
        return self._paged("/me/playlists", offset, limit, _maybe(_playlist))

    def playlist_items(self, id: str, offset: int = 0, limit: int = 50) -> Page[Track]:  # noqa: A002
        def item(i):
            if not isinstance(i, dict):
                return None
            return _track(i.get("item") if "item" in i else i.get("track"))

        return self._paged(f"/playlists/{_q(id)}/items", offset, limit, item,
                           forbidden_message=_FORBIDDEN_PLAYLIST)

    def track(self, id: str) -> Track:  # noqa: A002
        t = _track(self._request("GET", f"/tracks/{_q(id)}"))
        if t is None:
            raise errors.ApiError(200, "bad response from Spotify")
        return t

    def album(self, id: str) -> Album:  # noqa: A002
        return _album(self._request("GET", f"/albums/{_q(id)}") or {})

    def album_tracks(self, id: str, offset: int = 0, limit: int = 50) -> Page[Track]:  # noqa: A002
        return self._paged(f"/albums/{_q(id)}/tracks", offset, limit, _track)

    def artist(self, id: str) -> Artist:  # noqa: A002
        return _artist(self._request("GET", f"/artists/{_q(id)}") or {})

    def artist_albums(self, id: str, offset: int = 0, limit: int = 10) -> Page[Album]:  # noqa: A002
        return self._paged(f"/artists/{_q(id)}/albums", offset, limit, _maybe(_album),
                           max_limit=ARTIST_ALBUMS_MAX_LIMIT,
                           extra={"include_groups": "album,single"})

    def search(self, q: str, types: Iterable[str] = SEARCH_TYPES, limit: int = 5,
               offset: int = 0) -> SearchResults:
        types = tuple(types)
        bad = [t for t in types if t not in SEARCH_TYPES]
        if bad or not types:
            raise ValueError(f"unsupported search types: {bad or types}")
        q = (q or "").strip()
        if not q:
            return SearchResults()
        data = self._request("GET", "/search", {
            "q": q,
            "type": ",".join(types),
            "limit": _clamp(limit, 1, SEARCH_MAX_LIMIT),
            "offset": max(0, int(offset)),
        }) or {}
        return SearchResults(
            tracks=_page(data.get("tracks"), _track),
            albums=_page(data.get("albums"), _maybe(_album)),
            artists=_page(data.get("artists"), _maybe(_artist)),
            playlists=_page(data.get("playlists"), _maybe(_playlist)),
        )

    def library_contains(self, uris: Iterable[str]) -> list[bool]:
        uris = list(uris)
        out: list[bool] = []
        for i in range(0, len(uris), LIBRARY_BATCH):
            chunk = uris[i:i + LIBRARY_BATCH]
            data = self._request("GET", "/me/library/contains", {"uris": ",".join(chunk)})
            if (not isinstance(data, list) or len(data) != len(chunk)
                    or any(not isinstance(value, bool) for value in data)):
                raise errors.ApiError(200, "bad response from Spotify")
            out.extend(data)
        return out

    # -- writes --------------------------------------------------------

    def transfer(self, device_id: str, play: bool = False) -> None:
        self._command("PUT", "/me/player", json_body={"device_ids": [device_id], "play": bool(play)})

    def play(self, device_id: str | None = None, context_uri: str | None = None,
             uris: list[str] | None = None, offset_uri: str | None = None,
             offset_position: int | None = None, position_ms: int = 0) -> None:
        """Start playback. With no context_uri/uris this resumes."""
        if context_uri and uris:
            raise ValueError("give context_uri or uris, not both")
        body: dict[str, Any] | None = None
        if context_uri or uris:
            body = {"context_uri": context_uri} if context_uri else {"uris": list(uris)}
            if offset_uri:
                body["offset"] = {"uri": offset_uri}
            elif offset_position is not None:
                body["offset"] = {"position": max(0, int(offset_position))}
            body["position_ms"] = max(0, int(position_ms))
        self._command("PUT", "/me/player/play", {"device_id": device_id}, body)

    def uris_blocked(self, device_id: str | None) -> bool:
        """True if this device refused a `uris` play earlier in this session."""
        return device_id in getattr(self, "_uris_blocked", ())

    def play_tracks(self, uris: list[str], offset_uri: str | None = None,
                    device_id: str | None = None, context_uri: str | None = None) -> str:
        """Play a list of songs; see play_tracks_with_fallback()."""
        return play_tracks_with_fallback(self, uris, offset_uri=offset_uri,
                                         device_id=device_id, context_uri=context_uri)

    def pause(self, device_id: str | None = None) -> None:
        self._command("PUT", "/me/player/pause", {"device_id": device_id}, retry=True)

    def resume(self, device_id: str | None = None) -> None:
        self._command("PUT", "/me/player/play", {"device_id": device_id}, retry=True)

    def next(self, device_id: str | None = None) -> None:
        # Never retried: a 5xx can come after Spotify already skipped.
        self._command("POST", "/me/player/next", {"device_id": device_id})

    def previous(self, device_id: str | None = None) -> None:
        self._command("POST", "/me/player/previous", {"device_id": device_id})

    def seek(self, ms: int, device_id: str | None = None) -> None:
        self._command("PUT", "/me/player/seek",
                      {"position_ms": max(0, int(ms)), "device_id": device_id}, retry=True)

    def set_shuffle(self, state: bool, device_id: str | None = None) -> None:
        self._command("PUT", "/me/player/shuffle",
                      {"state": "true" if state else "false", "device_id": device_id})

    def set_repeat(self, mode: str, device_id: str | None = None) -> None:
        if mode not in REPEAT_MODES:
            raise ValueError(f"repeat mode must be one of {REPEAT_MODES}")
        self._command("PUT", "/me/player/repeat", {"state": mode, "device_id": device_id})

    def set_volume(self, pct: int, device_id: str | None = None) -> None:
        self._command("PUT", "/me/player/volume",
                      {"volume_percent": _clamp(pct, 0, 100), "device_id": device_id}, retry=True)

    def add_to_queue(self, uri: str, device_id: str | None = None) -> None:
        self._command("POST", "/me/player/queue", {"uri": uri, "device_id": device_id})

    def _library(self, method: str, uris: Iterable[str]) -> None:
        uris = list(uris)
        for i in range(0, len(uris), LIBRARY_BATCH):
            self._command(method, "/me/library", {"uris": ",".join(uris[i:i + LIBRARY_BATCH])})

    def library_save(self, uris: Iterable[str]) -> None:
        self._library("PUT", uris)

    def library_remove(self, uris: Iterable[str]) -> None:
        self._library("DELETE", uris)

    # -- helpers -------------------------------------------------------

    def ensure_vinyl_device(self, settings) -> Device:
        """Find the laptop device by name and make it active (paused) if needed.

        The device ID is looked up every time and never stored: spotifyd
        derives it from the device name.
        """
        dev = self.find_device(settings.device_name)
        if not dev.is_active:
            self.transfer(dev.id, play=False)
            dev = replace(dev, is_active=True)
        return dev
