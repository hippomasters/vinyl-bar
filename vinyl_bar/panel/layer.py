"""gtk4-layer-shell loading.

libgtk4-layer-shell must be loaded before libwayland-client, which `gi`
pulls in with GTK. So preload() runs before the first `import gi`.
Without layer-shell the panel cannot be placed above the bar; we stop with
an error, unless VINYL_BAR_DEV_WINDOW=1 asks for a plain window (development
only).
"""

from __future__ import annotations

import ctypes
import os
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


def dev_window_allowed() -> bool:
    return os.environ.get("VINYL_BAR_DEV_WINDOW") == "1"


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
