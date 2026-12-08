## Panel

`vinyl-bar toggle` opens the panel. Run it again to close it. `vinyl-bar panel`
opens it, or brings the open panel forward. The panel starts on tap and exits
when it closes. It does not install a service.

### Look and windowing

The panel uses GTK4, libadwaita and gtk4-layer-shell. Install the GTK4
introspection data, PyGObject and pycairo too. The fonts are **Stack Sans Text**,
**Stack Sans Headline**, **JetBrainsMono Nerd Font** and **Symbols Nerd Font**.
Without them Pango uses fallback fonts, so the result will not match the mock-ups.

The window is 420 × 600 logical pixels (the login view is shorter). Its fill is
`rgba(20,20,25,0.70)`, with cream `#f0e8d8` text, a 20 px radius and a fine border.
The cover label turns at 33⅓ rpm while playing and eases to a stop on pause.
Search focus or scrolling a list makes Now Playing compact. Click the compact
strip to expand it. Each tab keeps its page and scroll position while open.

Blur is supplied by Hyprland, not GTK. For Hyprland's Lua config:

```lua
hl.layer_rule({
    name = "vinyl-bar-glass",
    match = { namespace = "^vinyl-bar$" },
    blur = true,
    blur_popups = true,
    ignore_alpha = 0.2,
})
```

For the older hyprlang rule syntax with `match:namespace`:

```ini
layerrule = blur on, blur_popups on, ignore_alpha 0.2, match:namespace ^vinyl-bar$
```

Do not match `vinyl-bar-catcher`: that surface is fully transparent and covers
the screen only to catch outside clicks. The panel is on OVERLAY, the catcher on
TOP. The panel takes EXCLUSIVE keyboard focus. The catcher consumes the closing
click; it does not pass that click to another app. It uses a transparent texture
so GTK sends a real buffer (an empty Gtk.Box is not enough to map a layer).

At tap time the panel reads `hyprctl cursorpos` and `hyprctl -j monitors`. It
centres over the pointer x, using monitor offsets, scale and rotation, and clamps
15 px from the edges. Its bottom margin is **56 px**: Waybar bottom margin 10 +
height 38 + gap 8. The layer's exclusive zone is **−1**, so those 56 px are measured
from the screen edge, not added to Waybar's reserved zone. Check the real laptop's
monitor scale and bar geometry before calling this positioning verified.

The application ID is `io.github.hippomasters.VinylBar`. A second toggle is sent
to the open instance over the session bus. No socket or background panel service
is needed. Production requires layer-shell. A plain-window fallback is available
only when `VINYL_BAR_DEV_WINDOW=1` is set for development.

### Controls

- Seek by clicking or dragging the seek bar. Dragging sends one seek after a
  short pause, not a request for every pixel.
- Shuffle, Previous, Play/Pause, Next, and Repeat (off → all → one).
- The heart adds or removes the song from Liked Songs.
- The volume slider can be dragged. Scrolling it changes volume in 5 % steps.
- Click the device chip to list devices and move playback to one.
- Right-click or two-finger-tap a song for Play next, Add to queue, Like/Unlike,
  Go to album, Go to artist and Open in Spotify. Long-press and Shift+F10/Menu
  also open the menu. Both queue actions call Spotify's `add_to_queue`; the Web
  API does not provide a separate insert-at-next-position call.
- Library has Liked Songs, Playlists, saved Albums and Recently played. Album
  and playlist tracks play with their context URI and the clicked song as an
  offset. Liked Songs reads the remaining pages in a worker and plays the full
  remaining sequence as URIs; Recently played uses its returned sequence. The
  client contract has no supported Liked Songs context URI. Very large liked
  libraries still need testing against Spotify's playback request limits.
- Search waits 250 ms after typing stops. It shows up to 5 items per group;
  More opens a paged list with requests of 10. A picked song plays by itself;
  spotifyd's autoplay can continue with related songs. Artist pages show albums,
  not top tracks. Followed-playlist restrictions get a clear notice and a Play
  button, rather than an empty list with no explanation.
