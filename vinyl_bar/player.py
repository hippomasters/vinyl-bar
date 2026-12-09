"""Local player layer: any Spotify player over D-Bus (GDBus via Gio).

Which player: settings.mpris_bus_prefix. "auto" (default) picks, in order,
spotifyd (`org.mpris.MediaPlayer2.spotifyd*`), the official Spotify app
(`org.mpris.MediaPlayer2.spotify*`), then any MPRIS player whose Identity
contains "Spotify". Any other value is a bus name prefix to use alone.

spotifyd 0.4.2 facts this relies on:
- While connected to Spotify it owns `rs.spotifyd.instance<PID>`.
- Only while it is the ACTIVE Spotify device does it also own the MPRIS
  name `org.mpris.MediaPlayer2.spotifyd.instance<PID>`.

So: no player names (and, for spotifyd, systemd says inactive) = "Off";
only the rs.spotifyd name = idle ("Stopped"); MPRIS name = full state over
MPRIS. Commands use MPRIS when present and otherwise fall back to the
Spotify Web API on the device named settings.device_name.

One-shot calls (state, commands) are synchronous and need no main loop.
subscribe() needs a running GLib main loop on the default main context.
"""

from __future__ import annotations

import logging
import subprocess
import time
from typing import Any, Callable

from vinyl_bar import errors
from vinyl_bar.models import LocalState

log = logging.getLogger(__name__)

MPRIS_BASE = "org.mpris.MediaPlayer2."
MPRIS_PREFIX = "org.mpris.MediaPlayer2.spotifyd"
OFFICIAL_PREFIX = "org.mpris.MediaPlayer2.spotify"
CONTROLS_PREFIX = "rs.spotifyd.instance"
MPRIS_PATH = "/org/mpris/MediaPlayer2"
ROOT_IFACE = "org.mpris.MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
PROPS_IFACE = "org.freedesktop.DBus.Properties"
DBUS_NAME = "org.freedesktop.DBus"
DBUS_PATH = "/org/freedesktop/DBus"
CALL_TIMEOUT_MS = 2000
SYSTEMCTL_TIMEOUT_S = 20
CAN_START_CACHE_S = 30.0
# Volume steps: the volume this Player set last is the base for the next step
# for this long, instead of reading the player's Volume back. A swipe sends a
# step every 30 ms; spotifyd reports a new Volume only after librespot has
# applied it (heard 35-45 ms after the write on the owner's laptop), so a
# read-back during a swipe can return the old value and lose a step. After a
# pause this long the player is asked again (the volume may have changed
# elsewhere).
VOLUME_TARGET_TTL_S = 1.0


class BusError(Exception):
    """A D-Bus call failed (no bus, name gone, timeout...)."""


