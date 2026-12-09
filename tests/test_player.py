"""Tests for vinyl_bar.player.

Unit tests use a fake bus (no session bus needed). The GDBus test at the end
starts a private dbus-daemon with a fake spotifyd and is skipped when
dbus-daemon or PyGObject is missing.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
import unittest
import warnings

from vinyl_bar import errors, models, player
from vinyl_bar.models import Device, LocalState, PlaybackState
from vinyl_bar.settings import Settings

MPRIS = "org.mpris.MediaPlayer2.spotifyd.instance4242"
CONTROLS = "rs.spotifyd.instance4242"

PROPS = {
    "PlaybackStatus": "Playing",
    "Metadata": {
        "mpris:trackid": "/org/spotify/track/t1",
        "xesam:title": "Song One",
        "xesam:artist": ["Artist A", "Artist B"],
        "xesam:album": "Album X",
        "mpris:length": 215_000_000,
        "mpris:artUrl": "https://i.scdn.co/image/abc",
    },
    "Position": 12_000_000,
    "Volume": 0.42,
}


class WatchdogProbeTest(unittest.TestCase):
    def test_bus_failure_is_not_absence(self):
        bus = FakeBus([MPRIS])
        p = player.Player(bus=bus, settings=Settings())
        self.assertEqual(p.watchdog_mpris_name(), MPRIS)
        bus.names.clear()
        self.assertIsNone(p.watchdog_mpris_name())
        bus.fail.add("list_names")
        with self.assertRaises(player.BusError):
            p.watchdog_mpris_name()

    def test_only_spotify_players_count(self):
        browser = "org.mpris.MediaPlayer2.firefox.instance_1_7"
        official = "org.mpris.MediaPlayer2.spotify"
        bus = FakeBus([browser, CONTROLS])
        bus.identities[browser] = "Mozilla Firefox"
        p = player.Player(bus=bus, settings=Settings())
        self.assertIsNone(p.watchdog_mpris_name())       # a browser tab never blocks
        bus.names.append(official)
        self.assertEqual(p.watchdog_mpris_name(), official)
        bus.names.remove(official)
        other = "org.mpris.MediaPlayer2.ncspot"
        bus.names.append(other)
        bus.identities[other] = "ncspot (Spotify)"
        self.assertEqual(p.watchdog_mpris_name(), other)
        bus.identities[other] = "Music"
        self.assertIsNone(p.watchdog_mpris_name())
        bus.fail.add("get_all")                           # unknown identity counts
        self.assertEqual(p.watchdog_mpris_name(), browser)
        custom = player.Player(bus=FakeBus([other]),
                               settings=Settings(mpris_bus_prefix="org.mpris.MediaPlayer2.ncspot"))
        custom._bus.identities[other] = "Music"
        self.assertEqual(custom.watchdog_mpris_name(), other)


class FakeBus:
    def __init__(self, names=(), props=None, owners=None):
        self.names = list(names)
        self.props = dict(PROPS if props is None else props)
        self.owners = owners or {MPRIS: ":1.7"}
        self.calls = []
        self.sets = []
        self.fail = set()
        self.subs = {}
        self._next = 1
        self.identities = {}

    def _check(self, what):
        if what in self.fail:
            raise player.BusError(f"{what} failed")

    def list_names(self):
        self._check("list_names")
        return list(self.names)

    def get_name_owner(self, name):
        return self.owners.get(name) if name in self.names else None

    def call(self, name, path, iface, method, signature=None, args=(), timeout_ms=None):
        self._check("call")
        self.calls.append((name, path, iface, method, signature, tuple(args)))
        return ()

    def get_all(self, name, path, iface):
        self._check("get_all")
        self.calls.append((name, path, "org.freedesktop.DBus.Properties", "GetAll", "s", (iface,)))
        if iface == "org.mpris.MediaPlayer2" and name in self.identities:
            return {"Identity": self.identities[name]}
        return dict(self.props)

    def set_property(self, name, path, iface, prop, signature, value):
        self._check("set_property")
        self.sets.append((name, path, iface, prop, signature, value))

    def get_property(self, name, path, iface, prop):
        self._check("get_property")
        if prop not in self.props:
            raise player.BusError(f"No such property {prop}")
        return self.props[prop]

    def subscribe(self, sender, iface, member, path, callback):
        sid = self._next
        self._next += 1
        self.subs[sid] = (sender, iface, member, path, callback)
        return sid

    def unsubscribe(self, sid):
        del self.subs[sid]

    def emit(self, sender, path, iface, member, args):
        for s, i, m, p, cb in list(self.subs.values()):
            if (s in (None, sender) and i == iface and m == member and p in (None, path)):
                cb(sender, path, iface, member, args)


class FakeClient:
    def __init__(self, devices=(), state=None):
        self._devices = list(devices)
        self.state = state
        self.calls = []

    def find_device(self, name):
        self.calls.append(("find_device", name))
        for d in self._devices:
            if d.name.casefold() == name.casefold():
                return d
        raise errors.DeviceNotFound()

    def ensure_vinyl_device(self, settings):
        self.calls.append(("ensure_vinyl_device", settings.device_name))
        d = self.find_device(settings.device_name)
        return d

    def playback_state(self):
        self.calls.append(("playback_state",))
        return self.state

    def __getattr__(self, name):
        if name in ("pause", "resume", "next", "previous", "transfer", "set_volume"):
            return lambda *a, **kw: self.calls.append((name, a, kw))
        raise AttributeError(name)


def completed(code):
    return subprocess.CompletedProcess([], code, "", "")


class RunRecorder:
    def __init__(self, code=0, exc=None):
        self.code = code
        self.exc = exc
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if self.exc:
            raise self.exc
        return completed(self.code)


VINYL = Device("dv", "Vinyl", "Computer", False, 40)
VINYL_ACTIVE = Device("dv", "Vinyl", "Computer", True, 40)


def make(names=(MPRIS, CONTROLS), client=None, run=None, settings=None, **bus_kw):
    bus = FakeBus(names, **bus_kw)
    run = run or RunRecorder(3)
    p = player.Player(bus=bus, client=client or FakeClient(), settings=settings or Settings(), run=run)
    return p, bus, run


class DetectTests(unittest.TestCase):
    def test_running_when_controls_name_present(self):
        p, _, run = make(names=(CONTROLS,))
        self.assertTrue(p.spotifyd_running())
        self.assertEqual(run.calls, [])

    def test_running_when_mpris_name_present(self):
        p, _, _ = make(names=(MPRIS,))
        self.assertTrue(p.spotifyd_running())

    def test_running_falls_back_to_systemctl(self):
        p, _, run = make(names=("org.other",), run=RunRecorder(0))
        self.assertTrue(p.spotifyd_running())
        self.assertEqual(run.calls[0], ["systemctl", "--user", "is-active", "--quiet", "spotifyd"])

    def test_not_running(self):
        p, _, _ = make(names=(), run=RunRecorder(3))
        self.assertFalse(p.spotifyd_running())

    def test_systemctl_missing_means_not_running(self):
        p, _, _ = make(names=(), run=RunRecorder(exc=FileNotFoundError()))
        self.assertFalse(p.spotifyd_running())

    def test_no_session_bus_uses_systemctl(self):
        p, bus, _ = make(run=RunRecorder(0))
        bus.fail.add("list_names")
        self.assertTrue(p.spotifyd_running())
        self.assertIsNone(p.mpris_name())

    def test_mpris_name(self):
        p, _, _ = make(names=("org.mpris.MediaPlayer2.firefox.instance1", CONTROLS, MPRIS))
        self.assertEqual(p.mpris_name(), MPRIS)
        p, _, _ = make(names=(CONTROLS,))
        self.assertIsNone(p.mpris_name())

    def test_plain_mpris_name_without_instance(self):
        p, _, _ = make(names=("org.mpris.MediaPlayer2.spotifyd",))
        self.assertEqual(p.mpris_name(), "org.mpris.MediaPlayer2.spotifyd")

    def test_similar_name_is_not_spotifyd(self):
        p, _, _ = make(names=("org.mpris.MediaPlayer2.spotifydx",), run=RunRecorder(3))
        self.assertIsNone(p.mpris_name())
        self.assertFalse(p.spotifyd_running())


class StateTests(unittest.TestCase):
    def test_state_from_mpris(self):
        p, bus, _ = make()
        self.assertEqual(
            p.state(),
            LocalState(
                status="Playing",
                title="Song One",
                artist="Artist A, Artist B",
                album="Album X",
                length_us=215_000_000,
                position_us=12_000_000,
                art_url="https://i.scdn.co/image/abc",
                volume=0.42,
            ),
        )
        self.assertEqual(bus.calls[-1][:4], (MPRIS, "/org/mpris/MediaPlayer2",
                                             "org.freedesktop.DBus.Properties", "GetAll"))
        self.assertEqual(bus.calls[-1][5], ("org.mpris.MediaPlayer2.Player",))

    def test_state_paused_with_sparse_metadata(self):
        p, _, _ = make(props={"PlaybackStatus": "Paused", "Metadata": {"xesam:title": "T"}})
        st = p.state()
        self.assertEqual((st.status, st.title, st.artist, st.length_us, st.volume),
                         ("Paused", "T", "", 0, None))

    def test_unknown_status_is_stopped(self):
        p, _, _ = make(props={"PlaybackStatus": "Weird"})
        self.assertEqual(p.state().status, "Stopped")

    def test_idle_spotifyd_is_stopped(self):
        p, _, _ = make(names=(CONTROLS,))
        self.assertEqual(p.state(), LocalState(status="Stopped"))

    def test_off_when_not_running(self):
        p, _, _ = make(names=())
        self.assertEqual(p.state(), LocalState(status="Off"))

    def test_name_vanishing_mid_call(self):
        p, bus, _ = make(names=(MPRIS, CONTROLS))
        bus.fail.add("get_all")
        self.assertEqual(p.state().status, "Stopped")


class DeviceTargetReviewTests(unittest.TestCase):
    def test_fallback_commands_pin_the_selected_device(self):
        # Device discovery can become stale before the command is sent (phone
        # takes playback). Never let an omitted device_id target that phone.
        for method, command in (("next", "next"), ("previous", "previous"),
                                ("play_pause", "pause"), ("volume_step", "set_volume")):
            with self.subTest(method=method):
                client = FakeClient([VINYL_ACTIVE],
                                    state=PlaybackState(is_playing=True, device=VINYL_ACTIVE))
                p, _, _ = make(names=(CONTROLS,), client=client)
                getattr(p, method)(5) if method == "volume_step" else getattr(p, method)()
                self.assertEqual(client.calls[-1][0], command)
                self.assertEqual(client.calls[-1][2], {"device_id": "dv"})


class ControlTests(unittest.TestCase):
    def test_mpris_commands(self):
        for meth, dbus_method in (("play_pause", "PlayPause"), ("next", "Next"), ("previous", "Previous")):
            with self.subTest(meth=meth):
                client = FakeClient()
                p, bus, _ = make(client=client)
                getattr(p, meth)()
                self.assertEqual(bus.calls[-1], (MPRIS, "/org/mpris/MediaPlayer2",
                                                 "org.mpris.MediaPlayer2.Player", dbus_method, None, ()))
                self.assertEqual(client.calls, [])

    def test_volume_step_mpris(self):
        p, bus, _ = make()
        p.volume_step(5)
        self.assertEqual(bus.sets[-1], (MPRIS, "/org/mpris/MediaPlayer2",
                                        "org.mpris.MediaPlayer2.Player", "Volume", "d", 0.47))
        p.volume_step(-50)
        self.assertEqual(bus.sets[-1][5], 0.0)

    def test_volume_step_mpris_clamps_top(self):
        p, bus, _ = make(props=dict(PROPS, Volume=0.98))
        p.volume_step(5)
        self.assertEqual(bus.sets[-1][5], 1.0)

    def test_volume_steps_build_on_the_last_set_volume(self):
        # The player still reports 42 % (it has not caught up): quick steps
        # start from what this Player set, not from the stale read.
        now = [100.0]
        p, bus, _ = make()
        p._clock = lambda: now[0]
        for _ in range(3):
            p.volume_step(1)
            now[0] += 0.03
        p.volume_step(-5)
        self.assertEqual([s[5] for s in bus.sets], [0.43, 0.44, 0.45, 0.4])
        reads = [c for c in bus.calls if c[3] == "GetAll"]
        self.assertEqual(len(reads), 1)                   # only before the first step
        # after a pause of VOLUME_TARGET_TTL_S the player is asked again
        now[0] += player.VOLUME_TARGET_TTL_S
        p.volume_step(1)
        self.assertEqual(bus.sets[-1][5], 0.43)            # 42 % (read) + 1
        # a failed write is not trusted as a base
        bus.fail.add("set_property")
        with self.assertRaises(errors.VinylBarError):  # falls back to the Web API: no device
            p.volume_step(1)
        bus.fail.clear()
        bus.props["Volume"] = 0.2
        p.volume_step(1)
        self.assertEqual(bus.sets[-1][5], 0.21)

    def test_volume_step_rounds_the_read_volume_to_whole_percent(self):
        p, bus, _ = make(props=dict(PROPS, Volume=0.4987))  # a log curve's read-back
        p.volume_step(1)
        self.assertEqual(bus.sets[-1][5], 0.51)
        p, bus, _ = make(props=dict(PROPS, Volume=0.005))
        p.volume_step(-1)
        self.assertEqual(bus.sets[-1][5], 0.0)

    def test_volume_step_without_readable_volume_uses_web_api_level(self):
        props = {k: v for k, v in PROPS.items() if k != "Volume"}
        client = FakeClient([VINYL_ACTIVE])  # Web API: 40 %
        p, bus, _ = make(props=props, client=client)
        p.volume_step(5)
        self.assertEqual(bus.sets[-1][3:], ("Volume", "d", 0.45))  # set over MPRIS
        self.assertNotIn("set_volume", [c[0] for c in client.calls])

    def test_volume_step_get_used_when_getall_lacks_volume(self):
        props = {k: v for k, v in PROPS.items() if k != "Volume"}
        p, bus, _ = make(props=props)
        bus.get_all = lambda *a: dict(props)          # GetAll without Volume...
        bus.props = dict(PROPS)                       # ...but Get answers
        p.volume_step(5)
        self.assertEqual(bus.sets[-1][5], 0.47)

    def test_spotifyd_full_volume_is_checked_once(self):
        client = FakeClient([VINYL_ACTIVE])
        p, bus, _ = make(props=dict(PROPS, Volume=1.0), client=client)
        p.volume_step(-5)
        self.assertEqual(bus.sets[-1][5], 0.35)
        bus.props["Volume"] = 0.35
        p.volume_step(-5)
        self.assertEqual(bus.sets[-1][5], 0.3)
        self.assertEqual([c[0] for c in client.calls], ["find_device"])

    def test_spotifyd_full_volume_trusted_after_a_change_signal(self):
        client = FakeClient([VINYL_ACTIVE])
        p, bus, _ = make(props=dict(PROPS, Volume=1.0), client=client)
        p.subscribe(lambda *_: None)
        bus.emit(":1.7", player.MPRIS_PATH, player.PROPS_IFACE, "PropertiesChanged",
                 (player.PLAYER_IFACE, {"Volume": 1.0}, []))
        p.volume_step(-5)
        self.assertEqual(bus.sets[-1][5], 0.95)
        self.assertEqual(client.calls, [])

    def test_full_volume_without_web_api_answer(self):
        p, bus, _ = make(props=dict(PROPS, Volume=1.0), client=FakeClient())  # no device
        p.volume_step(-5)
        self.assertEqual(bus.sets[-1][5], 0.95)

    def test_volume_unknown_everywhere(self):
        props = {k: v for k, v in PROPS.items() if k != "Volume"}
        p, bus, _ = make(props=props, client=FakeClient())
        with self.assertRaises(errors.VinylBarError) as cm:
            p.volume_step(5)
        self.assertEqual(cm.exception.user_message, "Volume is not known yet. Change it once in Spotify.")
        self.assertEqual(bus.sets, [])

    def test_api_fallback_play_pause_transfers_when_inactive(self):
        client = FakeClient([VINYL])
        p, _, _ = make(names=(CONTROLS,), client=client)
        p.play_pause()
        self.assertIn(("transfer", ("dv",), {"play": True}), client.calls)

    def test_api_fallback_play_pause_toggles_when_active(self):
        playing = PlaybackState(is_playing=True, device=VINYL_ACTIVE)
        client = FakeClient([VINYL_ACTIVE], state=playing)
        p, _, _ = make(names=(CONTROLS,), client=client)
        p.play_pause()
        self.assertEqual(client.calls[-1][0], "pause")
        client.state = PlaybackState(is_playing=False, device=VINYL_ACTIVE)
        p.play_pause()
        self.assertEqual(client.calls[-1][0], "resume")

    def test_api_fallback_next_previous(self):
        client = FakeClient([VINYL])
        p, _, _ = make(names=(CONTROLS,), client=client)
        p.next()
        p.previous()
        names = [c[0] for c in client.calls]
        self.assertEqual(names, ["ensure_vinyl_device", "find_device", "next",
                                 "ensure_vinyl_device", "find_device", "previous"])

    def test_api_fallback_uses_custom_device_name(self):
        client = FakeClient([Device("k", "Kitchen", is_active=True)])
        p, _, _ = make(names=(CONTROLS,), client=client, settings=Settings(device_name="Kitchen"))
        p.next()
        self.assertEqual(client.calls[0], ("ensure_vinyl_device", "Kitchen"))

    def test_api_fallback_volume(self):
        client = FakeClient([VINYL_ACTIVE])
        p, _, _ = make(names=(CONTROLS,), client=client)
        p.volume_step(5)
        self.assertEqual(client.calls[-1], ("set_volume", (45,), {"device_id": "dv"}))
        client._devices = [VINYL]
        p.volume_step(-100)
        self.assertEqual(client.calls[-1], ("set_volume", (0,), {"device_id": "dv"}))

    def test_api_fallback_volume_unknown(self):
        client = FakeClient([Device("dv", "Vinyl", is_active=True, volume_percent=None)])
        p, _, _ = make(names=(CONTROLS,), client=client)
        with self.assertRaises(errors.VinylBarError):
            p.volume_step(5)

    def test_mpris_failure_falls_back_to_api(self):
        client = FakeClient([VINYL_ACTIVE])
        p, bus, _ = make(client=client)
        bus.fail.add("call")
        p.next()
        self.assertEqual(client.calls[-1][0], "next")

    def test_not_running_raises(self):
        client = FakeClient([VINYL])
        p, _, _ = make(names=(), client=client)
        for meth, args in (("play_pause", ()), ("next", ()), ("previous", ()), ("volume_step", (5,))):
            with self.subTest(meth=meth), self.assertRaises(errors.PlayerNotRunning):
                getattr(p, meth)(*args)
        self.assertEqual(client.calls, [])

    def test_default_client_is_created_lazily(self):
        bus = FakeBus((MPRIS,))
        p = player.Player(bus=bus, settings=Settings(), run=RunRecorder(3))
        p.next()  # MPRIS path: no client needed, no login needed
        self.assertEqual(bus.calls[-1][3], "Next")


class GioFailureReviewTests(unittest.TestCase):
    def test_missing_gi_is_a_bus_error_on_all_entry_points(self):
        from unittest import mock
        import builtins
        real_import = builtins.__import__

        def without_gi(name, *args, **kwargs):
            if name == "gi" or name.startswith("gi."):
                raise ModuleNotFoundError("No module named gi", name="gi")
            return real_import(name, *args, **kwargs)

        calls = (lambda b: b.list_names(),
                 lambda b: b.set_property(MPRIS, player.MPRIS_PATH, player.PLAYER_IFACE,
                                          "Volume", "d", 0.5),
                 lambda b: b.subscribe(None, player.PROPS_IFACE, "PropertiesChanged",
                                       player.MPRIS_PATH, lambda *a: None))
        with mock.patch("builtins.__import__", side_effect=without_gi):
            for call in calls:
                with self.subTest(call=call), self.assertRaises(player.BusError):
                    call(player.GioBus())


class SubscribeTests(unittest.TestCase):
    def test_partial_subscription_failure_cleans_up_before_retry(self):
        from unittest import mock
        p, bus, _ = make()
        original = bus.subscribe

        def fail_second(*args):
            if bus.subs:
                raise player.BusError("bus lost during subscribe")
            return original(*args)

        with mock.patch.object(bus, "subscribe", side_effect=fail_second):
            with self.assertRaises(player.BusError):
                p.subscribe(lambda st: None)
        self.assertEqual(bus.subs, {})

    def test_name_owner_changed_for_spotifyd_names(self):
        p, bus, _ = make()
        got = []
        unsub = p.subscribe(got.append)
        bus.emit("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                 "NameOwnerChanged", (MPRIS, "", ":1.7"))
        bus.emit("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                 "NameOwnerChanged", ("org.other", "", ":1.9"))
        bus.emit("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                 "NameOwnerChanged", (CONTROLS, ":1.7", ""))
        self.assertEqual(len(got), 2)
        self.assertIsInstance(got[0], models.LocalState)
        unsub()
        self.assertEqual(bus.subs, {})

    def test_properties_changed_from_spotifyd_only(self):
        p, bus, _ = make()
        got = []
        p.subscribe(got.append)
        bus.emit(":1.7", "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties",
                 "PropertiesChanged", ("org.mpris.MediaPlayer2.Player", {"PlaybackStatus": "Paused"}, []))
        bus.emit(":1.99", "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties",
                 "PropertiesChanged", ("org.mpris.MediaPlayer2.Player", {}, []))
        bus.emit(":1.7", "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties",
                 "PropertiesChanged", ("org.mpris.MediaPlayer2", {}, []))
        bus.emit(":1.7", "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player",
                 "Seeked", (5_000_000,))
        self.assertEqual(len(got), 2)

    def test_callback_errors_do_not_escape(self):
        p, bus, _ = make()

        def boom(state):
            raise RuntimeError("bug in callback")

        p.subscribe(boom)
        with self.assertLogs("vinyl_bar.player", level="ERROR"):
            bus.emit("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                     "NameOwnerChanged", (MPRIS, "", ":1.7"))


OFFICIAL = "org.mpris.MediaPlayer2.spotify"
FIREFOX = "org.mpris.MediaPlayer2.firefox.instance_1_2"
OTHER_APP = "org.mpris.MediaPlayer2.chromium.instance77"


class SystemctlShow:
    """Answers `systemctl --user show -p LoadState --value spotifyd.service`."""

    def __init__(self, load_state="loaded", exc=None):
        self.load_state = load_state
        self.exc = exc
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if self.exc:
            raise self.exc
        if "show" in cmd:
            return subprocess.CompletedProcess(cmd, 0, self.load_state + "\n", "")
        return completed(3)


class AnyPlayerTests(unittest.TestCase):
    def test_auto_prefers_spotifyd_over_official_client(self):
        p, _, _ = make(names=(OFFICIAL, MPRIS, CONTROLS))
        self.assertEqual(p.mpris_name(), MPRIS)

    def test_auto_finds_official_client(self):
        for name in (OFFICIAL, OFFICIAL + ".instance123"):
            with self.subTest(name=name):
                p, _, run = make(names=(FIREFOX, name))
                self.assertEqual(p.mpris_name(), name)
                self.assertTrue(p.spotifyd_running())
                self.assertTrue(p.player_running())
                self.assertEqual(run.calls, [])

    def test_auto_finds_player_by_identity(self):
        p, bus, _ = make(names=(FIREFOX, OTHER_APP))
        bus.identities = {FIREFOX: "Mozilla Firefox", OTHER_APP: "Spotify (web player)"}
        self.assertEqual(p.mpris_name(), OTHER_APP)
        self.assertTrue(p.spotifyd_running())

    def test_identity_is_looked_up_once_per_name(self):
        p, bus, _ = make(names=(FIREFOX,))
        bus.identities = {FIREFOX: "Mozilla Firefox"}
        for _ in range(3):
            self.assertIsNone(p.mpris_name())
        lookups = [c for c in bus.calls if c[3] == "GetAll" and c[5] == ("org.mpris.MediaPlayer2",)]
        self.assertEqual(len(lookups), 1)

    def test_identity_lookup_failure_is_not_a_match(self):
        p, bus, _ = make(names=(FIREFOX,))
        bus.fail.add("get_all")
        self.assertIsNone(p.mpris_name())

    def test_identity_state_and_commands_go_to_that_player(self):
        p, bus, _ = make(names=(OTHER_APP,))
        bus.identities = {OTHER_APP: "spotify"}
        self.assertEqual(p.state().title, "Song One")
        p.next()
        self.assertEqual(bus.calls[-1][:4], (OTHER_APP, player.MPRIS_PATH, player.PLAYER_IFACE, "Next"))

    def test_explicit_prefix_only_uses_that_player(self):
        s = Settings(mpris_bus_prefix="org.mpris.MediaPlayer2.ncspot")
        p, _, run = make(names=(MPRIS, CONTROLS, OFFICIAL, "org.mpris.MediaPlayer2.ncspot.instance9"),
                         settings=s)
        self.assertEqual(p.mpris_name(), "org.mpris.MediaPlayer2.ncspot.instance9")
        p, _, run = make(names=(MPRIS, CONTROLS, OFFICIAL), settings=s, run=RunRecorder(0))
        self.assertIsNone(p.mpris_name())
        self.assertFalse(p.spotifyd_running())
        self.assertEqual(run.calls, [])  # not spotifyd: systemd is not asked

    def test_explicit_prefix_does_not_match_longer_names(self):
        s = Settings(mpris_bus_prefix=OFFICIAL)
        p, _, _ = make(names=(MPRIS,), settings=s)
        self.assertIsNone(p.mpris_name())

    def test_explicit_spotifyd_prefix_keeps_old_behaviour(self):
        s = Settings(mpris_bus_prefix="org.mpris.MediaPlayer2.spotifyd")
        p, _, run = make(names=(OFFICIAL, CONTROLS), settings=s, run=RunRecorder(3))
        self.assertIsNone(p.mpris_name())
        self.assertTrue(p.spotifyd_running())
        p, _, run = make(names=(), settings=s, run=RunRecorder(0))
        self.assertTrue(p.spotifyd_running())

    def test_invalid_prefix_falls_back_to_auto(self):
        p, _, _ = make(names=(OFFICIAL,), settings=Settings(mpris_bus_prefix="nonsense"))
        self.assertEqual(p.mpris_name(), OFFICIAL)

    def test_settings_without_new_field_use_auto(self):
        class Old:
            device_name = "Vinyl"

        p, _, _ = make(names=(OFFICIAL,), settings=Old())
        self.assertEqual(p.mpris_name(), OFFICIAL)

    def test_name_owner_changed_for_other_spotify_players(self):
        p, bus, _ = make(names=(FIREFOX,))
        bus.identities = {FIREFOX: "Mozilla Firefox"}
        p.mpris_name()  # learns that Firefox is not Spotify
        got = []
        p.subscribe(got.append)

        def owner(name, old, new):
            bus.emit("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                     "NameOwnerChanged", (name, old, new))

        owner(OFFICIAL, "", ":1.20")
        self.assertEqual(len(got), 1)
        owner(FIREFOX, ":1.3", "")  # known non-Spotify player
        self.assertEqual(len(got), 1)
        owner(OTHER_APP, "", ":1.21")  # unknown new player: check it
        self.assertEqual(len(got), 2)
        owner("org.other", "", ":1.22")
        self.assertEqual(len(got), 2)

    def test_name_owner_changed_with_explicit_prefix(self):
        s = Settings(mpris_bus_prefix="org.mpris.MediaPlayer2.ncspot")
        p, bus, _ = make(names=(), settings=s)
        got = []
        p.subscribe(got.append)
        for name in ("org.mpris.MediaPlayer2.ncspot.instance2", OTHER_APP, MPRIS):
            bus.emit("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                     "NameOwnerChanged", (name, "", ":1.30"))
        self.assertEqual(len(got), 1)


class CanStartTests(unittest.TestCase):
    def test_spotifyd_unit_present(self):
        run = SystemctlShow("loaded")
        p, _, _ = make(names=(), run=run)
        self.assertTrue(p.can_start_player())
        self.assertEqual(run.calls[0], ["systemctl", "--user", "show", "--property=LoadState",
                                        "--value", "spotifyd.service"])

    def test_unit_missing_or_masked(self):
        for state in ("not-found", "masked", ""):
            with self.subTest(state=state):
                p, _, _ = make(names=(), run=SystemctlShow(state))
                self.assertFalse(p.can_start_player())

    def test_systemctl_missing(self):
        for exc in (FileNotFoundError(), subprocess.TimeoutExpired("systemctl", 5)):
            p, _, _ = make(names=(), run=SystemctlShow(exc=exc))
            self.assertFalse(p.can_start_player())

    def test_other_configured_player_never_offers_start(self):
        run = SystemctlShow("loaded")
        p, _, _ = make(names=(), run=run, settings=Settings(mpris_bus_prefix=OFFICIAL))
        self.assertFalse(p.can_start_player())
        self.assertEqual(run.calls, [])

    def test_result_is_cached_briefly(self):
        now = [100.0]
        run = SystemctlShow("loaded")
        p, _, _ = make(names=(), run=run)
        p._clock = lambda: now[0]
        p.can_start_player()
        p.can_start_player()
        self.assertEqual(len(run.calls), 1)
        now[0] += 31
        p.can_start_player()
        self.assertEqual(len(run.calls), 2)

    def test_start_refused_when_it_cannot_start(self):
        run = SystemctlShow("loaded")
        p, _, _ = make(names=(), run=run, settings=Settings(mpris_bus_prefix=OFFICIAL))
        with self.assertRaises(errors.PlayerNotRunning) as cm:
            p.start_spotifyd()
        self.assertEqual(cm.exception.user_message, "Start your Spotify player")
        self.assertEqual(run.calls, [])


class LocalControlTests(unittest.TestCase):
    """MPRIS-only commands used by the panel before the Web API."""

    def test_commands_go_over_mpris_only(self):
        client = FakeClient([VINYL_ACTIVE])
        p, bus, _ = make(client=client)
        for method in ("Play", "Pause", "PlayPause", "Next", "Previous"):
            self.assertTrue(p.local_command(method))
            self.assertEqual(bus.calls[-1][:4], (MPRIS, player.MPRIS_PATH, player.PLAYER_IFACE, method))
        self.assertEqual(client.calls, [])

    def test_unknown_method_is_refused(self):
        p, bus, _ = make()
        with self.assertRaises(ValueError):
            p.local_command("Quit")

    def test_no_mpris_or_bus_error_returns_false(self):
        p, _, _ = make(names=(CONTROLS,))
        self.assertFalse(p.local_command("Pause"))
        self.assertFalse(p.local_seek(1000))
        self.assertFalse(p.local_set_volume(30))
        p, bus, _ = make()
        bus.fail.add("call")
        self.assertFalse(p.local_command("Pause"))

    def test_seek_uses_set_position_with_track_id(self):
        p, bus, _ = make()
        self.assertTrue(p.local_seek(61_000))
        name, path, iface, method, sig, args = bus.calls[-1]
        self.assertEqual((name, iface, method, sig), (MPRIS, player.PLAYER_IFACE, "SetPosition", "ox"))
        self.assertEqual(args, ("/org/spotify/track/t1", 61_000_000))

    def test_seek_without_track_id_uses_relative_seek(self):
        props = dict(PROPS, Metadata={"xesam:title": "x"})
        p, bus, _ = make(props=props)
        self.assertTrue(p.local_seek(20_000))
        self.assertEqual(bus.calls[-1][3:], ("Seek", "x", (8_000_000,)))

    def test_set_volume_sets_property(self):
        p, bus, _ = make()
        self.assertTrue(p.local_set_volume(35))
        self.assertEqual(bus.sets[-1], (MPRIS, player.MPRIS_PATH, player.PLAYER_IFACE, "Volume", "d", 0.35))
        self.assertTrue(p.local_set_volume(140))
        self.assertEqual(bus.sets[-1][-1], 1.0)
        bus.fail.add("set_property")
        self.assertFalse(p.local_set_volume(10))


class LocalPlayerMatchTests(unittest.TestCase):
    """In "auto" mode, a local (MPRIS) command must reach the player behind
    the active configured device. spotifyd's MPRIS player is that device's
    player; another player (official app) is used only when it plays the
    same song the Web API shows, else the panel uses the Web API."""

    OFFICIAL_PROPS = dict(PROPS, Metadata={"mpris:trackid": "/com/spotify/track/abc123",
                                           "xesam:url": "https://open.spotify.com/track/abc123"})

    def test_official_app_with_another_song_is_not_used_when_spotifyd_is_gone(self):
        p, bus, _ = make(names=(OFFICIAL,), props=self.OFFICIAL_PROPS)
        uri = "spotify:track:zzz999"
        self.assertFalse(p.local_command("Pause", expect_track=uri))
        self.assertFalse(p.local_seek(1000, expect_track=uri))
        self.assertFalse(p.local_set_volume(30, expect_track=uri))
        self.assertFalse([c for c in bus.calls if c[2] == player.PLAYER_IFACE])
        self.assertEqual(bus.sets, [])

    def test_official_app_playing_the_same_song_is_used(self):
        p, bus, _ = make(names=(OFFICIAL,), props=self.OFFICIAL_PROPS)
        self.assertTrue(p.local_command("Pause", expect_track="spotify:track:abc123"))
        self.assertEqual(bus.calls[-1][:4], (OFFICIAL, player.MPRIS_PATH, player.PLAYER_IFACE, "Pause"))

    def test_official_app_matches_by_url_too(self):
        props = dict(PROPS, Metadata={"xesam:url": "https://open.spotify.com/track/abc123"})
        p, _, _ = make(names=(OFFICIAL,), props=props)
        self.assertTrue(p.local_set_volume(30, expect_track="spotify:track:abc123"))

    def test_unknown_song_never_uses_a_non_spotifyd_player(self):
        p, _, _ = make(names=(OFFICIAL,), props=self.OFFICIAL_PROPS)
        self.assertFalse(p.local_command("Pause"))

    def test_spotifyd_is_the_configured_device_player(self):
        # spotifyd's track ID may use another form: the device is spotifyd.
        p, bus, _ = make(names=(MPRIS, CONTROLS, OFFICIAL))
        self.assertTrue(p.local_command("Pause", expect_track="spotify:track:other"))
        self.assertEqual(bus.calls[-1][0], MPRIS)

    def test_explicit_official_prefix_still_needs_the_same_song(self):
        s = Settings()
        s.mpris_bus_prefix = OFFICIAL
        p, _, _ = make(names=(OFFICIAL,), props=self.OFFICIAL_PROPS, settings=s)
        self.assertFalse(p.local_command("Pause", expect_track="spotify:track:zzz999"))
        self.assertTrue(p.local_command("Pause", expect_track="spotify:track:abc123"))


class StartTests(unittest.TestCase):
    def test_start_spotifyd(self):
        run = RunRecorder(0)
        p, _, _ = make(run=run)
        p.start_spotifyd()
        self.assertEqual(run.calls[-1], ["systemctl", "--user", "start", "spotifyd"])

    def test_start_failure(self):
        for run in (RunRecorder(1), RunRecorder(exc=FileNotFoundError()),
                    RunRecorder(exc=subprocess.TimeoutExpired("systemctl", 20))):
            with self.subTest(run=run.exc):
                p, _, _ = make(run=run)
                with self.assertRaises(errors.VinylBarError) as cm:
                    p.start_spotifyd()
                self.assertIn("spotifyd", cm.exception.user_message)


# ---------------------------------------------------------------- real GDBus


FAKE_SPOTIFYD_XML = """
<node>
  <interface name="org.mpris.MediaPlayer2">
    <property name="Identity" type="s" access="read"/>
  </interface>
  <interface name="org.mpris.MediaPlayer2.Player">
    <method name="PlayPause"/>
    <method name="Next"/>
    <method name="Previous"/>
    <method name="SetPosition"><arg name="TrackId" type="o" direction="in"/><arg name="Position" type="x" direction="in"/></method>
    <signal name="Seeked"><arg name="Position" type="x"/></signal>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="Metadata" type="a{sv}" access="read"/>
    <property name="Position" type="x" access="read"/>
    <property name="Volume" type="d" access="readwrite"/>
  </interface>
