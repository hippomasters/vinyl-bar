"""Vinyl Bar panel (GTK4 + libadwaita + gtk4-layer-shell).

`run(argv)` is called by `vinyl-bar panel` and `vinyl-bar toggle`.
GTK is imported only inside run(), so importing this package is cheap and
works without GTK (tests of the pure helpers).
"""

from __future__ import annotations


def normalize_args(argv: list[str]) -> list[str]:
    """Core CLI passes ['--toggle']; Gio sees a positional 'toggle'."""
    return ["toggle" if arg == "--toggle" else arg for arg in argv] or ["panel"]


def run(argv: list[str] | None = None) -> int:
    from vinyl_bar.panel import layer

    layer.preload()  # must happen before `gi` is imported
    from vinyl_bar.panel.app import main

    return main(normalize_args(list(argv or [])))
