"""Playback state and actions. Runs on the GTK main thread; every Spotify
call goes through Tasks (worker threads)."""

from __future__ import annotations

import time
from dataclasses import replace

from gi.repository import GLib

from vinyl_bar import ctl, errors, watchdog
from vinyl_bar.panel import logic

POLL_MS = 1500
TICK_MS = 250
VOLUME_DEBOUNCE_MS = 150
REFRESH_AFTER_ACTION_MS = 450
# After a local (MPRIS) play/pause, how long to wait for the player to report
# the new status before also sending the Web API command.
LOCAL_VERIFY_S = 1.0

# Shown once per panel when the player refuses single-song plays (stock
# spotifyd) and the song is played from its album / its list instead.
FALLBACK_ALBUM_INFO = "This player can't start single songs; playing from the album instead."
FALLBACK_LIST_INFO = "This player can't start single songs; playing from the list instead."
# Second line of the "Player is not running" state, and whether to offer the
# start button (`systemctl --user start spotifyd`).
OFF_HINT_SPOTIFYD = ("spotifyd is stopped.", True)
OFF_HINT_OTHER = ("Start your Spotify player.", False)
# Shuffle, repeat and volume need an active device: Spotify answers them with
# 5xx/404 for a device that is listed but idle (e.g. spotifyd just started).
START_A_SONG_FIRST = "Start a song first"


class NeedsActiveDevice(errors.VinylBarError):
    """The target device is listed but not active; nothing was sent."""

    def __init__(self):
        super().__init__(START_A_SONG_FIRST)


