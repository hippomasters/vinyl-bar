"""Custom widgets: the vinyl disc, level icon, list fade, covers, glyphs."""

from __future__ import annotations

import math

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, GLib, GObject, Graphene, Gsk, Gtk  # noqa: E402

from vinyl_bar.panel.logic import pick_image  # noqa: E402

# Material Design glyphs from the Nerd Font symbols set.
G = {
    "shuffle": "\U000F049D",
    "prev": "\U000F04AE",
    "next": "\U000F04AD",
    "play": "\U000F040A",
    "pause": "\U000F03E4",
    "repeat": "\U000F0456",
    "repeat_one": "\U000F0458",
    "heart": "\U000F02D1",
    "heart_outline": "\U000F02D5",
    "volume": "\U000F057E",
    "volume_mid": "\U000F0580",
    "volume_low": "\U000F057F",
    "volume_off": "\U000F0581",
    "laptop": "\U000F0322",
    "phone": "\U000F011C",
    "speaker": "\U000F04C3",
    "tv": "\U000F0502",
    "chevron_down": "\U000F0140",
    "chevron_right": "\U000F0142",
    "back": "\U000F0141",  # chevron-left
    "cog": "\U000F0493",
    "search": "\U000F0349",
    "close": "\U000F0156",
    "play_next": "\U000F0411",
    "queue_add": "\U000F0412",
    "album": "\U000F0025",
    "artist": "\U000F0803",
    "open": "\U000F03CC",
    "power": "\U000F0425",
    "copy": "\U000F018F",
    "alert": "\U000F05D6",
    "check": "\U000F012C",
    "spotify": "\U000F04C7",
    "info": "\U000F02FD",
}

DEVICE_GLYPH = {"Computer": "laptop", "Smartphone": "phone", "Speaker": "speaker", "TV": "tv"}


def glyph(name: str, *classes: str) -> Gtk.Label:
    lab = Gtk.Label(label=G[name])
    lab.add_css_class("icon")
    for c in classes:
        lab.add_css_class(c)
    return lab


def label(text: str = "", *classes: str, xalign: float = 0.0, ellipsize: bool = True) -> Gtk.Label:
    lab = Gtk.Label(label=text, xalign=xalign)
    if ellipsize:
        from gi.repository import Pango

        lab.set_ellipsize(Pango.EllipsizeMode.END)
    for c in classes:
        lab.add_css_class(c)
    return lab


def button(child: Gtk.Widget | None = None, *classes: str, tooltip: str | None = None,
           on_click=None) -> Gtk.Button:
    b = Gtk.Button()
    if child is not None:
        b.set_child(child)
    for c in classes:
        b.add_css_class(c)
    if tooltip:
        b.set_tooltip_text(tooltip)
    if on_click is not None:
        b.connect("clicked", lambda *_: on_click())
    b.set_cursor(Gdk.Cursor.new_from_name("pointer"))
    return b


def hbox(*children, spacing: int = 0, classes=()) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
    for c in children:
        box.append(c)
    for c in classes:
        box.add_css_class(c)
    return box


def vbox(*children, spacing: int = 0, classes=()) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
    for c in children:
        box.append(c)
    for c in classes:
        box.add_css_class(c)
    return box


def spacer() -> Gtk.Box:
    s = Gtk.Box()
    s.set_hexpand(True)
    return s


def rect(x, y, w, h) -> Graphene.Rect:
    # Keep the struct alive: Graphene.Rect().init() returns a view into a temporary.
    r = Graphene.Rect()
    r.init(x, y, w, h)
    return r


def point(x, y) -> Graphene.Point:
    p = Graphene.Point()
    p.init(x, y)
    return p


def rrect(x, y, w, h, radius) -> Gsk.RoundedRect:
    rr = Gsk.RoundedRect()
    rr.init_from_rect(rect(x, y, w, h), radius)
    return rr


# ---------------------------------------------------------------- covers

class CoverLoader:
    """Loads cover textures off the main thread; caches them in memory."""

    def __init__(self, cache, tasks, limit: int = 300):
        self.cache = cache
        self.tasks = tasks
        self.mem: dict[str, Gdk.Texture] = {}
        self.waiting: dict[str, list] = {}
        self.limit = limit

    def request(self, url: str | None, callback) -> None:
        if not url:
            return
        tex = self.mem.get(url)
        if tex is not None:
            callback(tex)
            return
        if url in self.waiting:
            self.waiting[url].append(callback)
            return
        self.waiting[url] = [callback]

        def load():
            path = self.cache.get(url)
            return Gdk.Texture.new_from_filename(str(path))

        def done(tex):
            if len(self.mem) >= self.limit:
                self.mem.pop(next(iter(self.mem)))
            self.mem[url] = tex
            for cb in self.waiting.pop(url, []):
                cb(tex)

        def fail(_e):
            self.waiting.pop(url, None)

        self.tasks.run(load, done=done, fail=fail)


