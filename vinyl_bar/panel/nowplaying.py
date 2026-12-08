"""Now Playing: the full block and the compact strip."""

from __future__ import annotations

from gi.repository import Gdk, GLib, Gtk, Pango

from vinyl_bar.panel import logic
from vinyl_bar.panel.widgets import (
    DEVICE_GLYPH,
    Disc,
    G,
    Line,
    button,
    glyph,
    hbox,
    label,
    spacer,
    vbox,
)

SEEK_SEND_MS = 200


def _ctl(name: str, tooltip: str, on_click, toggle: bool = False) -> Gtk.Button:
    icon = glyph(name)
    inner = Gtk.Overlay(child=icon)
    if toggle:
        # 4 px dot under the icon; an overlay so the icon stays level with the others
        dot = Gtk.Box()
        dot.add_css_class("dot")
        dot.set_halign(Gtk.Align.CENTER)
        dot.set_valign(Gtk.Align.CENTER)
        dot.set_margin_top(30)
        inner.add_overlay(dot)
    b = button(inner, "ctl", tooltip=tooltip, on_click=on_click)
    if toggle:
        b.add_css_class("toggle")
    b.icon = icon
    return b


class SeekBar(Gtk.Scale):
    """Click or drag to seek. Sends one seek after the user stops moving."""

    def __init__(self, on_seek, css: str = "", interactive: bool = True):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.set_draw_value(False)
        self.set_range(0, 1)
        self.set_hexpand(True)
        if css:
            self.add_css_class(css)
        self._on_seek = on_seek
        self._pending = None
        self._send_id = None
        self.user_busy = False
        if interactive:
            self.connect("change-value", self._changed)
        else:
            self.set_can_target(False)
            self.set_focusable(False)
        self.set_cursor(Gdk.Cursor.new_from_name("pointer"))

    def _changed(self, _scale, _scroll, value):
        lo, hi = self.get_adjustment().get_lower(), self.get_adjustment().get_upper()
        value = max(lo, min(hi, value))
        self._pending = value
        self.user_busy = True
        self.set_value(value)
        if self._send_id:
            GLib.source_remove(self._send_id)
        self._send_id = GLib.timeout_add(SEEK_SEND_MS, self._send)
        self.emit_preview(value)
        return True

    def emit_preview(self, value):
        pass

    def _send(self):
        self._send_id = None
        value, self._pending = self._pending, None
        if value is not None:
            self._on_seek(value)
        GLib.timeout_add(400, self._release)
        return GLib.SOURCE_REMOVE

    def _release(self):
        if self._send_id is None:
            self.user_busy = False
        return GLib.SOURCE_REMOVE

    def show(self, value: float, upper: float) -> None:
        if self.user_busy:
            return
        upper = max(1.0, float(upper))
        adj = self.get_adjustment()
        if adj.get_upper() != upper:
            adj.set_upper(upper)
        self.set_value(max(0.0, min(upper, float(value))))