- Queue shows Now playing and Next up. Clicking an item skips the preceding
  entries in a worker, keeping the real queue order. The Web API has no queue-
  jump call. A rate limit during a long jump is shown rather than hidden.
- The gear opens notices on/off, swipe direction, cover-cache size, cache Clear,
  and Log out. Logging out needs a second click, deletes local account data
  through `vinyl-bar logout`, then closes the panel. In-flight cover downloads cannot
  recreate the deleted cache.
- The small Spotify mark opens the current song or page in Spotify. Each item's
  context menu has Open in Spotify too.

Keyboard shortcuts:

| Key | Action |
| --- | --- |
| Space | Play / pause (not while typing in Search) |
| Ctrl+Left / Ctrl+Right | Previous / next |
| Left / Right | Seek −10 / +10 seconds (not while typing) |
| Ctrl+F or `/` | Search |
| Ctrl+1 / Ctrl+2 / Ctrl+3 | Library / Search / Queue |
| Esc | Back one page, then close (also while typing in Search) |

Song-change notices are off by default. When enabled, they use the desktop's
`org.freedesktop.Notifications` service (for example swaync), with title, artist,
album and a cached cover. No notice is sent just for opening the panel.

### Network and covers

Spotify calls and cover downloads run in worker threads. Results go back to GTK
with `GLib.idle_add`. Superseded searches and stale cover results are dropped.
Volume changes are coalesced. Rate limits pause playback polling and show a
seconds countdown. Network errors do not discard the last known song.

Covers live in `paths.covers_dir()` (`$XDG_CACHE_HOME/vinyl-bar/covers`). The
cache is 50 MB by default, with oldest-used files removed first (mtime is updated
on use). Settings can change the limit or clear the cache. File names are hashes
of the cover URLs. Downloads have a timeout and a 5 MB image-size limit.

### Fake data, tests and screenshots

`VINYL_BAR_FAKE=1 vinyl-bar panel` runs without Spotify credentials or spotifyd.
The panel uses `FakeSpotify` and `FakePlayer`; before the parts are merged it can
use a small local Player stub. All fake data is invented, deterministic and in
English. Fake covers are generated locally; they are not Spotify content.

`VINYL_BAR_FAKE_STATE` accepts `playing`, `paused`, `stopped`, `off`, `idle`,
`phone`, `login`, `noconn`, `ratelimit` or `premium`. `VINYL_BAR_FAKE_DELAY` adds
latency (seconds; default 0.03). Tests can inject any `errors.*` per method with
`FakeSpotify.fail(method, error, times=None)`, and clear them with
`clear_failures()`.

Run tests from the repo:

```sh
python3 -m unittest discover -s tests -v
```

Logic and fake-client tests do not need GTK. GTK tests are skipped if GTK or a
display is absent. To exercise the rendered UI, run on a Wayland compositor with
layer-shell (headless sway works), then run the same test command. On Debian the
system `/usr/bin/python3` sees the apt-installed GI/Cairo modules; a separately
installed Python may not.

`tests/panel_screens.py SCENE OUT.png` captures a fake-data scene with `grim`.
Scenes include `now-playing`, `library`, `search`, `queue`, `context-menu`,
`error-player-off`, `error-login`, `settings`, `artist`, `devices`, `error-line`,
`search-more` and `compact-scroll`. Use a 1920 × 1080 output. The helper crops
non-full-screen scenes to the mock-ups' 900 × 720 frame. Set fake state `off` for
`error-player-off` and `login` for `error-login`.

`dbus-run-session -- python3 tests/panel_process_probe.py` checks a real second
process closing the first instance and, with `wtype`, Esc through the compositor.
For an outside-click check, set `VINYL_BAR_TEST_POINTER` to a test helper that
moves a virtual pointer to (100,100) on the 1920 × 1080 output and clicks. The
pointer must stay connected between its move and click; separate short-lived
`wlrctl` calls lose pointer focus on headless sway.

`VINYL_BAR_TIMING=1` prints process-start to first-painted-frame time on stderr.
This is a process cold-start measure, not a reboot-cold or real-laptop result.
Real Spotify playback, Hyprland blur and fractional-scale placement still need
host testing.