class FixedPicture(Gtk.Picture):
    """A picture that always asks for exactly size x size (not the image size)."""

    __gtype_name__ = "VinylFixedPicture"

    def __init__(self, size: int):
        super().__init__()
        self.size = size
        self.set_content_fit(Gtk.ContentFit.COVER)
        self.set_can_shrink(True)

    def do_measure(self, orientation, for_size):
        return self.size, self.size, -1, -1


def tile(size: int, glyph_name: str, *classes: str) -> Gtk.Box:
    """A square (or round) placeholder cover with one centred glyph."""
    box = Gtk.Box()
    box.set_size_request(size, size)
    box.set_valign(Gtk.Align.CENTER)
    box.set_halign(Gtk.Align.START)
    box.add_css_class("cover")
    for c in classes:
        box.add_css_class(c)
    g = glyph(glyph_name)
    g.set_hexpand(True)
    g.set_halign(Gtk.Align.CENTER)
    box.append(g)
    box.set_hexpand(False)  # do not inherit the glyph's hexpand
    return box


class Cover(Gtk.Box):
    """Square (or round) cover image with a placeholder."""

    def __init__(self, loader: CoverLoader | None, images=(), size: int = 36, round_: bool = False,
                 big: bool = False):
        super().__init__()
        self.set_size_request(size, size)
        self.set_halign(Gtk.Align.START)
        self.set_valign(Gtk.Align.CENTER)
        self.set_hexpand(False)
        self.set_vexpand(False)
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.add_css_class("cover")
        if round_:
            self.add_css_class("round")
        if big:
            self.add_css_class("big")
        self.size = size
        self.pic = FixedPicture(size)
        self.append(self.pic)
        self._url = None
        if loader is not None:
            self.set_images(loader, images)

    def set_images(self, loader, images):
        url = pick_image(tuple(images or ()), self.size * 2)
        self._url = url
        if url is None:
            self.pic.set_paintable(None)
            return

        def got(tex, url=url):
            if self._url == url:
                self.pic.set_paintable(tex)

        loader.request(url, got)


def liked_tile(size: int = 36, big: bool = False) -> Gtk.Box:
    return tile(size, "heart", "liked-tile", *(("big",) if big else ()))


# ---------------------------------------------------------------- disc

RPM_DEG_PER_S = 360 / 1.8  # 33 1/3 rpm
STOP_S = 0.6


class Spin(GObject.Object):
    """Shared rotation clock for the big and the small disc."""

    def __init__(self):
        super().__init__()
        self.playing = False
        self.base_angle = 0.0
        self.base_t = 0.0

    def angle(self, t: float) -> float:
        d = t - self.base_t
        if self.playing:
            return (self.base_angle + d * RPM_DEG_PER_S) % 360
        if d < STOP_S:  # ease out to a stop
            return (self.base_angle + RPM_DEG_PER_S * (d - d * d / (2 * STOP_S))) % 360
        return (self.base_angle + RPM_DEG_PER_S * STOP_S / 2) % 360

    def moving(self, t: float) -> bool:
        return self.playing or (t - self.base_t) < STOP_S

    def set_playing(self, playing: bool, t: float) -> None:
        if playing == self.playing:
            return
        a = self.angle(t)
        self.playing = playing
        self.base_angle = a
        self.base_t = t


def _now() -> float:
    return GLib.get_monotonic_time() / 1e6


_static_cache: dict[tuple, Gdk.Texture] = {}


