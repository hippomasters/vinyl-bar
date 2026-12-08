"""Tab content: rows, navigation, Library, Search, Queue, Settings, Login."""

from __future__ import annotations

import weakref

from gi.repository import Gdk, GLib, Gtk

from vinyl_bar import errors
from vinyl_bar.panel import logic
from vinyl_bar.panel.widgets import (
    Cover,
    FadeBin,
    G,
    Level,
    button,
    glyph,
    hbox,
    label,
    liked_tile,
    spacer,
    tile,
    vbox,
)

PAGE = 50
SEARCH_PREVIEW = 5
SEARCH_PAGE = 10
AUTO_LOAD_MAX = 300
SEARCH_DEBOUNCE_MS = 250


def _artists(track) -> str:
    return ", ".join(a.name for a in track.artists)


def _year(album) -> str:
    return (album.release_date or "")[:4]


# ---------------------------------------------------------------- rows

class Row(Gtk.ListBoxRow):
    """48 px list row: cover, title + subtitle, right side."""

    def __init__(self, cover: Gtk.Widget, title: str, subtitle: str, right: Gtk.Widget | None,
                 on_activate=None, on_menu=None, explicit: bool = False):
        super().__init__()
        self.add_css_class("vrow")
        self.on_activate = on_activate
        self.on_menu = on_menu
        t = label(title, "row-title")
        sub = label(subtitle, "row-sub")
        if explicit:
            e = Gtk.Label(label="E")
            e.add_css_class("explicit")
            e.set_valign(Gtk.Align.CENTER)
            subrow = hbox(e, sub)
        else:
            subrow = sub
        text = vbox(t, subrow)
        text.set_valign(Gtk.Align.CENTER)
        text.set_hexpand(True)
        box = hbox(cover, text, spacing=12)
        if right is not None:
            right.set_valign(Gtk.Align.CENTER)
            box.append(right)
        self.set_child(box)
        self.set_cursor(Gdk.Cursor.new_from_name("pointer"))
        if on_menu is not None:
            g = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
            g.connect("pressed", lambda _g, _n, x, y: self.on_menu(self, x, y))
            self.add_controller(g)
            lp = Gtk.GestureLongPress()
            lp.connect("pressed", lambda _g, x, y: self.on_menu(self, x, y))
            self.add_controller(lp)
            keys = Gtk.EventControllerKey()
            keys.connect("key-pressed", self._key)
            self.add_controller(keys)

    def _key(self, _c, keyval, _code, state):
        if keyval == Gdk.KEY_Menu or (keyval == Gdk.KEY_F10 and state & Gdk.ModifierType.SHIFT_MASK):
            self.on_menu(self, 20, self.get_height() / 2)
            return True
        return False


class TrackRow(Row):
    """A song row. Shows the level icon instead of the time when it is playing."""

    def __init__(self, ctx, track, on_activate, subtitle: str | None = None):
        self.track = track
        self.ctx = ctx
        self.right = Gtk.Stack()
        self.right.set_hhomogeneous(False)
        dur = label(logic.fmt_time(track.duration_ms), "mono", "row-right", xalign=1, ellipsize=False)
        self.level = Level(False)
        self.level.set_halign(Gtk.Align.END)
        self.level.set_margin_end(4)
        self.right.add_named(dur, "time")
        self.right.add_named(self.level, "level")
        cover = Cover(ctx.covers, track.album.images if track.album else (), 36)
        super().__init__(cover, track.name, subtitle if subtitle is not None else _artists(track),
                         self.right, on_activate,
                         on_menu=lambda row, x, y: ctx.song_menu(row, x, y, track),
                         explicit=track.explicit)
        ctx.track_rows.add(self)
        self.mark(ctx.current_uri(), ctx.is_playing())

    def mark(self, uri, playing: bool) -> None:
        cur = uri is not None and self.track.uri == uri
        if cur:
            self.add_css_class("current")
            self.right.set_visible_child_name("level")
            self.level.set_playing(playing)
        else:
            self.remove_css_class("current")
            self.right.set_visible_child_name("time")
            self.level.set_playing(False)


def _no_cover() -> Gtk.Box:
    b = Gtk.Box()
    b.set_size_request(1, 40)
    return b


def chevron() -> Gtk.Label:
    return glyph("chevron_right", "row-right")


