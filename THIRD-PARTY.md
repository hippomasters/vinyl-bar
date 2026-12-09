# Third-party software

Vinyl Bar is public domain ([The Unlicense](LICENSE)). That covers only the code
in this repository.

The repository contains no third-party code, fonts or binaries. The programs
and libraries below are used at run time. Your package manager installs them;
Vinyl Bar does not bundle them. Each keeps its own license.

## Runtime dependencies

| Software | Use | License |
|---|---|---|
| [requests](https://github.com/psf/requests) | HTTP calls to Spotify | Apache-2.0 |
| [PyGObject](https://gitlab.gnome.org/GNOME/pygobject) | Python bindings for GTK, GLib and Gio (D-Bus) | LGPL-2.1-or-later |
| [pycairo](https://github.com/pygobject/pycairo) | Drawing the record disc and the fake covers | LGPL-2.1-only or MPL-1.1 |
| [GTK 4](https://gitlab.gnome.org/GNOME/gtk) | User interface | LGPL-2.1-or-later |
| [libadwaita](https://gitlab.gnome.org/GNOME/libadwaita) | User interface | LGPL-2.1-or-later |
| [gtk4-layer-shell](https://github.com/wmww/gtk4-layer-shell) | Layer panel on Wayland (optional) | MIT |
| [GTK 3](https://gitlab.gnome.org/GNOME/gtk) and GLib | Native Waybar module (`native/`, links to them; Waybar loads it) | LGPL-2.1-or-later |

## Optional programs

These are separate programs. Vinyl Bar talks to them over D-Bus, the Spotify
Web API or the command line.

| Software | Use | License |
|---|---|---|
| [Waybar](https://github.com/Alexays/Waybar) | Shows the bar icon | MIT |
| [playerctl](https://github.com/altdesktop/playerctl) | Command-line player control | LGPL-3.0 |
| [spotifyd](https://github.com/Spotifyd/spotifyd) | Spotify Connect player | GPL-3.0 |
| [librespot](https://github.com/librespot-org/librespot) | Spotify library inside spotifyd | MIT |

spotifyd is a separate program. Vinyl Bar does not link to it or include it.
You may share a spotifyd binary that you patched (for example with librespot
PR #1870). If you do, the GPL requires you to also share its source and your
changes.

## Fonts

The panel and the bar icon ask for these fonts by name: Stack Sans Text, Stack
Sans Headline, JetBrainsMono Nerd Font and Symbols Nerd Font. The bar icon uses
Nerd Font glyph code points. Vinyl Bar does not include these fonts. Install them yourself
under their own licenses.

## Screenshots

The images in `docs/images/` show Vinyl Bar with invented music data. The
covers in them are drawn by Vinyl Bar's fake mode. They are not Spotify
content.

## Spotify

"Spotify" is a trademark of Spotify AB. Vinyl Bar is not made, endorsed or
supported by Spotify. Music data and cover art shown in the panel come from
Spotify and stay subject to Spotify's terms.
