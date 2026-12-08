# Vinyl Bar

A Spotify mini player for Waybar on Hyprland. It plays through spotifyd.

**Development status:** the native panel, login and library access work on the
owner's Arch laptop. Direct song selection works with a test spotifyd build that
backports librespot PR #1875; the packaged spotifyd 0.4.2 still rejects it.
Multi-song queue order, transfer and Autoplay need further real-device tests.
This is development code, not a finished release. See
`docs/integrated-review.md` for the earlier review and remaining limits.

## License

Public domain: [The Unlicense](LICENSE). Anyone may use, copy, change, sell or
share this code for any purpose, with no conditions. This covers the Vinyl Bar
code in this repository only. The repository contains no third-party code,
fonts, images or binaries. Runtime dependencies are used, not bundled, and keep
their own licenses: requests (Apache-2.0), PyGObject, GTK 4, libadwaita
(LGPL-2.1-or-later), gtk4-layer-shell (MIT), playerctl (LGPL-3.0), Waybar (MIT),
spotifyd (GPL-3.0, a separate program). If you share a patched spotifyd binary,
the GPL requires you to share its source and patch too. "Spotify" is a
trademark of Spotify AB; this project is not made or endorsed by Spotify.

## Install

You need Python 3.13 or newer, `python-requests`, `python-gobject`, GTK 4,
libadwaita, `gtk4-layer-shell` and a running `spotifyd` user service with
MPRIS on (`use_mpris = true`). On Arch:

```sh
sudo pacman -S --needed python-requests python-gobject python-cairo gtk4 libadwaita gtk4-layer-shell spotifyd
```

Copy the app and link the launcher:

```sh
git clone https://github.com/hippomasters/vinyl-bar ~/.local/share/vinyl-bar
mkdir -p ~/.local/bin
ln -s ~/.local/share/vinyl-bar/bin/vinyl-bar ~/.local/bin/vinyl-bar
vinyl-bar --version
```

`bin/vinyl-bar` follows the symlink, finds the app folder and runs
`python3 -m vinyl_bar`. To use another Python, set `VINYL_BAR_PYTHON`.
`~/.local/bin` must be in your `PATH`.

Run the tests:

```sh
cd ~/.local/share/vinyl-bar
python3 -m unittest discover -s tests -v
```

## Log in

You need your own Spotify app (Spotify for Developers dashboard) with the
redirect URI `http://127.0.0.1:3000/callback`. Spotify Premium is required.

Read the Client ID, secret and redirect URI from a `.env` file:

```sh
vinyl-bar login --import-env ~/path/to/.env
```

The file may contain:

```sh
SPOTIFY_CLIENT_ID=...
SPOTIFY_CLIENT_SECRET=...
REDIRECT_URI=http://127.0.0.1:3000/callback
```

Or give the Client ID and type the secret when asked. Leave the secret
empty to log in with PKCE (no secret):

```sh
vinyl-bar login --client-id YOUR_CLIENT_ID
```

If `vinyl_env_path` is set in `~/.config/vinyl-bar/settings.json`, a plain
`vinyl-bar login` reads that file.

The browser opens Spotify's page. Click **Agree**. The page then says
"Logged in". The link is also printed in the terminal; use `--no-browser`
to only print it. Login waits up to 2 minutes.

Nothing else may use port 3000 during login (close any other app that uses
the same redirect URI). Other options: `--redirect-uri URI` (must be `http`
on `127.0.0.1`, `localhost` or `[::1]` with a port).

The token renews itself. Log in again only if Spotify access is removed.

## Log out / data

```sh
vinyl-bar logout
```

This deletes the app's saved credentials and its whole cache folder (cover art).
Your settings file and any original imported `.env` file stay. An empty
credential-refresh lock also stays so other processes cannot race logout.
Logout removes local credentials; it does not revoke access on Spotify's servers.

Files:

| File | Content |
|---|---|
| `~/.config/vinyl-bar/credentials.json` | Client ID, secret, redirect URI, tokens. Mode 0600, folder 0700. |
| `~/.config/vinyl-bar/settings.json` | Settings (no secrets). |
| `~/.cache/vinyl-bar/` | Cover art cache (max 50 MB). |