def section(title: str, more=None, note: str | None = None) -> Gtk.Box:
    box = hbox(label(title.upper(), "section-label", ellipsize=False), spacer(), classes=("section",))
    if note:
        box.append(label(note, "section-note", xalign=1))
    if more is not None:
        box.append(button(Gtk.Label(label="More"), "more", on_click=more))
    return box


def new_list() -> Gtk.ListBox:
    lb = Gtk.ListBox()
    lb.set_selection_mode(Gtk.SelectionMode.NONE)
    lb.set_activate_on_single_click(True)
    lb.connect("row-activated", lambda _lb, row: row.on_activate and row.on_activate())
    return lb


def notice(title: str, detail: str = "") -> Gtk.Box:
    box = vbox(label(title, ellipsize=False), classes=("notice",))
    box.get_first_child().set_wrap(True)
    if detail:
        d = label(detail, "ink2", ellipsize=False)
        d.set_wrap(True)
        box.append(d)
    return box


# ---------------------------------------------------------------- pages

class Page(Gtk.Box):
    """A scrolling page. `body` is a vertical box inside the scroller."""

    title_for_menu = ""

    def __init__(self, ctx, header: Gtk.Widget | None = None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.ctx = ctx
        self.uri: str | None = None  # for "Open in Spotify"
        if header is not None:
            self.append(header)
        self.body = vbox()
        self.body.set_margin_bottom(18)  # last row clears the 28 px fade
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_child(self.body)
        self.scroller.set_vexpand(True)
        self.scroller.set_propagate_natural_height(False)
        self.scroller.get_vadjustment().connect("value-changed", lambda *_: ctx.scroll_changed())
        self.scroller.connect("edge-reached", self._edge)
        self.append(FadeBin(self.scroller))

    def _edge(self, _sw, pos):
        if pos == Gtk.PositionType.BOTTOM:
            self.load_more()

    def load_more(self):
        pass

    def scroll_top(self):
        self.scroller.get_vadjustment().set_value(0)

    def scrolled(self) -> float:
        return self.scroller.get_vadjustment().get_value()


def list_header(ctx, cover: Gtk.Widget, title: str, on_play=None, on_back=None):
    back = button(glyph("back"), "backbtn", tooltip="Back (Esc)", on_click=on_back or ctx.back)
    back.set_valign(Gtk.Align.CENTER)
    t = label(title, "listhead-title")
    sub = label("", "listhead-sub")
    text = vbox(t, sub, classes=("listhead-text",))
    text.set_valign(Gtk.Align.CENTER)
    text.set_hexpand(True)
    box = hbox(back, cover, text, classes=("listhead",))
    box.set_spacing(0)
    cover.set_margin_start(6)
    play = None
    if on_play is not None:
        play = button(hbox(glyph("play"), Gtk.Label(label="Play")), "pill", tooltip="Play all",
                      on_click=on_play)
        play.set_valign(Gtk.Align.CENTER)
        box.append(play)
    box.sub = sub
    box.title = t
    box.play = play
    return box


class Nav(Gtk.Stack):
    """Stack of pages inside one tab (Library > playlist > album ...)."""

    def __init__(self, ctx, root: Gtk.Widget):
        super().__init__()
        self.ctx = ctx
        self.set_transition_duration(180)
        self.set_hhomogeneous(True)
        self.set_vhomogeneous(True)
        self.pages = [root]
        self.add_child(root)
        self.connect("notify::transition-running", self._cleanup)
        self._dead: list = []

    def push(self, page: Gtk.Widget) -> None:
        self.pages.append(page)
        self.add_child(page)
        self.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT)
        self.set_visible_child(page)
        self.ctx.scroll_changed()

    def pop(self) -> bool:
        if len(self.pages) <= 1:
            return False
        old = self.pages.pop()
        self.set_transition_type(Gtk.StackTransitionType.SLIDE_RIGHT)
        self.set_visible_child(self.pages[-1])
        self._dead.append(old)
        if not self.get_transition_running():
            self._cleanup()
        self.ctx.scroll_changed()
        return True

    def pop_all(self) -> None:
        while len(self.pages) > 1:
            self.pop()

    def _cleanup(self, *_):
        if self.get_transition_running():
            return
        while self._dead:
            w = self._dead.pop()
            if w.get_parent() is self:
                self.remove(w)

    def top(self) -> Gtk.Widget:
        return self.pages[-1]


# ---------------------------------------------------------------- track lists

