"""The panel window: layout, tabs, keyboard, error line, layer-shell setup."""

from __future__ import annotations

import time

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from vinyl_bar import errors, paths
from vinyl_bar.panel import layer, logic, menu, position
from vinyl_bar.panel.covers import CoverCache
from vinyl_bar.panel.nowplaying import CompactNowPlaying, NowPlaying
from vinyl_bar.panel.views import (
    ArtistPage,
    LibraryRoot,
    LoginView,
    Nav,
    QueuePage,
    SearchRoot,
    SettingsPage,
    TrackListPage,
    TrackRowSet,
)
from vinyl_bar.panel.widgets import (
    CoverLoader,
    Spin,
    button,
    glyph,
    hbox,
    label,
    spacer,
    vbox,
)

PANEL_W, PANEL_H = 420, 600
COMPACT_AT = 8  # px scrolled before Now Playing shrinks
COMPACT_SPARE = 24  # px the list must still scroll once Now Playing has shrunk
INFO_SECONDS = 2.5
ERROR_SECONDS = 10


class PanelWindow(Gtk.ApplicationWindow):
    def __init__(self, app, ctl, tasks, cover_tasks, settings, layer_shell, placement):
        super().__init__(application=app)
        self.ctl = ctl
        self.tasks = tasks
        self.settings = settings
        self.spin = Spin()
        self.cover_cache = CoverCache(paths.covers_dir(), settings.cover_cache_mb * 1024 * 1024)
        self.covers = CoverLoader(self.cover_cache, cover_tasks)
        self.track_rows = TrackRowSet()
        self.playlists = None
        self._compact = False
        self._error = None
        self._error_at = 0.0
        self._error_timer = None
        self._line_hide_id = None
        self._login_built = False

        self.set_title("Vinyl Bar")
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_default_size(PANEL_W, PANEL_H)
        self.add_css_class("vinyl")
        if layer_shell is not None:
            self._setup_layer(layer_shell, placement)

        # ---- layout ----
        self.root = vbox(classes=("panel",))
        self.root.set_size_request(PANEL_W, PANEL_H)
        self.root.set_overflow(Gtk.Overflow.HIDDEN)
        self.set_child(self.root)

        self.np = NowPlaying(self)
        self.mini = CompactNowPlaying(self, self.expand)
        self.head = Gtk.Stack()
        self.head.set_transition_type(Gtk.StackTransitionType.NONE)
        self.head.set_interpolate_size(False)
        self.head.set_vhomogeneous(False)
        self.head.add_named(self.np, "full")
        self.head.add_named(self.mini, "compact")
        self.root.append(self.head)

        hair = Gtk.Box()
        hair.add_css_class("hairline")
        self.hair = hair
        self.root.append(hair)

        self.body = Gtk.Stack()
        self.body.set_vexpand(True)
        self.root.append(self.body)

        # normal mode: tabs + error line + tab content
        self.tabs = {}
        tabbar = hbox(spacing=4, classes=("tabbar",))
        group = None
        for key, text in (("library", "Library"), ("search", "Search"), ("queue", "Queue")):
            b = Gtk.ToggleButton(label=text)
            b.add_css_class("tab")
            b.set_cursor(Gdk.Cursor.new_from_name("pointer"))
            b.set_tooltip_text({"library": "Ctrl+1", "search": "Ctrl+2 or /",
                                "queue": "Ctrl+3"}[key])
            if group is None:
                group = b
            else:
                b.set_group(group)
            b.connect("toggled", self._tab_toggled, key)
            tabbar.append(b)
            self.tabs[key] = b
        tabbar.append(spacer())
        self.spotify_btn = button(glyph("spotify"), "iconbtn", "spotify-mark",
                                  tooltip="Open in Spotify", on_click=self._open_current)
        self.spotify_btn.set_margin_end(2)
        tabbar.append(self.spotify_btn)
        self.gear = button(glyph("cog"), "iconbtn", tooltip="Settings", on_click=self.open_settings)
        tabbar.append(self.gear)
        self.tabbar = tabbar

        self.line_glyph = glyph("alert")
        # Up to two lines, so longer notes (stock-spotifyd fallback) are not
        # cut off at 420 px; short ones keep the single 37 px line.
        self.line_text = label("", "line-text", ellipsize=True)
        self.line_text.set_wrap(True)
        self.line_text.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.line_text.set_lines(2)
        self.line_text.set_max_width_chars(1)
        self.line_text.set_hexpand(True)
        self.line = hbox(self.line_glyph, self.line_text, classes=("errorline",))
        self.line_rev = Gtk.Revealer(child=self.line)
        self.line_rev.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.line_rev.set_transition_duration(150)

        self.content = Gtk.Stack()
        self.content.set_vexpand(True)
        self.content.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.content.set_transition_duration(120)
        self.content.add_css_class("content")
        self.navs: dict[str, Nav] = {}
        self.normal = vbox(tabbar, self.line_rev, self.content)
        self.body.add_named(self.normal, "normal")

        # Library is built now; Search, Queue and Settings when first opened.
        self.tabs["library"].set_active(True)

        # ---- keyboard ----
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)

        self.connect("notify::focus-widget", lambda *_: self.scroll_changed())
        ctl.on("mode", self._on_mode)
        ctl.on("error", self._on_error)
        ctl.on("ok", self._on_ok)
        ctl.on("info", self._on_info)
        ctl.on("state", self._on_state)
        ctl.on("track", self._on_track_notify)

    # ---------------------------------------------------------------- layer
    def _setup_layer(self, L, placement):
        L.init_for_window(self)
        L.set_namespace(self, layer.NAMESPACE)
        L.set_layer(self, L.Layer.OVERLAY)
        # Anchor one vertical edge and, unless centred, one side edge.
        for edge, margin in position.layer_edges(L, placement):
            L.set_anchor(self, edge, True)
            L.set_margin(self, edge, margin)
        # -1: ignore other surfaces' exclusive zones, so margins count from the screen edge.
        L.set_exclusive_zone(self, -1)
        L.set_keyboard_mode(self, L.KeyboardMode.EXCLUSIVE)
        mon = find_monitor(placement.monitor)
        if mon is not None:
            L.set_monitor(self, mon)

    # ---------------------------------------------------------------- tabs
    def _tab_toggled(self, btn, key):
        if not btn.get_active():
            return
        self.show_tab(key)

    def _nav(self, key) -> Nav:
        nav = self.navs.get(key)
        if nav is None:
            root = {"library": LibraryRoot, "search": SearchRoot, "queue": QueuePage}[key](self)
            nav = Nav(self, root)
            self.navs[key] = nav
            self.content.add_named(nav, key)
        return nav

    def show_tab(self, key):
        self._nav(key)
        self.content.set_visible_child_name(key)
        if not self.tabs[key].get_active():
            self.tabs[key].set_active(True)
        if key == "search":
            GLib.idle_add(lambda: (self._nav("search").pages[0].focus(), False)[1])
        self.scroll_changed()

    def current_key(self) -> str:
        return self.content.get_visible_child_name() or "library"

    def current_nav(self) -> Nav | None:
        return self.navs.get(self.current_key())

    def push(self, page):
        key = self.current_key()
        if key == "settings":
            key = "library"
            self.show_tab(key)
        self._nav(key).push(page)

    def back(self) -> bool:
        key = self.current_key()
        if key == "settings":
            self._close_settings()
            return True
        nav = self.current_nav()
        return bool(nav and nav.pop())

    def open_settings(self):
        if self.current_key() == "settings":
            self._close_settings()
            return
        self._before_settings = self.current_key()
        page = SettingsPage(self, self._close_settings)
        old = self.content.get_child_by_name("settings")
        if old is not None:
            self.content.remove(old)
        self.content.add_named(page, "settings")
        self.content.set_visible_child_name("settings")
        for b in self.tabs.values():  # no tab is selected while Settings is open
            b.set_can_focus(True)
        self.gear.add_css_class("on")
        self.scroll_changed()

    def _close_settings(self):
        self.gear.remove_css_class("on")
        self.show_tab(getattr(self, "_before_settings", "library"))

    # ---------------------------------------------------------------- open things
    def open_liked(self):
        self.push(TrackListPage(self, "liked"))

    def open_playlist(self, pl):
        self.push(TrackListPage(self, "playlist", pl))

    def open_album(self, album):
        self.push(TrackListPage(self, "album", album))

    def open_artist(self, artist):
        self.push(ArtistPage(self, artist))

    def open_in_spotify(self, uri):
        url = logic.open_url(uri)
        if not url:
            return

        def done(launcher, res):
            try:
                ok = launcher.launch_finish(res)
            except GLib.Error:
                ok = False
            if ok:
                # The panel sits above all windows; close it so the opened
                # page is visible (it used to open hidden behind the panel).
                app = self.get_application()
                if app is not None and hasattr(app, "close_panel"):
                    app.close_panel()
            else:
                self._show_line("Could not open the link. Set a default web browser.", seconds=6)

        try:
            # parent=None on purpose: passing the layer-shell panel as parent
            # makes GTK export a layer surface for the portal, which Hyprland
            # rejects with Wayland protocol error 71 and kills the panel.
            Gtk.UriLauncher.new(url).launch(None, None, done)
        except (AttributeError, TypeError):
            try:
                Gio.AppInfo.launch_default_for_uri(url, None)
            except GLib.Error:
                self._show_line("Could not open the link. Set a default web browser.", seconds=6)
                return
            app = self.get_application()
            if app is not None and hasattr(app, "close_panel"):
                app.close_panel()

    def _open_current(self):
        nav = self.current_nav()
        uri = None
        if nav is not None and len(nav.pages) > 1:
            uri = getattr(nav.top(), "uri", None)
        if uri is None:
            st = self.ctl.state
            uri = st.track.uri if st and st.track else "spotify:user:me:collection"
        self.open_in_spotify(uri)

    def open_devices(self, anchor):
        menu.device_menu(self, anchor)

    def song_menu(self, row, x, y, track):
        menu.song_menu(self, row, x, y, track)

    def item_menu(self, row, x, y, uri, play):
        menu.item_menu(self, row, x, y, uri, play)

    def current_uri(self):
        st = self.ctl.state
        return st.track.uri if st and st.track else None

    def is_playing(self):
        return bool(self.ctl.state and self.ctl.state.is_playing)

    def logout(self):
        def run():
            from vinyl_bar.panel.backend import logout_account

            logout_account()

        if self.settings_fake():
            self.ctl.client.fail("*", errors.NotLoggedIn())
            self.ctl.handle_error(errors.NotLoggedIn())
            return
        # No in-flight cover download may recreate the cache after logout.
        self.cover_cache.close()
        self.covers.tasks.shutdown()
        self.covers.mem.clear()
        self.ctl.stop()
        self.tasks.run(run, done=lambda _r: self.get_application().close_panel(),
                       fail=self.ctl.handle_error)

    @staticmethod
    def settings_fake():
        from vinyl_bar.panel.backend import fake_mode

        return fake_mode()

    # ---------------------------------------------------------------- compact
    def scroll_changed(self):
        GLib.idle_add(self._update_compact)

    def _update_compact(self):
        compact = False
        if self.ctl.mode == "normal" and self.body.get_visible_child_name() == "normal":
            key = self.current_key()
            nav = self.navs.get(key)
            page = nav.top() if nav else self.content.get_child_by_name(key)
            if key == "search" and nav is not None and len(nav.pages) == 1 \
                    and nav.pages[0].has_focus_in_field():
                compact = True
            elif page is not None and hasattr(page, "scroller"):
                compact = self._compact_for(page.scroller.get_vadjustment())
        if compact != self._compact:
            self._compact = compact
            self.head.set_visible_child_name("compact" if compact else "full")
        return GLib.SOURCE_REMOVE

    def _compact_for(self, adj) -> bool:
        """Compact or full for a list scrolled to `adj`, with hysteresis.

        The strip gives the list `gain` px more room. A list that overflows by
        less than that would fit once compact: GTK clamps the scroll value to 0,
        the panel goes full again, the list overflows again, and so on (a
        jittering loop; the last rows could not be reached). So shrink only if
        the list can still scroll by more than COMPACT_SPARE afterwards; then
        the value stays > 1 and only the user, scrolling back to the top,
        brings the full Now Playing back.
        """
        y = adj.get_value()
        if self._compact:
            return y > 1
        if y <= COMPACT_AT:
            return False
        gain = self.head.get_height() - self.mini.measure(Gtk.Orientation.VERTICAL, PANEL_W)[1]
        return adj.get_upper() - adj.get_page_size() - gain > COMPACT_SPARE

    def expand(self):
        nav = self.current_nav()
        if nav is not None:
            page = nav.top()
            if hasattr(page, "scroll_top"):
                page.scroll_top()
        self.tabs[self.current_key()].grab_focus() if self.current_key() in self.tabs \
            else self.gear.grab_focus()
        self._compact = False
        self.head.set_visible_child_name("full")

    # ---------------------------------------------------------------- modes and errors
    def _on_mode(self, mode):
        if mode == "login":
            if not self._login_built:
                self.body.add_named(LoginView(self), "login")
                self._login_built = True
            self.body.set_visible_child_name("login")
            self.hair.add_css_class("login-mode")
            self.head.set_visible_child_name("full")
            self.root.set_size_request(PANEL_W, -1)
            self.body.set_vexpand(False)
            self.body.set_vhomogeneous(False)
            self.body.set_interpolate_size(False)
            self.set_default_size(PANEL_W, 1)
            self._hide_line()
        else:
            self.body.set_visible_child_name("normal")
            self.hair.remove_css_class("login-mode")
            self.root.set_size_request(PANEL_W, PANEL_H)
            self.body.set_vexpand(True)
            if mode == "off":
                self.content.add_css_class("dim45")
            else:
                self.content.remove_css_class("dim45")
        self.scroll_changed()

    def _on_state(self, st):
        self.track_rows.mark(st.track.uri if st and st.track else None, bool(st and st.is_playing))

    def _on_ok(self):
        if self._error is not None and isinstance(self._error, (errors.NoConnection, errors.RateLimited)):
            self._hide_line()

    def _show_line(self, text, info=False, seconds=None):
        self.line_text.set_text(text)
        self.line_glyph.set_text(glyph("info" if info else "alert").get_text())
        if info:
            self.line.add_css_class("info")
        else:
            self.line.remove_css_class("info")
        self.line_rev.set_reveal_child(True)
        if self._line_hide_id:
            GLib.source_remove(self._line_hide_id)
            self._line_hide_id = None
        if seconds:
            self._line_hide_id = GLib.timeout_add(int(seconds * 1000), self._auto_hide)

    def _auto_hide(self):
        self._line_hide_id = None
        self._hide_line()
        return GLib.SOURCE_REMOVE

    def _hide_line(self):
        self._error = None
        if self._error_timer:
            GLib.source_remove(self._error_timer)
            self._error_timer = None
        self.line_rev.set_reveal_child(False)

    def _on_error(self, e):
        self._error = e
        self._error_at = time.monotonic()
        self._show_line(logic.error_text(e), seconds=None if isinstance(
            e, (errors.NoConnection, errors.RateLimited)) else ERROR_SECONDS)
        if isinstance(e, errors.RateLimited) and self._error_timer is None:
            self._error_timer = GLib.timeout_add(1000, self._tick_rate)

    def _tick_rate(self):
        e = self._error
        if not isinstance(e, errors.RateLimited):
            self._error_timer = None
            return GLib.SOURCE_REMOVE
        elapsed = time.monotonic() - self._error_at
        self.line_text.set_text(logic.error_text(e, elapsed))
        if elapsed >= e.retry_after:
            self._error_timer = None
            self._hide_line()
            self.ctl.poll()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _on_info(self, text):
        if self._error is None:
            self._show_line(text, info=True, seconds=INFO_SECONDS)

    def _on_track_notify(self, track):
        if track is None:
            return
        first = not getattr(self, "_first_track_seen", False)
        self._first_track_seen = True
        if not first and self.settings.notify_on_track_change:
            from vinyl_bar.panel import notify

            notify.track_changed(track, self.cover_cache)

    # ---------------------------------------------------------------- keyboard
    def _key(self, _c, keyval, _code, state):
        name = Gdk.keyval_name(keyval) or ""
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        focus = self.get_focus()
        typing = isinstance(focus, Gtk.Text)
        action = logic.shortcut(name, ctrl, typing)
        if action is None:
            return False
        ctl = self.ctl
        if action == "back":
            if not self.back():
                self.get_application().quit()
        elif action == "play-pause":
            ctl.play_pause()
        elif action == "next":
            ctl.next()
        elif action == "previous":
            ctl.previous()
        elif action == "seek-forward":
            ctl.seek_by(logic.SEEK_STEP_MS)
        elif action == "seek-back":
            ctl.seek_by(-logic.SEEK_STEP_MS)
        elif action == "search":
            self._nav("search").pop_all()
            self.show_tab("search")
        elif action.startswith("tab-"):
            self.show_tab(action[4:])
        return True