</node>
"""


def _have_gdbus():
    if not shutil.which("dbus-daemon"):
        return False
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio  # noqa: F401
    except (ImportError, ValueError):
        return False
    return True


@unittest.skipUnless(_have_gdbus(), "needs dbus-daemon and PyGObject")
class GioBusTests(unittest.TestCase):
    """Runs Player against a fake spotifyd on a private session bus."""

    @classmethod
    def setUpClass(cls):
        from gi.repository import Gio, GLib

        cls.Gio, cls.GLib = Gio, GLib
        cls.daemon = subprocess.Popen(
            ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        cls.address = cls.daemon.stdout.readline().strip()
        cls.service_calls = []
        cls.service_args = []
        cls.volume = 0.5
        cls.status = "Playing"
        ready = threading.Event()
        cls.thread = threading.Thread(target=cls._serve, args=(ready,), daemon=True)
        cls.thread.start()
        if not ready.wait(10):
            raise RuntimeError("fake spotifyd did not start")

    @classmethod
    def tearDownClass(cls):
        cls.loop.quit()
        cls.thread.join(5)
        cls.daemon.terminate()
        cls.daemon.wait(5)
        cls.daemon.stdout.close()

    @classmethod
    def _serve(cls, ready):
        Gio, GLib = cls.Gio, cls.GLib
        ctx = GLib.MainContext.new()
        ctx.push_thread_default()
        cls.loop = GLib.MainLoop.new(ctx, False)
        conn = Gio.DBusConnection.new_for_address_sync(
            cls.address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None,
        )
        cls.service_conn = conn
        cls.service_ctx = ctx
        root_info, info = Gio.DBusNodeInfo.new_for_xml(FAKE_SPOTIFYD_XML).interfaces

        def method_call(conn_, sender, path, iface, method, params, invocation):
            cls.service_calls.append(method)
            cls.service_args.append(params.unpack() if params is not None else ())
            if method == "PlayPause":
                cls.status = "Paused" if cls.status == "Playing" else "Playing"
                conn_.emit_signal(None, path, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                  GLib.Variant("(sa{sv}as)", ("org.mpris.MediaPlayer2.Player",
                                                              {"PlaybackStatus": GLib.Variant("s", cls.status)}, [])))
            invocation.return_value(None)

        def get_prop(conn_, sender, path, iface, prop):
            if prop == "PlaybackStatus":
                return GLib.Variant("s", cls.status)
            if prop == "Metadata":
                return GLib.Variant("a{sv}", {
                    "mpris:trackid": GLib.Variant("o", "/org/spotify/track/real1"),
                    "xesam:title": GLib.Variant("s", "Real Bus Song"),
                    "xesam:artist": GLib.Variant("as", ["Bus Artist"]),
                    "xesam:album": GLib.Variant("s", "Bus Album"),
                    "mpris:length": GLib.Variant("x", 180_000_000),
                    "mpris:artUrl": GLib.Variant("s", "https://img/x"),
                })
            if prop == "Position":
                return GLib.Variant("x", 3_000_000)
            if prop == "Volume":
                return GLib.Variant("d", cls.volume)
            return None

        def set_prop(conn_, sender, path, iface, prop, value):
            if prop == "Volume":
                cls.volume = value.unpack()
                return True
            return False

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            conn.register_object("/org/mpris/MediaPlayer2", info, method_call, get_prop, set_prop)
            conn.register_object("/org/mpris/MediaPlayer2", root_info, None,
                                 lambda *_a: GLib.Variant("s", "Spotifyd Test"), None)

        def own(name):
            conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                           "RequestName", GLib.Variant("(su)", (name, 0)), None,
                           Gio.DBusCallFlags.NONE, 2000, None)

        cls.own = staticmethod(own)
        own(CONTROLS)
        own(MPRIS)
        ready.set()
        cls.loop.run()
        ctx.pop_thread_default()

    def make_player(self, client=None):
        bus = player.GioBus(address=self.address)
        return player.Player(bus=bus, client=client or FakeClient(), settings=Settings(),
                             run=RunRecorder(3))

    def test_real_bus_state_and_commands(self):
        p = self.make_player()
        self.assertTrue(p.spotifyd_running())
        self.assertEqual(p.mpris_name(), MPRIS)
        st = p.state()
        self.assertEqual((st.title, st.artist, st.album, st.length_us, st.position_us, st.art_url),
                         ("Real Bus Song", "Bus Artist", "Bus Album", 180_000_000, 3_000_000, "https://img/x"))
        p.next()
        p.previous()
        self.assertEqual(self.service_calls[-2:], ["Next", "Previous"])
        before = p.state().volume
        p.volume_step(5)
        self.assertAlmostEqual(p.state().volume, min(1.0, round(before + 0.05, 2)))

    def test_real_bus_identity_lookup(self):
        p = self.make_player()
        self.assertEqual(p._identity(MPRIS), "Spotifyd Test")

    def test_real_bus_local_seek_and_pause(self):
        p = self.make_player()
        self.assertTrue(p.local_seek(5_000))
        self.assertEqual(self.service_calls[-1], "SetPosition")
        self.assertEqual(self.service_args[-1], ("/org/spotify/track/real1", 5_000_000))
        self.assertTrue(p.local_command("PlayPause"))
        self.assertEqual(self.service_calls[-1], "PlayPause")

    def test_real_bus_signals(self):
        GLib = self.GLib
        p = self.make_player()
        got = []
        ctx = GLib.MainContext.default()
        unsub = p.subscribe(got.append)
        try:
            p.play_pause()
            deadline = time.monotonic() + 5
            while not got and time.monotonic() < deadline:
                ctx.iteration(False)
                time.sleep(0.01)
            self.assertTrue(got, "no PropertiesChanged callback")
            self.assertIn(got[-1].status, ("Playing", "Paused"))
        finally:
            unsub()

    def test_missing_bus_address(self):
        bus = player.GioBus(address="unix:path=/nonexistent/bus")
        p = player.Player(bus=bus, client=FakeClient(), settings=Settings(), run=RunRecorder(3))
        self.assertFalse(p.spotifyd_running())
        self.assertEqual(p.state(), LocalState(status="Off"))


# ------------------------------------------- volume before the first change

LAZY_XML = """
<node>
  <interface name="org.mpris.MediaPlayer2.Player">
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="Volume" type="d" access="readwrite"/>
  </interface>