class TrackListPage(Page):
    """Liked Songs, a playlist, an album or Recently played."""

    def __init__(self, ctx, kind: str, obj=None):
        self.kind = kind
        self.obj = obj
        if kind == "liked":
            cover, title = liked_tile(40, big=True), "Liked Songs"
        elif kind == "recent":
            cover, title = Cover(None, (), 40, big=True), "Recently played"
            cover.pic.set_paintable(None)
        else:
            cover, title = Cover(ctx.covers, obj.images, 40, big=True), obj.name
        self.head = list_header(ctx, cover, title, on_play=self.play_all)
        super().__init__(ctx, self.head)
        self.uri = {"liked": "spotify:user:me:collection", "recent": None}.get(kind, getattr(obj, "uri", None))
        self.list = new_list()
        self.body.append(self.list)
        self.tracks: list = []
        self._next_offset = 0
        self.total = None
        self.has_next = True
        self.loading = False
        self.forbidden = False
        self._set_sub()
        self.load_more()

    def _set_sub(self):
        n = self.total if self.total is not None else len(self.tracks)
        parts = []
        if self.kind == "album":
            parts.append(", ".join(a.name for a in self.obj.artists))
            if _year(self.obj):
                parts.append(_year(self.obj))
        if self.kind == "playlist" and self.forbidden:
            parts.append(f"Playlist · {self.obj.owner_name}" if self.obj.owner_name else "Playlist")
            if self.obj.total_tracks:
                parts.append(logic.songs(self.obj.total_tracks))
        elif self.total is not None or self.tracks:
            parts.append(logic.songs(n))
            if not self.has_next and self.kind != "liked":
                parts.append(logic.fmt_total(sum(t.duration_ms for t in self.tracks)))
        self.head.sub.set_text(" · ".join(p for p in parts if p))

    def _fetch(self, offset):
        c = self.ctx.ctl.client
        if self.kind == "liked":
            return c.saved_tracks(offset, PAGE)
        if self.kind == "playlist":
            return c.playlist_items(self.obj.id, offset, PAGE)
        if self.kind == "album":
            return c.album_tracks(self.obj.id, offset, PAGE)
        tracks = c.recently_played(limit=50)
        from vinyl_bar.models import Page as P

        return P(tuple(tracks), len(tracks), 0, len(tracks), False)

    def load_more(self):
        if self.loading or not self.has_next or self.forbidden:
            return
        self.loading = True
        self.ctx.tasks.run(self._fetch, self._next_offset, done=self._got, fail=self._failed)

    def _got(self, page):
        self.loading = False
        start = len(self.tracks)
        items = list(page.items)
        if self.kind == "album":
            # album_tracks may return tracks without album data: fill it in.
            from dataclasses import replace

            items = [t if t.album else replace(t, album=self.obj) for t in items]
        self.tracks += items
        self.total = page.total
        next_offset = page.offset + page.limit
        self.has_next = page.has_next and page.limit > 0 and next_offset > self._next_offset
        self._next_offset = next_offset
        for i, t in enumerate(items, start):
            sub = _artists(t)
            self.list.append(TrackRow(self.ctx, t, (lambda i=i: self.play_at(i)), sub))
        if not self.tracks and not self.has_next:
            self.body.append(label("No songs here yet", "empty", xalign=0.5))
        self._set_sub()
        if self.has_next and (not items or (len(self.tracks) < AUTO_LOAD_MAX and self.kind != "liked")):
            self.load_more()

    def _failed(self, e):
        self.loading = False
        if isinstance(e, errors.Forbidden) and self.kind == "playlist":
            self.forbidden = True
            self.has_next = False
            self.body.append(notice("Spotify does not share the songs of playlists you only follow.",
                                    "Press Play to play it, or open it in Spotify."))
            self._set_sub()
            return
        self.ctx.ctl.handle_error(e)

    def play_at(self, i: int):
        t = self.tracks[i]
        if self.kind in ("playlist", "album"):
            self.ctx.ctl.play_context(self.obj.uri, t.uri)
        elif self.kind == "liked":
            self._play_liked(t.uri)
        else:
            self.ctx.ctl.play_uris([x.uri for x in self.tracks[i:]])

    def play_all(self):
        if self.kind in ("playlist", "album"):
            self.ctx.ctl.play_context(self.obj.uri)
        elif self.kind == "liked":
            self._play_liked(None)
        elif self.tracks:
            self.ctx.ctl.play_uris([x.uri for x in self.tracks])

    def _play_liked(self, from_uri):
        # The API contract has no Liked Songs context URI. Read the remaining
        # pages in a worker, then play the complete sequence (not just page 1).
        def fetch():
            tracks, offset = [], 0
            while True:
                page = self.ctx.ctl.client.saved_tracks(offset, PAGE)
                tracks.extend(page.items)
                next_offset = page.offset + page.limit
                if not page.has_next or page.limit <= 0 or next_offset <= offset:
                    break
                # items excludes unavailable/local/null entries. Its length is
                # not the server's page width, even when an entire page is empty.
                offset = next_offset
            if from_uri is not None:
                start = next((i for i, t in enumerate(tracks) if t.uri == from_uri), 0)
                tracks = tracks[start:]
            return [t.uri for t in tracks]

        self.ctx.tasks.run(fetch, done=lambda uris: self.ctx.ctl.play_uris(uris) if uris else None,
                           fail=self.ctx.ctl.handle_error, key="play-liked")


