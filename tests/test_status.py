import io
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
# Only parses tooltips this code generated in the test itself; no external XML.
import xml.etree.ElementTree as ET  # noqa: S405
from contextlib import redirect_stderr
from pathlib import Path

from vinyl_bar import errors, status
from vinyl_bar.fake_player import FakePlayer
from vinyl_bar.models import LocalState
from vinyl_bar.settings import Settings

ROOT = Path(__file__).resolve().parent.parent
PLAY = "\U000F099A"
IDLE = "\U000F0960"

SONG = LocalState(status="Playing", title="Paper Lanterns", artist="Juniper Vale",
                  album="Low Tide Hours", length_us=225_000_000, position_us=83_000_000,
                  volume=0.5)
PAUSED = LocalState(status="Paused", title="Paper Lanterns", artist="Juniper Vale",
                    album="Low Tide Hours", length_us=225_000_000, position_us=83_000_000)


def replace(state, **kw):
    import dataclasses
    return dataclasses.replace(state, **kw)


def parse_markup(tooltip):
    """Pango markup is a GMarkup (XML subset) document fragment."""
    return ET.fromstring(f"<markup>{tooltip}</markup>")


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class FormatTest(unittest.TestCase):
    def test_fmt_time(self):
        self.assertEqual(status.fmt_time(0), "0:00")
        self.assertEqual(status.fmt_time(83_000_000), "1:23")
        self.assertEqual(status.fmt_time(83_999_999), "1:23")
        self.assertEqual(status.fmt_time(225_000_000), "3:45")
        self.assertEqual(status.fmt_time(3_723_000_000), "1:02:03")
        self.assertEqual(status.fmt_time(-5), "0:00")

    def test_escape(self):
        self.assertEqual(status.escape("a & b <c> \"d\" 'e'"),
                         "a &amp; b &lt;c&gt; &quot;d&quot; &apos;e&apos;")
        self.assertEqual(status.escape("line\nbreak\ttab\x00nul\x1b"), "line break tabnul")


