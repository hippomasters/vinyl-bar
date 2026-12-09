"""Smooth touchpad volume, helper side: many small `g-vol` messages.

The native module sends up to one "g-vol <±pct>" per 30 ms during a swipe
(1 % changes, added up per 30 ms). The helper must apply every one of them,
in order, without falling behind, and never leave 0..100 %.

These tests run the real Player against a fake MPRIS player on a private
session bus (dbus-daemon). The fake can behave like spotifyd:
- `lag_s`: its Volume property reads the old value for a while after a Set
  (spotifyd answers Get from a cached value that only changes when librespot
  reports the new volume; on the owner's laptop a change is heard 35-45 ms
  after the write);
- `set_delay_s`: Set takes this long (a slow or busy player).
"""

from __future__ import annotations

import io
import os
import select
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path

from vinyl_bar import ctl, player, status
from vinyl_bar.settings import Settings

MPRIS = "org.mpris.MediaPlayer2.spotifyd.instance7777"
CONTROLS = "rs.spotifyd.instance7777"

XML = """
<node>
  <interface name="org.mpris.MediaPlayer2.Player">
    <method name="Next"/>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="Volume" type="d" access="readwrite"/>
  </interface>
</node>
"""


def _have_gdbus() -> bool:
    if not shutil.which("dbus-daemon"):
        return False
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio  # noqa: F401
    except (ImportError, ValueError):
        return False
    return True


class FakeClient:
    """Web API stand-in: never needed when MPRIS works."""

    def find_device(self, name):
        raise AssertionError("the Web API must not be used")