class ArtistPage(Page):
    """Artist: albums only (Spotify no longer gives top tracks to small apps)."""

    def __init__(self, ctx, artist):
        self.artist = artist
        self.head = list_header(ctx, tile(40, "artist", "round"), artist.name,
                                on_play=lambda: ctx.ctl.play_context(artist.uri))
        self.head.sub.set_text("Artist")
        super().__init__(ctx, self.head)
        self.uri = artist.uri
        self.body.append(section("Albums"))
        self.list = new_list()
        self.body.append(self.list)
        self.count = 0
        self.has_next = True
        self.loading = False
        self.load_more()

    def load_more(self):
        if self.loading or not self.has_next:
            return
        self.loading = True
        self.ctx.tasks.run(self.ctx.ctl.client.artist_albums, self.artist.id, self.count, 20,
                           done=self._got, fail=self._failed)

    def _got(self, page):
        self.loading = False
        for a in page.items:
            self.list.append(album_row(self.ctx, a, sub=" · ".join(x for x in (_year(a), "Album") if x)))
        self.count += len(page.items)
        self.has_next = page.has_next and bool(page.items)
        if self.count == 0:
            self.body.append(label("No albums", "empty", xalign=0.5))

    def _failed(self, e):
        self.loading = False
        self.ctx.ctl.handle_error(e)


def album_row(ctx, album, sub: str | None = None, right=True) -> Row:
    if sub is None:
        sub = " · ".join(x for x in (", ".join(a.name for a in album.artists), _year(album)) if x)
    return Row(Cover(ctx.covers, album.images, 36), album.name, sub,
               chevron() if right else None, lambda: ctx.open_album(album),
               on_menu=lambda row, x, y: ctx.item_menu(row, x, y, album.uri,
                                                       lambda: ctx.ctl.play_context(album.uri)))


def playlist_row(ctx, pl, sub: str | None = None) -> Row:
    if sub is None:
        sub = f"Playlist · {logic.songs(pl.total_tracks)}"
    return Row(Cover(ctx.covers, pl.images, 36), pl.name, sub, chevron(),
               lambda: ctx.open_playlist(pl),
               on_menu=lambda row, x, y: ctx.item_menu(row, x, y, pl.uri,
                                                       lambda: ctx.ctl.play_context(pl.uri)))


def artist_row(ctx, artist, right=True) -> Row:
    return Row(tile(36, "artist", "round"), artist.name, "Artist", chevron() if right else None, lambda: ctx.open_artist(artist),
               on_menu=lambda row, x, y: ctx.item_menu(row, x, y, artist.uri,
                                                       lambda: ctx.ctl.play_context(artist.uri)))


# ---------------------------------------------------------------- library