</node>
"""


@unittest.skipUnless(_have_gdbus(), "needs dbus-daemon and PyGObject")
class VolumeBeforeFirstChangeTests(unittest.TestCase):
    """Owner report: bar volume swipes only worked after the volume had been
    set once by hand. A player whose MPRIS Volume is not usable until the
    first change must still get volume steps, from the swipe on.

    Two player behaviours, each on a real private session bus:
    - "hidden": Volume cannot be read (Get fails, GetAll leaves it out) until
      it is set once.
    - "stale": Volume reads 1.0 until it is set once. spotifyd 0.4.2 starts its
      cached MPRIS volume at u16::MAX (src/dbus_mpris.rs: `volume: u16::MAX`)
      and only updates it on a librespot VolumeChanged event.
    The real volume is 60 %, and the Web API reports 60 % for the device.
    """

    @classmethod
    def setUpClass(cls):
        from gi.repository import Gio, GLib

        cls.Gio, cls.GLib = Gio, GLib
        cls.daemon = subprocess.Popen(
            ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        cls.address = cls.daemon.stdout.readline().strip()
        ready = threading.Event()
        cls.thread = threading.Thread(target=cls._serve, args=(ready,), daemon=True)
        cls.thread.start()
        if not ready.wait(10):
            raise RuntimeError("fake player did not start")

    @classmethod
    def tearDownClass(cls):
        cls.loop.quit()
        cls.thread.join(5)
        cls.daemon.terminate()
        cls.daemon.wait(5)
        cls.daemon.stdout.close()

    @classmethod
    def _serve(cls, ready):
        Gio, GLib = cls.Gio, cls.GLib
        ctx = GLib.MainContext.new()
        ctx.push_thread_default()
        cls.loop = GLib.MainLoop.new(ctx, False)
        conn = Gio.DBusConnection.new_for_address_sync(
            cls.address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        info = Gio.DBusNodeInfo.new_for_xml(LAZY_XML).interfaces[0]

        def get_prop(conn_, sender, path, iface, prop):
            if prop == "PlaybackStatus":
                return GLib.Variant("s", "Playing")
            if prop == "Volume":
                if cls.mode == "hidden" and not cls.was_set:
                    return None  # GDBus: error for Get, left out of GetAll
                if cls.mode == "stale" and not cls.was_set:
                    return GLib.Variant("d", 1.0)
                return GLib.Variant("d", cls.real_volume)
            return None

        def set_prop(conn_, sender, path, iface, prop, value):
            if prop != "Volume":
                return False
            cls.real_volume = value.unpack()
            cls.was_set = True
            cls.sets.append(cls.real_volume)
            return True

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            conn.register_object("/org/mpris/MediaPlayer2", info, None, get_prop, set_prop)
        for name in (CONTROLS, MPRIS):
            conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                           "RequestName", GLib.Variant("(su)", (name, 0)), None,
                           Gio.DBusCallFlags.NONE, 2000, None)
        ready.set()
        cls.loop.run()
        ctx.pop_thread_default()

    def setUp(self):
        cls = type(self)
        cls.real_volume = 0.6
        cls.was_set = False
        cls.sets = []
        cls.mode = "hidden"

    def make_player(self, api_volume=60):
        self.client = FakeClient([Device("dv", "Vinyl", "Computer", True, api_volume)])
        return player.Player(bus=player.GioBus(address=self.address), client=self.client,
                             settings=Settings(), run=RunRecorder(3))

    def api_calls(self):
        return [c for c in self.client.calls if c[0] in ("find_device", "set_volume")]

    def test_hidden_volume_first_swipe_works_over_mpris(self):
        type(self).mode = "hidden"
        p = self.make_player()
        p.volume_step(5)
        self.assertEqual(self.sets, [0.65])          # set over MPRIS, from the Web API's 60 %
        self.assertNotIn("set_volume", [c[0] for c in self.client.calls])
        p.volume_step(5)                              # now readable: no Web API needed
        self.assertEqual(self.sets, [0.65, 0.7])
        self.assertEqual([c[0] for c in self.api_calls()], ["find_device"])

    def test_stale_volume_is_not_trusted_before_the_first_change(self):
        type(self).mode = "stale"
        p = self.make_player()
        p.volume_step(-5)
        self.assertEqual(self.sets, [0.55])           # not 0.95 (a jump up on a down swipe)
        p.volume_step(5)
        self.assertEqual(self.sets, [0.55, 0.6])
        self.assertEqual([c[0] for c in self.api_calls()], ["find_device"])

    def test_stale_volume_up_is_not_a_no_op(self):
        type(self).mode = "stale"
        p = self.make_player()
        p.volume_step(5)
        self.assertEqual(self.sets, [0.65])           # not 1.0 (clamped stale value)

    def test_without_web_api_volume_uses_what_mpris_says(self):
        type(self).mode = "stale"
        p = self.make_player(api_volume=None)
        p.volume_step(-5)
        self.assertEqual(self.sets, [0.95])           # best effort: nothing better is known

    def test_hidden_and_no_web_api_volume_says_so(self):
        type(self).mode = "hidden"
        p = self.make_player(api_volume=None)
        with self.assertRaises(errors.VinylBarError) as cm:
            p.volume_step(5)
        self.assertIn("volume", cm.exception.user_message.lower())
        self.assertEqual(self.sets, [])


if __name__ == "__main__":
    unittest.main()
