"""FakeSpotify: an in-memory stand-in for api.SpotifyClient.

Used by tests and by the panel when VINYL_BAR_FAKE=1. All data is invented
and the same on every run. Any method can be told to raise an error:

    sp = FakeSpotify()
    sp.fail("*", errors.NotLoggedIn())            # every call fails
    sp.fail("next", errors.RateLimited(12), times=1)
    sp.clear_failures()

Cover art URLs look like ``fake://cover/<style>/<seed>``; render_cover()
draws them (needs pycairo).
"""

from __future__ import annotations

import functools
import hashlib
import os
import threading
import time
from dataclasses import replace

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

OWNER = "Aditya"
LIKED_CONTEXT = "spotify:user:fake:collection"
SEARCH_MAX = 10


def _slug(kind: str, name: str) -> str:
    return kind[:2] + hashlib.sha1(f"{kind}:{name}".encode()).hexdigest()[:20]


def _num(text: str, lo: int, hi: int) -> int:
    h = int(hashlib.sha1(text.encode()).hexdigest()[:8], 16)
    return lo + h % (hi - lo + 1)


def _cover(style: str, seed: str) -> tuple[Image, ...]:
    return (Image(f"fake://cover/{style}/{_slug('img', seed)}", 640, 640),)


def _mmss(text: str) -> int:
    m, s = text.split(":")
    return (int(m) * 60 + int(s)) * 1000


# Artist name -> list of (album name, year, cover style, [(track, "m:ss"), ...])
_CATALOG: dict[str, list[tuple[str, str, str, list[tuple[str, str]]]]] = {
    "Juniper Vale": [
        ("Low Tide Hours", "2024", "sunset", [
            ("Paper Lanterns", "3:45"), ("Harbor Lights", "3:58"), ("Slow Current", "4:12"),
            ("Driftwood", "3:21"), ("Blue Hour", "4:40"), ("Salt Air", "3:05"),
            ("Ferry at Dusk", "4:03"), ("Low Tide", "5:10")]),
        ("Glasshouse", "2022", "teal", [
            ("Glasshouse", "4:02"), ("Fern Room", "3:33"), ("Condensation", "3:48"),
            ("Greenhouse Rain", "4:21"), ("Morning Light", "3:16")]),
    ],
    "Ada Lumen": [
        ("City After Rain", "2023", "navy-streaks", [
            ("Neon Overpass", "3:12"), ("Wet Asphalt", "3:44"), ("Taxi Lights", "3:29"),
            ("Last Train", "4:18"), ("Window Seat", "3:51"), ("Sodium Glow", "3:07")]),
    ],
    "The Quiet Arcade": [
        ("Night Shift", "2022", "stripes", [
            ("Northbound Static", "3:18"), ("Lantern Light", "2:58"), ("Graveyard Shift", "4:06"),
            ("Vending Machine Hum", "3:24"), ("Fluorescent", "3:39"), ("Clocking Out", "4:44")]),
    ],
    "Echo Harbor": [
        ("Coastal Lines", "2020", "bluesky", [
            ("Long Way Home", "4:27"), ("Tidewater", "3:36"), ("Lighthouse Keeper", "4:09"),
            ("Seawall", "3:14"), ("Gulls", "2:47")]),
        ("Lantern Season", "2023", "purple-dots", [
            ("First Frost", "3:52"), ("Ember Walk", "4:15"), ("Paper Moons", "3:31"),
            ("Festival Night", "4:01"), ("Smoke and Silk", "3:43")]),
    ],
    "Maren Holt": [
        ("Salt & Cedar", "2021", "beige", [
            ("Salt & Cedar", "2:56"), ("Lanterns on the Water", "4:11"), ("Pine Needles", "3:27"),
            ("Cabin Smoke", "3:49"), ("Hollow Oak", "4:22")]),
    ],
    "Wren & Oak": [
        ("Lanterns", "2021", "brown-circle", [
            ("Porch Swing", "3:19"), ("Amber", "3:54"), ("Wick", "2:51"),
            ("Kindling", "3:37"), ("Hearth", "4:28")]),
    ],
    "The Lantern Club": [
        ("Paper Boats", "2019", "person", [
            ("Paper Boats", "3:26"), ("Canal Street", "3:58"), ("Rowing Home", "4:14")]),
    ],
}

