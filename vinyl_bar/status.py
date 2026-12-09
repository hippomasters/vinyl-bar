"""`vinyl-bar status`: the long-running Waybar helper.

Waybar starts this once per bar (`exec`, `return-type: json`). It prints one
JSON line each time the bar icon or tooltip changes, and it listens on
paths.control_socket() for one-word commands from `vinyl-bar ctl`.

- Event driven: player.subscribe() wakes it on MPRIS / D-Bus name changes.
- While playing, the tooltip time is updated once per second from the last
  known position, and the player is read again every RESYNC_S seconds (this
  catches seeks, which send no PropertiesChanged).
- Every HOUSEKEEPING_S seconds it retries a missing player, subscription or
  control socket, and checks whether the login changed. A full re-read
  happens every REFRESH_EVERY_S seconds as a safety net.
- Only one helper owns the control socket (flock on "<socket>.lock"). With
  two monitors Waybar starts two helpers: the second one only prints, and
  takes over the socket if the first one exits.
- Player actions run on one worker thread, so a slow call never delays the
  socket or the bar. Debounce times are taken when a command arrives.
"""

from __future__ import annotations

import json
import os
import stat
import queue
import socket
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from vinyl_bar import ctl, errors, paths
from vinyl_bar.models import LocalState
from vinyl_bar.private_fs import check_runtime_dir, open_private_file

GLYPH_PLAYING = "\U000F099A"  # md-record_player
GLYPH_IDLE = "\U000F0960"     # md-disc_player (paused, stopped, off)

TIME_SPAN = '<span font_family="monospace" alpha="70%">{}</span>'

RESYNC_S = 5            # re-read the player this often while playing
MIN_TICK_S = 0.25       # never tick faster than this
TICK_SLACK_S = 0.02     # land just after the second changes
HOUSEKEEPING_S = 5
REFRESH_EVERY_S = 30
LOG_REPEAT_S = 60       # same stderr message at most once a minute

_STRIP = {c: None for c in range(32)} | {0x7F: None}
_STRIP.update({ord("\n"): " ", ord("\r"): " ", ord("\t"): " "})


def escape(text: str) -> str:
    """Escape for Pango markup and keep it on one line."""
    text = str(text).translate(_STRIP)
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def fmt_time(us: int) -> str:
    s = max(0, int(us)) // 1_000_000
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _out(cls: str, tooltip: str) -> dict:
    glyph = GLYPH_PLAYING if cls == "playing" else GLYPH_IDLE
    return {"text": glyph, "alt": cls, "class": cls, "tooltip": tooltip}


def has_track(state: LocalState | None) -> bool:
    return (state is not None and state.status in ("Playing", "Paused")
            and bool(state.title or state.artist or state.album))


def render(state: LocalState | None, logged_in: bool, error: str | None = None,
           position_us: int | None = None) -> dict:
    """Waybar JSON for one state. Song text only ever goes in the tooltip."""
    if has_track(state):
        playing = state.status == "Playing"
        lines = [f"<b>{escape(state.title or 'Unknown song')}</b>"]
        lines += [escape(x) for x in (state.artist, state.album) if x]
        pos = state.position_us if position_us is None else position_us
        if state.length_us > 0:
            pos = min(pos, state.length_us)
            clock = f"{fmt_time(pos)} / {fmt_time(state.length_us)}"
        else:
            clock = fmt_time(pos)
        if not playing:
            clock = "Paused · " + clock
        lines.append(TIME_SPAN.format(clock))
        return _out("playing" if playing else "paused", "\n".join(lines))
    if error:
        return _out("off", escape(error))
    if not logged_in:
        return _out("off", "Not logged in")
    if state is None or state.status == "Off":
        return _out("off", "Player is not running")
    return _out("paused", "Nothing playing")


def to_line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False)