`XDG_CONFIG_HOME` and `XDG_CACHE_HOME` are used when set. Tokens are never
printed or logged. To also remove access on Spotify's side, remove the app
under "Manage apps" in your Spotify account.
<!-- Bar sections below. Other sections come from the core and panel parts. -->

## Waybar

Vinyl Bar adds one icon to Waybar: `custom/vinyl`. It shows no text, only a
record-player glyph (JetBrainsMono Nerd Font):

| State | Glyph | Class | Colour |
|---|---|---|---|
| Playing | `U+F099A` | `playing` | `#FFFFFF` |
| Paused, or nothing playing | `U+F0960` | `paused` | `#FFFFFF` |
| Player off, or not logged in | `U+F0960` | `off` | `#FFFFFF` |

Hover shows a tooltip: the title in bold, artist, album, and `1:23 / 3:45`
(paused: `Paused · 1:23 / 3:45`). Otherwise it shows `Nothing playing`,
`Player is not running` or `Not logged in`. If spotifyd is playing a song,
the song is shown even when Vinyl Bar is not logged in.

**Install**

1. In `~/.config/waybar/config`, put `"custom/vinyl"` first in `modules-right`
   and copy the block from `contrib/waybar/vinyl-bar.jsonc`.
2. In `~/.config/waybar/style.css`, add `#custom-vinyl` to your shared padding
   list and `#custom-vinyl:hover` to your shared hover list, then paste
   `contrib/waybar/vinyl-bar.css` after them.
3. Reload Waybar: `pkill -SIGUSR2 waybar`.

The icon is white in every state; its shape shows the state. Hover adds the glow.


**How it works**

- Waybar starts `vinyl-bar status` once per bar. It prints one JSON line when
  something changes. It wakes on player events (D-Bus), not on a timer.
- While a song plays, the tooltip time moves once per second. It is counted
  from the last known position, and the player is read again every 5 s, so a
  seek shows up within 5 s.
- Every 5 s it retries what is missing (player, D-Bus watch, control socket)
  and checks for a new login. Every 30 s it reads the player again as a safety
  net. It does not exit on player or D-Bus errors. It exits when Waybar closes
  it (SIGTERM, or its output pipe closes). If it ever exits by itself, Waybar
  starts it again after 5 s (`restart-interval`).
- With two monitors Waybar starts two helpers. Both print; only the first owns
  the control socket. If it exits, the other one takes over within 5 s.
- Errors go to stderr, so they show up in Waybar's log. The same message is
  printed at most once a minute.

Test it without Spotify: `VINYL_BAR_FAKE=1 vinyl-bar status`
(`VINYL_BAR_FAKE_STATE=paused|stopped|off` for the other states).

## Touchpad controls

| On the icon | Result |
|---|---|
| Tap | Open / close the panel |
| Two-finger tap | Play / pause |
| Two-finger swipe left / right | Previous / next song |
| Two-finger swipe up / down | Volume +5 % / −5 % |
| Middle click | Nothing |

Waybar starts a new process for every scroll step, so one swipe can start
dozens of `vinyl-bar ctl` commands. Each one only sends a word (`next`,
`prev`, `toggle`, `play-pause`, `vol-up`, `vol-down`) to the helper over a
UNIX socket (`$XDG_RUNTIME_DIR/vinyl-bar.sock`, mode 0600) and exits. The
helper decides what to do:

- **One swipe = one song.** After a song change, more song events are ignored
  for 1.0 s.
- **No volume jumps during a song swipe.** Volume events are ignored for 0.5 s
  after a song change (a sideways swipe often drifts a little up or down).
- Volume steps are 5 %. Steps that queue up are sent as one change.
- `toggle` and `play-pause` both mean play / pause.
- **`swipe_reverse`**: set `"swipe_reverse": true` in
  `~/.config/vinyl-bar/settings.json` to swap previous and next (for example
  with natural scrolling). It also swaps the Hyprland gesture.