# Extra artists and albums with generated song names, so lists are long.
_ADJ = ["Quiet", "Golden", "Silver", "Hidden", "Northern", "Electric", "Velvet", "Faded",
        "Distant", "Open", "Gentle", "Midnight", "Paper", "Wild", "Broken", "Bright"]
_NOUN = ["Rivers", "Signals", "Gardens", "Windows", "Satellites", "Mornings", "Roads",
         "Letters", "Islands", "Echoes", "Bridges", "Shadows", "Fields", "Engines", "Waves",
         "Stars", "Rooms", "Tides"]
_EXTRA_ARTISTS = ["Cobalt Fields", "Mira Sol", "Low Orbit", "Hollow Pines", "Tessa Quinn",
                  "Velvet Static", "Northern Kites", "June Harlow", "Static Bloom", "Ivy Marsh"]
_STYLES = ["gradient", "rings", "diagonal", "dots"]
_POPULAR = ["Paper Lanterns", "Lanterns on the Water", "Lantern Light"]


def _build_catalog():
    artists: dict[str, Artist] = {}
    albums: list[Album] = []
    tracks: list[Track] = []
    album_tracks: dict[str, list[Track]] = {}
    catalog = dict(_CATALOG)
    k = 0
    for ai, name in enumerate(_EXTRA_ARTISTS):
        entries = []
        for j in range(3):
            album_name = f"{_ADJ[(ai * 3 + j) % len(_ADJ)]} {_NOUN[(ai * 5 + j * 7) % len(_NOUN)]}"
            songs = []
            for n in range(9):
                title = f"{_ADJ[(k * 7 + 3) % len(_ADJ)]} {_NOUN[(k * 5 + 1) % len(_NOUN)]}"
                if n % 3 == 1:
                    title = f"{title} ({['Live', 'Demo', 'Reprise'][k % 3]})"
                k += 1
                secs = _num(f"{name}/{album_name}/{n}", 150, 300)
                songs.append((title, f"{secs // 60}:{secs % 60:02d}"))
            entries.append((album_name, str(2010 + _num(album_name + name, 0, 14)),
                            _STYLES[(ai + j) % len(_STYLES)], songs))
        catalog[name] = entries
    for artist_name, entries in catalog.items():
        artist = Artist(_slug("artist", artist_name), "", artist_name)
        artist = replace(artist, uri=f"spotify:artist:{artist.id}")
        artists[artist_name] = artist
        for album_name, year, style, songs in entries:
            aid = _slug("album", f"{artist_name}/{album_name}")
            album = Album(aid, f"spotify:album:{aid}", album_name, (artist,),
                          _cover(style, f"{artist_name}/{album_name}"), year)
            albums.append(album)
            album_tracks[aid] = []
            for title, length in songs:
                tid = _slug("track", f"{artist_name}/{album_name}/{title}")
                t = Track(tid, f"spotify:track:{tid}", title, (artist,), album, _mmss(length),
                          explicit=_num(tid, 0, 9) == 0)
                tracks.append(t)
                album_tracks[aid].append(t)
    return artists, albums, tracks, album_tracks


