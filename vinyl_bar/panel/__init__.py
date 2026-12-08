"""Vinyl Bar panel (GTK4 + libadwaita + gtk4-layer-shell).

`run(argv)` is called by `vinyl-bar panel` and `vinyl-bar toggle`.
GTK is imported only inside run(), so importing this package is cheap and
works without GTK (tests of the pure helpers).
"""

from __future__ import annotations


def run(argv: list[str] | None = None) -> int:
    from vinyl_bar.panel import layer

    layer.preload()  # must happen before `gi` is imported
    from vinyl_bar.panel.app import main

    return main(list(argv or []))