class RenderTest(unittest.TestCase):
    def test_playing(self):
        out = status.render(SONG, logged_in=True)
        self.assertEqual(out["text"], PLAY)
        self.assertEqual(out["class"], "playing")
        self.assertEqual(out["alt"], "playing")
        self.assertEqual(out["tooltip"],
                         "<b>Paper Lanterns</b>\nJuniper Vale\nLow Tide Hours\n"
                         '<span font_family="monospace" alpha="70%">1:23 / 3:45</span>')
        parse_markup(out["tooltip"])

    def test_paused(self):
        out = status.render(PAUSED, logged_in=True)
        self.assertEqual((out["text"], out["class"], out["alt"]), (IDLE, "paused", "paused"))
        self.assertTrue(out["tooltip"].endswith(
            '<span font_family="monospace" alpha="70%">Paused · 1:23 / 3:45</span>'))

    def test_song_text_never_in_text(self):
        for st in (SONG, PAUSED):
            self.assertNotIn("Paper", status.render(st, logged_in=True)["text"])

    def test_escaping_hostile_metadata(self):
        st = replace(SONG, title="<b>Rock & Roll</b>", artist="AC/DC & \"Friends\"",
                     album="It's <i>live</i>\nagain")
        out = status.render(st, logged_in=True)
        root = parse_markup(out["tooltip"])
        self.assertEqual(root.find("b").text, "<b>Rock & Roll</b>")
        self.assertIn("&amp;", out["tooltip"])
        self.assertIn("It&apos;s &lt;i&gt;live&lt;/i&gt; again", out["tooltip"])
        self.assertEqual(out["tooltip"].count("\n"), 3)

    def test_real_pango_accepts_markup(self):
        try:
            import gi
            gi.require_version("Pango", "1.0")
            from gi.repository import Pango
        except (ImportError, ValueError):
            self.skipTest("Pango typelib not installed")
        st = replace(PAUSED, title="It's <Rock> & \"Roll\"", album="Tab\there")
        for tooltip in (status.render(st, logged_in=True)["tooltip"],
                        status.render(SONG, logged_in=True)["tooltip"]):
            ok, _attrs, text, _accel = Pango.parse_markup(tooltip, -1, "\0")
            self.assertTrue(ok)
            self.assertNotIn("<", text.replace("<Rock>", ""))
        self.assertIn("It's <Rock> & \"Roll\"", Pango.parse_markup(
            status.render(st, logged_in=True)["tooltip"], -1, "\0")[2])

    def test_missing_fields_are_skipped(self):
        st = replace(SONG, artist="", album="", length_us=0)
        out = status.render(st, logged_in=True)
        self.assertEqual(out["tooltip"],
                         '<b>Paper Lanterns</b>\n<span font_family="monospace" alpha="70%">1:23</span>')

    def test_untitled_track(self):
        st = replace(SONG, title="")
        self.assertTrue(status.render(st, logged_in=True)["tooltip"].startswith("<b>Unknown song</b>"))

    def test_position_clamped(self):
        st = replace(SONG, position_us=999_000_000)
        self.assertIn("3:45 / 3:45", status.render(st, logged_in=True)["tooltip"])
        self.assertIn("2:00 / 3:45", status.render(SONG, logged_in=True, position_us=120_000_000)["tooltip"])

    def test_stopped_is_nothing_playing(self):
        out = status.render(LocalState(status="Stopped"), logged_in=True)
        self.assertEqual((out["text"], out["class"], out["tooltip"]), (IDLE, "paused", "Nothing playing"))
        out = status.render(replace(PAUSED, title="", artist="", album=""), logged_in=True)
        self.assertEqual(out["tooltip"], "Nothing playing")

    def test_off(self):
        out = status.render(LocalState(status="Off"), logged_in=True)
        self.assertEqual((out["text"], out["class"], out["alt"], out["tooltip"]),
                         (IDLE, "off", "off", "Player is not running"))
        self.assertEqual(status.render(None, logged_in=True)["tooltip"], "Player is not running")

    def test_not_logged_in(self):
        for st in (LocalState(status="Off"), LocalState(status="Stopped"), None):
            out = status.render(st, logged_in=False)
            self.assertEqual((out["class"], out["tooltip"]), ("off", "Not logged in"))

    def test_local_song_shown_even_when_not_logged_in(self):
        # spotifyd plays without a Vinyl Bar login (e.g. started from the phone)
        self.assertEqual(status.render(SONG, logged_in=False)["class"], "playing")

    def test_error_text(self):
        out = status.render(None, logged_in=True, error="No connection")
        self.assertEqual((out["class"], out["tooltip"]), ("off", "No connection"))
        out = status.render(None, logged_in=True, error="a < b")
        self.assertEqual(out["tooltip"], "a &lt; b")

    def test_json_line_is_one_line_utf8(self):
        line = status.to_line(status.render(replace(SONG, title="Ünïcødé ☃"), logged_in=True))
        self.assertNotIn("\n", line)
        self.assertIn(PLAY, line)
        self.assertIn("☃", line)
        self.assertEqual(json.loads(line)["alt"], "playing")


class Out(io.StringIO):
    def __init__(self):
        super().__init__()
        self.flushes = 0

    def flush(self):
        self.flushes += 1
        super().flush()

    def lines(self):
        return [json.loads(x) for x in self.getvalue().splitlines()]


class HelperCase(unittest.TestCase):
    def make(self, player=None, logged_in=True, reverse=False, factory=None):
        self.clock = FakeClock()
        self.out = Out()
        self.player = player if player is not None else FakePlayer(SONG)
        self.err = io.StringIO()
        self._r = redirect_stderr(self.err)
        self._r.__enter__()
        self.addCleanup(self._r.__exit__, None, None, None)
        self.login = [logged_in]
        h = status.StatusHelper(factory or (lambda: self.player), self.out, clock=self.clock,
                                logged_in=lambda: self.login[0],
                                settings_loader=lambda: Settings(swipe_reverse=reverse))
        # default: actions run inline, refresh runs at once (no threads, no main loop)
        h.start()
        return h