class LibraryRoot(Page):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.uri = "spotify:user:me:collection"
        self.chips = {}
        chips = hbox(spacing=7, classes=("chips",))
        group = None
        for key, text in (("playlists", "Playlists"), ("albums", "Albums"),
                          ("recent", "Recently played")):
            b = Gtk.ToggleButton(label=text)
            b.add_css_class("chip")
            b.set_cursor(Gdk.Cursor.new_from_name("pointer"))
            if group is None:
                group = b
            else:
                b.set_group(group)
            b.connect("toggled", self._chip, key)
            chips.append(b)
            self.chips[key] = b
        self.insert_child_after(chips, None)
        self.list = new_list()
        self.body.append(self.list)
        self.liked_total = None
        self.cache: dict[str, list] = {}
        self.has_more: dict[str, bool] = {}
        self.loading = False
        self.current = None
        self.chips["playlists"].set_active(True)
        self.ctx.tasks.run(ctx.ctl.client.saved_tracks, 0, 1, done=self._liked_count,
                           fail=lambda e: ctx.ctl.handle_error(e))
        ctx.ctl.on("library-changed", lambda *_: self.ctx.tasks.run(
            ctx.ctl.client.saved_tracks, 0, 1, done=self._liked_count, fail=lambda e: None))

    def _liked_count(self, page):
        self.liked_total = page.total
        if self.liked_row is not None:
            self.liked_row_sub.set_text(logic.songs(page.total))

    def _chip(self, btn, key):
        if btn.get_active():
            self.show(key)

    liked_row = None
    liked_row_sub = None

    def _clear(self):
        while (row := self.list.get_row_at_index(0)) is not None:
            self.list.remove(row)

    def show(self, key: str):
        self.ctx.tasks.cancel("library-list")
        self.loading = False
        self.current = key
        self._clear()
        sub = logic.songs(self.liked_total) if self.liked_total is not None else "Liked Songs"
        self.liked_row = Row(liked_tile(36), "Liked Songs", sub, chevron(),
                             lambda: self.ctx.open_liked())
        self.liked_row_sub = self.liked_row.get_child().get_first_child().get_next_sibling() \
            .get_last_child()
        self.list.append(self.liked_row)
        if key in self.cache:
            self._fill(key, self.cache[key])
            return
        self.loading = False
        self.load_more()

    def load_more(self):
        key = self.current
        if self.loading or self.has_more.get(key) is False:
            return
        self.loading = True
        offset = len(self.cache.get(key, []))
        c = self.ctx.ctl.client
        fn = {"playlists": lambda: c.my_playlists(offset, 50),
              "albums": lambda: c.saved_albums(offset, 50),
              "recent": lambda: c.recently_played(limit=50)}[key]
        self.ctx.tasks.run(fn, done=lambda page: self._got(key, page),
                           fail=self._failed, key="library-list")

    def _failed(self, e):
        self.loading = False
        self.ctx.ctl.handle_error(e)

    def _got(self, key, page):
        self.loading = False
        if isinstance(page, list):  # recently played is not paginated
            items, has_next = page, False
        else:
            items, has_next = list(page.items), page.has_next
        self.cache.setdefault(key, []).extend(items)
        self.has_more[key] = bool(items) and has_next
        if key == "playlists":
            self.ctx.playlists = self.cache[key]
        if self.current == key:
            self._fill(key, items)

    def _fill(self, key, items):
        if key == "playlists":
            for pl in items:
                self.list.append(playlist_row(self.ctx, pl))
        elif key == "albums":
            for a in items:
                self.list.append(album_row(self.ctx, a))
        else:
            uris = [t.uri for t in items]
            for i, t in enumerate(items):
                self.list.append(TrackRow(self.ctx, t, (lambda i=i: self.ctx.ctl.play_uris(uris[i:]))))
        if not items:
            self.list.append(Gtk.ListBoxRow(child=label("Nothing here yet", "empty", xalign=0.5),
                                            activatable=False))

    def reload(self):
        self.cache.clear()
        self.has_more.clear()
        self.loading = False
        if self.current:
            self.show(self.current)


# ---------------------------------------------------------------- search