def _disc_static(size: int, scale: int) -> Gdk.Texture:
    """Grooves + light wedges (they do not turn), rendered once."""
    key = (size, scale)
    if key in _static_cache:
        return _static_cache[key]
    import cairo

    px = size * scale
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, px, px)
    c = cairo.Context(surf)
    c.scale(scale, scale)
    r = size / 2
    c.translate(r, r)
    # base
    c.arc(0, 0, r, 0, 2 * math.pi)
    c.set_source_rgb(0x12 / 255, 0x12 / 255, 0x14 / 255)
    c.fill()
    # grooves: rings every 2.4 px (scaled for small discs, min 1.2 px)
    step = max(1.2, 2.4 * size / 120)
    rr = r
    while rr > 0:
        c.arc(0, 0, rr, 0, 2 * math.pi)
        c.arc_negative(0, 0, max(0.0, rr - step / 2), 2 * math.pi, 0)
        c.set_source_rgb(0x19 / 255, 0x19 / 255, 0x1C / 255)
        c.fill()
        rr -= step
    # two soft light wedges (room light), 7-10 % white
    for centre, peak in ((-55, 0.075), (125, 0.055)):
        n = 60
        width = 46
        for i in range(n):
            a0 = centre - width / 2 + width * i / n
            a1 = a0 + width / n + 0.3
            k = math.sin(math.pi * (i + 0.5) / n) ** 2
            c.move_to(0, 0)
            c.arc(0, 0, r, math.radians(a0), math.radians(a1))
            c.close_path()
            c.set_source_rgba(1, 1, 1, peak * k)
            c.fill()
    # outer edge
    c.arc(0, 0, r - 0.5, 0, 2 * math.pi)
    c.set_line_width(1)
    c.set_source_rgba(1, 1, 1, 0.06)
    c.stroke()
    surf.flush()
    stride = surf.get_stride()
    data = bytes(surf.get_data())
    tex = Gdk.MemoryTexture.new(px, px, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
                                GLib.Bytes.new(data), stride)
    _static_cache[key] = tex
    return tex


class Disc(Gtk.Widget):
    """Black record with the cover as label; the label turns while playing."""

    __gtype_name__ = "VinylDisc"

    def __init__(self, spin: Spin, size: int = 120):
        super().__init__()
        self.spin = spin
        self.size = size
        self.cover: Gdk.Texture | None = None
        self.grey = False
        self._tick = None
        self.set_size_request(size, size)
        self.set_halign(Gtk.Align.START)
        self.set_valign(Gtk.Align.START)
        self.set_overflow(Gtk.Overflow.HIDDEN)

    def set_cover(self, tex: Gdk.Texture | None) -> None:
        self.cover = tex
        self.queue_draw()

    def set_grey(self, grey: bool) -> None:
        self.grey = grey
        self.queue_draw()

    def update(self) -> None:
        """Start or stop the frame clock to follow the spin state."""
        moving = self.spin.moving(_now())
        if moving and self._tick is None and self.get_mapped():
            self._tick = self.add_tick_callback(self._on_tick)
        self.queue_draw()

    def _on_tick(self, _w, _clock):
        self.queue_draw()
        if not self.spin.moving(_now()):
            self._tick = None
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def do_map(self):
        Gtk.Widget.do_map(self)
        self.update()

    def do_unmap(self):
        if self._tick is not None:
            self.remove_tick_callback(self._tick)
            self._tick = None
        Gtk.Widget.do_unmap(self)

    def do_measure(self, orientation, for_size):
        return self.size, self.size, -1, -1

    def do_snapshot(self, snap):
        s = self.size
        scale = max(1, self.get_scale_factor())
        snap.append_texture(_disc_static(s, scale), rect(0, 0, s, s))
        k = s / 120
        label_d = 46 * k
        ring = 3 * k
        c = s / 2
        # dark ring around the label
        outer = label_d / 2 + ring
        snap.push_rounded_clip(rrect(c - outer, c - outer, 2 * outer, 2 * outer, outer))
        snap.append_color(_rgba("#0f0f11"), rect(c - outer, c - outer, 2 * outer, 2 * outer))
        snap.pop()
        # label (cover), rotated
        lr = label_d / 2
        snap.push_rounded_clip(rrect(c - lr, c - lr, label_d, label_d, lr))
        if self.cover is not None and not self.grey:
            snap.save()
            snap.translate(point(c, c))
            snap.rotate(self.spin.angle(_now()))
            snap.append_texture(self.cover, rect(-lr, -lr, label_d, label_d))
            snap.restore()
        else:
            snap.append_color(_rgba("#1c1c20"), rect(c - lr, c - lr, label_d, label_d))
            # faint label print, so a still grey disc still reads as a record
            pr = lr * 0.62
            snap.push_rounded_clip(rrect(c - pr, c - pr, 2 * pr, 2 * pr, pr))
            snap.append_color(_rgba("#232328"), rect(c - pr, c - pr, 2 * pr, 2 * pr))
            snap.pop()
        snap.pop()
        # spindle hole
        h = 3 * k if s >= 80 else max(1.5, 3 * k)
        snap.push_rounded_clip(rrect(c - h, c - h, 2 * h, 2 * h, h))
        snap.append_color(_rgba("#5c5c62" if (self.grey or self.cover is None) else "#0b0b0c"),
                          rect(c - h, c - h, 2 * h, 2 * h))
        snap.pop()


