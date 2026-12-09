"""`vinyl-bar doctor`: check this computer and print one fix per problem.

Essentials (exit 1 if one fails): Python 3.11+, PyGObject, GTK 4,
libadwaita, login, Spotify reachable. Everything else is printed with a
fix but does not change the exit code.

GTK and gtk4-layer-shell are checked in a child process, because
gtk4-layer-shell must be loaded before GTK and this process should not
open a display connection.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, Mapping, TextIO

from vinyl_bar import errors

OK, BAD, SKIP = "✓", "✗", "–"
PROBE_TIMEOUT_S = 15

_PROBE = r"""
import ctypes, json, sys
out = {"gi": False, "gtk": None, "adw": None, "layer_lib": False, "layer_gi": False,
       "layer_supported": None, "display": False}
for name in ("libgtk4-layer-shell.so", "libgtk4-layer-shell.so.0"):
    try:
        ctypes.CDLL(name)
    except OSError:
        continue
    out["layer_lib"] = True
    break
try:
    import gi
    out["gi"] = True
except ImportError:
    print(json.dumps(out)); sys.exit(0)
Gtk = None
try:
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk
    out["gtk"] = "%d.%d.%d" % (Gtk.get_major_version(), Gtk.get_minor_version(),
                               Gtk.get_micro_version())
except (ImportError, ValueError):
    pass
try:
    gi.require_version("Adw", "1")
    from gi.repository import Adw
    out["adw"] = "%d.%d.%d" % (Adw.get_major_version(), Adw.get_minor_version(),
                               Adw.get_micro_version())
except (ImportError, ValueError):
    pass
if Gtk is not None:
    try:
        from gi.repository import Gdk
        out["display"] = Gdk.Display.get_default() is not None
    except Exception:
        pass
if out["layer_lib"] and Gtk is not None:
    try:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell
        out["layer_gi"] = True
        if out["display"]:
            out["layer_supported"] = bool(Gtk4LayerShell.is_supported())
    except (ImportError, ValueError):
        pass