class SearchRoot(Page):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.text = Gtk.Text()
        self.text.set_hexpand(True)
        self.text.set_placeholder_text("Songs, albums, artists, playlists")
        self.clear_btn = button(glyph("close"), "clearbtn", tooltip="Clear",
                                on_click=self.clear)
        self.clear_btn.set_valign(Gtk.Align.CENTER)
        self.clear_btn.set_visible(False)
        field = hbox(glyph("search"), self.text, self.clear_btn, classes=("searchfield",))
        field.set_valign(Gtk.Align.START)
        self.field = field
        self.insert_child_after(field, None)
        self.text.connect("changed", self._changed)
        self.text.connect("activate", self._activate)
        focus = Gtk.EventControllerFocus()
        focus.connect("enter", lambda *_: ctx.scroll_changed())
        focus.connect("leave", lambda *_: ctx.scroll_changed())
        self.text.add_controller(focus)
        self.results = vbox()
        self.body.append(self.results)
        self._timer = None
        self.query = ""
        self._show_hint()

    def has_focus_in_field(self) -> bool:
        # The window's focus widget, so this also works before the window is active.
        root = self.text.get_root()
        return root is not None and root.get_focus() is self.text

    def focus(self):
        self.text.grab_focus()

    def clear(self):
        self.text.set_text("")
        self.text.grab_focus()

    def _show_hint(self):
        self._reset()
        self.results.append(label("Type to search Spotify", "empty", xalign=0.5))

    def _reset(self):
        while (c := self.results.get_first_child()) is not None:
            self.results.remove(c)

    def _changed(self, *_):
        self.ctx.tasks.cancel("search")  # any result for the old text is stale now
        q = self.text.get_text()
        self.clear_btn.set_visible(bool(q))
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(SEARCH_DEBOUNCE_MS, self._fire)

    def _activate(self, *_):
        if self._timer:
            GLib.source_remove(self._timer)
        self._fire()

    def _fire(self):
        self._timer = None
        q = self.text.get_text().strip()
        self.query = q
        if not q:
            self.ctx.tasks.cancel("search")
            self._show_hint()
            return GLib.SOURCE_REMOVE
        self.ctx.tasks.run(self.ctx.ctl.client.search, q, limit=SEARCH_PREVIEW,
                           done=lambda res, q=q: self._show(q, res),
                           fail=lambda e: self.ctx.ctl.handle_error(e), key="search")
        return GLib.SOURCE_REMOVE

    def _show(self, q, res):
        if q != self.query:
            return
        self._reset()
        ctx = self.ctx
        any_hit = False

        def group(title, page, make, kind):
            nonlocal any_hit
            if not page.items:
                return
            any_hit = True
            # "More" opens the full list (pages of 10), like the mock-up: always shown.
            more = (lambda: ctx.push(SearchMorePage(ctx, q, kind, title)))
            self.results.append(section(title, more))
            lb = new_list()
            for i, item in enumerate(page.items[:SEARCH_PREVIEW]):
                lb.append(make(item))
            self.results.append(lb)

        group("Songs", res.tracks, lambda t: search_track_row(ctx, t), "track")
        group("Albums", res.albums, lambda a: album_row(ctx, a, right=False), "album")
        group("Artists", res.artists, lambda a: artist_row(ctx, a, right=False), "artist")
        group("Playlists", res.playlists,
              lambda p: playlist_row(ctx, p, sub=f"Playlist · {p.owner_name}" if p.owner_name
                                     else "Playlist"), "playlist")
        if not any_hit:
            self.results.append(label(f"No results for \u201c{q}\u201d", "empty", xalign=0.5))


def search_track_row(ctx, t) -> TrackRow:
    sub = _artists(t) + (f" · {t.album.name}" if t.album else "")
    # Picking a song plays only that song (like the Spotify app); autoplay continues.
    return TrackRow(ctx, t, lambda: ctx.ctl.play_uris([t.uri]), sub)


class SearchMorePage(Page):
    def __init__(self, ctx, q, kind, title):
        self.head = list_header(ctx, _no_cover(), f"{title} for \u201c{q}\u201d")
        super().__init__(ctx, self.head)
        self.q, self.kind = q, kind
        self.list = new_list()
        self.body.append(self.list)
        self.offset = 0
        self.has_next = True
        self.loading = False
        self.load_more()

    def load_more(self):
        if self.loading or not self.has_next:
            return
        self.loading = True
        self.ctx.tasks.run(self.ctx.ctl.client.search, self.q, types=(self.kind,), limit=SEARCH_PAGE,
                           offset=self.offset, done=self._got, fail=self._failed)

    def _got(self, res):
        self.loading = False
        page = {"track": res.tracks, "album": res.albums, "artist": res.artists,
                "playlist": res.playlists}[self.kind]
        ctx = self.ctx
        for item in page.items:
            if self.kind == "track":
                self.list.append(search_track_row(ctx, item))
            elif self.kind == "album":
                self.list.append(album_row(ctx, item, right=False))
            elif self.kind == "artist":
                self.list.append(artist_row(ctx, item, right=False))
            else:
                self.list.append(playlist_row(ctx, item, sub=f"Playlist · {item.owner_name}"))
        self.offset += len(page.items)
        self.has_next = page.has_next and bool(page.items)
        self.head.sub.set_text(f"{page.total:,} results" if page.total else "")
        # Fill the view if the first page does not need scrolling.
        if self.has_next and self.offset < 20:
            self.load_more()

    def _failed(self, e):
        self.loading = False
        self.ctx.ctl.handle_error(e)