class HelperOutputTest(HelperCase):
    def test_start_prints_first_line_and_flushes(self):
        self.make()
        lines = self.out.lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["class"], "playing")
        self.assertGreaterEqual(self.out.flushes, 1)

    def test_same_state_is_not_printed_twice(self):
        h = self.make()
        h.refresh()
        self.player.emit()
        self.assertEqual(len(self.out.lines()), 1)

    def test_player_event_prints_new_line(self):
        self.make()
        self.player.set_state(PAUSED)
        self.player.set_state(LocalState(status="Off"))
        self.assertEqual([x["class"] for x in self.out.lines()], ["playing", "paused", "off"])

    def test_spotifyd_restart_and_name_change(self):
        self.make()
        self.player.set_state(LocalState(status="Off"))        # spotifyd stops
        self.player.set_state(LocalState(status="Stopped"))    # back, idle, no MPRIS yet
        self.player.set_state(SONG)                            # MPRIS name appears
        self.assertEqual([x["tooltip"].split("\n")[0] for x in self.out.lines()],
                         ["<b>Paper Lanterns</b>", "Player is not running", "Nothing playing",
                          "<b>Paper Lanterns</b>"])

    def test_state_errors_do_not_kill_helper(self):
        self.make()
        self.player.fail["state"] = RuntimeError("org.freedesktop.DBus.Error.ServiceUnknown")
        self.player.emit()
        self.player.fail["state"] = errors.NoConnection()
        self.player.emit()
        self.player.fail["state"] = errors.PlayerNotRunning()
        self.player.emit()
        del self.player.fail["state"]
        self.player.emit()
        self.assertEqual([x["tooltip"].split("\n")[0] for x in self.out.lines()],
                         ["<b>Paper Lanterns</b>", "Player is not running", "No connection",
                          "Player is not running", "<b>Paper Lanterns</b>"])
        self.assertIn("ServiceUnknown", self.err.getvalue())

    def test_not_logged_in_error(self):
        self.make()
        self.player.fail["state"] = errors.NotLoggedIn()
        self.player.emit()
        self.assertEqual(self.out.lines()[-1]["tooltip"], "Not logged in")

    def test_player_factory_failure_then_recovery(self):
        calls = {"n": 0}
        player = FakePlayer(SONG)

        def factory():
            calls["n"] += 1
            if calls["n"] < 3:
                raise ImportError("no player module")
            return player

        self.player = player
        h = self.make(player=player, factory=factory)
        self.assertEqual(self.out.lines()[-1]["tooltip"], "Player is not running")
        h.housekeeping()
        h.housekeeping()
        self.assertEqual(self.out.lines()[-1]["class"], "playing")
        player.set_state(PAUSED)  # subscribed after recovery
        self.assertEqual(self.out.lines()[-1]["class"], "paused")

    def test_subscribe_failure_is_retried(self):
        p = FakePlayer(SONG)
        p.fail["subscribe"] = RuntimeError("no session bus")
        h = self.make(player=p)
        self.assertFalse(h.subscribed)
        del p.fail["subscribe"]
        h.housekeeping()
        self.assertTrue(h.subscribed)
        p.set_state(PAUSED)
        self.assertEqual(self.out.lines()[-1]["class"], "paused")

    def test_login_change_is_picked_up_by_housekeeping(self):
        h = self.make(player=FakePlayer(), logged_in=False)
        self.assertEqual(self.out.lines()[-1]["tooltip"], "Not logged in")
        self.login[0] = True
        h.housekeeping()
        self.assertEqual(self.out.lines()[-1]["tooltip"], "Player is not running")

    def test_broken_pipe_marks_closed(self):
        h = self.make()

        class Broken(io.StringIO):
            def write(self, s):
                raise BrokenPipeError

        closed = []
        h.out = Broken()
        h.on_closed = lambda: closed.append(True)
        self.player.set_state(PAUSED)
        self.assertEqual(closed, [True])
        self.assertTrue(h.closed)


