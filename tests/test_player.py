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
        return dict(self.props)

    def set_property(self, name, path, iface, prop, signature, value):
        self._check("set_property")
        self.sets.append((name, path, iface, prop, signature, value))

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
  <interface name="org.mpris.MediaPlayer2.Player">
    <method name="PlayPause"/>
    <method name="Next"/>
    <method name="Previous"/>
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
        info = Gio.DBusNodeInfo.new_for_xml(FAKE_SPOTIFYD_XML).interfaces[0]

        def method_call(conn_, sender, path, iface, method, params, invocation):
            cls.service_calls.append(method)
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


if __name__ == "__main__":
    unittest.main()