@unittest.skipUnless(_have_gdbus(), "needs dbus-daemon and PyGObject")
class VolumeStreamTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from gi.repository import Gio, GLib

        cls.Gio, cls.GLib = Gio, GLib
        cls.daemon = subprocess.Popen(
            ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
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
        info = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]

        def get_prop(conn_, sender, path, iface, prop):
            if prop == "PlaybackStatus":
                return GLib.Variant("s", "Playing")
            if prop == "Volume":
                cls.reads += 1
                return GLib.Variant("d", cls.reported)
            return None

        def set_prop(conn_, sender, path, iface, prop, value):
            if prop != "Volume":
                return False
            if cls.set_delay_s:
                time.sleep(cls.set_delay_s)
            v = value.unpack()
            cls.sets.append((time.monotonic(), v))
            cls.volume = v
            if cls.lag_s:
                gen = cls.generation
                src = GLib.timeout_source_new(int(cls.lag_s * 1000))

                def catch_up(*_a, v=v, gen=gen):
                    if gen == cls.generation:  # not from an earlier test
                        cls.reported = v
                    return False

                src.set_callback(catch_up)
                src.attach(ctx)
            else:
                cls.reported = v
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
        cls.generation = getattr(cls, "generation", 0) + 1
        cls.volume = cls.reported = 0.5
        cls.lag_s = 0.0
        cls.set_delay_s = 0.0
        cls.sets = []
        cls.reads = 0
        self.player = player.Player(bus=player.GioBus(address=self.address), client=FakeClient(),
                                    settings=Settings(), run=lambda *a, **k: None)
        self.player.volume_step(1)  # the volume is now known to be real
        self.player.volume_step(-1)
        cls.sets.clear()
        cls.reads = 0
        time.sleep(0.05)

    def set_volume(self, v):
        """The volume changes outside Vinyl Bar (another app)."""
        cls = type(self)
        cls.volume = cls.reported = v

    def values(self):
        return [round(v, 4) for _, v in self.sets]

    def steps(self):
        """The change of every Set, in order (from 50 %)."""
        values = self.values()
        return [round(b - a, 4) for a, b in zip([0.5] + values[:-1], values, strict=True)]

    # --- Player.volume_step -------------------------------------------
    def test_lagging_player_loses_no_step(self):
        # spotifyd-like: Volume reads the old value for 45 ms after a Set.
        # Twenty +1 % steps 30 ms apart must give +20 %, one percent each.
        type(self).lag_s = 0.045
        for _ in range(20):
            self.player.volume_step(1)
            time.sleep(0.03)
        self.assertEqual(self.values(), [round(0.51 + i / 100, 4) for i in range(20)])
        self.assertAlmostEqual(type(self).volume, 0.70)

    def test_up_then_down_with_lag(self):
        type(self).lag_s = 0.045
        for d in [1] * 10 + [-1] * 15:
            self.player.volume_step(d)
            time.sleep(0.03)
        self.assertAlmostEqual(type(self).volume, 0.45)
        self.assertEqual(self.steps(), [0.01] * 10 + [-0.01] * 15)

    def test_writes_are_faster_than_the_messages(self):
        # One step per message must take far less than the 30 ms between
        # messages: one MPRIS write, and no Volume read while the player
        # cannot have caught up yet.
        times = []
        for i in range(40):
            start = time.perf_counter()
            self.player.volume_step(1 if i < 20 else -1)
            times.append(time.perf_counter() - start)
        times.sort()
        median, worst = times[len(times) // 2], times[-1]
        self.assertLess(median, 0.010, f"median {median * 1000:.1f} ms")
        self.assertLess(worst, 0.100, f"worst {worst * 1000:.1f} ms")
        self.assertEqual(len(self.sets), 40)
        self.assertEqual(type(self).reads, 0, "read the Volume back during a swipe")
        if os.environ.get("VINYL_BAR_TEST_REPORT"):
            print(f"\nvolume_step over D-Bus: median {median * 1000:.2f} ms, "
                  f"worst {worst * 1000:.2f} ms")

    def test_never_beyond_0_and_100(self):
        self.set_volume(0.97)
        time.sleep(1.1)  # the last own write is too old to trust: read again
        for d in [1] * 10 + [-1] * 5:
            self.player.volume_step(d)
        self.assertEqual(self.values(), [0.98, 0.99, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0,
                                         0.99, 0.98, 0.97, 0.96, 0.95])
        self.sets.clear()
        self.set_volume(0.02)
        time.sleep(1.1)
        for _ in range(5):
            self.player.volume_step(-1)
        self.player.volume_step(+100)
        self.player.volume_step(-100)
        self.assertEqual(self.values(), [0.01, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0])
        self.assertTrue(all(0.0 <= v <= 1.0 for _, v in self.sets))

    def test_change_elsewhere_is_seen_after_a_pause(self):
        self.player.volume_step(1)                       # 51 %
        self.set_volume(0.30)                            # another app
        time.sleep(1.1)
        self.player.volume_step(1)
        self.assertEqual(self.values(), [0.51, 0.31])

    # --- the helper: socket -> handle_command -> worker -> Player ------
    def make_helper(self):
        out = io.StringIO()
        helper = status.StatusHelper(lambda: self.player, out, logged_in=lambda: True,
                                     settings_loader=Settings)
        helper.player = self.player
        worker = status.ActionWorker(helper.perform_action)
        self.addCleanup(worker.stop)
        helper.run_action = worker.submit
        return helper, worker

    def test_slow_player_merges_pending_steps(self):
        # Set takes 60 ms, the module sends every 30 ms: one Set per message
        # would fall 1.2 s behind over 40 messages. The worker adds the steps
        # that queue up meanwhile into one absolute Set, so it keeps up and
        # ends on the exact sum.
        type(self).set_delay_s = 0.06
        type(self).lag_s = 0.045
        helper, worker = self.make_helper()
        for i in range(40):
            helper.handle_command("g-vol +1" if i < 30 else "g-vol -1")
            time.sleep(0.03)
        last = time.monotonic()
        self.assertTrue(worker.wait_idle(3))
        self.assertLess(time.monotonic() - last, 0.3, "the worker fell behind")
        self.assertAlmostEqual(type(self).volume, 0.70)
        self.assertLess(len(self.sets), 40)              # merged
        steps = self.steps()
        self.assertTrue(all(d != 0 for d in steps), steps)

    def test_socket_messages_all_applied_in_order(self):
        # The real control socket: 60 messages 30 ms apart, while the
        # helper's main loop stalls twice for 150 ms (5 messages queue up,
        # the kernel holds ~10). Nothing may be dropped.
        tmp = tempfile.TemporaryDirectory(prefix="vbs")
        self.addCleanup(tmp.cleanup)
        rt = Path(tmp.name) / "rt"
        rt.mkdir(mode=0o700)
        server = status.ControlServer(rt / "vinyl-bar.sock")
        self.assertTrue(server.acquire())
        self.addCleanup(server.close)
        helper, worker = self.make_helper()
        pattern = [+1] * 25 + [-1] * 10 + [+2] * 15 + [-3] * 10
        expected = 50 + sum(pattern)

        def sender():
            for d in pattern:
                self.assertTrue(ctl.send(f"g-vol {d:+d}", rt / "vinyl-bar.sock"))
                time.sleep(0.03)

        t = threading.Thread(target=sender)
        t.start()
        got = []
        deadline = time.monotonic() + 10
        stalls = {15, 40}
        while len(got) < len(pattern) and time.monotonic() < deadline:
            if len(got) in stalls:
                stalls.discard(len(got))
                time.sleep(0.15)
            r, _, _ = select.select([server.fileno()], [], [], 0.1)
            if r:
                for word in server.recv_commands():
                    got.append(word)
                    helper.handle_command(word)
        t.join(5)
        self.assertEqual(got, [f"g-vol {d:+d}" for d in pattern])
        self.assertTrue(worker.wait_idle(2))
        self.assertAlmostEqual(type(self).volume, expected / 100)
        self.assertTrue(all(0.0 <= v <= 1.0 for _, v in self.sets))

    def test_queue_limit_is_far_away(self):
        # What the 30 ms coalescing protects: the kernel queue on the
        # helper's socket. Ten datagrams fit (the Linux default
        # net.unix.max_dgram_qlen); at one per 30 ms that is 300 ms of a
        # stalled helper.
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as a:
            tmp = tempfile.mkdtemp(prefix="vbq")
            self.addCleanup(shutil.rmtree, tmp)
            path = os.path.join(tmp, "s")
            a.bind(path)
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as b:
                b.setblocking(False)
                sent = 0
                try:
                    for _ in range(1000):
                        b.sendto(b"g-vol +1", path)
                        sent += 1
                except BlockingIOError:
                    pass
        self.assertGreaterEqual(sent, 10)


if __name__ == "__main__":
    unittest.main()