class GioBus:
    """Thin wrapper over a Gio.DBusConnection. Values are plain Python.

    `address` connects to a given bus (used by tests); default is the
    session bus. The connection is opened on first use.
    """

    def __init__(self, address: str | None = None):
        self._address = address
        self._conn = None

    def _connection(self):
        if self._conn is not None:
            return self._conn
        try:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
        except (ImportError, ValueError) as exc:
            raise BusError(f"PyGObject is missing: {exc}") from None
        try:
            if self._address:
                self._conn = Gio.DBusConnection.new_for_address_sync(
                    self._address,
                    Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                    | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                    None,
                    None,
                )
            else:
                self._conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error as exc:
            raise BusError(exc.message) from None
        return self._conn

    def call(self, name: str, path: str, iface: str, method: str,
             signature: str | None = None, args: tuple = (),
             timeout_ms: int = CALL_TIMEOUT_MS) -> tuple:
        conn = self._connection()
        from gi.repository import Gio, GLib

        params = GLib.Variant(f"({signature})", tuple(args)) if signature else None
        try:
            result = conn.call_sync(name, path, iface, method, params, None,
                                    Gio.DBusCallFlags.NONE, timeout_ms, None)
        except GLib.Error as exc:
            raise BusError(exc.message) from None
        return result.unpack() if result is not None else ()

    def list_names(self) -> list[str]:
        return list(self.call(DBUS_NAME, DBUS_PATH, DBUS_NAME, "ListNames")[0])

    def get_name_owner(self, name: str) -> str | None:
        try:
            return self.call(DBUS_NAME, DBUS_PATH, DBUS_NAME, "GetNameOwner", "s", (name,))[0]
        except BusError:
            return None

    def get_all(self, name: str, path: str, iface: str) -> dict:
        return dict(self.call(name, path, PROPS_IFACE, "GetAll", "s", (iface,))[0])

    def get_property(self, name: str, path: str, iface: str, prop: str) -> Any:
        return self.call(name, path, PROPS_IFACE, "Get", "ss", (iface, prop))[0]

    def set_property(self, name: str, path: str, iface: str, prop: str,
                     signature: str, value: Any) -> None:
        conn = self._connection()
        from gi.repository import Gio, GLib

        params = GLib.Variant("(ssv)", (iface, prop, GLib.Variant(signature, value)))
        try:
            conn.call_sync(name, path, PROPS_IFACE, "Set", params, None,
                           Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None)
        except GLib.Error as exc:
            raise BusError(exc.message) from None

    def subscribe(self, sender: str | None, iface: str, member: str, path: str | None,
                  callback: Callable[[str, str, str, str, tuple], None]) -> int:
        conn = self._connection()
        from gi.repository import Gio

        def on_signal(_conn, snd, obj_path, iface_name, signal, params, *_user):
            callback(snd, obj_path, iface_name, signal, params.unpack())

        return conn.signal_subscribe(sender, iface, member, path, None,
                                     Gio.DBusSignalFlags.NONE, on_signal)

    def unsubscribe(self, sid: int) -> None:
        if self._conn is not None:
            self._conn.signal_unsubscribe(sid)