class NowPlaying(Gtk.Box):
    """Full Now Playing block (disc, text, seek, controls, volume, device)."""

    def __init__(self, ctx):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.ctx = ctx
        ctl = ctx.ctl
        self.add_css_class("np")

        self.disc = Disc(ctx.spin, 120)

        # text column: song info, or a message (player off / not logged in)
        self.title = Gtk.Label(xalign=0, wrap=True, lines=2)
        self.title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.title.set_ellipsize(Pango.EllipsizeMode.END)
        self.title.set_max_width_chars(1)
        self.title.set_hexpand(True)
        self.title.add_css_class("np-title")
        self.artist = button(label("", xalign=0), "np-artist", "np-link",
                             tooltip="Go to artist", on_click=self._go_artist)
        self.artist.set_halign(Gtk.Align.START)
        self.album = button(label("", xalign=0), "np-album", "np-link",
                            tooltip="Go to album", on_click=self._go_album)
        self.album.set_halign(Gtk.Align.START)
        self.sub = label("", "np-sub", ellipsize=False)
        self.sub.set_wrap(True)
        self.start_btn = button(hbox(glyph("power"), Gtk.Label(label="Start")), "pill",
                                on_click=self._start_player)
        self.start_btn.set_halign(Gtk.Align.START)
        self.start_btn.set_margin_top(14)
        self.text = vbox(self.title, self.artist, self.album, self.sub, self.start_btn,
                         classes=("np-text",))
        self.text.set_hexpand(True)
        self.text.set_valign(Gtk.Align.START)

        self.heart_glyph = glyph("heart_outline")
        self.heart = button(self.heart_glyph, "heart", tooltip="Like", on_click=ctl.toggle_like)
        self.heart.set_valign(Gtk.Align.START)

        top = hbox(self.disc, self.text, self.heart)
        self.append(top)

        # seek bar + times
        self.seek = SeekBar(lambda v: ctl.seek(int(v)))
        self.seek.emit_preview = lambda v: self.pos.set_text(logic.fmt_time(int(v)))
        self.seek.set_margin_top(14)
        self.pos = label("0:00", "mono")
        self.dur = label("0:00", "mono", xalign=1)
        times = hbox(self.pos, spacer(), self.dur, classes=("times",))

        # transport
        self.shuffle = _ctl("shuffle", "Shuffle", ctl.toggle_shuffle, toggle=True)
        self.prev = _ctl("prev", "Previous", ctl.previous)
        self.play_glyph = glyph("play")
        self.play = button(self.play_glyph, "playbtn", tooltip="Play", on_click=ctl.play_pause)
        self.play.set_valign(Gtk.Align.CENTER)
        self.next = _ctl("next", "Next", ctl.next)
        self.repeat = _ctl("repeat", "Repeat", ctl.cycle_repeat, toggle=True)
        row = hbox(self.shuffle, self.prev, self.play, self.next, self.repeat, spacing=18,
                   classes=("controls",))
        row.set_halign(Gtk.Align.CENTER)

        # volume + device
        self.vol_glyph = glyph("volume", "volicon")
        self.volume = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL)
        self.volume.set_range(0, 100)
        self.volume.set_draw_value(False)
        self.volume.add_css_class("volume")
        self.volume.set_size_request(150, -1)
        self.volume.set_valign(Gtk.Align.CENTER)
        self.volume.set_cursor(Gdk.Cursor.new_from_name("pointer"))
        self.volume.connect("change-value", self._volume_changed)
        scroll = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.VERTICAL | Gtk.EventControllerScrollFlags.DISCRETE)
        scroll.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        scroll.connect("scroll", self._volume_scroll)
        self.volume.add_controller(scroll)
        self._vol_busy_id = None

        self.dev_glyph = glyph("laptop")
        self.dev_name = label("", xalign=0)
        self.dev_name.set_max_width_chars(14)
        self.device = button(hbox(self.dev_glyph, self.dev_name, glyph("chevron_down"), spacing=7),
                             "chip-device", tooltip="Play on another device",
                             on_click=self._open_devices)
        self.device.set_valign(Gtk.Align.CENTER)
        volrow = hbox(self.vol_glyph, self.volume, spacer(), self.device, classes=("volrow",))

        self.controls = vbox(self.seek, times, row, volrow)
        self.append(self.controls)

        ctl.on("state", self._on_state)
        ctl.on("progress", self._on_progress)
        ctl.on("like", self._on_like)
        ctl.on("track", self._on_track)
        ctl.on("mode", self._on_mode)
        ctl.on("player-started", self._on_started)
        ctl.on("player-hint", self._on_player_hint)
        self._on_mode(ctl.mode)
        self._on_state(ctl.state)

    # ---- navigation from the text -----------------------------------------
    def _go_artist(self):
        st = self.ctx.ctl.state
        if st and st.track and st.track.artists:
            self.ctx.open_artist(st.track.artists[0])

    def _go_album(self):
        st = self.ctx.ctl.state
        if st and st.track and st.track.album:
            self.ctx.open_album(st.track.album)

    def _start_player(self):
        self.start_btn.set_sensitive(False)
        self.start_btn.get_child().get_last_child().set_text("Starting…")
        self.ctx.ctl.start_player()

    def _off_hint(self) -> tuple[str, bool]:
        """(second line, offer Start) for the player-off state. Start is only
        offered when the player is spotifyd with a systemd user unit."""
        hint = getattr(self.ctx.ctl, "off_hint", None)
        return hint() if hint is not None else ("Start your Spotify player.", False)

    def _on_player_hint(self, text, show_button):
        if self.ctx.ctl.mode == "off":
            self.sub.set_text(text)
            self.start_btn.set_visible(show_button)

    def _on_started(self, _ok):
        self.start_btn.set_sensitive(True)
        self.start_btn.get_child().get_last_child().set_text("Start")

    def _open_devices(self):
        self.ctx.open_devices(self.device)

    # ---- volume -------------------------------------------------------------
    def _volume_changed(self, _s, _scroll, value):
        value = max(0, min(100, value))
        self._mark_vol_busy()
        self.ctx.ctl.set_volume(round(value))
        self.volume.set_value(value)
        return True

    def _volume_scroll(self, _c, _dx, dy):
        if dy == 0:
            return False
        self._mark_vol_busy()
        self.ctx.ctl.step_volume(-1 if dy > 0 else +1)
        v = self.ctx.ctl.volume()
        if v is not None:
            self.volume.set_value(v)
        return True

    def _mark_vol_busy(self):
        if self._vol_busy_id:
            GLib.source_remove(self._vol_busy_id)
        self._vol_busy_id = GLib.timeout_add(1500, self._vol_free)

    def _vol_free(self):
        self._vol_busy_id = None
        return GLib.SOURCE_REMOVE

    # ---- state ----------------------------------------------------------------
    def _on_mode(self, mode):
        off = mode == "off"
        login = mode == "login"
        song = not (off or login)
        self.artist.set_visible(song)
        self.album.set_visible(song)
        self.heart.set_visible(song)
        self.sub.set_visible(not song)
        self.start_btn.set_visible(off and self._off_hint()[1])
        self.controls.set_visible(not login)
        self.controls.set_sensitive(song)
        if off:
            self.controls.add_css_class("dim30")
            self.title.set_text("Player is not running")
            self.sub.set_text(self._off_hint()[0])
        else:
            self.controls.remove_css_class("dim30")
        if login:
            self.title.set_text("Not logged in")
            self.sub.set_text("You only need to do this once.")
        self.disc.set_grey(not song)
        if login:
            self.add_css_class("login-mode")
        else:
            self.remove_css_class("login-mode")
        if song:
            self.remove_css_class("msg")
        else:
            self.add_css_class("msg")
        if song:
            self._on_state(self.ctx.ctl.state)

    def _on_track(self, track):
        self.disc.set_cover(None)
        self._cover_uri = track.uri if track else None
        if track and track.album:
            self.ctx.covers.request(logic.pick_image(track.album.images, 240),
                                    lambda tex, uri=track.uri: self._got_cover(uri, tex))

    def _got_cover(self, uri, tex):
        if uri == self._cover_uri:
            self.disc.set_cover(tex)

    def _on_like(self, liked):
        self.heart_glyph.set_text(G["heart"] if liked else G["heart_outline"])
        self.heart.set_tooltip_text("Remove from Liked Songs" if liked else "Add to Liked Songs")
        if liked:
            self.heart.add_css_class("on")
        else:
            self.heart.remove_css_class("on")
        self.heart.set_sensitive(liked is not None)

    def _on_state(self, st):
        if self.ctx.ctl.mode in ("off", "login"):
            self._set_play_glyph(False)
            self.seek.show(0, 1)
            self.pos.set_text("0:00")
            self.dur.set_text("0:00")
            return
        t = st.track if st else None
        if t is None:
            self.title.set_text("Nothing playing")
            self.artist.get_child().set_text("Pick a song below")
            self.artist.set_sensitive(False)
            self.album.set_visible(False)
            self.heart.set_visible(False)
        else:
            self.title.set_text(t.name)
            self.artist.get_child().set_text(", ".join(a.name for a in t.artists))
            self.artist.set_sensitive(True)
            self.album.set_visible(t.album is not None)
            self.album.get_child().set_text(t.album.name if t.album else "")
            self.heart.set_visible(True)
        playing = bool(st and st.is_playing)
        self._set_play_glyph(playing)
        self._set_toggle(self.shuffle, bool(st and st.shuffle))
        repeat = st.repeat if st else "off"
        self._set_toggle(self.repeat, repeat != "off")
        self.repeat.icon.set_text(G["repeat_one"] if repeat == "track" else G["repeat"])
        self.repeat.set_tooltip_text({"off": "Repeat: off", "context": "Repeat: all",
                                      "track": "Repeat: this song"}[repeat])
        self.shuffle.set_tooltip_text("Shuffle: on" if st and st.shuffle else "Shuffle: off")
        dur = t.duration_ms if t else 0
        self.dur.set_text(logic.fmt_time(dur))
        self._on_progress(self.ctx.ctl.progress())
        dev = st.device if st else None
        self.dev_name.set_text(dev.name if dev else self.ctx.settings.device_name)
        self.dev_glyph.set_text(G[DEVICE_GLYPH.get(dev.type if dev else "Computer", "laptop")])
        vol = dev.volume_percent if dev else None
        self.volume.set_sensitive(vol is not None)
        if vol is not None and self._vol_busy_id is None:
            self.volume.set_value(vol)
        self.vol_glyph.set_text(G["volume_off"] if vol == 0 else
                                G["volume_low"] if vol is not None and vol < 34 else
                                G["volume_mid"] if vol is not None and vol < 67 else G["volume"])

    def _set_play_glyph(self, playing: bool):
        self.play_glyph.set_text(G["pause"] if playing else G["play"])
        self.play.set_tooltip_text("Pause" if playing else "Play")
        self.ctx.spin.set_playing(playing, GLib.get_monotonic_time() / 1e6)
        self.disc.update()

    @staticmethod
    def _set_toggle(btn, on: bool):
        if on:
            btn.add_css_class("on")
        else:
            btn.remove_css_class("on")

    def _on_progress(self, ms):
        st = self.ctx.ctl.state
        if not st or not st.track:
            self.seek.show(0, 1)
            self.pos.set_text("0:00")
            return
        self.seek.show(ms, st.track.duration_ms)
        if not self.seek.user_busy:
            self.pos.set_text(logic.fmt_time(ms))