If the helper is not running (no Waybar), `vinyl-bar ctl` does the action
itself, with the same 1.0 s song lock kept in a file under a file lock. This
path is slower because it has to load the player.

**Tuning `smooth-scrolling-threshold`** (default in the snippet: 5)

This is how far you must scroll for one event, and both axes share it.

- To see every event, run Waybar from a terminal with the debug log on:
  `pkill waybar; VINYL_BAR_DEBUG=1 waybar`. Each event prints a line such as
  `vinyl-bar status: next ignored at 1234.567`.
- A short sideways swipe should give one song change (the lock hides extra
  events, so this is easy).
- A long up/down swipe should give about 3–6 volume steps. Too many steps:
  raise the value (try 8, then 12). Swipes that do nothing: lower it (try 3).
- Change it in the Waybar config and reload Waybar.

## Hyprland gesture

`contrib/hyprland/vinyl-bar.lua` adds a 4-finger swipe anywhere on the screen:
left = previous song, right = next song. It runs `vinyl-bar ctl prev|next`,
once per swipe, when your fingers lift.

```lua
hl.gesture({ fingers = 4, direction = "left",  action = function() hl.exec_cmd("vinyl-bar ctl prev") end })
hl.gesture({ fingers = 4, direction = "right", action = function() hl.exec_cmd("vinyl-bar ctl next") end })
```

It uses 4 fingers because 3-finger left/right already switches workspaces.

**Check that it does not clash** after adding it and reloading Hyprland:

1. Run `hyprctl configerrors`. It must not show
   `Gesture will be overshadowed by a previous gesture`. That error means
   another gesture already uses 4 fingers sideways (or a 4-finger `swipe`) with
   the same mods.
2. Look for other 4-finger gestures: `grep -n "fingers *= *4" ~/.config/hypr/*.lua`.
3. Try it: a 3-finger sideways swipe still switches workspaces and does not
   change the song; a 4-finger sideways swipe changes the song and does not
   switch workspaces.

If Hyprland cannot find `vinyl-bar`, set the full path in the snippet
(for example `os.getenv("HOME") .. "/.local/bin/vinyl-bar"`).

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
- Right-click or two-finger-tap a song for Add to queue, Like/Unlike,
  Go to album, Go to artist and Open in Spotify. Long-press and Shift+F10/Menu
  also open the menu. Play next is disabled, with an explanatory tooltip:
  `add_to_queue` appends and cannot insert ahead of already queued songs.
  The panel does not claim that an appended song will play next.
- Library has Liked Songs, Playlists, saved Albums and Recently played. Album
  and playlist tracks play with their context URI and the clicked song as an
  offset. Liked Songs reads the remaining pages in a worker and submits the
  remaining sequence as one URI playback request; Recently played uses its
  returned sequence. The client contract has no supported Liked Songs context
  URI. The fake test sends 248 URIs; this does **not** establish that Spotify
  accepts more than 100 URIs, or all 977 tracks in the tested live library.
  No verified request limit or continuation/chunking mechanism is implemented.
  Treat large-library playback as unverified, not guaranteed continuous playback.
- Search waits 250 ms after typing stops. It shows up to 5 items per group;
  More opens a paged list with requests of 10. A picked song plays by itself;
  spotifyd's autoplay can continue with related songs. Artist pages show albums,
  not top tracks. Followed-playlist restrictions get a clear notice and a Play
  button, rather than an empty list with no explanation.
- Queue shows Now playing and Next up. Clicking an item attempts consecutive
  Next commands in a worker; it does not replace the queue with a new context.
  This is best-effort, not an atomic jump: external queue changes and Spotify's
  command execution order can affect the target. A failure stops further skips
  and is displayed; already completed skips are not undone.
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
of the cover URLs. Downloads have a timeout and a 5 MB image-size limit;
real cover requests and every followed redirect must use HTTPS. No Spotify
Authorization header is sent to image servers.

### Fake data, tests and screenshots

`VINYL_BAR_FAKE=1 vinyl-bar panel` runs without Spotify credentials or spotifyd.
The panel uses `FakeSpotify` and `FakePlayer`. All fake data is invented,
deterministic and in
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