class TickTest(HelperCase):
    def test_tick_moves_time_while_playing(self):
        h = self.make()
        self.clock.advance(1.0)
        h.tick()
        self.clock.advance(1.0)
        h.tick()
        times = [x["tooltip"].rsplit(">", 2)[-2].split("<")[0] for x in self.out.lines()]
        self.assertEqual(times, ["1:23 / 3:45", "1:24 / 3:45", "1:25 / 3:45"])

    def test_tick_does_nothing_when_paused(self):
        h = self.make(player=FakePlayer(PAUSED))
        self.assertIsNone(h.tick())
        self.clock.advance(5)
        self.assertIsNone(h.tick())
        self.assertEqual(len(self.out.lines()), 1)
        self.assertFalse(h.wants_tick())

    def test_tick_delay_aligns_to_next_second_and_is_bounded(self):
        h = self.make(player=FakePlayer(replace(SONG, position_us=83_400_000)))
        self.assertTrue(h.wants_tick())
        delay = h.tick()
        self.assertAlmostEqual(delay, 0.62, places=2)
        for _ in range(50):
            self.clock.advance(delay)
            delay = h.tick()
            self.assertGreaterEqual(delay, status.MIN_TICK_S)
            self.assertLessEqual(delay, 1.0 + status.TICK_SLACK_S)

    def test_at_most_one_line_per_second(self):
        h = self.make()
        for _ in range(100):  # ticks every 0.1 s for 10 s
            self.clock.advance(0.1)
            h.tick()
        self.assertLessEqual(len(self.out.lines()), 11 + 1)

    def test_resync_reads_player_again(self):
        h = self.make()
        reads = []
        orig = self.player.state
        self.player.state = lambda: (reads.append(1), orig())[1]
        for _ in range(status.RESYNC_S * 2):
            self.clock.advance(1.0)
            h.tick()
        self.assertEqual(len(reads), 2)  # one read per RESYNC_S seconds, not per tick

    def test_resync_catches_seek(self):
        h = self.make()
        self.player.set_state(replace(SONG, position_us=10_000_000), notify=False)
        for _ in range(status.RESYNC_S):
            self.clock.advance(1.0)
            h.tick()
        self.assertIn("0:10 / 3:45", self.out.lines()[-1]["tooltip"])

    def test_position_stops_at_track_end(self):
        h = self.make(player=FakePlayer(replace(SONG, position_us=224_000_000)))
        for _ in range(3):
            self.clock.advance(1.0)
            h.tick()
        self.assertIn("3:45 / 3:45", self.out.lines()[-1]["tooltip"])


class CommandTest(HelperCase):
    def test_rapid_touchpad_burst_gives_one_track_change(self):
        h = self.make()
        for _ in range(40):  # 40 scroll events in 300 ms
            h.handle_command("next")
            self.clock.advance(0.3 / 40)
        self.assertEqual(self.player.count("next"), 1)
        self.assertEqual(self.player.count("previous"), 0)

    def test_mixed_burst_with_vertical_drift(self):
        h = self.make()
        for i in range(40):
            h.handle_command("next" if i % 4 else "vol-up")
            self.clock.advance(0.3 / 40)
        # first event was vol-up (accepted), then next locks volume for 0.5 s
        self.assertEqual(self.player.calls, [("volume_step", 5), ("next",)])

    def test_next_allowed_again_after_one_second(self):
        h = self.make()
        h.handle_command("next")
        self.clock.advance(0.99)
        h.handle_command("next")
        self.clock.advance(0.01)
        h.handle_command("prev")
        self.assertEqual(self.player.calls, [("next",), ("previous",)])

    def test_volume_steps_and_guard(self):
        h = self.make()
        h.handle_command("vol-up")
        h.handle_command("vol-up")
        h.handle_command("prev")
        self.clock.advance(0.49)
        h.handle_command("vol-down")
        self.clock.advance(0.01)
        h.handle_command("vol-down")
        self.assertEqual(self.player.calls,
                         [("volume_step", 5), ("volume_step", 5), ("previous",), ("volume_step", -5)])

    def test_swipe_reverse(self):
        h = self.make(reverse=True)
        h.handle_command("next")
        self.clock.advance(1.0)
        h.handle_command("prev")
        self.assertEqual(self.player.calls, [("previous",), ("next",)])

    def test_play_pause_and_toggle(self):
        h = self.make()
        h.handle_command("play-pause")
        h.handle_command("toggle")
        self.assertEqual(self.player.calls, [("play_pause",), ("play_pause",)])
        self.assertEqual([x["class"] for x in self.out.lines()], ["playing", "paused", "playing"])

    def test_debug_log_for_tuning(self):
        h = self.make()
        h.debug = True
        h.handle_command("next")
        self.clock.advance(0.25)
        h.handle_command("next")
        self.assertIn("vinyl-bar status: next accepted", self.err.getvalue())
        self.assertIn("vinyl-bar status: next ignored", self.err.getvalue())

    def test_no_debug_log_by_default(self):
        h = self.make()
        h.handle_command("next")
        self.assertEqual(self.err.getvalue(), "")

    def test_unknown_words_ignored(self):
        h = self.make()
        self.assertFalse(h.handle_command("rm -rf"))
        self.assertFalse(h.handle_command(""))
        self.assertEqual(self.player.calls, [])

    def test_action_error_does_not_kill_helper(self):
        h = self.make()
        self.player.fail["next"] = errors.NoConnection()
        h.handle_command("next")
        self.assertIn("No connection", self.err.getvalue())
        h.handle_command("vol-up")
        self.clock.advance(0.5)
        h.handle_command("vol-up")
        self.assertEqual(self.player.count("volume_step"), 1)

    def test_command_without_player(self):
        def factory():
            raise ImportError("x")
        h = self.make(factory=factory)
        h.handle_command("next")  # no crash
        self.assertIn("Player is not running", self.err.getvalue())


