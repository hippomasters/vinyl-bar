"""Popover menus in the fuzzel style: song menu, item menu, device list."""

from __future__ import annotations

from gi.repository import Gdk, GLib, Gtk

from vinyl_bar.panel import logic
from vinyl_bar.panel.widgets import DEVICE_GLYPH, G, glyph, hbox, label, spacer, vbox

MENU_WIDTH = 208


MENU_HEIGHT_GUESS = 240


def _near_bottom(widget: Gtk.Widget, y: float) -> bool:
    root = widget.get_root()
    if root is None:
        return False
    ok, pt = widget.compute_point(root, _point(0, y))
    if not ok:
        return False
    return pt.y + MENU_HEIGHT_GUESS > root.get_height() - 8


def _point(x, y):
    from gi.repository import Graphene

    p = Graphene.Point()
    p.init(x, y)
    return p


class Menu(Gtk.Popover):
    def __init__(self, parent: Gtk.Widget, x: float | None = None, y: float | None = None):
        super().__init__()
        self.add_css_class("vinyl-menu")
        self.set_has_arrow(False)
        self.set_autohide(True)
        self.box = vbox()
        self.box.set_size_request(MENU_WIDTH - 14, -1)
        self.set_child(self.box)
        self.set_parent(parent)
        if x is not None and y is not None:
            r = Gdk.Rectangle()
            r.x, r.y, r.width, r.height = int(x), int(y), 1, 1
            self.set_pointing_to(r)
            # Open at the pointer (left edge at the pointer); flip up near the panel bottom.
            self.set_position(Gtk.PositionType.TOP if _near_bottom(parent, y)
                              else Gtk.PositionType.BOTTOM)
            self.set_offset(MENU_WIDTH // 2 - 12, 0)
        self.connect("closed", self._closed)
        self.items: list[str] = []

    def _closed(self, *_):
        GLib.idle_add(self._drop)

    def _drop(self):
        if self.get_parent() is not None:
            self.unparent()
        return GLib.SOURCE_REMOVE

    def add(self, icon: str, text: str, action, right: Gtk.Widget | None = None) -> Gtk.Button:
        row = hbox(glyph(icon), label(text))
        if right is not None:
            row.append(spacer())
            row.append(right)
        b = Gtk.Button()
        b.set_child(row)
        b.set_cursor(Gdk.Cursor.new_from_name("pointer"))

        b.action = action

        def clicked(*_):
            self.popdown()
            b.action()

        b.connect("clicked", clicked)
        self.box.append(b)
        self.items.append(text)
        return b

    def separator(self):
        s = Gtk.Box()
        s.add_css_class("sep")
        self.box.append(s)
        self.items.append("-")

    def head(self, text: str):
        lab = label(text.upper(), "menu-head")
        self.box.append(lab)


def song_menu(ctx, parent, x, y, track) -> Menu:
    """Play next · Add to queue | Like | Go to album · Go to artist | Open in Spotify."""
    m = Menu(parent, x, y)
    ctl = ctx.ctl
    play_next = m.add("play_next", "Play next", lambda: None)
    play_next.set_sensitive(False)
    play_next.set_tooltip_text("Spotify's Web API cannot insert a song ahead of queued songs; use Add to queue.")
    m.add("queue_add", "Add to queue", lambda: ctl.add_to_queue(track.uri))
    m.separator()
    like_btn = m.add("heart_outline", "Like", lambda: None)
    like_btn.set_sensitive(False)
    m.separator()
    if track.album is not None:
        m.add("album", "Go to album", lambda: ctx.open_album(track.album))
    if track.artists:
        m.add("artist", "Go to artist", lambda: ctx.open_artist(track.artists[0]))
    m.separator()
    m.add("open", "Open in Spotify", lambda: ctx.open_in_spotify(track.uri))

    # Like / Unlike needs one quick lookup.
    def got(res):
        liked = bool(res and res[0])
        row = like_btn.get_child()
        row.get_first_child().set_text(G["heart"] if liked else G["heart_outline"])
        row.get_first_child().get_next_sibling().set_text("Unlike" if liked else "Like")
        like_btn.set_sensitive(True)
        like_btn.action = lambda: ctl.set_liked(
            track.uri, not liked,
            done=lambda now: ctl.emit("info", "Added to Liked Songs" if now
                                      else "Removed from Liked Songs"))

    if ctl.state and ctl.state.track and ctl.state.track.uri == track.uri and ctl.liked is not None:
        got([ctl.liked])
    else:
        ctx.tasks.run(ctl.client.library_contains, [track.uri], done=got,
                      fail=lambda e: ctl.handle_error(e))
    m.popup()
    return m


def item_menu(ctx, parent, x, y, uri: str, play=None) -> Menu:
    """Menu for an album, playlist or artist row."""
    m = Menu(parent, x, y)
    if play is not None:
        m.add("play", "Play", play)
        m.separator()
    m.add("open", "Open in Spotify", lambda: ctx.open_in_spotify(uri))
    m.popup()
    return m


def device_menu(ctx, parent) -> Menu:
    m = Menu(parent)
    m.set_position(Gtk.PositionType.TOP)
    m.head("Play on")
    waiting = label("Looking for devices…", "menu-head")
    m.box.append(waiting)

    def got(devices):
        m.box.remove(waiting)
        if not devices:
            m.box.append(label("No devices found", "menu-head"))
            return
        for dv in devices:
            right = glyph("check", "check") if dv.is_active else None
            m.add(DEVICE_GLYPH.get(dv.type, "speaker"), dv.name,
                  (lambda dv=dv: ctx.ctl.transfer(dv)), right=right)

    def fail(e):
        m.popdown()
        ctx.ctl.handle_error(e)

    ctx.tasks.run(ctx.ctl.client.devices, done=got, fail=fail, key="devices")
    m.popup()
    return m


__all__ = ["Menu", "device_menu", "item_menu", "logic", "song_menu"]