# ---------------------------------------------------------------- queue

class QueuePage(Page):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.now = new_list()
        self.next_list = new_list()
        self.from_label = label("", "section-note", xalign=1)
        self.next_head = section("Next up")
        self.next_head.append(self.from_label)
        first = section("Now playing")
        first.add_css_class("first")
        self.body.append(first)
        self.body.append(self.now)
        self.body.append(self.next_head)
        self.body.append(self.next_list)
        self.empty = label("The queue is empty", "empty", xalign=0.5)
        self.body.append(self.empty)
        self.queue: list = []
        ctx.ctl.on("track", lambda *_: self.refresh() if self.get_mapped() else None)
        ctx.ctl.on("queue-changed", lambda *_: self.refresh() if self.get_mapped() else None)
        self.connect("map", lambda *_: self.refresh())

    def refresh(self):
        self.ctx.tasks.run(self.ctx.ctl.client.queue, done=self._got,
                           fail=lambda e: self.ctx.ctl.handle_error(e), key="queue")

    def _clear(self, lb):
        while (row := lb.get_row_at_index(0)) is not None:
            lb.remove(row)

    def _got(self, res):
        current, upcoming = res
        self._clear(self.now)
        self._clear(self.next_list)
        self.queue = list(upcoming)
        if current is not None:
            self.now.append(TrackRow(self.ctx, current, None))
        for i, t in enumerate(self.queue):
            self.next_list.append(TrackRow(self.ctx, t,
                                           (lambda i=i: self.ctx.ctl.jump_in_queue(self.queue, i))))
        self.empty.set_visible(current is None and not self.queue)
        self.next_head.set_visible(bool(self.queue))
        self._context_name()

    def _context_name(self):
        st = self.ctx.ctl.state
        uri = st.context_uri if st else None
        self.from_label.set_text("")
        if not uri:
            return
        kind, _, ident = uri.rpartition(":")
        kind = kind.split(":")[-1]
        if uri.endswith(":collection"):
            self.from_label.set_text("From Liked Songs")
            return
        for pl in self.ctx.playlists or ():
            if pl.uri == uri:
                self.from_label.set_text(f"From {pl.name}")
                return
        c = self.ctx.ctl.client
        fn = {"album": c.album, "artist": c.artist}.get(kind)
        if fn is None:
            if kind == "playlist":  # not loaded yet: load my playlists once
                self.ctx.tasks.run(lambda: list(c.my_playlists(0, 50).items),
                                   done=self._got_playlists, fail=lambda e: None)
            return
        self.ctx.tasks.run(fn, ident, done=lambda obj: self.from_label.set_text(f"From {obj.name}"),
                           fail=lambda e: None, key="queue-from")

    def _got_playlists(self, items):
        if self.ctx.playlists is None:
            self.ctx.playlists = items
            self._context_name()


# ---------------------------------------------------------------- settings

CACHE_SIZES = (25, 50, 100, 200)