class GestureCommandTest(HelperCase):
    """g-next / g-prev / g-vol from the native Waybar module: one message per
    recognized gesture, so the helper does not debounce them."""

    def test_two_quick_swipes_give_two_song_changes(self):
        h = self.make()
        self.assertTrue(h.handle_command("g-next"))
        self.clock.advance(0.4)
        self.assertTrue(h.handle_command("g-next"))
        self.clock.advance(0.1)
        self.assertTrue(h.handle_command("g-prev"))
        self.assertEqual(self.player.calls, [("next",), ("next",), ("previous",)])

    def test_volume_right_after_a_song_change(self):
        h = self.make()
        h.handle_command("g-next")
        h.handle_command("g-vol +10")
        h.handle_command("g-vol -5")
        self.assertEqual(self.player.calls, [("next",), ("volume_step", 10), ("volume_step", -5)])

    def test_panel_swipe_reverse_setting_applies(self):
        h = self.make(reverse=True)
        h.handle_command("g-next")
        h.handle_command("g-prev")
        h.handle_command("g-vol +5")
        self.assertEqual(self.player.calls, [("previous",), ("next",), ("volume_step", 5)])

    def test_old_words_keep_their_debounce(self):
        h = self.make()
        h.handle_command("g-next")
        self.clock.advance(0.5)
        self.assertFalse(h.handle_command("next"))
        self.assertEqual(self.player.calls, [("next",)])

    def test_bad_messages_ignored(self):
        h = self.make()
        for bad in ("g-vol", "g-vol 500", "g-vol x", "g-next now", "g-vol +5 +5"):
            self.assertFalse(h.handle_command(bad), bad)
        self.assertEqual(self.player.calls, [])

    def test_debug_log(self):
        h = self.make()
        h.debug = True
        h.handle_command("g-vol -10")
        self.assertIn("vinyl-bar status: g-vol -10 accepted", self.err.getvalue())

    def test_worker_merges_gesture_volume_steps(self):
        act = status.ctl.action_for
        merged = status.ActionWorker.merge([act("g-vol", arg=5), act("g-vol", arg=10),
                                            act("g-next"), act("g-vol", arg=-5)])
        self.assertEqual(merged, [("volume_step", 15), ("next",), ("volume_step", -5)])