print(json.dumps(out))
"""

_EMPTY_PROBE = {"gi": False, "gtk": None, "adw": None, "layer_lib": False, "layer_gi": False,
                "layer_supported": None, "display": False}


def gui_probe() -> dict:
    """Run the GTK checks in a child Python and return what it found."""
    try:
        res = subprocess.run([sys.executable, "-c", _PROBE], capture_output=True, text=True,
                             timeout=PROBE_TIMEOUT_S, check=False)
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return dict(_EMPTY_PROBE)
    return {k: data.get(k, v) for k, v in _EMPTY_PROBE.items()}


def compositor(env: Mapping[str, str]) -> str:
    if env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "Hyprland"
    if env.get("SWAYSOCK"):
        return "Sway"
    desktops = [d.strip() for d in env.get("XDG_CURRENT_DESKTOP", "").split(":") if d.strip()]
    upper = [d.upper() for d in desktops]
    if "KDE" in upper:
        return "KDE Plasma"
    if "GNOME" in upper:
        return "GNOME"
    for d in desktops:
        if d.upper() == "HYPRLAND":
            return "Hyprland"
        if d.upper() == "SWAY":
            return "Sway"
    return desktops[-1] if desktops else "unknown"


def session_type(env: Mapping[str, str]) -> str | None:
    kind = env.get("XDG_SESSION_TYPE", "").lower()
    if kind in ("wayland", "x11"):
        return kind
    if env.get("WAYLAND_DISPLAY"):
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    return None


@dataclass
class Check:
    text: str
    ok: bool | None  # None = skipped
    fix: str = ""
    essential: str = ""  # short name of an essential check, shown when it fails

    @property
    def mark(self) -> str:
        return SKIP if self.ok is None else (OK if self.ok else BAD)


_WINDOW = "The panel opens as a normal window instead."


class Doctor:
    def __init__(self, env: Mapping[str, str] | None = None, run=subprocess.run,
                 which: Callable[[str], str | None] = shutil.which, version_info=sys.version_info,
                 gui_probe: Callable[[], dict] = gui_probe, credentials: Callable | None = None,
                 client_factory: Callable | None = None, player_factory: Callable | None = None,
                 settings=None):
        self.env = os.environ if env is None else env
        self.run_cmd = run
        self.which = which
        self.version_info = version_info
        self.gui_probe = gui_probe
        self.credentials = credentials or _read_credentials
        self.client_factory = client_factory or _make_client
        self.player_factory = player_factory or _make_player
        self._settings = settings

    @property
    def settings(self):
        if self._settings is None:
            from vinyl_bar import settings as settings_mod

            self._settings = settings_mod.load()
        return self._settings

    # -- checks ----------------------------------------------------------

    def checks(self, test_playback: bool = False) -> list[Check]:
        out: list[Check] = []
        v = tuple(self.version_info[:3])
        out.append(Check(f"Python {v[0]}.{v[1]}.{v[2]}", v >= (3, 11),
                         "Install Python 3.11 or newer.", essential="Python 3.11+"))
        out += self._gui_checks()
        out += self._session_checks()
        out += self._spotify_checks(test_playback)
        out.append(self._waybar_check())
        return out

    def _gui_checks(self) -> list[Check]:
        try:
            gui = self.gui_probe()
        except Exception:  # noqa: BLE001 - report, never crash the doctor
            gui = dict(_EMPTY_PROBE)
        out = [
            Check("PyGObject" if gui.get("gi") else "PyGObject is missing", bool(gui.get("gi")),
                  "Install PyGObject (Arch: python-gobject, Debian: python3-gi, "
                  "Fedora: python3-gobject).", essential="PyGObject"),
            Check(f"GTK {gui['gtk']}" if gui.get("gtk") else "GTK 4 is missing", bool(gui.get("gtk")),
                  "Install GTK 4 and its GObject data (Arch: gtk4, Debian: gir1.2-gtk-4.0, "
                  "Fedora: gtk4).", essential="GTK 4"),
            Check(f"libadwaita {gui['adw']}" if gui.get("adw") else "libadwaita is missing",
                  bool(gui.get("adw")),
                  "Install libadwaita (Arch: libadwaita, Debian: gir1.2-adw-1, "
                  "Fedora: libadwaita).", essential="libadwaita"),
        ]
        if not gui.get("layer_lib") or not gui.get("layer_gi"):
            out.append(Check("gtk4-layer-shell is not installed", False,
                             "Install gtk4-layer-shell. " + _WINDOW))
        elif not gui.get("display"):
            out.append(Check("gtk4-layer-shell: not checked (no display)", None))
        elif gui.get("layer_supported"):
            out.append(Check("gtk4-layer-shell works on this desktop", True))
        else:
            out.append(Check("gtk4-layer-shell is not supported by this desktop", False,
                             "GNOME and X11 have no layer-shell. " + _WINDOW))
        return out

    def _session_checks(self) -> list[Check]:
        out = []
        kind = session_type(self.env)
        if kind == "wayland":
            out.append(Check("Wayland session", True))
        elif kind == "x11":
            out.append(Check("X11 session", False, "Vinyl Bar works best on Wayland. " + _WINDOW))
        else:
            out.append(Check("No graphical session found", False,
                             "Run this inside your desktop session."))
        name = compositor(self.env)
        if name == "GNOME":
            out.append(Check("Desktop: GNOME", False, "GNOME has no layer-shell. " + _WINDOW))
        elif name in ("Hyprland", "Sway", "KDE Plasma"):
            out.append(Check(f"Desktop: {name}", True))
        else:
            out.append(Check(f"Desktop: {name} (not tested)", True))
        return out

    def _spotify_checks(self, test_playback: bool) -> list[Check]:
        out = []
        name = self.settings.device_name
        try:
            self.credentials()
            logged_in = True
        except errors.VinylBarError:
            logged_in = False
        except OSError:
            logged_in = False
        out.append(Check("Logged in" if logged_in else "Not logged in", logged_in,
                         'Run "vinyl-bar login".', essential="login"))
        client = devices = None
        if logged_in:
            try:
                client = self.client_factory()
                devices = client.devices()
                out.append(Check(f"Spotify reachable ({len(devices)} devices)", True))
            except errors.VinylBarError as exc:
                out.append(Check(f"Spotify reachable: no ({exc.user_message})", False,
                                 _fix_for(exc), essential="Spotify connection"))
        else:
            out.append(Check("Spotify reachable: not checked (not logged in)", None))
        device = None
        if devices is None:
            out.append(Check(f'Device "{name}": not checked', None))
        else:
            wanted = name.strip().casefold()
            device = next((d for d in devices if d.name.strip().casefold() == wanted), None)
            if device is not None:
                out.append(Check(f'Device "{name}" found', True))
            else:
                seen = ", ".join(sorted(d.name for d in devices))
                where = f"Devices now: {seen}." if seen else "Spotify sees no devices."
                out.append(Check(f'Device "{name}" not found', False,
                                 'Start your Spotify player, or set "device_name" in '
                                 f"settings.json. {where}"))
        out.append(self._mpris_check(client))
        connection = self._connection_check(devices, device)
        if connection is not None:
            out.append(connection)
        out.append(self._spotifyd_version())
        out.append(self._playback_check(test_playback, client, device))
        return out

    def _mpris_check(self, client) -> Check:
        fix = ("Start your Spotify player. Until then the bar controls use the Web API. "
               "spotifyd shows on D-Bus only while it is the active device.")
        self._player = None
        self._mpris_known = False
        try:
            player = self._player = self.player_factory(client, self.settings)
            mpris = player.mpris_name()
            self._mpris_known = True
        except Exception:  # noqa: BLE001 - D-Bus trouble is a failed check, not a crash
            mpris = None
        self._mpris = mpris
        if mpris:
            return Check(f"MPRIS player: {mpris}", True)
        return Check("MPRIS player not found", False, fix)

    def _connection_check(self, devices, device) -> Check | None:
        """The incident the player watchdog fixes: the spotifyd unit runs but
        lost its Spotify connection (no MPRIS player, not in the device
        list). Only shown when it applies; offline is not this problem."""
        if devices is None or device is not None or self._mpris or not self._mpris_known:
            return None
        from vinyl_bar import watchdog

        try:
            strict = getattr(self._player, "watchdog_mpris_name", None)
            if strict is not None and strict():  # e.g. the official app is running
                return None
            if not (self._player.can_start_player() and watchdog.unit_active(self.run_cmd)):
                return None
        except Exception:  # noqa: BLE001 - unknown is not a diagnosis
            return None
        return Check("spotifyd active but not connected to Spotify", False,
                     'Run "systemctl --user restart spotifyd". The Vinyl Bar status helper '
                     "does this by itself after about a minute (setting player_watchdog).")

    def _spotifyd_version(self) -> Check:
        exe = self.which("spotifyd")
        if not exe:
            return Check("spotifyd: not installed (not needed with another player)", None)
        try:
            res = self.run_cmd([exe, "--version"], capture_output=True, text=True, timeout=5)
            text = (res.stdout or res.stderr or "").strip().splitlines()
            version = text[0] if text else "spotifyd (unknown version)"
        except (OSError, subprocess.SubprocessError):
            version = "spotifyd (unknown version)"
        return Check(version, True)

    def _playback_check(self, test_playback: bool, client, device) -> Check:
        label = "Single-song play"
        if not test_playback:
            return Check(f"{label}: not tested (add --test-playback; it starts music)", None)
        if client is None or device is None:
            return Check(f"{label}: not tested (no device)", None)
        try:
            state = client.playback_state()
            was_playing = bool(state and state.is_playing and state.device
                               and state.device.id == device.id)
            uri = state.track.uri if state and state.track else None
            if uri is None:
                liked = client.saved_tracks(0, 1).items
                uri = liked[0].uri if liked else None
            if uri is None:
                return Check(f"{label}: not tested (no song to play)", None)
            from vinyl_bar.api import RestrictionViolated

            try:
                client.play(device_id=device.id, uris=[uri])
            except RestrictionViolated:
                return Check(f"{label}: this player can't start single songs (stock spotifyd)",
                             False, "Vinyl Bar plays them from their album instead. To play "
                             "single songs, build spotifyd with librespot PR #1870.")
            if not was_playing:
                try:
                    client.pause(device_id=device.id)
                except errors.VinylBarError:
                    pass
            return Check(f"{label} works", True)
        except errors.VinylBarError as exc:
            return Check(f"{label}: failed ({exc.user_message})", False, _fix_for(exc))

    def _waybar_check(self) -> Check:
        pgrep = self.which("pgrep")
        if not pgrep:
            return Check("Waybar: not checked (no pgrep)", None)
        try:
            res = self.run_cmd([pgrep, "-x", "waybar"], capture_output=True, timeout=5)
            running = res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return Check("Waybar: not checked", None)
        if running:
            return Check("Waybar is running", True)
        return Check("Waybar is not running", False,
                     "Start Waybar and add the cffi/vinyl module (or the older custom/vinyl) "
                     "from contrib/waybar. "
                     "Without Waybar, bind keys to vinyl-bar toggle and vinyl-bar ctl.")

    # -- output ------------------------------------------------------------

    def run(self, test_playback: bool = False, out: TextIO | None = None) -> int:
        out = out or sys.stdout
        print("Vinyl Bar doctor", file=out)
        results = self.checks(test_playback)
        for c in results:
            print(f"{c.mark} {c.text}", file=out)
            if c.ok is False and c.fix:
                print(f"    Fix: {c.fix}", file=out)
        failed = [c for c in results if c.essential and c.ok is not True]
        print(file=out)
        if failed:
            names = ", ".join(c.essential for c in failed)
            print(f"Missing essentials: {names}", file=out)
            return 1
        print("All essentials pass.", file=out)
        return 0


def _fix_for(exc: Exception) -> str:
    if isinstance(exc, errors.NotLoggedIn):
        return 'Run "vinyl-bar login".'
    if isinstance(exc, errors.NoConnection):
        return "Check your internet connection."
    if isinstance(exc, errors.RateLimited):
        return "Wait a minute and run this again."
    if isinstance(exc, errors.PremiumRequired):
        return "Playback control needs Spotify Premium."
    return "Run this again; if it keeps failing, check your Spotify app settings."


def _read_credentials():
    from vinyl_bar import auth

    return auth.read_credentials()


def _make_client():
    from vinyl_bar.api import SpotifyClient

    return SpotifyClient()


def _make_player(client, settings):
    from vinyl_bar.player import Player

    return Player(client=client, settings=settings)


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vinyl-bar doctor")
    parser.add_argument("--test-playback", action="store_true")
    try:
        args = parser.parse_args(list(argv or []))
    except SystemExit as exc:
        return int(exc.code or 0)
    return Doctor().run(test_playback=args.test_playback)