def _has_prefix(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def _is_mpris_name(name: str) -> bool:
    return _has_prefix(name, MPRIS_PREFIX)


def _is_spotifyd_name(name: str) -> bool:
    return _is_mpris_name(name) or name.startswith(CONTROLS_PREFIX)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _state_from_props(props: dict) -> LocalState:
    status = props.get("PlaybackStatus")
    if status not in ("Playing", "Paused", "Stopped"):
        status = "Stopped"
    meta = props.get("Metadata") or {}
    artists = meta.get("xesam:artist") or []
    if isinstance(artists, str):
        artists = [artists]
    volume = props.get("Volume")

    def as_int(v):
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0

    def as_str(v):
        return v if isinstance(v, str) else ""

    return LocalState(
        status=status,
        title=as_str(meta.get("xesam:title")),
        artist=", ".join(a for a in artists if isinstance(a, str)),
        album=as_str(meta.get("xesam:album")),
        length_us=as_int(meta.get("mpris:length")),
        position_us=as_int(props.get("Position")),
        art_url=as_str(meta.get("mpris:artUrl")),
        volume=float(volume) if isinstance(volume, (int, float)) else None,
    )


class Player:
    """Local Spotify player control. Inject `bus`, `client`, `settings` and
    `run` in tests."""

    def __init__(self, bus=None, client=None, settings=None, run=subprocess.run):
        self._bus = bus if bus is not None else GioBus()
        self._client = client
        self._settings = settings
        self._run = run
        self._clock = time.monotonic
        self._identities: dict[str, str] = {}  # MPRIS bus name -> Identity
        self._last_name: str | None = None
        self._can_start: tuple[float, bool] | None = None
        # MPRIS names whose Volume this Player has set or seen change (see
        # _current_volume).
        self._volume_confirmed: set[str] = set()
        # (MPRIS name, percent, monotonic time) of the last volume this
        # Player set over MPRIS (see VOLUME_TARGET_TTL_S).
        self._volume_target: tuple[str, int, float] | None = None

    # -- helpers -------------------------------------------------------

    @property
    def settings(self):
        if self._settings is None:
            from vinyl_bar import settings as settings_mod

            self._settings = settings_mod.load()
        return self._settings

    @property
    def client(self):
        if self._client is None:
            from vinyl_bar.api import SpotifyClient

            self._client = SpotifyClient()
        return self._client

    def _names(self) -> list[str]:
        try:
            return self._bus.list_names()
        except BusError:
            return []

    def _systemd_active(self) -> bool:
        try:
            res = self._run(["systemctl", "--user", "is-active", "--quiet", "spotifyd"],
                            capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return False
        return res.returncode == 0

    def _prefix(self) -> str:
        """The configured bus name prefix, or "auto"."""
        from vinyl_bar.settings import valid_mpris_prefix

        value = getattr(self.settings, "mpris_bus_prefix", "auto")
        return value if valid_mpris_prefix(value) else "auto"

    def uses_spotifyd(self) -> bool:
        """True when the configured player is (or may be) spotifyd."""
        prefix = self._prefix()
        return prefix == "auto" or _has_prefix(prefix, MPRIS_PREFIX)

    def _identity(self, name: str) -> str:
        """MPRIS Identity of a bus name ("" if unknown). Cached per name."""
        if name not in self._identities:
            try:
                value = self._bus.get_all(name, MPRIS_PATH, ROOT_IFACE).get("Identity")
            except BusError:
                return ""  # do not cache: the player may still be starting
            self._identities[name] = value if isinstance(value, str) else ""
        return self._identities[name]

    def _pick(self, names: list[str]) -> str | None:
        prefix = self._prefix()
        if prefix != "auto":
            found = sorted(n for n in names if _has_prefix(n, prefix))
            return found[0] if found else None
        for p in (MPRIS_PREFIX, OFFICIAL_PREFIX):
            found = sorted(n for n in names if _has_prefix(n, p))
            if found:
                return found[0]
        live = set(names)
        for gone in [n for n in self._identities if n not in live]:
            del self._identities[gone]
        for n in sorted(names):
            if n.startswith(MPRIS_BASE) and "spotify" in self._identity(n).casefold():
                return n
        return None

    # -- detection -----------------------------------------------------

    def spotifyd_running(self) -> bool:
        """True when the configured Spotify player is running.

        (Named for spotifyd for compatibility; works for any player.)
        """
        names = self._names()
        if self.uses_spotifyd() and any(_is_spotifyd_name(n) for n in names):
            return True
        if self._pick(names) is not None:
            return True
        return self.uses_spotifyd() and self._systemd_active()

    player_running = spotifyd_running

    def mpris_name(self) -> str | None:
        name = self._pick(self._names())
        if name:
            self._last_name = name
        return name

    def watchdog_mpris_name(self) -> str | None:
        """For the player watchdog: a Spotify MPRIS player on the bus, or None.

        Strict: a failed bus read raises BusError (unknown is not absent).
        Any Spotify player counts (spotifyd, the official app, the configured
        prefix, or an Identity that says Spotify), so a running official app
        never leads to a spotifyd restart. Other players (a browser tab) do
        not count, or they would block recovery for as long as they run. A
        player whose Identity cannot be read counts as Spotify.
        """
        names = sorted(n for n in self._bus.list_names() if n.startswith(MPRIS_BASE))
        prefix = self._prefix()
        for n in names:
            if (_has_prefix(n, MPRIS_PREFIX) or _has_prefix(n, OFFICIAL_PREFIX)
                    or (prefix != "auto" and _has_prefix(n, prefix))):
                return n
        for n in names:
            try:
                identity = self._bus.get_all(n, MPRIS_PATH, ROOT_IFACE).get("Identity")
            except BusError:
                return n
            if not isinstance(identity, str) or "spotify" in identity.casefold():
                return n
        return None

    def can_start_player(self) -> bool:
        """True if `systemctl --user start spotifyd` can start the player:
        the configured player is spotifyd and a spotifyd user unit exists."""
        if not self.uses_spotifyd():
            return False
        now = self._clock()
        if self._can_start is not None and now - self._can_start[0] < CAN_START_CACHE_S:
            return self._can_start[1]
        try:
            res = self._run(["systemctl", "--user", "show", "--property=LoadState",
                             "--value", "spotifyd.service"],
                            capture_output=True, text=True, timeout=5)
            ok = res.returncode == 0 and (res.stdout or "").strip() == "loaded"
        except (OSError, subprocess.SubprocessError):
            ok = False
        self._can_start = (now, ok)
        return ok

    def state(self) -> LocalState:
        name = self.mpris_name()
        if name:
            try:
                return _state_from_props(self._bus.get_all(name, MPRIS_PATH, PLAYER_IFACE))
            except BusError:
                pass  # name went away between calls
        return LocalState(status="Stopped") if self.spotifyd_running() else LocalState(status="Off")

    # -- commands ------------------------------------------------------

    def _mpris_call(self, method: str) -> bool:
        name = self.mpris_name()
        if not name:
            return False
        try:
            self._bus.call(name, MPRIS_PATH, PLAYER_IFACE, method)
            return True
        except BusError:
            return False

    def _require_running(self) -> None:
        if not self.spotifyd_running():
            raise errors.PlayerNotRunning()

    # -- MPRIS only (no Web API fallback; return False when not possible) --

    LOCAL_METHODS = ("Play", "Pause", "PlayPause", "Next", "Previous")

    def _local_name(self, expect_track: str | None) -> str | None:
        """The MPRIS player behind the active configured device, or None.

        spotifyd's MPRIS player is taken as that device's player. Any other
        player (the official app, or one found by Identity) only counts when
        it plays `expect_track`, the song the Web API shows on the device:
        with "auto", spotifyd's MPRIS name can be gone while the official app
        runs, and a command must not go to the wrong player."""
        name = self.mpris_name()
        if not name:
            return None
        if _is_mpris_name(name):
            return name
        return name if expect_track and self._plays(name, expect_track) else None

    def _plays(self, name: str, uri: str) -> bool:
        want = uri.rsplit(":", 1)[-1]
        if not want:
            return False
        try:
            meta = self._bus.get_all(name, MPRIS_PATH, PLAYER_IFACE).get("Metadata") or {}
        except BusError:
            return False
        if not isinstance(meta, dict):
            return False
        for key in ("mpris:trackid", "xesam:url"):
            value = meta.get(key)
            if isinstance(value, str):
                tail = value.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
                if tail == want:
                    return True
        return False

    def local_command(self, method: str, expect_track: str | None = None) -> bool:
        """Send Play/Pause/PlayPause/Next/Previous over MPRIS only."""
        if method not in self.LOCAL_METHODS:
            raise ValueError(f"not an MPRIS player command: {method}")
        name = self._local_name(expect_track)
        if not name:
            return False
        try:
            self._bus.call(name, MPRIS_PATH, PLAYER_IFACE, method)
            return True
        except BusError:
            return False

    def local_seek(self, ms: int, expect_track: str | None = None) -> bool:
        """Jump to `ms` over MPRIS (SetPosition; Seek when there is no track ID)."""
        name = self._local_name(expect_track)
        if not name:
            return False
        target_us = max(0, int(ms)) * 1000
        try:
            props = self._bus.get_all(name, MPRIS_PATH, PLAYER_IFACE)
            meta = props.get("Metadata") or {}
            track_id = meta.get("mpris:trackid") if isinstance(meta, dict) else None
            if isinstance(track_id, str) and track_id.startswith("/"):
                self._bus.call(name, MPRIS_PATH, PLAYER_IFACE, "SetPosition", "ox",
                               (track_id, target_us))
            else:
                pos = props.get("Position")
                pos = int(pos) if isinstance(pos, (int, float)) and not isinstance(pos, bool) else 0
                self._bus.call(name, MPRIS_PATH, PLAYER_IFACE, "Seek", "x", (target_us - pos,))
            return True
        except (BusError, TypeError, ValueError):
            return False

    def local_set_volume(self, pct: int, expect_track: str | None = None) -> bool:
        """Set the volume (0-100 %) over MPRIS."""
        name = self._local_name(expect_track)
        if not name:
            return False
        value = max(0.0, min(1.0, round(int(pct) / 100.0, 2)))
        try:
            self._bus.set_property(name, MPRIS_PATH, PLAYER_IFACE, "Volume", "d", value)
            self._volume_target = (name, round(value * 100), self._clock())
            return True
        except BusError:
            self._volume_target = None
            return False

    def play_pause(self) -> None:
        if self._mpris_call("PlayPause"):
            return
        self._require_running()
        client = self.client
        dev = client.find_device(self.settings.device_name)
        if not dev.is_active:
            client.transfer(dev.id, play=True)
            return
        st = client.playback_state()
        if st is not None and st.is_playing:
            client.pause(device_id=dev.id)
        else:
            client.resume(device_id=dev.id)

    def next(self) -> None:
        if self._mpris_call("Next"):
            return
        self._require_running()
        dev = self.client.ensure_vinyl_device(self.settings)
        self.client.next(device_id=dev.id)

    def previous(self) -> None:
        if self._mpris_call("Previous"):
            return
        self._require_running()
        dev = self.client.ensure_vinyl_device(self.settings)
        self.client.previous(device_id=dev.id)

    def volume_step(self, delta_pct: int) -> None:
        """Change the Vinyl device volume by delta_pct percent (e.g. +5 / -5),
        clamped to 0..100 %.

        Over MPRIS when the player is there: one absolute Set of base +
        delta, where the base is the volume this Player set less than
        VOLUME_TARGET_TTL_S ago, else the best known current volume (see
        _current_volume). Else on the Vinyl device over the Web API.
        """
        name = self.mpris_name()
        if name:
            base = self._volume_base(name)
            if base is not None:
                new_pct = max(0, min(100, base + int(delta_pct)))
                try:
                    self._bus.set_property(name, MPRIS_PATH, PLAYER_IFACE, "Volume", "d",
                                           new_pct / 100.0)
                    self._volume_confirmed.add(name)
                    self._volume_target = (name, new_pct, self._clock())
                    return
                except BusError:
                    self._volume_target = None
            elif self._mpris_present(name):
                raise errors.VinylBarError("Volume is not known yet. Change it once in Spotify.")
        self._require_running()
        dev = self.client.find_device(self.settings.device_name)
        if dev.volume_percent is None:
            raise errors.VinylBarError("Volume cannot be changed on this device")
        new_pct = max(0, min(100, dev.volume_percent + int(delta_pct)))
        self.client.set_volume(new_pct, device_id=dev.id)

    def _volume_base(self, name: str) -> int | None:
        """The volume (whole percent) a step on `name` starts from."""
        target = self._volume_target
        if target is not None and target[0] == name:
            age = self._clock() - target[2]
            if 0 <= age < VOLUME_TARGET_TTL_S:
                return target[1]
        current = self._current_volume(name)
        if current is None:
            return None
        return max(0, min(100, int(current * 100 + 0.5)))

    # Volume before the first change. Some players do not report a usable
    # MPRIS Volume until it has changed once:
    # - spotifyd 0.4.2 starts its cached value at 1.0 (u16::MAX) and updates
    #   it only on a librespot VolumeChanged event;
    # - others leave Volume out (or fail to read it) until it is set.
    # Stepping from such a value gives a jump to 100 % or nothing at all.
    # So: an unreadable Volume, or a spotifyd 1.0 that this Player has not
    # seen change, is checked against the Web API's volume for the device.
    def _mpris_volume(self, name: str) -> float | None:
        try:
            value = self._bus.get_all(name, MPRIS_PATH, PLAYER_IFACE).get("Volume")
        except BusError:
            value = None
        if not _is_number(value):
            try:
                value = self._bus.get_property(name, MPRIS_PATH, PLAYER_IFACE, "Volume")
            except BusError:
                value = None
        return float(value) if _is_number(value) else None

    def _api_volume(self) -> float | None:
        try:
            pct = self.client.find_device(self.settings.device_name).volume_percent
        except Exception:  # noqa: BLE001 - not logged in, offline, no device: no answer
            return None
        return pct / 100.0 if _is_number(pct) else None

    def _current_volume(self, name: str) -> float | None:
        value = self._mpris_volume(name)
        trusted = value is not None and not (
            value >= 1.0 and _is_mpris_name(name) and name not in self._volume_confirmed)
        if trusted:
            return value
        api = self._api_volume()
        return api if api is not None else value

    def _mpris_present(self, name: str) -> bool:
        return self._bus.get_name_owner(name) is not None

    # -- events --------------------------------------------------------

    def subscribe(self, callback: Callable[[LocalState], None]) -> Callable[[], None]:
        """Call `callback(state)` when the Spotify player appears, goes or changes.

        Listens to NameOwnerChanged for player names, and MPRIS
        PropertiesChanged / Seeked from the chosen player. Callbacks run from the
        GLib main loop of the default main context, so one must be running.
        Returns a function that removes the subscriptions.
        """
        bus = self._bus

        def emit():
            try:
                callback(self.state())
            except Exception:  # noqa: BLE001 - keep the bus loop alive
                log.exception("player callback failed")

        def from_spotifyd(sender: str) -> bool:
            name = self.mpris_name()
            return bool(name) and bus.get_name_owner(name) == sender

        def relevant(name: str) -> bool:
            prefix = self._prefix()
            if prefix != "auto":
                return _has_prefix(name, prefix) or (
                    _has_prefix(prefix, MPRIS_PREFIX) and name.startswith(CONTROLS_PREFIX))
            if _is_spotifyd_name(name) or _has_prefix(name, OFFICIAL_PREFIX) or name == self._last_name:
                return True
            if not name.startswith(MPRIS_BASE):
                return False
            known = self._identities.get(name)
            return known is None or "spotify" in known.casefold()

        def on_owner(_sender, _path, _iface, _member, args):
            if args and isinstance(args[0], str) and relevant(args[0]):
                emit()

        def on_props(sender, _path, _iface, _member, args):
            if args and args[0] == PLAYER_IFACE and from_spotifyd(sender):
                changed = args[1] if len(args) > 1 and isinstance(args[1], dict) else {}
                if "Volume" in changed and self._last_name:
                    self._volume_confirmed.add(self._last_name)
                emit()

        def on_seeked(sender, _path, _iface, _member, _args):
            if from_spotifyd(sender):
                emit()

        ids = []
        try:
            for sender, iface, member, path, handler in (
                (DBUS_NAME, DBUS_NAME, "NameOwnerChanged", DBUS_PATH, on_owner),
                (None, PROPS_IFACE, "PropertiesChanged", MPRIS_PATH, on_props),
                (None, PLAYER_IFACE, "Seeked", MPRIS_PATH, on_seeked),
            ):
                ids.append(bus.subscribe(sender, iface, member, path, handler))
        except Exception:
            for sid in ids:
                bus.unsubscribe(sid)
            raise

        def unsubscribe():
            while ids:
                bus.unsubscribe(ids.pop())

        return unsubscribe

    # -- service -------------------------------------------------------

    def start_spotifyd(self) -> None:
        """Run `systemctl --user start spotifyd`."""
        if not self.uses_spotifyd():
            raise errors.PlayerNotRunning("Start your Spotify player")
        try:
            res = self._run(["systemctl", "--user", "start", "spotifyd"],
                            capture_output=True, text=True, timeout=SYSTEMCTL_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError):
            raise errors.VinylBarError("Could not start spotifyd") from None
        if res.returncode != 0:
            raise errors.VinylBarError("Could not start spotifyd")