class WorkerTest(unittest.TestCase):
    def test_worker_runs_in_order_and_merges_volume(self):
        p = FakePlayer(SONG)
        gate = threading.Event()
        done = []
        w = status.ActionWorker(lambda action: (gate.wait(2), status.ctl.perform(p, action)),
                                on_done=lambda: done.append(1))
        w.submit(("next",))
        for _ in range(4):
            w.submit(("volume_step", 5))
        w.submit(("volume_step", -5))
        w.submit(("play_pause",))
        gate.set()
        self.assertTrue(w.wait_idle(3))
        w.stop()
        self.assertEqual(p.calls, [("next",), ("volume_step", 15), ("play_pause",)])
        self.assertTrue(done)

    def test_worker_survives_errors(self):
        p = FakePlayer(SONG)
        p.fail["next"] = RuntimeError("boom")
        err = io.StringIO()
        with redirect_stderr(err):
            w = status.ActionWorker(lambda a: status.ctl.perform(p, a))
            w.submit(("next",))
            w.submit(("previous",))
            self.assertTrue(w.wait_idle(3))
            w.stop()
        self.assertEqual(p.calls, [("next",), ("previous",)])
        self.assertIn("boom", err.getvalue())


class SocketCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="vb", dir="/tmp")
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "vinyl-bar.sock"
        self.err = io.StringIO()
        self._r = redirect_stderr(self.err)
        self._r.__enter__()

    def tearDown(self):
        self._r.__exit__(None, None, None)
        self._tmp.cleanup()


class ControlServerTest(SocketCase):
    def test_regular_file_is_not_stale_socket(self):
        self.path.write_text("keep this")
        s = status.ControlServer(self.path)
        self.addCleanup(s.close)
        self.assertFalse(s.acquire())
        self.assertEqual(self.path.read_text(), "keep this")

    def test_live_socket_without_our_lock_is_not_unlinked(self):
        other = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        other.bind(str(self.path))
        self.addCleanup(other.close)
        inode = self.path.stat().st_ino
        s = status.ControlServer(self.path)
        self.addCleanup(s.close)
        self.assertFalse(s.acquire())
        self.assertEqual(self.path.stat().st_ino, inode)

    def test_symlink_lock_is_rejected(self):
        target = self.dir / "target"
        target.write_text("keep")
        self.path.with_name(self.path.name + ".lock").symlink_to(target)
        s = status.ControlServer(self.path)
        self.addCleanup(s.close)
        self.assertFalse(s.acquire())

    def test_shared_runtime_dir_is_rejected_without_chmod(self):
        self.dir.chmod(0o777)
        s = status.ControlServer(self.path)
        self.addCleanup(s.close)
        self.assertFalse(s.acquire())
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o777)

    def test_bind_mode_and_receive(self):
        s = status.ControlServer(self.path)
        self.assertTrue(s.acquire())
        self.addCleanup(s.close)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertTrue(stat.S_ISSOCK(os.stat(self.path).st_mode))
        from vinyl_bar import ctl
        for word in ("next", "vol-up", "garbage", "play-pause"):
            self.assertTrue(ctl.send(word, self.path))
        self.assertEqual(s.recv_commands(), ["next", "vol-up", "play-pause"])
        self.assertEqual(s.recv_commands(), [])
        for msg in ("g-next", "g-vol +10", "g-vol 9999", "g-prev"):
            self.assertTrue(ctl.send(msg, self.path))
        self.assertEqual(s.recv_commands(), ["g-next", "g-vol +10", "g-prev"])

    def test_stale_socket_is_replaced(self):
        old = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        old.bind(str(self.path))
        old.close()
        s = status.ControlServer(self.path)
        self.assertTrue(s.acquire())
        self.addCleanup(s.close)
        from vinyl_bar import ctl
        self.assertTrue(ctl.send("next", self.path))
        self.assertEqual(s.recv_commands(), ["next"])

    def test_single_owner_and_takeover(self):
        a = status.ControlServer(self.path)
        b = status.ControlServer(self.path)
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())
        self.assertTrue(self.path.exists())  # b did not remove a's socket
        a.close()
        self.assertFalse(self.path.exists())
        self.assertTrue(b.acquire())
        b.close()

    def test_close_keeps_someone_elses_socket(self):
        a = status.ControlServer(self.path)
        self.assertTrue(a.acquire())
        os.unlink(self.path)
        other = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        other.bind(str(self.path))
        self.addCleanup(other.close)
        a.close()
        self.assertTrue(self.path.exists())

    def test_creates_missing_dir_private(self):
        path = self.dir / "sub" / "vinyl-bar.sock"
        s = status.ControlServer(path)
        self.assertTrue(s.acquire())
        s.close()
        self.assertEqual(stat.S_IMODE(os.stat(path.parent).st_mode), 0o700)

    def test_path_too_long_fails_soft(self):
        s = status.ControlServer(self.dir / ("x" * 120) / "s.sock")
        self.assertFalse(s.acquire())
        s.close()

    def test_umask_restored(self):
        before = os.umask(0o022)
        os.umask(before)
        s = status.ControlServer(self.path)
        s.acquire()
        s.close()
        after = os.umask(before)
        self.assertEqual(after, before)