class Catcher(Gtk.Window):
    """Transparent layer under the panel, over the free screen area (not over
    bars): a click on it closes the panel."""

    def __init__(self, app, L, monitor_name, on_click):
        super().__init__(application=app)
        self.add_css_class("vinyl-catcher")
        self.set_decorated(False)
        L.init_for_window(self)
        L.set_namespace(self, layer.CATCHER_NAMESPACE)
        L.set_layer(self, L.Layer.TOP)
        for edge in (L.Edge.TOP, L.Edge.BOTTOM, L.Edge.LEFT, L.Edge.RIGHT):
            L.set_anchor(self, edge, True)
        # 0, not -1: the compositor fits the catcher into the area other layer
        # surfaces leave free, so it never covers a bar's exclusive zone (Waybar
        # on the same TOP layer would otherwise get no taps or swipes).
        L.set_exclusive_zone(self, 0)
        L.set_keyboard_mode(self, L.KeyboardMode.NONE)
        mon = find_monitor(monitor_name)
        if mon is not None:
            L.set_monitor(self, mon)
        # An empty transparent Gtk.Box produces no render node. GTK then never
        # attaches a buffer and the layer surface never maps (so no click events).
        # A transparent texture forces a real frame while staying fully clear.
        tex = Gdk.MemoryTexture.new(1, 1, Gdk.MemoryFormat.R8G8B8A8,
                                    GLib.Bytes.new(b"\0\0\0\0"), 4)
        fill = Gtk.Picture.new_for_paintable(tex)
        fill.set_can_shrink(True)
        fill.set_content_fit(Gtk.ContentFit.FILL)
        fill.set_hexpand(True)
        fill.set_vexpand(True)
        self.set_child(fill)
        g = Gtk.GestureClick(button=0)
        g.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        g.connect("pressed", lambda *_: on_click())
        self.add_controller(g)


def find_monitor(name):
    if not name:
        return None
    display = Gdk.Display.get_default()
    if display is None:
        return None
    mons = display.get_monitors()
    for i in range(mons.get_n_items()):
        m = mons.get_item(i)
        if m.get_connector() == name:
            return m
    return None
