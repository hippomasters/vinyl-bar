# Dependencies and install, per distro

The package lists and install methods on this page are run by CI in clean
containers (`.github/workflows/tests.yml`, script `packaging/ci/run.sh`).
Debian and Fedora install with no recommended / weak packages, so the lists
are complete. CI runs pip on a local clone (not the `git+https` URL) and does
not test `PREFIX=/usr/local`.

Vinyl Bar is pure Python. It needs:

- Python 3.11 or newer
- `requests`
- PyGObject (with cairo support), GTK 4, libadwaita, gtk4-layer-shell —
  from your distro, not from pip

## 1. Install the system packages

Arch Linux:

```sh
sudo pacman -S --needed python python-requests python-gobject python-cairo gtk4 libadwaita gtk4-layer-shell
```

Debian 13 (trixie):

```sh
sudo apt install python3 python3-requests python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 libgtk4-layer-shell0 gir1.2-gtk4layershell-1.0
```

Fedora:

```sh
sudo dnf install python3 python3-requests python3-gobject python3-cairo gobject-introspection gtk4 libadwaita gtk4-layer-shell
```

Fedora note: `gobject-introspection` holds the cairo typelib. Without it GTK
fails with "Typelib file for namespace 'cairo', version '1.0' not found".
A normal `dnf install` pulls it in anyway; it is listed for minimal systems.

You also need a Spotify Connect player (for example `spotifyd` or the
official Spotify app) and, for the bar icon, Waybar. These are not checked by CI.

## 2. Install Vinyl Bar (pick one)

### a. `make install` (no root)

```sh
git clone https://github.com/hippomasters/vinyl-bar
cd vinyl-bar
make install PREFIX=$HOME/.local
vinyl-bar --version
```

This copies the app to `~/.local/share/vinyl-bar/` and links
`~/.local/bin/vinyl-bar`. `~/.local/bin` must be in your `PATH`.
Install for all users with `sudo make install PREFIX=/usr/local`.

Remove it with `make uninstall PREFIX=$HOME/.local` (same `PREFIX`). Your login
and settings stay in `~/.config/vinyl-bar` and `~/.cache/vinyl-bar`; run
`vinyl-bar logout` first to remove them.

`make install` will not overwrite `~/.local/share/vinyl-bar` if it is a git
clone (the old install way). Move the clone away first.

### b. pip, in a virtual environment

PyGObject must come from the distro, so make the venv with
`--system-site-packages`:

```sh
python3 -m venv --system-site-packages ~/.local/share/vinyl-bar-venv
~/.local/share/vinyl-bar-venv/bin/pip install git+https://github.com/hippomasters/vinyl-bar
~/.local/share/vinyl-bar-venv/bin/vinyl-bar --version
```

On Debian you need `python3-venv` for this. The Waybar and Hyprland snippets
are in `<venv>/share/vinyl-bar/contrib/`.

### c. Arch package (`vinyl-bar-git`)

```sh
git clone https://github.com/hippomasters/vinyl-bar
cd vinyl-bar/packaging/arch
makepkg -si
```

Installs `/usr/bin/vinyl-bar` and the snippets in `/usr/share/vinyl-bar/contrib/`.
Optional: `spotifyd`, `waybar`, `playerctl`.

### d. Straight from a git clone

`bin/vinyl-bar` still works from a clone: link it into your `PATH`.

## What CI checks on each distro

| | Arch (`archlinux:latest`) | Debian (`debian:trixie`) | Fedora (`fedora:latest`) |
|---|---|---|---|
| Python seen in CI (Dec 2026) | 3.14 | 3.13 | 3.15 |
| Tests without a display | yes | yes | yes |
| GUI tests under headless sway | yes | yes | yes |
| `make install` + `--version` + panel start + `make uninstall` | yes | yes | yes |
| `pip install .` in a `--system-site-packages` venv + panel start | yes | yes | yes |
| PKGBUILD: `makepkg --printsrcinfo` matches `.SRCINFO`, `makepkg -si`, run, remove | yes | — | — |

"Panel start" means `VINYL_BAR_FAKE=1 vinyl-bar panel` stays up for 6 s on
headless sway without a Python error.

Extra packages CI installs only to run the tests: see `ARCH_TEST`,
`DEBIAN_TEST` and `FEDORA_TEST` in `packaging/ci/run.sh` (sway, dbus, make,
git, lua, pip, setuptools, and on Arch base-devel and the Python build tools).

CI containers need `--cap-add=SYS_NICE` to start sway on Arch and Fedora
(their sway binary has a file capability). This only matters for containers.

## Not tested

- Ubuntu, openSUSE, NixOS and other distros.
- Real desktops (CI uses headless sway). gtk4-layer-shell does not work on
  GNOME or under X11.
- Playing music: CI uses the built-in fake Spotify (`VINYL_BAR_FAKE=1`).