class _Data:
    """The fixed catalog, built once and shared (it is read-only)."""

    _lock = threading.Lock()
    _built = None

    @classmethod
    def get(cls):
        with cls._lock:
            if cls._built is None:
                cls._built = cls._make()
            return cls._built

    @staticmethod
    def _make():
        artists, albums, tracks, album_tracks = _build_catalog()
        by_name = {t.name: t for t in tracks}
        others = [t for t in tracks if t.album.artists[0].name in _EXTRA_ARTISTS]

        def take(names, n_total, filler_from, target_ms=None):
            items = [by_name[x] for x in names]
            i = filler_from
            while len(items) < n_total:
                t = others[i % len(others)]
                if t not in items:
                    items.append(t)
                i += 1
            if target_ms is not None:
                # Stretch the filler songs a little so the total is exact.
                diff = target_ms - sum(t.duration_ms for t in items)
                fill = range(len(names), len(items))
                step, rest = divmod(diff, len(fill))
                for i in fill:
                    extra = step + (rest if i == len(items) - 1 else 0)
                    items[i] = replace(items[i], duration_ms=items[i].duration_ms + extra)
            return items

        late = take(["Neon Overpass", "Paper Lanterns", "Northbound Static", "Long Way Home",
                     "Glasshouse", "Salt & Cedar", "Taxi Lights", "Last Train", "Blue Hour"],
                    32, 0, target_ms=(1 * 3600 + 54 * 60) * 1000)
        playlists_spec = [
            ("Late Night Drive", OWNER, "navy-streaks", late),
            ("Focus Flow", OWNER, "split-gray", take(["Fern Room", "Slow Current"], 58, 40)),
            ("Sunday Kitchen", OWNER, "sunday", take(["Porch Swing", "Amber"], 24, 100)),
            ("Rainy Window", OWNER, "rain", take(["Greenhouse Rain", "Wet Asphalt"], 41, 130)),
            ("Lantern Walk", "Night Owl Radio", "purple-dots",
             take(["Ember Walk", "Paper Moons", "Lantern Light"], 50, 170)),
            ("Morning Commute", OWNER, "bluesky", take(["Morning Light", "Seawall"], 20, 60)),
            # Short: overflows the list by less than the compact strip gains.
            ("Short Walk", OWNER, "teal", take(["Driftwood", "Salt Air"], 6, 210)),
        ]
        playlists, playlist_tracks = [], {}
        for name, owner, style, items in playlists_spec:
            pid = _slug("playlist", name)
            pl = Playlist(pid, f"spotify:playlist:{pid}", name, owner, _cover(style, name), len(items))
            playlists.append(pl)
            playlist_tracks[pid] = items
        # A public playlist the user does not follow (only found by search).
        pid = _slug("playlist", "Lantern Festival")
        playlists.append(Playlist(pid, f"spotify:playlist:{pid}", "Lantern Festival", "Spotify",
                                  _cover("rings", "Lantern Festival"), 0))
        playlist_tracks[pid] = take(["Festival Night"], 30, 200)
        playlists[-1] = replace(playlists[-1], total_tracks=30)

        liked_first = ["Paper Lanterns", "Neon Overpass", "Long Way Home", "Glasshouse"]
        liked = [by_name[x] for x in liked_first]
        for t in tracks:
            if len(liked) >= 248:
                break
            # Northbound Static stays unliked: the mock-up's menu shows "Like" for it.
            if t not in liked and "Lantern" not in t.name and t.name != "Northbound Static":
                liked.append(t)
        return {
            "artists": artists, "albums": albums, "tracks": tracks,
            "album_tracks": album_tracks, "playlists": playlists,
            "playlist_tracks": playlist_tracks, "liked": liked, "by_name": by_name,
        }


def _api(fn):
    """Record the call, apply failure rules, hold the lock."""

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            self.calls.append((fn.__name__, args, kwargs))
            self._maybe_fail(fn.__name__)
            if self.delay:
                time.sleep(self.delay)
            self._settle()
            return fn(self, *args, **kwargs)

    return wrapper


