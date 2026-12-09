"""A fake Waybar for tests: a layer-shell bar with an exclusive zone.

    python3 tests/_fake_bar.py bottom|top HEIGHT

It sits on the TOP layer (like Waybar), anchored to one edge and both sides,
reserves HEIGHT px, and prints one line per event on stdout:
"bar-ready", "bar-click", "bar-scroll". The test reads them.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from vinyl_bar.panel import layer  # noqa: E402  (loads gtk4-layer-shell before GTK)

L = layer.module()
if L is None:
    print("bar-no-layer-shell", flush=True)
    raise SystemExit(2)

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

edge_name, height = sys.argv[1], int(sys.argv[2])


def say(text):
    print(text, flush=True)


def activate(app):
    win = Gtk.Window(application=app)
    L.init_for_window(win)
    L.set_namespace(win, "fake-waybar")
    L.set_layer(win, L.Layer.TOP)
    edge = L.Edge.BOTTOM if edge_name == "bottom" else L.Edge.TOP
    for e in (edge, L.Edge.LEFT, L.Edge.RIGHT):
        L.set_anchor(win, e, True)
    L.set_exclusive_zone(win, height)
    area = Gtk.DrawingArea()
    area.set_content_height(height)
    area.set_draw_func(lambda _a, cr, w, h: (cr.set_source_rgb(0.2, 0.2, 0.3), cr.paint()))
    win.set_child(area)
    click = Gtk.GestureClick(button=0)
    click.connect("pressed", lambda *_: say("bar-click"))
    win.add_controller(click)
    scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
    scroll.connect("scroll", lambda *_: (say("bar-scroll"), True)[1])
    win.add_controller(scroll)
    win.connect("map", lambda *_: GLib.timeout_add(300, lambda: say("bar-ready")))
    win.present()


app = Gtk.Application(application_id=None)
app.connect("activate", activate)
raise SystemExit(app.run([sys.argv[0]]))