class Log:
    """stderr lines for the Waybar log, without flooding it."""

    def __init__(self):
        self._seen: dict[str, float] = {}

    def __call__(self, msg: str) -> None:
        now = time.monotonic()
        last = self._seen.get(msg)
        if last is not None and now - last < LOG_REPEAT_S:
            return
        self._seen[msg] = now
        try:
            print(f"vinyl-bar status: {msg}", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass


def _credentials_exist() -> bool:
    return paths.credentials_file().exists()


def _load_settings():
    from vinyl_bar import settings
    return settings.load()


class StatusHelper:
    """All helper logic, without a main loop. The GLib glue is in run()."""

    def __init__(self, player_factory: Callable, out, *, clock: Callable[[], float] = time.monotonic,
                 logged_in: Callable[[], bool] = _credentials_exist,
                 settings_loader: Callable = _load_settings,
                 run_action: Callable[[tuple], None] | None = None,
                 watchdog_factory: Callable | None = None):
        self.player_factory = player_factory
        # Builds the player watchdog thread (vinyl_bar/watchdog.py); run()
        # starts it only in the helper that owns the control socket.
        self.watchdog_factory = watchdog_factory
        self._watchdog = None
        self.out = out
        self.clock = clock
        self.logged_in = logged_in
        self.settings_loader = settings_loader
        self.run_action = run_action or self.perform_action
        self.request_refresh: Callable = self.refresh  # run() swaps in an idle-coalescing one
        self.on_closed: Callable[[], None] = lambda: None
        self.log = Log()
        self.debug = os.environ.get("VINYL_BAR_DEBUG") == "1"
        self.debouncer = ctl.Debouncer()
        self.player = None
        self.subscribed = False
        self.closed = False
        self._state: LocalState | None = None
        self._state_at = 0.0
        self._logged = True
        self._last_line: str | None = None
        self._last_full_refresh = clock()

    # --- player -------------------------------------------------------
    def start(self) -> None:
        self._ensure_player()
        self.refresh()

    def _ensure_player(self) -> bool:
        if self.player is None:
            try:
                self.player = self.player_factory()
            except Exception as exc:  # noqa: BLE001 - keep running, retry later
                self.log(f"cannot load the player: {exc}")
                return False
        if not self.subscribed:
            try:
                self.player.subscribe(self._on_player_event)
                self.subscribed = True
            except Exception as exc:  # noqa: BLE001
                self.log(f"cannot watch the player: {exc}")
        return True

    def _on_player_event(self, *args) -> None:
        self.request_refresh()

    def refresh(self, *args) -> bool:
        """Read the player and print if anything changed. False for GLib."""
        logged = bool(self.logged_in())
        state, error = None, None
        if self.player is not None:
            try:
                state = self.player.state()
            except errors.NotLoggedIn:
                logged = False
            except errors.PlayerNotRunning:
                pass
            except errors.VinylBarError as exc:
                error = exc.user_message
            except Exception as exc:  # noqa: BLE001 - D-Bus errors and the like
                self.log(f"cannot read the player: {exc}")
        self._logged = logged
        self._state, self._state_at = state, self.clock()
        self._last_full_refresh = self._state_at
        self.emit(render(state, logged, error))
        return False

    def housekeeping(self) -> bool:
        """Slow safety net. True so GLib keeps the timer."""
        if self.player is None or not self.subscribed:
            if self._ensure_player():
                self.refresh()
            return True
        if bool(self.logged_in()) != self._logged:
            self.refresh()
        elif self.clock() - self._last_full_refresh >= REFRESH_EVERY_S:
            self.refresh()
        return True

    # --- output -------------------------------------------------------
    def emit(self, obj: dict) -> None:
        if self.closed:
            return
        line = to_line(obj)
        if line == self._last_line:
            return
        try:
            self.out.write(line + "\n")
            self.out.flush()
        except (BrokenPipeError, ValueError, OSError):
            self.closed = True  # Waybar is gone
            self.on_closed()
            return
        self._last_line = line

    # --- tooltip clock --------------------------------------------------
    def wants_tick(self) -> bool:
        return self._state is not None and self._state.status == "Playing" and has_track(self._state)

    def _position(self, now: float) -> int:
        st = self._state
        pos = st.position_us + int((now - self._state_at) * 1_000_000)
        return min(pos, st.length_us) if st.length_us > 0 else pos

    def _delay(self, pos: int) -> float:
        st = self._state
        if st.length_us > 0 and pos >= st.length_us:
            return 1.0
        return max(MIN_TICK_S, 1.0 - (pos % 1_000_000) / 1_000_000 + TICK_SLACK_S)

    def next_tick_delay(self) -> float | None:
        if not self.wants_tick():
            return None
        return self._delay(self._position(self.clock()))

    def tick(self) -> float | None:
        """Update the time in the tooltip. Returns seconds to the next tick."""
        if not self.wants_tick():
            return None
        now = self.clock()
        if now - self._state_at >= RESYNC_S - 1e-6:
            self.refresh()
            if not self.wants_tick():
                return None
        else:
            self.emit(render(self._state, self._logged, position_us=self._position(now)))
        return self._delay(self._position(self.clock()))

    # --- player watchdog ------------------------------------------------
    def start_watchdog(self) -> None:
        """Start the watchdog once. Only the control socket owner calls this,
        so two bars (two helpers) never restart the player twice."""
        if self._watchdog is not None or self.watchdog_factory is None:
            return
        try:
            thread = self.watchdog_factory()
            if thread is not None:
                thread.start()
        except Exception as exc:  # noqa: BLE001 - the bar must work without it
            self.log(f"cannot start the player watchdog: {exc}")
            return
        self._watchdog = thread

    def stop_watchdog(self) -> None:
        thread, self._watchdog = self._watchdog, None
        if thread is not None:
            thread.stop()

    def request_watchdog_check(self) -> None:
        """Check the player connection now (thread-safe). The watchdog still
        keeps its own 30 s floor and API back-off."""
        thread = self._watchdog
        if thread is not None:
            thread.request_check()

    # --- commands -------------------------------------------------------
    def handle_command(self, message: str) -> bool:
        """One socket message: an old `ctl` word or a gesture word with its
        argument (see ctl.parse_message)."""
        parsed = ctl.parse_message(message)
        if parsed is None:
            return False
        word, arg = parsed
        if word == ctl.WATCHDOG_CHECK:  # from the panel; not a player action
            self.request_watchdog_check()
            return True
        now = self.clock()
        accepted = self.debouncer.accept(word, now)
        if self.debug:  # VINYL_BAR_DEBUG=1: timing of every command
            print(f"vinyl-bar status: {message} {'accepted' if accepted else 'ignored'} at {now:.3f}",
                  file=sys.stderr, flush=True)
        if not accepted:
            return False
        try:
            reverse = bool(self.settings_loader().swipe_reverse)
        except Exception:  # noqa: BLE001 - a bad settings file must not stop controls
            reverse = False
        self.run_action(ctl.action_for(word, reverse, arg))
        return True

    def perform_action(self, action: tuple) -> None:
        """Runs on the worker thread in run(); inline in tests."""
        player = self.player
        if player is None:
            self.log("Player is not running")
            return
        try:
            ctl.perform(player, action)
        except errors.DeviceNotFound as exc:
            # The player may be running but disconnected from Spotify.
            self.log(f"{action[0]}: {exc.user_message}")
            self.request_watchdog_check()
        except errors.VinylBarError as exc:
            self.log(f"{action[0]}: {exc.user_message}")
        except Exception as exc:  # noqa: BLE001
            self.log(f"{action[0]}: {exc}")


class ActionWorker:
    """One thread that runs player actions in order. Queued volume steps are
    added together into one call (fewer D-Bus / Web API calls)."""

    def __init__(self, perform: Callable[[tuple], None], on_done: Callable[[], None] | None = None):
        self._perform = perform
        self._on_done = on_done or (lambda: None)
        self._queue: queue.Queue = queue.Queue()
        self._idle = threading.Condition()
        self._busy = 0
        self._thread = threading.Thread(target=self._loop, name="vinyl-bar-actions", daemon=True)
        self._thread.start()

    def submit(self, action: tuple) -> None:
        with self._idle:
            self._busy += 1
        self._queue.put(action)

    def stop(self, timeout: float = 2.0) -> None:
        self._queue.put(None)
        self._thread.join(timeout)

    def wait_idle(self, timeout: float) -> bool:
        with self._idle:
            return self._idle.wait_for(lambda: self._busy == 0, timeout)

    @staticmethod
    def merge(batch: list[tuple]) -> list[tuple]:
        merged: list[tuple] = []
        for action in batch:
            if action[0] == "volume_step" and merged and merged[-1][0] == "volume_step":
                merged[-1] = ("volume_step", merged[-1][1] + action[1])
            else:
                merged.append(action)
        return [a for a in merged if not (a[0] == "volume_step" and a[1] == 0)]

    def _loop(self) -> None:
        stop = False
        while not stop:
            batch = [self._queue.get()]
            while True:
                try:
                    batch.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            if None in batch:
                stop = True
                batch = batch[:batch.index(None)]
            for action in self.merge(batch):
                try:
                    self._perform(action)
                except Exception as exc:  # noqa: BLE001 - the worker must not die
                    print(f"vinyl-bar status: {action[0]}: {exc}", file=sys.stderr, flush=True)
            if batch:
                try:
                    self._on_done()
                except Exception:  # noqa: BLE001
                    pass
            with self._idle:
                self._busy -= len(batch)
                self._idle.notify_all()


class ControlServer:
    """The helper end of the control socket (UNIX datagram, mode 0600)."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path or paths.control_socket())
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.sock: socket.socket | None = None
        self._lock_fd: int | None = None
        self._inode: int | None = None

    def fileno(self) -> int:
        return self.sock.fileno()

    def acquire(self) -> bool:
        """Become the one socket owner. False if another helper owns it."""
        if self.sock is not None:
            return True
        import fcntl
        try:
            check_runtime_dir(self.path.parent)
            fd = open_private_file(self.lock_path, os.O_RDWR | os.O_CREAT)
        except OSError as exc:
            print(f"vinyl-bar status: control socket: {exc}", file=sys.stderr, flush=True)
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC | socket.SOCK_NONBLOCK)
        try:
            try:
                info = self.path.lstat()
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                    raise PermissionError("Refusing to remove a non-owned socket")
                # A socket can be live even if its server did not use our lock
                # (older helper or a different program). Only ECONNREFUSED is
                # evidence that this owned socket is stale.
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as probe:
                    try:
                        probe.connect(str(self.path))
                    except ConnectionRefusedError:
                        pass
                    else:
                        raise FileExistsError("Control socket already has a listener")
                self.path.unlink()
            except FileNotFoundError:
                pass
            old = os.umask(0o177)
            try:
                sock.bind(str(self.path))
            finally:
                os.umask(old)
            os.chmod(self.path, 0o600)
            self._inode = os.stat(self.path).st_ino
        except OSError as exc:
            sock.close()
            os.close(fd)
            print(f"vinyl-bar status: control socket: {exc}", file=sys.stderr, flush=True)
            return False
        self.sock, self._lock_fd = sock, fd
        return True

    def recv_commands(self) -> list[str]:
        words = []
        if self.sock is None:
            return words
        while True:
            try:
                data = self.sock.recv(64)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                break
            word = data.decode("ascii", "replace").strip()
            if ctl.parse_message(word) is not None:
                words.append(word)
        return words

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None
            try:
                if os.stat(self.path).st_ino == self._inode:
                    self.path.unlink()
            except OSError:
                pass
        if self._lock_fd is not None:
            os.close(self._lock_fd)
            self._lock_fd = None


def _player_factory():
    if os.environ.get("VINYL_BAR_FAKE") == "1":
        from vinyl_bar.fake_player import FakePlayer
        return FakePlayer.from_env()
    from vinyl_bar.player import Player
    return Player()


def _watchdog_factory():
    """The player watchdog thread, with its own Player and SpotifyClient (the
    action worker's are never shared across threads). None in fake mode."""
    if os.environ.get("VINYL_BAR_FAKE") == "1":
        return None
    from vinyl_bar import watchdog
    from vinyl_bar.api import SpotifyClient
    from vinyl_bar.player import Player

    def make_player(current):
        return Player(settings=current)

    dog = watchdog.PlayerWatchdog(make_player(_load_settings()), SpotifyClient,
                                  player_factory=make_player)
    return watchdog.WatchdogThread(dog)


def run(argv: list[str] | None = None, player_factory: Callable | None = None) -> int:
    if argv:
        print("usage: vinyl-bar status", file=sys.stderr)
        return 2
    import signal

    import gi
    gi.require_version("GLib", "2.0")
    from gi.repository import GLib

    out = open(sys.stdout.fileno(), "w", encoding="utf-8", errors="replace",
               newline="\n", closefd=False)
    loop = GLib.MainLoop()
    helper = StatusHelper(player_factory or _player_factory, out,
                          watchdog_factory=_watchdog_factory if player_factory is None else None)
    server = ControlServer()
    timers = {"tick": None, "refresh": False}

    def ensure_tick():
        if timers["tick"] is None and not helper.closed:
            delay = helper.next_tick_delay()
            if delay is not None:
                timers["tick"] = GLib.timeout_add(max(1, int(delay * 1000)), on_tick)

    def on_tick():
        timers["tick"] = None
        ensure_tick_after(helper.tick())
        return False

    def ensure_tick_after(delay):
        if delay is not None and not helper.closed and timers["tick"] is None:
            timers["tick"] = GLib.timeout_add(max(1, int(delay * 1000)), on_tick)

    def do_refresh():
        timers["refresh"] = False
        helper.refresh()
        ensure_tick()
        return False

    def request_refresh(*_):
        # many PropertiesChanged signals arrive together: read the player once
        if not timers["refresh"]:
            timers["refresh"] = True
            GLib.idle_add(do_refresh)

    def from_worker():
        GLib.idle_add(lambda: (request_refresh(), False)[1])

    worker = ActionWorker(helper.perform_action, on_done=from_worker)
    helper.request_refresh = request_refresh
    helper.run_action = worker.submit
    helper.on_closed = loop.quit

    def on_socket(_fd, _cond):
        for word in server.recv_commands():
            helper.handle_command(word)
        return True

    def try_server():
        if server.sock is None and server.acquire():
            GLib.io_add_watch(server.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN, on_socket)
            helper.start_watchdog()

    def housekeeping():
        helper.housekeeping()
        try_server()
        ensure_tick()
        return True

    def quit_loop(*_):
        loop.quit()
        return False

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, sig, quit_loop)
    # Waybar closed our stdout: exit instead of waiting for the next write.
    GLib.io_add_watch(sys.stdout.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_ERR | GLib.IO_HUP, quit_loop)

    helper.start()
    try_server()
    ensure_tick()
    GLib.timeout_add_seconds(HOUSEKEEPING_S, housekeeping)
    try:
        if not helper.closed:
            loop.run()
    finally:
        helper.stop_watchdog()
        worker.stop()
        server.close()
        try:
            out.close()
        except OSError:
            pass
        # stdout may be a dead pipe; stop Python from complaining at exit
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
    return 0


main = run

if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