class FakeSpotify:
    """Implements the SpotifyClient surface from docs/dev/INTERFACE.md."""

    def __init__(self, session_provider=None, *, clock=time.monotonic, scenario: str = "playing",
                 delay: float = 0.0, uris_restricted: bool | None = None):
        self._lock = threading.RLock()
        # Act like stock spotifyd 0.4.2: `uris` plays fail with "Restriction
        # violated". Default from VINYL_BAR_FAKE_STOCK_SPOTIFYD=1.
        if uris_restricted is None:
            uris_restricted = os.environ.get("VINYL_BAR_FAKE_STOCK_SPOTIFYD") == "1"
        self.uris_restricted = bool(uris_restricted)
        self._uris_blocked: set = set()
        self._clock = clock
        self._failures: list[list] = []  # [method, exc, times_left]
        self.calls: list[tuple] = []
        self.delay = delay
        d = _Data.get()
        self._d = d
        self._liked: list[Track] = list(d["liked"])
        self._saved_albums: list[Album] = [a for a in d["albums"]
                                           if a.name in ("Low Tide Hours", "Night Shift",
                                                         "Coastal Lines", "Salt & Cedar",
                                                         "Lanterns", "City After Rain")]
        self._devices = [
            Device(_slug("device", "Vinyl"), "Vinyl", "Computer", True, 72),
            Device(_slug("device", "phone"), "Aditya's Phone", "Smartphone", False, 60),
            Device(_slug("device", "living"), "Living Room", "Speaker", False, 35),
        ]
        late = d["playlists"][0]
        order = list(d["playlist_tracks"][late.id])
        by = d["by_name"]
        # Shuffle is on in the mock-ups: this is the shuffled play order.
        first = ["Paper Lanterns", "Glasshouse", "Northbound Static", "Salt & Cedar", "Long Way Home"]
        order = [by[n] for n in first] + [t for t in order if t.name not in first]
        self._context_uri: str | None = late.uri
        self._order: list[Track] = order
        self._pos = 0
        self._user_queue: list[Track] = []
        self._history: list[Track] = []
        self._recent: list[Track] = [t for t in d["tracks"][::3]][:50]
        self._shuffle = True
        self._repeat = "off"
        self._playing = scenario in ("playing", "phone")
        self._has_playback = scenario != "idle"
        self._progress_ms = 83000
        self._since = self._clock()
        if scenario == "paused":
            self._playing = False
        if scenario == "phone":
            self._devices = [replace(x, is_active=x.name == "Aditya's Phone") for x in self._devices]

    # ---- failure injection -------------------------------------------------
    def fail(self, method: str, exc: Exception, times: int | None = None) -> None:
        """Make `method` ("*" = all) raise `exc`, `times` times (None = always)."""
        with self._lock:
            self._failures.append([method, exc, times])

    def clear_failures(self) -> None:
        with self._lock:
            self._failures.clear()

    def _maybe_fail(self, name: str) -> None:
        for rule in self._failures:
            method, exc, left = rule
            if method in ("*", name) and (left is None or left > 0):
                if left is not None:
                    rule[2] = left - 1
                raise exc

    # ---- internal playback model -------------------------------------------
    def _current(self) -> Track | None:
        if not self._has_playback or not self._order:
            return None
        return self._order[self._pos]

    def _progress(self) -> int:
        p = self._progress_ms
        if self._playing:
            p += int((self._clock() - self._since) * 1000)
        return p

    def _set_progress(self, ms: int) -> None:
        self._progress_ms = max(0, int(ms))
        self._since = self._clock()

    def _settle(self) -> None:
        """Move on to the next song when the current one has ended."""
        for _ in range(1000):
            cur = self._current()
            if cur is None or not self._playing:
                return
            p = self._progress()
            if p < cur.duration_ms:
                return
            over = p - cur.duration_ms
            if self._repeat == "track":
                self._set_progress(over)
                continue
            if not self._advance():
                self._playing = False
                self._set_progress(cur.duration_ms)
                return
            self._set_progress(over)

    def _advance(self) -> bool:
        cur = self._current()
        if self._user_queue:
            if cur:
                self._history.append(cur)
            nxt = self._user_queue.pop(0)
            self._order.insert(self._pos + 1, nxt)
            self._pos += 1
            return True
        if self._pos + 1 < len(self._order):
            if cur:
                self._history.append(cur)
            self._pos += 1
            return True
        if self._repeat == "context" and self._order:
            if cur:
                self._history.append(cur)
            self._pos = 0
            return True
        return False

    def _active_device(self) -> Device | None:
        for dv in self._devices:
            if dv.is_active:
                return dv
        return None

    def _context_tracks(self, uri: str) -> list[Track]:
        kind = uri.split(":")[-2] if uri.count(":") >= 2 else ""
        ident = uri.split(":")[-1]
        if uri == LIKED_CONTEXT:
            return list(self._liked)
        if kind == "playlist" and ident in self._d["playlist_tracks"]:
            return list(self._d["playlist_tracks"][ident])
        if kind == "album" and ident in self._d["album_tracks"]:
            return list(self._d["album_tracks"][ident])
        if kind == "artist":
            out = []
            for a in self._d["albums"]:
                if a.artists and a.artists[0].id == ident:
                    out += self._d["album_tracks"][a.id]
            return out
        raise errors.ApiError(404, "Context not found")

    def _track_by_uri(self, uri: str) -> Track:
        for t in self._d["tracks"]:
            if t.uri == uri:
                return t
        for items in self._d["playlist_tracks"].values():
            for t in items:
                if t.uri == uri:
                    return t
        raise errors.ApiError(404, "Track not found")

    @staticmethod
    def _page(items, offset, limit) -> Page:
        items = list(items)
        offset, limit = max(0, int(offset)), max(0, int(limit))
        chunk = tuple(items[offset:offset + limit])
        return Page(chunk, len(items), offset, limit, offset + limit < len(items))

    # ---- read ----------------------------------------------------------------
    @_api
    def playback_state(self) -> PlaybackState | None:
        cur = self._current()
        if cur is None:
            return None
        return PlaybackState(self._playing, cur, min(self._progress(), cur.duration_ms),
                             self._shuffle, self._repeat, self._active_device(),
                             self._context_uri)

    @_api
    def devices(self) -> list[Device]:
        return list(self._devices)

    @_api
    def find_device(self, name: str) -> Device:
        for dv in self._devices:
            if dv.name == name:
                return dv
        raise errors.DeviceNotFound()

    @_api
    def user_id(self) -> str:
        return LIKED_CONTEXT.split(":")[2]

    @_api
    def liked_context_uri(self) -> str:
        return LIKED_CONTEXT

    @_api
    def queue(self):
        cur = self._current()
        if cur is None:
            return None, []
        upcoming = list(self._user_queue) + self._order[self._pos + 1:]
        if self._repeat == "context":
            upcoming += self._order[:self._pos + 1]
        return cur, upcoming[:20]

    @_api
    def recently_played(self, limit: int = 20) -> list[Track]:
        return list(self._recent[:min(int(limit), 50)])

    @_api
    def saved_tracks(self, offset: int = 0, limit: int = 50) -> Page:
        return self._page(self._liked, offset, min(limit, 50))

    @_api
    def saved_albums(self, offset: int = 0, limit: int = 50) -> Page:
        return self._page(self._saved_albums, offset, min(limit, 50))

    @_api
    def my_playlists(self, offset: int = 0, limit: int = 50) -> Page:
        mine = [p for p in self._d["playlists"] if p.name != "Lantern Festival"]
        return self._page(mine, offset, min(limit, 50))

    @_api
    def playlist_items(self, id: str, offset: int = 0, limit: int = 50) -> Page:
        pl = next((p for p in self._d["playlists"] if p.id == id), None)
        if pl is None:
            raise errors.ApiError(404, "Playlist not found")
        if pl.owner_name != OWNER:
            raise errors.Forbidden("Spotify only lists songs of playlists you own")
        return self._page(self._d["playlist_tracks"][id], offset, min(limit, 50))

    @_api
    def album(self, id: str) -> Album:
        for a in self._d["albums"]:
            if a.id == id:
                return a
        raise errors.ApiError(404, "Album not found")

    @_api
    def track(self, id: str) -> Track:  # noqa: A002
        return self._track_by_uri(f"spotify:track:{id}")

    @_api
    def album_tracks(self, id: str, offset: int = 0, limit: int = 50) -> Page:
        if id not in self._d["album_tracks"]:
            raise errors.ApiError(404, "Album not found")
        return self._page(self._d["album_tracks"][id], offset, min(limit, 50))

    @_api
    def artist(self, id: str) -> Artist:
        for a in self._d["artists"].values():
            if a.id == id:
                return a
        raise errors.ApiError(404, "Artist not found")

    @_api
    def artist_albums(self, id: str, offset: int = 0, limit: int = 20) -> Page:
        albums = [a for a in self._d["albums"] if a.artists and a.artists[0].id == id]
        albums.sort(key=lambda a: a.release_date or "", reverse=True)
        return self._page(albums, offset, min(limit, 50))

    @_api
    def search(self, q: str, types=("track", "album", "artist", "playlist"), limit: int = 5,
               offset: int = 0) -> SearchResults:
        limit = min(int(limit), SEARCH_MAX)
        needle = q.strip().lower()

        def hit(*names):
            return bool(needle) and any(needle in n.lower() for n in names)

        out = {}
        if "track" in types:
            items = [t for t in self._d["tracks"] if hit(t.name)]
            # Stand-in for Spotify's popularity ranking.
            items.sort(key=lambda t: _POPULAR.index(t.name) if t.name in _POPULAR else 99)
            out["tracks"] = self._page(items, offset, limit)
        if "album" in types:
            out["albums"] = self._page([a for a in self._d["albums"] if hit(a.name)], offset, limit)
        if "artist" in types:
            out["artists"] = self._page([a for a in self._d["artists"].values() if hit(a.name)],
                                        offset, limit)
        if "playlist" in types:
            out["playlists"] = self._page([p for p in self._d["playlists"] if hit(p.name)],
                                          offset, limit)
        return SearchResults(**out)

    @_api
    def library_contains(self, uris) -> list[bool]:
        liked = {t.uri for t in self._liked} | {a.uri for a in self._saved_albums}
        return [u in liked for u in uris]

    # ---- write ---------------------------------------------------------------
    @_api
    def transfer(self, device_id: str, play: bool = False) -> None:
        if not any(dv.id == device_id for dv in self._devices):
            raise errors.DeviceNotFound()
        p = self._progress()
        self._devices = [replace(dv, is_active=dv.id == device_id) for dv in self._devices]
        self._set_progress(p)
        if play:
            self._playing = True

    @_api
    def play(self, device_id=None, context_uri=None, uris=None, offset_uri=None,
             offset_position=None, position_ms=0) -> None:
        if device_id is not None:
            if not any(dv.id == device_id for dv in self._devices):
                raise errors.DeviceNotFound()
            self._devices = [replace(dv, is_active=dv.id == device_id) for dv in self._devices]
        elif self._active_device() is None:
            raise errors.DeviceNotFound()
        if context_uri is None and uris is None:
            self._playing = True
            self._has_playback = True
            self._since = self._clock()
            return
        if uris is not None and self.uris_restricted:
            from vinyl_bar.api import RestrictionViolated

            raise RestrictionViolated()
        cur = self._current()
        if context_uri is not None:
            order = self._context_tracks(context_uri)
        else:
            order = [self._track_by_uri(u) for u in uris]
        if not order:
            raise errors.ApiError(400, "Nothing to play")
        pos = 0
        if offset_uri is not None:
            pos = next((i for i, t in enumerate(order) if t.uri == offset_uri), None)
            if pos is None:
                raise errors.ApiError(400, "Song is not in this list")
        elif offset_position is not None:
            pos = int(offset_position)
            if not 0 <= pos < len(order):
                raise errors.ApiError(400, "Bad position")
        if cur:
            self._history.append(cur)
        self._order, self._pos = order, pos
        self._context_uri = context_uri
        self._has_playback = True
        self._playing = True
        self._set_progress(position_ms)

    def uris_blocked(self, device_id) -> bool:
        return device_id in self._uris_blocked

    def play_tracks(self, uris, offset_uri=None, device_id=None, context_uri=None) -> str:
        from vinyl_bar.api import play_tracks_with_fallback

        with self._lock:
            self.calls.append(("play_tracks", (list(uris),), {
                "offset_uri": offset_uri, "device_id": device_id, "context_uri": context_uri}))
            return play_tracks_with_fallback(self, uris, offset_uri=offset_uri,
                                             device_id=device_id, context_uri=context_uri)

    def _target(self, device_id):
        if device_id is not None:
            if not any(d.id == device_id for d in self._devices):
                raise errors.DeviceNotFound()
            self._devices = [replace(d, is_active=d.id == device_id) for d in self._devices]

    @_api
    def pause(self, device_id=None) -> None:
        self._target(device_id)
        if self._playing:
            self._set_progress(self._progress())
            self._playing = False

    @_api
    def resume(self, device_id=None) -> None:
        self._target(device_id)
        if not self._playing and self._has_playback:
            self._since = self._clock()
            self._playing = True

    @_api
    def next(self, device_id=None) -> None:
        self._target(device_id)
        if self._advance():
            self._set_progress(0)

    @_api
    def previous(self, device_id=None) -> None:
        self._target(device_id)
        if self._history:
            prev = self._history.pop()
            if self._pos > 0 and self._order[self._pos - 1] == prev:
                self._pos -= 1
            else:
                self._order.insert(self._pos, prev)
        self._set_progress(0)

    @_api
    def seek(self, ms: int, device_id=None) -> None:
        self._target(device_id)
        cur = self._current()
        if cur:
            self._set_progress(min(int(ms), cur.duration_ms))

    @_api
    def set_shuffle(self, state: bool, device_id=None) -> None:
        self._target(device_id)
        self._shuffle = bool(state)

    @_api
    def set_repeat(self, mode: str, device_id=None) -> None:
        self._target(device_id)
        if mode not in ("off", "context", "track"):
            raise ValueError(f"bad repeat mode: {mode}")
        self._repeat = mode

    @_api
    def set_volume(self, pct: int, device_id=None) -> None:
        self._target(device_id)
        pct = max(0, min(100, int(pct)))
        self._devices = [replace(dv, volume_percent=pct) if dv.is_active else dv
                         for dv in self._devices]

    @_api
    def add_to_queue(self, uri: str, device_id=None) -> None:
        self._target(device_id)
        if self._current() is None:
            raise errors.DeviceNotFound()
        self._user_queue.insert(0, self._track_by_uri(uri))

    @_api
    def library_save(self, uris) -> None:
        for u in uris:
            if u.startswith("spotify:album:"):
                album = next((a for a in self._d["albums"] if a.uri == u), None)
                if album is not None and album not in self._saved_albums:
                    self._saved_albums.insert(0, album)
                continue
            if not any(t.uri == u for t in self._liked):
                try:
                    self._liked.insert(0, self._track_by_uri(u))
                except errors.ApiError:
                    pass

    @_api
    def library_remove(self, uris) -> None:
        drop = set(uris)
        self._liked = [t for t in self._liked if t.uri not in drop]
        self._saved_albums = [a for a in self._saved_albums if a.uri not in drop]

    @_api
    def ensure_vinyl_device(self, settings) -> Device:
        with self._lock:
            dv = next((d for d in self._devices if d.name == settings.device_name), None)
            if dv is None:
                raise errors.DeviceNotFound()
            if not dv.is_active:
                self._devices = [replace(x, is_active=x.id == dv.id) for x in self._devices]
                dv = replace(dv, is_active=True)
            return dv


