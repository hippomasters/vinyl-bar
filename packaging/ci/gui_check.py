"""CI helper: show why GTK is (not) usable, step by step. Exit 1 if not."""

import sys

sys.path.insert(0, ".")

steps = []


def step(name, fn):
    try:
        value = fn()
    except Exception as exc:  # noqa: BLE001 - report everything
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        sys.exit(1)
    print(f"ok   {name}{'' if value is None else ': ' + str(value)}")
    return value


from vinyl_bar.panel import layer  # noqa: E402

step("gtk4-layer-shell preload", lambda: layer.preload())
gi = step("import gi", lambda: __import__("gi"))
step("gi version", lambda: gi.__version__)
step("require Gtk 4.0", lambda: gi.require_version("Gtk", "4.0"))
step("require Adw 1", lambda: gi.require_version("Adw", "1"))
step("require Gtk4LayerShell 1.0", lambda: gi.require_version("Gtk4LayerShell", "1.0"))
step("import cairo", lambda: __import__("cairo").version)


def _gtk():
    from gi.repository import Adw, Gdk, Gtk  # noqa: F401
    Gtk.init()
    return Gdk.Display.get_default()


display = step("Gtk.init + default display", _gtk)
if display is None:
    print("FAIL no display")
    sys.exit(1)
def _layer():
    if layer.module() is None:
        raise RuntimeError("gtk4-layer-shell not usable on this display")
    return True


step("layer shell supported", _layer)


def _cover():
    import tempfile
    import time

    from gi.repository import Gdk

    from vinyl_bar import fake
    with tempfile.NamedTemporaryFile(suffix=".png") as f:
        f.write(fake.render_cover("fake://cover/disc/x", 300))
        f.flush()
        t = time.monotonic()
        tex = Gdk.Texture.new_from_filename(f.name)
        return f"{tex.get_width()}x{tex.get_height()} in {time.monotonic() - t:.3f}s"


step("load a PNG cover", _cover)