class CompactNowPlaying(Gtk.Box):
    """~74 px strip: small disc, title + artist, prev / play / next, 2 px line."""

    def __init__(self, ctx, on_expand):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.ctx = ctx
        self.add_css_class("mini")
        ctl = ctx.ctl
        self.disc = Disc(ctx.spin, 46)
        self.title = label("", "mini-title")
        self.artist = label("", "mini-artist")
        text = vbox(self.title, self.artist, classes=("mini-text",))
        text.set_valign(Gtk.Align.CENTER)
        text.set_hexpand(True)
        self.play_glyph = glyph("play")
        self.prev = _ctl("prev", "Previous", ctl.previous)
        self.play = button(self.play_glyph, "playbtn", tooltip="Play", on_click=ctl.play_pause)
        self.play.set_valign(Gtk.Align.CENTER)
        self.next = _ctl("next", "Next", ctl.next)
        for b in (self.prev, self.next):
            b.set_valign(Gtk.Align.CENTER)
        top = hbox(self.disc, text, self.prev, self.play, self.next)
        self.append(top)
        self.line = Line()
        self.line.add_css_class("mini-line")
        self.append(self.line)
        click = Gtk.GestureClick()
        click.connect("released", lambda *_: on_expand())
        text.add_controller(click)
        disc_click = Gtk.GestureClick()
        disc_click.connect("released", lambda *_: on_expand())
        self.disc.add_controller(disc_click)
        text.set_cursor(Gdk.Cursor.new_from_name("pointer"))
        text.set_tooltip_text("Show the full player")
        ctl.on("state", self._on_state)
        ctl.on("progress", self._on_progress)
        ctl.on("track", self._on_track)
        self._on_state(ctl.state)

    def _on_track(self, track):
        self.disc.set_cover(None)
        self._cover_uri = track.uri if track else None
        if track and track.album:
            self.ctx.covers.request(logic.pick_image(track.album.images, 100),
                                    lambda tex, uri=track.uri: self._got_cover(uri, tex))

    def _got_cover(self, uri, tex):
        if uri == self._cover_uri:
            self.disc.set_cover(tex)

    def _on_state(self, st):
        t = st.track if st else None
        off = self.ctx.ctl.mode in ("off", "login")
        self.title.set_text(t.name if t else ("Player is not running" if off else "Nothing playing"))
        self.artist.set_text(", ".join(a.name for a in t.artists) if t else "")
        playing = bool(st and st.is_playing)
        self.play_glyph.set_text(G["pause"] if playing else G["play"])
        self.play.set_tooltip_text("Pause" if playing else "Play")
        self.disc.set_grey(off)
        self.disc.update()
        self._on_progress(self.ctx.ctl.progress())

    def _on_progress(self, ms):
        st = self.ctx.ctl.state
        if st and st.track and st.track.duration_ms:
            self.line.set_fraction(ms / st.track.duration_ms)
        else:
            self.line.set_fraction(0)