# ---- cover art --------------------------------------------------------------

def render_cover(url: str, size: int = 300) -> bytes:
    """Draw the fake cover for a fake:// URL and return PNG bytes."""
    import io

    import cairo

    parts = url.split("/")
    style = parts[3] if len(parts) > 3 else "gradient"
    seed = parts[4] if len(parts) > 4 else url
    s = cairo.ImageSurface(cairo.FORMAT_RGB24, size, size)
    c = cairo.Context(s)
    c.scale(size / 100, size / 100)
    _draw(c, style, seed)
    buf = io.BytesIO()
    s.write_to_png(buf)
    return buf.getvalue()


def _rgb(c, hexstr, a=1.0):
    h = hexstr.lstrip("#")
    c.set_source_rgba(int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255, a)


def _draw(c, style, seed):
    import math

    import cairo

    def lin(x0, y0, x1, y1, *stops):
        g = cairo.LinearGradient(x0, y0, x1, y1)
        for off, col in stops:
            h = col.lstrip("#")
            g.add_color_stop_rgb(off, int(h[0:2], 16) / 255, int(h[2:4], 16) / 255,
                                 int(h[4:6], 16) / 255)
        return g

    def circle(x, y, r, col, a=1.0):
        _rgb(c, col, a)
        c.arc(x, y, r, 0, 2 * math.pi)
        c.fill()

    if style == "sunset":
        c.set_source(lin(0, 0, 0, 62, (0, "#5b3a6e"), (0.45, "#e0787a"), (1, "#f4a96a")))
        c.paint()
        circle(50, 52, 13, "#f8e3b0")
        _rgb(c, "#3b2350")
        c.move_to(0, 60)
        c.curve_to(30, 52, 60, 66, 100, 56)
        c.line_to(100, 100)
        c.line_to(0, 100)
        c.fill()
        _rgb(c, "#24163a")
        c.rectangle(0, 74, 100, 26)
        c.fill()
    elif style == "navy-streaks":
        _rgb(c, "#141a33")
        c.paint()
        c.set_line_width(1.6)
        for i, col in enumerate(["#e46a8f", "#f0e8d8", "#6ac6e4", "#e46a8f", "#f0e8d8"]):
            _rgb(c, col, 0.85)
            off = i * 14 - 10
            c.move_to(off, 100)
            c.line_to(off + 70, 0)
            c.stroke()
    elif style == "split-gray":
        _rgb(c, "#cfcfcc")
        c.paint()
        _rgb(c, "#2a2a2e")
        c.move_to(100, 0)
        c.line_to(100, 100)
        c.line_to(20, 100)
        c.fill()
    elif style == "sunday":
        _rgb(c, "#efe4cc")
        c.paint()
        circle(38, 44, 20, "#f2c94c")
        circle(62, 60, 20, "#e8775a", 0.92)
    elif style == "rain":
        _rgb(c, "#1d2128")
        c.paint()
        c.set_line_width(1.4)
        for i in range(12):
            x = 6 + i * 8 + _num(seed + str(i), 0, 4)
            y0 = _num(seed + "y" + str(i), 0, 40)
            _rgb(c, "#dfe6ee", 0.35 + (i % 3) * 0.15)
            c.move_to(x, y0)
            c.line_to(x, y0 + 30 + _num(seed + "l" + str(i), 0, 40))
            c.stroke()
    elif style == "stripes":
        for i, col in enumerate(["#efe4cc", "#c84a3c", "#222226", "#efe4cc", "#c84a3c", "#222226"]):
            _rgb(c, col)
            c.rectangle(i * 100 / 6, 0, 100 / 6 + 0.5, 100)
            c.fill()
    elif style == "bluesky":
        c.set_source(lin(0, 0, 0, 70, (0, "#2f6fb0"), (1, "#a9d2ee")))
        c.paint()
        circle(64, 42, 7, "#f28c38")
        _rgb(c, "#1a1f24")
        c.move_to(0, 70)
        c.curve_to(30, 62, 70, 74, 100, 66)
        c.line_to(100, 100)
        c.line_to(0, 100)
        c.fill()
    elif style == "teal":
        _rgb(c, "#123c3e")
        c.paint()
        circle(50, 50, 22, "#9fe3dc")
    elif style == "beige":
        _rgb(c, "#e6dac2")
        c.paint()
        _rgb(c, "#cdbb98", 0.8)
        c.move_to(20, 70)
        c.curve_to(35, 30, 60, 30, 80, 66)
        c.close_path()
        c.fill()
    elif style == "purple-dots":
        _rgb(c, "#2c1b3d")
        c.paint()
        circle(40, 46, 6, "#f29a3a")
        circle(60, 54, 5, "#f4cf5a")
    elif style == "brown-circle":
        _rgb(c, "#5a3a26")
        c.paint()
        circle(50, 50, 20, "#f0b27a")
    elif style == "person":
        _rgb(c, "#5d6b7a")
        c.paint()
        circle(50, 40, 14, "#dfe4ea")
        _rgb(c, "#dfe4ea")
        c.arc(50, 98, 32, math.pi, 2 * math.pi)
        c.fill()
    else:
        hue = _num(seed, 0, 359) / 360
        import colorsys

        a = colorsys.hls_to_rgb(hue, 0.35, 0.45)
        b = colorsys.hls_to_rgb((hue + 0.12) % 1, 0.18, 0.4)
        g = cairo.LinearGradient(0, 0, 100, 100)
        g.add_color_stop_rgb(0, *a)
        g.add_color_stop_rgb(1, *b)
        c.set_source(g)
        c.paint()
        light = colorsys.hls_to_rgb((hue + 0.5) % 1, 0.75, 0.5)
        c.set_source_rgba(*light, 0.8)
        if style == "rings":
            c.set_line_width(2)
            for r in (12, 22, 32):
                c.arc(50, 50, r, 0, 2 * math.pi)
                c.stroke()
        elif style == "diagonal":
            c.move_to(0, 100)
            c.line_to(100, 30)
            c.line_to(100, 55)
            c.line_to(0, 100)
            c.fill()
        elif style == "dots":
            for i in range(5):
                c.arc(20 + i * 15, 50 + (i % 2) * 12, 4, 0, 2 * math.pi)
                c.fill()
        else:
            c.arc(68, 34, 12, 0, 2 * math.pi)
            c.fill()
