"""Render panel screens with fake data and save PNGs (not a unit test).

Needs a Wayland compositor with layer-shell and screencopy (e.g. headless
sway) and `grim`. Usage:

    VINYL_BAR_FAKE=1 python3 tests/panel_screens.py SCENE OUT.png

Scenes: now-playing library search queue context-menu error-player-off
error-login settings artist devices error-line search-more compact-scroll
"""

from __future__ import annotations

import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from vinyl_bar.panel import layer  # noqa: E402

layer.preload()

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from vinyl_bar.panel import app as app_mod  # noqa: E402

SCENE, OUT = sys.argv[1], sys.argv[2]
FULL = SCENE == "now-playing"


def later(ms, fn):
    GLib.timeout_add(ms, lambda: (fn(), False)[1])


def shoot(app):
    args = ["grim", OUT]
    subprocess.run(args, check=True)
    if not FULL:
        # Same 900x720 crop as the mock-ups (panel at x 161, y 64).
        subprocess.run(["/usr/bin/python3", "-I", os.path.join(os.path.dirname(__file__),
                                                               "_crop.py"), OUT], check=True)
    app.close_panel()


def find_rows(widget, cls):
    out = []

    def walk(w):
        if isinstance(w, cls):
            out.append(w)
        c = w.get_first_child()
        while c is not None:
            walk(c)
            c = c.get_next_sibling()

    walk(widget)
    return out


def scene(win):
    app = win.get_application()
    from vinyl_bar.panel.views import Row, TrackRow

    def done(ms=900):
        later(ms, lambda: shoot(app))

    if SCENE in ("now-playing", "error-player-off", "error-login"):
        done(1400)
    elif SCENE in ("library", "context-menu"):
        def open_pl():
            lib = win.navs["library"].pages[0]
            rows = [r for r in find_rows(lib.list, Row)]
            rows[1].on_activate()  # Late Night Drive
            if SCENE == "context-menu":
                later(900, menu)
            else:
                done(1200)

        def menu():
            page = win.navs["library"].top()
            rows = find_rows(page.list, TrackRow)
            row = rows[2]  # Northbound Static, pointer where the mock-up shows it
            win.set_focus_visible(True)
            m = win.song_menu(row, 154, 21, row.track)
            later(500, lambda: focus_item(m))

        def focus_item(_m):
            pops = find_rows(win.navs["library"].top(), Gtk.Popover)
            if pops:
                btns = find_rows(pops[-1], Gtk.Button)
                btns[1].grab_focus()
            done(500)

        later(700, open_pl)
    elif SCENE == "search":
        win.show_tab("search")

        def typed():
            root = win.navs["search"].pages[0]
            root.text.set_text("lantern")
            root.text.set_position(-1)
            done(1300)

        later(400, typed)
    elif SCENE == "search-more":
        win.show_tab("search")
        root = win.navs["search"].pages[0]
        root.text.set_text("e")
        later(900, lambda: (win.navs["search"].pages[0].results.get_first_child()
                            .get_last_child().emit("clicked"), done(1200)))
    elif SCENE == "queue":
        win.show_tab("queue")
        done(1200)
    elif SCENE == "settings":
        win.open_settings()
        done(900)
    elif SCENE == "artist":
        later(600, lambda: (win.np._go_artist(), done(1200)))
    elif SCENE == "devices":
        later(600, lambda: (win.np._open_devices(), done(900)))
    elif SCENE == "error-line":
        later(600, lambda: (win.ctl.handle_error(__import__("vinyl_bar.errors").errors.RateLimited(12)),
                            done(700)))
    elif SCENE == "compact-scroll":
        def scroll():
            win.open_liked()
            later(500, lambda: (win.navs["library"].top().scroller.get_vadjustment().set_value(260),
                                 done(900)))

        later(600, scroll)
    else:
        raise SystemExit(f"unknown scene {SCENE}")


app = app_mod.App()
app.on_ready = scene
raise SystemExit(app.run([sys.argv[0], "panel"]))