class Controller:
    def __init__(self, client, player, settings, tasks):
        self.client = client
        self.player = player
        self.settings = settings
        self.tasks = tasks
        self.state = None  # PlaybackState | None
        self.fetched_at = time.monotonic()
        self._confirmed_state = None
        self._confirmed_at = self.fetched_at
        self.liked: bool | None = None
        self.mode = "loading"  # loading | normal | off | login
        self._listeners: dict[str, list] = {}
        self._track_uri = None
        self._poll_id = None
        self._tick_id = None
        self._vol_id = None
        self._vol_pending = None
        self._hold_until = 0.0  # ignore polled state briefly after an action
        self._paused_until = 0.0  # rate limit back-off
        self._unsub = None
        self._stopped = False
        self._fallback_told = False
        self._off_hint = OFF_HINT_SPOTIFYD
        self._off_hint_sent = None

    # ---- events ------------------------------------------------------------
    def on(self, event: str, cb) -> None:
        self._listeners.setdefault(event, []).append(cb)

    def emit(self, event: str, *args) -> None:
        for cb in list(self._listeners.get(event, [])):
            cb(*args)

    # ---- polling -----------------------------------------------------------
    def start(self) -> None:
        self.poll()
        self._poll_id = GLib.timeout_add(POLL_MS, self._poll_timer)
        self._tick_id = GLib.timeout_add(TICK_MS, self._tick)
        try:
            self._unsub = self.player.subscribe(lambda *_: GLib.idle_add(self._poll_once))
        except Exception:  # noqa: BLE001 - signals are a bonus, polling still works
            self._unsub = None

    def stop(self) -> None:
        self._stopped = True
        for sid in (self._poll_id, self._tick_id, self._vol_id):
            if sid:
                GLib.source_remove(sid)
        self._poll_id = self._tick_id = self._vol_id = None
        if callable(self._unsub):
            try:
                self._unsub()
            except Exception:  # noqa: BLE001, S110 - the bus may already be gone at shutdown
                pass

    def _poll_timer(self):
        self.poll()
        return GLib.SOURCE_CONTINUE

    def _poll_once(self):
        self.poll()
        return GLib.SOURCE_REMOVE

    def _tick(self):
        if self.state is not None and self.state.is_playing:
            self.emit("progress", self.progress())
        return GLib.SOURCE_CONTINUE

    def poll(self) -> None:
        if self._stopped or time.monotonic() < self._paused_until or self.mode == "login":
            return

        def fetch():
            running = self.player.spotifyd_running()
            hint = None if running else self._read_off_hint()
            return running, self.client.playback_state(), time.monotonic(), hint

        self.tasks.run(fetch, done=self._apply, fail=self._poll_failed, key="poll")

    def _read_off_hint(self):
        """Worker thread: may run systemctl, so never on GTK's thread."""
        check = getattr(self.player, "can_start_player", None)
        if check is None:
            return OFF_HINT_SPOTIFYD
        try:
            return OFF_HINT_SPOTIFYD if check() else OFF_HINT_OTHER
        except Exception:  # noqa: BLE001 - a hint must never break polling
            return OFF_HINT_SPOTIFYD

    def off_hint(self) -> tuple[str, bool]:
        """(second line, show start button) for the "Player is not running" state."""
        return self._off_hint

    def _set_off_hint(self, hint) -> None:
        self._off_hint = hint
        if hint != self._off_hint_sent:
            self._off_hint_sent = hint
            self.emit("player-hint", *hint)

    def refresh_soon(self, ms: int = REFRESH_AFTER_ACTION_MS) -> None:
        GLib.timeout_add(ms, self._poll_once)

    def _apply(self, result) -> None:
        running, st, at, *rest = result
        hint = rest[0] if rest else None
        if hint is not None:
            self._set_off_hint(hint)
        on_other_device = (st is not None and st.device is not None
                           and st.device.name != self.settings.device_name and st.is_playing)
        mode = "normal" if running or on_other_device else "off"
        if mode == "off":
            st = None
        if time.monotonic() < self._hold_until and mode == self.mode:
            return  # a fresh optimistic change is still on its way to Spotify
        self.emit("ok")
        self._set_mode(mode)
        self._confirmed_state, self._confirmed_at = st, at
        self._set_state(st, at)

    def _poll_failed(self, e) -> None:
        self.handle_error(e, from_poll=True)

    def _set_mode(self, mode: str) -> None:
        if mode != self.mode:
            self.mode = mode
            self.emit("mode", mode)

    def _set_state(self, st, at: float | None = None) -> None:
        self.state = st
        self.fetched_at = at if at is not None else time.monotonic()
        uri = st.track.uri if st and st.track else None
        self.emit("state", st)
        if uri != self._track_uri:
            self._track_uri = uri
            self.liked = None
            self.emit("track", st.track if st else None)
            if uri:
                self._check_liked(uri)

    def _check_liked(self, uri: str) -> None:
        def done(res):
            if self._track_uri == uri:
                self.liked = bool(res and res[0])
                self.emit("like", self.liked)

        self.tasks.run(self.client.library_contains, [uri], done=done,
                       fail=lambda e: self.handle_error(e), key="liked")

    def progress(self) -> int:
        if self.state is None:
            return 0
        return logic.progress_now(self.state, self.fetched_at, time.monotonic())

    # ---- errors ------------------------------------------------------------
    def handle_error(self, e: Exception, from_poll: bool = False) -> None:
        kind = logic.error_kind(e)
        if isinstance(e, NeedsActiveDevice):
            self.emit("info", e.user_message)
            return
        if isinstance(e, errors.DeviceNotFound) and self._reconnecting():
            if self.mode == "loading":
                self._set_mode("normal")
            self.emit("info", watchdog.RECONNECT_INFO)
            return
        if kind == "login":
            self._set_mode("login")
            return
        if kind == "player-off":
            self._set_mode("off")
            self._set_state(None)
            return
        if isinstance(e, errors.RateLimited):
            self._paused_until = time.monotonic() + max(1, e.retry_after)
        if self.mode == "loading":
            self._set_mode("normal")
        self.emit("error", e)

    def _reconnecting(self) -> bool:
        """After "player not found": ask the status helper's watchdog to check
        the player now, and say whether it restarted the player a moment ago
        (then the device is on its way back). Both are cheap local calls."""
        if not getattr(self.settings, "player_watchdog", True):
            return False
        ctl.send(ctl.WATCHDOG_CHECK)
        return watchdog.restarted_recently()

    # ---- optimistic helpers ------------------------------------------------
    def _optimistic(self, **changes) -> None:
        if self.state is None:
            return
        if "progress_ms" not in changes:
            changes["progress_ms"] = self.progress()
        self._hold_until = time.monotonic() + 1.2
        self._set_state(replace(self.state, **changes))

    def _act(self, fn, *args, refresh: bool = True, revert=None, done=None, **kwargs) -> None:
        def ok(res):
            if done:
                done(res)
            if refresh:
                self.refresh_soon()

        def fail(e):
            self._hold_until = 0.0
            if revert:
                revert()
            elif self._confirmed_state is not None:
                self._set_state(self._confirmed_state, self._confirmed_at)
            self.handle_error(e)
            self.refresh_soon(50)

        self.tasks.run(fn, *args, done=ok, fail=fail, **kwargs)

    def _device_act(self, fn, *args, need_active: bool = False, **kwargs) -> None:
        # Capture the displayed selection on GTK's thread, but resolve its name
        # afresh in the worker. Never send an implicit account-active command.
        name = (self.state.device.name if self.state and self.state.device
                else self.settings.device_name)

        def run():
            dev = self.client.find_device(name)
            if need_active and not dev.is_active:
                raise NeedsActiveDevice()
            return fn(*args, device_id=dev.id)

        self._act(run, **kwargs)

    def _shown_inactive(self) -> bool:
        """GTK thread: the displayed device is listed but not active."""
        st = self.state
        return st is not None and st.device is not None and not st.device.is_active

    def _local_target(self) -> bool:
        """GTK thread: is the displayed, active device the configured local one?"""
        st = self.state
        dev = st.device if st is not None else None
        return bool(dev is not None and dev.is_active
                    and dev.name.strip().casefold() == self.settings.device_name.strip().casefold())

    def _local_first(self, local_name: str, local_args: tuple, fn, *args,
                     need_active: bool = False, expect_status: str | None = None,
                     **kwargs) -> None:
        """Do a playback command over the local player (MPRIS) when the
        configured device is the active one and its MPRIS player is present;
        otherwise, or if MPRIS fails, over the Web API on the displayed device.
        Local control keeps working when Spotify's servers do not answer.

        expect_status ("Playing"/"Paused"): after the local command, check the
        local player reaches that status within LOCAL_VERIFY_S; if it does not
        (seen once on spotifyd: a local Pause was ignored), send the Web API
        command too."""
        local = getattr(self.player, local_name, None) if self._local_target() else None
        name = (self.state.device.name if self.state and self.state.device
                else self.settings.device_name)
        # The song the Web API shows on that device: the player uses an MPRIS
        # player other than spotifyd's only if it plays this song.
        track = self.state.track.uri if self.state and self.state.track else None

        def verified() -> bool:
            if expect_status is None:
                return True
            deadline = time.monotonic() + LOCAL_VERIFY_S
            while True:
                try:
                    if self.player.state().status == expect_status:
                        return True
                except Exception:  # noqa: BLE001 - cannot read: trust the Web API instead
                    return False
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.1)

        def run():
            if local is not None:
                try:
                    if local(*local_args, expect_track=track) and verified():
                        return None
                except Exception:  # noqa: BLE001 - any local failure: use the Web API
                    pass
            dev = self.client.find_device(name)
            if need_active and not dev.is_active:
                raise NeedsActiveDevice()
            return fn(*args, device_id=dev.id)

        self._act(run, **kwargs)

    # ---- actions -----------------------------------------------------------
    def play_pause(self) -> None:
        st = self.state
        if self.mode != "normal":
            return
        if st is None or st.track is None:
            self._act(self._start_on_vinyl)
            return
        if st.is_playing:
            self._optimistic(is_playing=False)
            self._local_first("local_command", ("Pause",), self.client.pause,
                              expect_status="Paused")
        else:
            self._optimistic(is_playing=True)
            self._local_first("local_command", ("Play",), self.client.resume,
                              expect_status="Playing")

    def _start_on_vinyl(self):
        dev = self.client.ensure_vinyl_device(self.settings)
        self.client.play(device_id=dev.id)

    def next(self) -> None:
        if self.mode == "normal":
            self._local_first("local_command", ("Next",), self.client.next, refresh=True)
            self.refresh_soon(900)

    def previous(self) -> None:
        if self.mode == "normal":
            self._local_first("local_command", ("Previous",), self.client.previous)
            self.refresh_soon(900)

    def seek(self, ms: int) -> None:
        st = self.state
        if st is None or st.track is None:
            return
        ms = max(0, min(int(ms), st.track.duration_ms))
        self._optimistic(progress_ms=ms)
        self.fetched_at = time.monotonic()
        self._local_first("local_seek", (ms,), self.client.seek, ms)

    def seek_by(self, delta_ms: int) -> None:
        st = self.state
        if st is None or st.track is None:
            return
        self.seek(logic.seek_by(self.progress(), st.track.duration_ms, delta_ms))

    def toggle_shuffle(self) -> None:
        st = self.state
        if st is None:
            return
        if self._shown_inactive():
            self.emit("info", START_A_SONG_FIRST)
            return
        new = not st.shuffle
        self._optimistic(shuffle=new)
        self._device_act(self.client.set_shuffle, new, need_active=True)

    def cycle_repeat(self) -> None:
        st = self.state
        if st is None:
            return
        if self._shown_inactive():
            self.emit("info", START_A_SONG_FIRST)
            return
        new = logic.next_repeat(st.repeat)
        self._optimistic(repeat=new)
        self._device_act(self.client.set_repeat, new, need_active=True)

    def toggle_like(self) -> None:
        st = self.state
        if st is None or st.track is None or self.liked is None:
            return
        self.set_liked(st.track.uri, not self.liked)

    def set_liked(self, uri: str, liked: bool, done=None) -> None:
        current = self._track_uri == uri
        old = self.liked
        if current:
            self.liked = liked
            self.emit("like", liked)

        def revert():
            if current and self._track_uri == uri:
                self.liked = old
                self.emit("like", old)

        def saved(_res):
            self.emit("library-changed", "liked")
            if done:
                done(liked)

        fn = self.client.library_save if liked else self.client.library_remove
        self._act(fn, [uri], refresh=False, revert=revert, done=saved)

    def set_volume(self, pct: int) -> None:
        st = self.state
        pct = max(0, min(100, int(pct)))
        if self._shown_inactive():
            self.emit("info", START_A_SONG_FIRST)
            return
        if st is not None and st.device is not None:
            self._optimistic(device=replace(st.device, volume_percent=pct))
        self._vol_pending = pct
        if self._vol_id is None:
            self._vol_id = GLib.timeout_add(VOLUME_DEBOUNCE_MS, self._send_volume)

    def _send_volume(self):
        self._vol_id = None
        pct, self._vol_pending = self._vol_pending, None
        if pct is not None:
            self._local_first("local_set_volume", (pct,), self.client.set_volume, pct,
                              need_active=True, refresh=False, key="volume")
        return GLib.SOURCE_REMOVE

    def volume(self) -> int | None:
        st = self.state
        if st is None or st.device is None:
            return None
        return st.device.volume_percent

    def step_volume(self, direction: int) -> None:
        v = self.volume()
        if v is not None:
            self.set_volume(logic.step_volume(v, direction))

    def transfer(self, device) -> None:
        playing = bool(self.state and self.state.is_playing)
        if self.state is not None:
            self._optimistic(device=replace(device, is_active=True))
        self._act(self.client.transfer, device.id, playing)
        self.refresh_soon(1200)

    def _play(self, **kwargs) -> None:
        def run(*, device_id):
            self.client.play(device_id=device_id, **kwargs)

        self._device_act(run)
        self.refresh_soon(1000)

    def play_context(self, context_uri: str, offset_uri: str | None = None) -> None:
        if offset_uri:
            self._play(context_uri=context_uri, offset_uri=offset_uri)
        else:
            self._play(context_uri=context_uri, offset_position=0)

    def play_uris(self, uris: list[str], offset_uri: str | None = None,
                  context_uri: str | None = None) -> None:
        """Play songs. `context_uri` names the list they come from (playlist,
        album, Liked Songs), if known; players that cannot start single songs
        (stock spotifyd) then play that list, else the song's album."""
        uris = list(uris)
        play_tracks = getattr(self.client, "play_tracks", None)

        def run(*, device_id):
            if play_tracks is None:  # older/stub clients
                kw = {"offset_uri": offset_uri} if offset_uri else {}
                self.client.play(device_id=device_id, uris=uris, **kw)
                return "uris"
            return play_tracks(uris, offset_uri=offset_uri, device_id=device_id,
                               context_uri=context_uri)

        self._device_act(run, done=self._played)
        self.refresh_soon(1000)

    def _played(self, how) -> None:
        if how in ("album", "context") and not self._fallback_told:
            self._fallback_told = True
            self.emit("info", FALLBACK_ALBUM_INFO if how == "album" else FALLBACK_LIST_INFO)

    def add_to_queue(self, uri: str, message: str = "Added to queue") -> None:
        self._device_act(self.client.add_to_queue, uri, refresh=False,
                  done=lambda _r: (self.emit("info", message), self.emit("queue-changed")))

    def jump_in_queue(self, queue: list, index: int) -> None:
        st = self.state
        plan = logic.plan_queue_jump(queue, index, st.context_uri if st else None)
        n = plan[1]

        def skip(*, device_id):
            for _ in range(n):
                self.client.next(device_id=device_id)

        self._device_act(skip)
        self.refresh_soon(1000)

    def start_player(self) -> None:
        def run():
            self.player.start_spotifyd()
            for _ in range(40):  # wait up to 10 s for spotifyd to appear
                if self.player.spotifyd_running():
                    return True
                time.sleep(0.25)
            return False

        def done(ok):
            self.emit("player-started", ok)
            if ok:
                self._set_mode("normal")
                self.poll()
                self.refresh_soon(1500)
            else:
                self.emit("error", errors.PlayerNotRunning("spotifyd did not start"))

        self.tasks.run(run, done=done, fail=lambda e: (self.emit("player-started", False),
                                                        self.emit("error", e)))
