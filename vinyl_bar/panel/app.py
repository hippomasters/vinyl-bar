"""Gtk application: single instance, opens or closes the panel.

Layer mode (layer-shell usable): the panel is a layer surface with a
click catcher below it. Window mode (GNOME, X11, or panel_mode "window"):
a normal undecorated 420x600 window that closes on Esc or focus loss.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from vinyl_bar import settings as settings_mod
from vinyl_bar.panel import backend, layer, position
from vinyl_bar.panel.closemark import just_closed, mark_closed
from vinyl_bar.panel.controller import Controller
from vinyl_bar.panel.tasks import Tasks

APP_ID = "io.github.hippomasters.VinylBar"
# Window mode: wait this long after focus loss before closing, so a short
# focus change (a menu popup opening) does not close the panel.
FOCUS_GRACE_MS = 150


def process_age_ms() -> float | None:
    """Milliseconds since this process started (Linux /proc)."""
    try:
        start_ticks = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
        uptime = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None
    return (uptime - start_ticks / os.sysconf("SC_CLK_TCK")) * 1000


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.window = None
        self.catcher = None
        self.mode = None  # "layer" or "window" once open
        self.ctl = None
        self.tasks = None
        self.cover_tasks = None
        self.on_ready = None  # test / screenshot hook: called with the window

    def do_startup(self):
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        if self.window is not None:
            if "toggle" in args:
                self.close_panel()
            else:
                self.window.present()
            return 0
        if "toggle" in args and just_closed():
            # Window mode: the click on the bar icon took focus from the panel,
            # which closed it a moment ago. This tap means "close", not "open".
            self.quit()
            return 0
        return self.open_panel()

    def do_activate(self):
        if self.window is None:
            self.open_panel()

    def open_panel(self) -> int:
        from vinyl_bar.panel.window import Catcher, PanelWindow

        settings = settings_mod.load()
        wanted = position.setting_mode(settings)
        L = layer.module() if wanted != "window" else None
        self.mode = position.choose_mode(wanted, L is not None)
        if self.mode == "window":
            L = None
            if wanted == "layer":
                print("vinyl-bar: gtk4-layer-shell is not usable here; "
                      "opening a normal window", file=sys.stderr)
        client, player = backend.make(settings)
        self.tasks = Tasks(post=GLib.idle_add)
        self.cover_tasks = Tasks(post=GLib.idle_add, workers=3)
        self.ctl = Controller(client, player, settings, self.tasks)
        place = position.placement_for(settings) if L is not None else None
        if L is not None:
            self.catcher = Catcher(self, L, place.monitor, self.close_panel)
            self.catcher.present()
        self.window = PanelWindow(self, self.ctl, self.tasks, self.cover_tasks, settings, L, place)
        self.window.connect("close-request", lambda *_: (self.close_panel(), True)[1])
        if self.mode == "window":
            self._was_active = False
            self.window.connect("notify::is-active", self._active_changed)
        if os.environ.get("VINYL_BAR_TIMING") == "1":
            self.window.connect("map", self._timing_map)
        self.window.present()
        self.ctl.start()
        if self.on_ready:
            GLib.idle_add(lambda: (self.on_ready(self.window), False)[1])
        return 0

    # Window mode has no click catcher: it closes when it loses focus.
    def _active_changed(self, win, _pspec):
        if win.is_active():
            self._was_active = True
        elif self._was_active:
            GLib.timeout_add(FOCUS_GRACE_MS, self._close_if_inactive, win)

    def _close_if_inactive(self, win):
        if self.window is win and not win.is_active():
            mark_closed()
            self.close_panel()
        return GLib.SOURCE_REMOVE

    def _timing_map(self, win):
        clock = win.get_frame_clock()
        if clock is None:
            return
        handler = None

        def painted(*_):
            clock.disconnect(handler)
            age = process_age_ms()
            print(f"vinyl-bar: first frame {age:.0f} ms after process start", file=sys.stderr)

        handler = clock.connect("after-paint", painted)

    def close_panel(self):
        self._close_resources()
        self.quit()

    def _close_resources(self):
        if self.ctl is not None:
            self.ctl.stop()
        for t in (self.tasks, self.cover_tasks):
            if t is not None:
                t.shutdown()
        # A slow in-flight request may take a little longer to finish. Do not
        # leave its last frame on screen while the worker is winding down.
        for name in ("window", "catcher"):
            win = getattr(self, name)
            if win is not None:
                win.destroy()
                setattr(self, name, None)

    def do_shutdown(self):
        self._close_resources()
        Adw.Application.do_shutdown(self)


def main(argv: list[str]) -> int:
    t0 = time.perf_counter()
    app = App()
    app._t0 = t0
    return app.run([sys.argv[0] if sys.argv else "vinyl-bar", *argv])
