"""gtk4-layer-shell loading.

libgtk4-layer-shell must be loaded before libwayland-client, which `gi`
pulls in with GTK. So preload() runs before the first `import gi`.
Where layer-shell is not usable (GNOME, X11, or `panel_mode = "window"`)
the panel opens as a normal window instead (window mode, see app.py).
"""

from __future__ import annotations

import ctypes
import sys

_LIBS = ("libgtk4-layer-shell.so", "libgtk4-layer-shell.so.0")
_loaded: bool | None = None

NAMESPACE = "vinyl-bar"
CATCHER_NAMESPACE = "vinyl-bar-catcher"


def preload() -> bool:
    global _loaded
    if _loaded is not None:
        return _loaded
    if "gi.repository.Gtk" in sys.modules:
        print("vinyl-bar: GTK was imported before gtk4-layer-shell", file=sys.stderr)
    for name in _LIBS:
        try:
            ctypes.CDLL(name)
        except OSError:
            continue
        _loaded = True
        return True
    _loaded = False
    return False


def module():
    """The Gtk4LayerShell GI module, or None if it is not usable."""
    if not preload():
        return None
    try:
        import gi

        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell
    except (ImportError, ValueError):
        return None
    if not Gtk4LayerShell.is_supported():
        return None
    return Gtk4LayerShell