def _rgba(hexstr: str, a: float = 1.0) -> Gdk.RGBA:
    col = Gdk.RGBA()
    col.parse(hexstr)
    col.alpha = a
    return col


# ---------------------------------------------------------------- level icon

class Level(Gtk.Widget):
    """Three small bars that mark the current song; they move while playing."""

    __gtype_name__ = "VinylLevel"

    def __init__(self, playing: bool = True):
        super().__init__()
        self.playing = playing
        self._tick = None
        self.set_size_request(14, 14)
        self.set_valign(Gtk.Align.CENTER)

    def set_playing(self, playing: bool) -> None:
        self.playing = playing
        if playing and self._tick is None and self.get_mapped():
            self._tick = self.add_tick_callback(self._on_tick)
        self.queue_draw()

    def _on_tick(self, *_):
        self.queue_draw()
        if not self.playing:
            self._tick = None
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def do_map(self):
        Gtk.Widget.do_map(self)
        self.set_playing(self.playing)

    def do_unmap(self):
        if self._tick is not None:
            self.remove_tick_callback(self._tick)
            self._tick = None
        Gtk.Widget.do_unmap(self)

    def do_measure(self, orientation, for_size):
        return 14, 14, -1, -1

    def do_snapshot(self, snap):
        t = _now()
        col = _rgba("#f0e8d8")
        base = (0.55, 1.0, 0.75)
        for i in range(3):
            if self.playing:
                hfrac = 0.35 + 0.65 * abs(math.sin(t * (2.6 + i * 0.9) + i * 1.7))
            else:
                hfrac = base[i]
            h = 12 * hfrac
            snap.append_color(col, rect(1 + i * 4.5, 13 - h, 3, h))


# ---------------------------------------------------------------- line

class Line(Gtk.Widget):
    """2 px progress line (compact Now Playing). Not interactive."""

    __gtype_name__ = "VinylLine"

    def __init__(self):
        super().__init__()
        self.fraction = 0.0
        self.set_hexpand(True)

    def set_fraction(self, f: float) -> None:
        f = max(0.0, min(1.0, f))
        if abs(f - self.fraction) > 1e-4:
            self.fraction = f
            self.queue_draw()

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.VERTICAL:
            return 2, 2, -1, -1
        return 0, 0, -1, -1

    def do_snapshot(self, snap):
        w = self.get_width()
        snap.append_color(_rgba("#ffffff", 0.14), rect(0, 0, w, 2))
        snap.append_color(_rgba("#f0e8d8"), rect(0, 0, w * self.fraction, 2))


# ---------------------------------------------------------------- fade

class FadeBin(Gtk.Widget):
    """Holds one child; its bottom 28 px fade out (list ends softly)."""

    __gtype_name__ = "VinylFadeBin"
    FADE = 28

    def __init__(self, child: Gtk.Widget):
        super().__init__()
        self.set_layout_manager(Gtk.BinLayout())
        child.set_parent(self)
        self.child = child
        self.set_vexpand(True)
        self.set_hexpand(True)

    def do_dispose(self):
        if self.child is not None:
            self.child.unparent()
            self.child = None

    def do_snapshot(self, snap):
        w, h = self.get_width(), self.get_height()
        if h <= self.FADE * 2:
            self.snapshot_child(self.child, snap)
            return
        snap.push_mask(Gsk.MaskMode.ALPHA)
        stops = [Gsk.ColorStop(), Gsk.ColorStop()]
        stops[0].offset, stops[0].color = 0.0, _rgba("#000000", 1.0)
        stops[1].offset, stops[1].color = 1.0, _rgba("#000000", 0.0)
        snap.append_color(_rgba("#000000"), rect(0, 0, w, h - self.FADE))
        snap.append_linear_gradient(rect(0, h - self.FADE, w, self.FADE),
                                    point(0, h - self.FADE), point(0, h), stops)
        snap.pop()
        self.snapshot_child(self.child, snap)
        snap.pop()