class SettingsPage(Page):
    def __init__(self, ctx, on_back):
        self.head = list_header(ctx, _no_cover(), "Settings", on_back=on_back)
        super().__init__(ctx, self.head)
        s = ctx.settings
        rows = new_list()
        self.body.append(rows)

        def setrow(title, sub, right):
            t = vbox(label(title, "row-title"), label(sub, "row-sub"))
            t.set_hexpand(True)
            t.set_valign(Gtk.Align.CENTER)
            right.set_valign(Gtk.Align.CENTER)
            r = Gtk.ListBoxRow(activatable=False, child=hbox(t, right, spacing=12))
            r.add_css_class("setrow")
            rows.append(r)
            return r

        sw = Gtk.Switch(active=s.notify_on_track_change)
        sw.connect("notify::active", lambda w, _p: self._save(notify_on_track_change=w.get_active()))
        setrow("Song change notice", "Show a notice when the song changes", sw)

        seg = hbox(spacing=2)
        a = Gtk.ToggleButton(label="Normal")
        b = Gtk.ToggleButton(label="Reversed")
        b.set_group(a)
        for x in (a, b):
            x.add_css_class("seg")
            seg.append(x)
        (b if s.swipe_reverse else a).set_active(True)
        b.connect("toggled", lambda w: self._save(swipe_reverse=w.get_active()))
        setrow("Swipe direction", "Two-finger swipe on the bar icon", seg)

        self.cache_sub = None
        dd = Gtk.DropDown.new_from_strings([f"{n} MB" for n in CACHE_SIZES])
        size = s.cover_cache_mb if s.cover_cache_mb in CACHE_SIZES else 50
        dd.set_selected(CACHE_SIZES.index(size))
        dd.connect("notify::selected", lambda w, _p: self._cache_size(CACHE_SIZES[w.get_selected()]))
        clear = button(Gtk.Label(label="Clear"), "plainbtn", on_click=self._clear_cache)
        r = setrow("Cover cache", "", hbox(dd, clear, spacing=8))
        self.cache_sub = r.get_child().get_first_child().get_last_child()
        self._update_cache_sub()

        self.logout_btn = button(Gtk.Label(label="Log out"), "danger", on_click=self._logout)
        setrow("Spotify account", "Log out and delete local data", self.logout_btn)
        self._logout_armed = False

        about = vbox(
            hbox(glyph("spotify"), label("  Music data and covers from Spotify.", ellipsize=False)),
            label("Vinyl Bar is not made by Spotify.", ellipsize=False),
            classes=("about",))
        self.body.append(about)

    def _save(self, **changes):
        from vinyl_bar import settings as settings_mod

        for k, v in changes.items():
            setattr(self.ctx.settings, k, v)
        try:
            settings_mod.save(self.ctx.settings)
        except OSError:
            self.ctx.ctl.emit("error", errors.VinylBarError("Could not save settings"))

    def _cache_size(self, mb):
        self._save(cover_cache_mb=mb)
        self.ctx.cover_cache.max_bytes = mb * 1024 * 1024
        self.ctx.tasks.run(self.ctx.cover_cache.prune, done=lambda _r: self._update_cache_sub())

    def _update_cache_sub(self):
        cache = self.ctx.cover_cache

        def done(size):
            self.cache_sub.set_text(f"{size / 1048576:.1f} MB used of {cache.max_bytes // 1048576} MB")

        self.ctx.tasks.run(cache.size, done=done)

    def _clear_cache(self):
        self.ctx.tasks.run(self.ctx.cover_cache.clear, done=lambda _r: self._update_cache_sub())

    def _logout(self):
        if not self._logout_armed:
            self._logout_armed = True
            self.logout_btn.get_child().set_text("Click again to log out")
            GLib.timeout_add_seconds(4, self._disarm)
            return
        self.ctx.logout()

    def _disarm(self):
        self._logout_armed = False
        self.logout_btn.get_child().set_text("Log out")
        return GLib.SOURCE_REMOVE


# ---------------------------------------------------------------- login

LOGIN_COMMAND = "vinyl-bar login"


class LoginView(Gtk.Box):
    def __init__(self, ctx):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("login")
        err = hbox(glyph("alert"), label('Run "vinyl-bar login" in a terminal'), classes=("errorline",))
        self.append(err)
        self.append(label("Steps", "section-label"))
        self.get_last_child().set_text("STEPS")
        self.append(label("1. Open a terminal and run:", "step"))
        self.copy_label = glyph("copy")
        copy = button(self.copy_label, "clearbtn", tooltip="Copy", on_click=self._copy)
        copy.set_valign(Gtk.Align.CENTER)
        code = hbox(label("$", "mono", "prompt"), label(LOGIN_COMMAND, "mono"), spacer(), copy,
                    classes=("codebox",))
        self.append(code)
        s2 = Gtk.Label(xalign=0)
        s2.set_markup("2. Click <b>Agree</b> on the Spotify page.")
        s2.add_css_class("step")
        self.append(s2)
        self.append(label("3. Open this panel again.", "step"))

    def _copy(self):
        self.get_clipboard().set(LOGIN_COMMAND)
        self.copy_label.set_text(G["check"])
        GLib.timeout_add(1500, lambda: (self.copy_label.set_text(G["copy"]), False)[1])


class TrackRowSet:
    """Weak set of live track rows, to mark the current song."""

    def __init__(self):
        self._rows = weakref.WeakSet()

    def add(self, row):
        self._rows.add(row)

    def mark(self, uri, playing):
        for row in list(self._rows):
            row.mark(uri, playing)