class ProcessTest(SocketCase):
    """Runs `python -m vinyl_bar.status` with the fake player and a real GLib loop."""

    def start(self, extra_env=None):
        env = dict(os.environ, XDG_RUNTIME_DIR=str(self.dir), XDG_CONFIG_HOME=str(self.dir / "cfg"),
                   XDG_CACHE_HOME=str(self.dir / "cache"), VINYL_BAR_FAKE="1",
                   PYTHONPATH=str(ROOT))
        env.update(extra_env or {})
        proc = subprocess.Popen([sys.executable, "-m", "vinyl_bar.status"], cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8")
        def cleanup():
            if proc.poll() is None:
                proc.kill()
            proc.wait(10)
            for f in (proc.stdout, proc.stderr):
                f.close()
        self.addCleanup(cleanup)
        return proc

    def read_line(self, proc, timeout=10):
        result = []
        t = threading.Thread(target=lambda: result.append(proc.stdout.readline()))
        t.start()
        t.join(timeout)
        self.assertTrue(result and result[0], "no output from helper")
        return json.loads(result[0])

    def wait_socket(self, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.path.exists():
                return
            time.sleep(0.02)
        self.fail("socket not created")

    def test_end_to_end(self):
        proc = self.start()
        first = self.read_line(proc)
        self.assertEqual(first["class"], "playing")
        self.assertEqual(first["text"], PLAY)
        self.assertEqual(first["tooltip"].split("\n")[0], "<b>Paper Lanterns</b>")
        self.wait_socket()
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        # the tooltip clock moves while playing
        second = self.read_line(proc, timeout=3)
        self.assertEqual(second["class"], "playing")
        self.assertNotEqual(first["tooltip"], second["tooltip"])
        # ctl in a separate process reaches the helper
        r = subprocess.run([sys.executable, "-m", "vinyl_bar.ctl", "play-pause"], cwd=ROOT,
                           env=dict(os.environ, XDG_RUNTIME_DIR=str(self.dir)), timeout=10)
        self.assertEqual(r.returncode, 0)
        for _ in range(5):
            line = self.read_line(proc)
            if line["class"] == "paused":
                break
        self.assertEqual(line["class"], "paused")
        self.assertIn("Paused · ", line["tooltip"])
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(10), 0)
        self.assertFalse(self.path.exists())

    def test_second_instance_prints_but_does_not_own_socket(self):
        a = self.start()
        self.read_line(a)
        self.wait_socket()
        b = self.start()
        self.assertEqual(self.read_line(b)["class"], "playing")
        a.send_signal(signal.SIGTERM)
        self.assertEqual(a.wait(10), 0)
        # b takes over within its housekeeping interval
        end = time.monotonic() + status.HOUSEKEEPING_S + 5
        while time.monotonic() < end and not self.path.exists():
            time.sleep(0.1)
        self.assertTrue(self.path.exists())
        b.send_signal(signal.SIGTERM)
        self.assertEqual(b.wait(10), 0)

    def test_exits_when_waybar_goes_away(self):
        proc = self.start({"VINYL_BAR_FAKE_STATE": "paused"})  # paused: nothing to print
        self.assertEqual(self.read_line(proc)["class"], "paused")
        proc.stdout.close()
        self.assertEqual(proc.wait(10), 0)


class ContribTest(unittest.TestCase):
    """The shipped Waybar, CSS and Hyprland snippets."""

    def test_waybar_module(self):
        import re
        text = (ROOT / "contrib/waybar/vinyl-bar.jsonc").read_text()
        conf = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
        mod = conf["custom/vinyl"]
        self.assertEqual(mod, {
            "exec": "vinyl-bar status",
            "return-type": "json",
            "restart-interval": 5,
            "format": "{}",
            "escape": False,
            "tooltip": True,
            "exec-on-event": False,
            "on-click": "vinyl-bar toggle",
            "on-click-right": "vinyl-bar ctl play-pause",
            "on-scroll-left": "vinyl-bar ctl prev",
            "on-scroll-right": "vinyl-bar ctl next",
            "on-scroll-up": "vinyl-bar ctl vol-up",
            "on-scroll-down": "vinyl-bar ctl vol-down",
            "smooth-scrolling-threshold": 5,
        })
        from vinyl_bar import ctl
        for key, cmd in mod.items():
            if key.startswith("on-") and " ctl " in cmd:
                self.assertIn(cmd.split()[-1], ctl.COMMANDS)

    def test_native_waybar_module(self):
        import re
        text = (ROOT / "contrib/waybar/vinyl-bar.jsonc").read_text()
        conf = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
        self.assertEqual(list(conf), ["cffi/vinyl", "custom/vinyl"])  # native first
        mod = conf["cffi/vinyl"]
        self.assertEqual(mod["module_path"], "/usr/lib/vinyl-bar/vinyl_bar_waybar.so")
        self.assertTrue(mod["tooltip"])
        # every key the snippet documents is one native/module.c reads
        module_c = (ROOT / "native/module.c").read_text()
        for key in re.findall(r'^\s*// "([a-z-]+)":', text, flags=re.M):
            self.assertIn(f'strcmp(key, "{key}")', module_c, key)
        # no on-* keys: the module handles clicks and scrolls itself
        self.assertFalse([k for k in mod if k.startswith("on-")])

    def test_native_install_path_matches_packaging(self):
        meson = (ROOT / "native/meson.build").read_text()
        self.assertIn("name_prefix: ''", meson)
        self.assertIn("shared_library('vinyl_bar_waybar'", meson)
        makefile = (ROOT / "Makefile").read_text()
        self.assertIn("LIBDIR = $(DESTDIR)$(PREFIX)/lib/vinyl-bar", makefile)
        self.assertIn("MODULE = vinyl_bar_waybar.so", makefile)

    def test_css_colours(self):
        import re
        css = (ROOT / "contrib/waybar/vinyl-bar.css").read_text()
        body = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        rules = dict((sel.strip(), decl.strip()) for sel, decl in re.findall(r"([^{}]+)\{([^}]*)\}", body))
        for name in ("#vinyl", "#custom-vinyl"):
            sel = f"{name}.playing,\n{name}.paused,\n{name}.off"
            self.assertEqual(rules[sel], "color: #FFFFFF;")  # white in every state (owner's choice)

    def test_hyprland_gesture(self):
        import shutil
        lua = shutil.which("lua5.4") or shutil.which("lua")
        if not lua:
            self.skipTest("lua not installed")
        stub = (
            'local out = {}\n'
            'hl = { exec_cmd = function(c) table.insert(out, "exec " .. c) end,\n'
            '       gesture = function(g)\n'
            '         table.insert(out, string.format("gesture %d %s %s %s", g.fingers, g.direction,\n'
            '           tostring(g.mods), type(g.action)))\n'
            '         g.action()\n'
            '       end }\n'
            f'dofile("{ROOT / "contrib/hyprland/vinyl-bar.lua"}")\n'
            'print(table.concat(out, "\\n"))\n')
        r = subprocess.run([lua, "-"], input=stub, capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "gesture 4 left nil function", "exec vinyl-bar ctl prev",
            "gesture 4 right nil function", "exec vinyl-bar ctl next"])


if __name__ == "__main__":
    unittest.main()
