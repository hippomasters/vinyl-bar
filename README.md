# Vinyl Bar

A small Spotify player for Linux desktops: one icon in Waybar and a glass panel
that opens on tap.

![Vinyl Bar panel above Waybar, with Now Playing and the Library tab. The song, artist, album and playlist names are fake placeholder data.](docs/images/layer-now-playing.png)

| Window mode (GNOME, X11) | Panel at the top right |
|---|---|
| ![Vinyl Bar as a normal window with the song menu open. All music names are fake placeholder data.](docs/images/window-mode-song-menu.png) | ![Vinyl Bar panel anchored at the top right of the screen. All music names are fake placeholder data.](docs/images/layer-top-right.png) |

The screenshots use the built-in fake data. The music names are invented.

Vinyl Bar controls Spotify through the Spotify Web API and a local Spotify
Connect player. It does not play audio itself.

## Features

- Waybar icon: tap to open the panel; touchpad gestures for play/pause,
  previous/next and volume; a tooltip with the song and time.
- Panel: Now Playing with seek, shuffle, repeat, like and volume; device list;
  Library (Liked Songs, playlists, albums, recently played); Search; Queue.
- Works without Waybar: bind keys to `vinyl-bar toggle` and `vinyl-bar ctl`.
- Opens as a layer panel on compositors with layer-shell, and as a normal
  window on GNOME and X11.
- When your local player is the active device, play, pause, next, previous,
  seek and volume go to it over MPRIS first. They keep working when Spotify's
  servers do not answer.
- Works with stock spotifyd. If the player refuses a single song, Vinyl Bar
  plays the song inside its album instead.
- `vinyl-bar doctor` checks your setup and prints a fix for each problem.

## Works on

Vinyl Bar needs Linux, Wayland or X11, GTK 4 and libadwaita.

| Desktop | Panel | Placement | Tested |
|---|---|---|---|
| Hyprland | Layer panel with blur | Above the bar icon, under the pointer | Yes, on real hardware (Arch) |
| Sway | Layer panel, no blur | Fixed corner (default bottom right) on the focused output | Only in CI (headless Sway) |
| Other wlroots compositors | Layer panel | Fixed corner (default bottom right) | No |
| KDE Plasma (Wayland) | Layer panel | Fixed corner (default bottom right) | No |
| GNOME | Normal window | The compositor places it | No |
| X11 | Normal window | The window manager places it | No |

Verified on real hardware: Arch Linux, Hyprland, Waybar, stock spotifyd 0.4.2
and a spotifyd build with the single-song fix. `vinyl-bar doctor` passes there.
Not yet verified on real hardware: the official Spotify client, Sway, KDE,
GNOME window mode and X11.

CI runs the tests on Arch, Debian trixie and Fedora (see
[Development](#development)).

## Requirements

- **Spotify Premium.** The Web API controls playback only for Premium accounts.
- **Your own Spotify developer app.** Vinyl Bar has no shared app. See
  [Spotify developer app](#spotify-developer-app).
- **A Spotify Connect player** on this computer:
  - **spotifyd** (recommended). It runs in the background as a user service.
    See [spotifyd](#spotifyd).
  - The **official Spotify app**. It must be open. (Not tested on real
    hardware.)
- Python 3.11 or newer, `requests`, PyGObject with cairo, GTK 4, libadwaita.
- gtk4-layer-shell for the layer panel. Without it the panel opens as a window.
- Optional: Waybar for the bar icon, playerctl.
- Optional fonts: Stack Sans Text, Stack Sans Headline, JetBrainsMono Nerd Font
  and Symbols Nerd Font. Without them GTK uses other fonts and the bar icon may
  show a box. Vinyl Bar does not include these fonts.

## Spotify developer app

Spotify keeps each new app in Development Mode. In Development Mode, an app
has a maximum of 5 users, and each user must have Spotify Premium. Each person
who uses Vinyl Bar should make their own app.

1. Go to <https://developer.spotify.com/dashboard> and log in.
2. Click **Create app**.
3. Type a name (for example `Vinyl Bar`) and a short description.
4. In **Redirect URIs**, type `http://127.0.0.1:3000/callback` and click
   **Add**. The text must be exactly the same.
5. In the API list, select **Web API**.
6. Accept the terms and click **Save**.
7. Open the app's **Settings**. Copy the **Client ID**. Click
   **View client secret** if you want to use the secret.
8. Optional: to let another Spotify account use your app, add its name and
   email under **User Management**. Your own account does not need this.

## Install

### 1. System packages

Arch Linux:

```sh
sudo pacman -S --needed python python-requests python-gobject python-cairo gtk4 libadwaita gtk4-layer-shell
```

Debian 13 (trixie):

```sh
sudo apt install python3 python3-requests python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 libgtk4-layer-shell0 gir1.2-gtk4layershell-1.0
```

Fedora:

```sh
sudo dnf install python3 python3-requests python3-gobject python3-cairo gobject-introspection gtk4 libadwaita gtk4-layer-shell
```

Other distros are not tested. Install the same libraries and their GObject
introspection data. [packaging/DEPENDENCIES.md](packaging/DEPENDENCIES.md) has
the details and what CI checks.

### 2. Vinyl Bar (pick one)

**`make install`** (no root):

```sh
git clone https://github.com/hippomasters/vinyl-bar
cd vinyl-bar
make install PREFIX=$HOME/.local
vinyl-bar --version
```

This copies the app to `~/.local/share/vinyl-bar/` and links
`~/.local/bin/vinyl-bar`. `~/.local/bin` must be in your `PATH`. For all users:
`sudo make install PREFIX=/usr/local` (not tested in CI).

**pip** in a virtual environment. PyGObject must come from the distro, so use
`--system-site-packages`:

```sh
python3 -m venv --system-site-packages ~/.local/share/vinyl-bar-venv
~/.local/share/vinyl-bar-venv/bin/pip install git+https://github.com/hippomasters/vinyl-bar
~/.local/share/vinyl-bar-venv/bin/vinyl-bar --version
```

On Debian, install `python3-venv` first. The Waybar and Hyprland snippets are in
`~/.local/share/vinyl-bar-venv/share/vinyl-bar/contrib/`.

**Arch package** (`vinyl-bar-git`):

```sh
git clone https://github.com/hippomasters/vinyl-bar
cd vinyl-bar/packaging/arch
makepkg -si
```

This installs `/usr/bin/vinyl-bar` and the snippets in
`/usr/share/vinyl-bar/contrib/`.

**From a git clone:** link `bin/vinyl-bar` into your `PATH`. To use another
Python, set `VINYL_BAR_PYTHON`.

### 3. Check

```sh
vinyl-bar doctor
```

See [vinyl-bar doctor](#vinyl-bar-doctor).

## Log in

Give the Client ID. Type the secret when asked, or leave it empty to log in
with PKCE (no secret):

```sh
vinyl-bar login --client-id YOUR_CLIENT_ID
```

Or read the values from a `.env` file:

```sh
vinyl-bar login --import-env ~/path/to/.env
```

```sh
SPOTIFY_CLIENT_ID=...
SPOTIFY_CLIENT_SECRET=...
REDIRECT_URI=http://127.0.0.1:3000/callback
```

If `vinyl_env_path` is set in the settings, a plain `vinyl-bar login` reads that
file. With no option and no file, `vinyl-bar login` asks for the Client ID.

The browser opens Spotify's page. Click **Agree**. The page then says
"Logged in". Login waits up to 2 minutes.

| Option | Use |
|---|---|
| `--no-browser` | Only print the login link. |
| `--redirect-uri URI` | Use another redirect URI. It must be `http` on `127.0.0.1`, `localhost` or `[::1]` with a port, and it must be in your Spotify app. |

No other program may use port 3000 during login. The token renews itself. Log
in again only if you remove the app's access in your Spotify account.

## spotifyd

Install spotifyd from your distro (Arch: `sudo pacman -S spotifyd`) or from
<https://github.com/Spotifyd/spotifyd>.

Put this in `~/.config/spotifyd/spotifyd.conf`:

```toml
[global]
device_name = "Vinyl"
use_mpris = true
autoplay = true
```

- `device_name` must match Vinyl Bar's `device_name` setting (default `Vinyl`).
- `use_mpris = true` lets the bar and panel control spotifyd locally.
- `autoplay = true` lets spotifyd continue with similar songs after a single
  song.

Log spotifyd in to Spotify once, then start it as a user service:

```sh
spotifyd authenticate
systemctl --user enable --now spotifyd
```

### Faster volume changes (optional)

spotifyd changes the volume inside the audio before it enters the sound
server's buffer, so you hear a change only after that buffer plays out. On one
test laptop (PipeWire) this was about 150 ms. A 30 ms buffer brought it to
35–45 ms, with no dropouts under full CPU load. To use it:

```sh
mkdir -p ~/.config/systemd/user/spotifyd.service.d
cp contrib/systemd/spotifyd-low-latency.conf ~/.config/systemd/user/spotifyd.service.d/
systemctl --user daemon-reload && systemctl --user restart spotifyd
```

If the audio crackles on a slow or busy machine, raise `PULSE_LATENCY_MSEC` in
that file (for example to 50).

### Single songs on stock spotifyd

Stock spotifyd 0.4.2 rejects a Web API play of single songs with
`403 Restriction violated`. This is a librespot bug. Albums, playlists and
Liked Songs play correctly.

Vinyl Bar works around this:

- A song from a playlist, an album or Liked Songs always plays inside that
  list. Next follows the list order. This works on stock spotifyd.
- A song from Search or Recently played is first sent as a single song. If the
  player refuses it, Vinyl Bar plays the same song inside its album.

The panel then shows this line once: "This player can't start single songs;
playing from the album instead." Vinyl Bar remembers the device until the panel
closes, so later plays go straight to the album.

### Build spotifyd with the single-song fix (optional)

[librespot PR #1870](https://github.com/librespot-org/librespot/pull/1870)
fixes single-song plays. It is not merged yet. To use it now, build spotifyd
yourself. These are the main steps; we did not test them in a clean build.

1. Install Rust with <https://rustup.rs> and the build packages from the
   spotifyd documentation (Arch: `base-devel alsa-lib libogg libpulse dbus`).
2. Get spotifyd 0.4.2:

   ```sh
   git clone https://github.com/Spotifyd/spotifyd
   cd spotifyd
   git checkout v0.4.2
   ```

3. Put the source of `librespot-connect` 0.8.0 (the version spotifyd 0.4.2
   uses) in `vendor/`:

   ```sh
   mkdir -p vendor
   curl -L https://static.crates.io/crates/librespot-connect/librespot-connect-0.8.0.crate | tar xz -C vendor
   ```

4. Apply the changes of PR #1870 under `connect/src/` to
   `vendor/librespot-connect-0.8.0/src/`. The PR is made against librespot's
   development branch, so you may have to apply some parts by hand.
5. Add this to the end of spotifyd's `Cargo.toml`:

   ```toml
   [patch.crates-io]
   librespot-connect = { path = "vendor/librespot-connect-0.8.0" }
   ```

6. Build and install the binary outside the package manager's paths:

   ```sh
   cargo build --release
   install -Dm755 target/release/spotifyd ~/.local/lib/vinyl-bar/spotifyd
   ```

7. Make the user service use it. Run `systemctl --user edit spotifyd` and add:

   ```ini
   [Service]
   ExecStart=
   ExecStart=%h/.local/lib/vinyl-bar/spotifyd --no-daemon
   ```

8. Run `systemctl --user restart spotifyd`. Then run
   `vinyl-bar doctor --test-playback`. This starts music on your player. It
   pauses again if nothing was playing before.

Your distro does not update this binary. Check spotifyd and librespot releases
from time to time. When a release has the fix, remove the drop-in with
`systemctl --user revert spotifyd`.

spotifyd is GPL-3.0. If you give a patched binary to other people, the GPL
requires you to also give them its source and your changes.

## Waybar module (native)

New in 0.3. A small C library that Waybar 0.16 loads as a `cffi` module. It
replaces `custom/vinyl` (next section), which stays as a fallback.

Why: a `custom` module gets no gesture data. Waybar adds up scroll distance
across swipes, so a short swipe can turn the next one into the wrong action,
and it starts a new `vinyl-bar ctl` process for every scroll step (slow). The
native module sees each touchpad gesture from start to end and sends one
short message per action to the running helper.

**Install.** `make install` (section [Install](#install)) builds it and puts
it in `~/.local/lib/vinyl-bar/vinyl_bar_waybar.so`. The Arch package puts it
in `/usr/lib/vinyl-bar/vinyl_bar_waybar.so`. Building needs a C compiler,
meson, pkg-config and the GTK 3 headers:

| Distro | Build packages |
|---|---|
| Arch | `gcc meson pkgconf gtk3` |
| Debian 13 | `gcc libc6-dev meson libgtk-3-dev pkg-config` |
| Fedora | `gcc meson gtk3-devel pkgconf-pkg-config` |

pip does not build it: run `make native` in a clone and use
`build/native/vinyl_bar_waybar.so`.

**Configure.** In `~/.config/waybar/config` put `"cffi/vinyl"` first in
`modules-right` and add (full path; Waybar does not expand `~`):

```jsonc
"cffi/vinyl": {
    "module_path": "/home/you/.local/lib/vinyl-bar/vinyl_bar_waybar.so"
}
```

Optional keys: `"command"` (path to `vinyl-bar` if Waybar cannot find it),
`"min-width"` (touch area in pixels, default 36), `"swipe-reverse"` (`true`
swaps previous and next for this bar), `"tooltip"` (default `true`),
`"debug"` (log every gesture to Waybar's log). Restart Waybar once so it
loads the library. CSS: the icon is `#vinyl` with class `playing`, `paused`
or `off`; see [contrib/waybar/vinyl-bar.css](contrib/waybar/vinyl-bar.css).
Do not add `on-click` or `on-scroll-*` keys: the module handles clicks and
scrolls itself.

The module starts one `vinyl-bar status` per bar (as `custom/vinyl` did)
and starts it again if it stops (after 1, 2, 4 … 30 s).

| On the icon | Result |
|---|---|
| Tap | Open or close the panel |
| Two-finger tap (right click) | Play / pause |
| Two-finger swipe left / right | Previous / next song: one per swipe, as soon as the swipe is clear (~20 ms) |
| Two-finger swipe up / down | Volume follows the fingers like a knob, smoothly: about 1 % per unit of travel (a long swipe is ~15–20 %), sent in 1 % changes at most every 30 ms; up and back down in one swipe works; nothing after the fingers stop |
| Mouse wheel | 5 % per notch |
| Middle click | Nothing |

The touch area is at least 36 px wide and as high as the bar. The panel
setting `swipe_reverse` works here too; the `swipe-reverse` key and the
setting cancel each other out, so use one.

The numbers come from swipes recorded on an ELAN touchpad
([tests/data](tests/data/touchpad-trace-elan.log)); CI replays them. To check
your touchpad, set `"debug": true`, restart Waybar and read its log: each
event shows `scroll finger … -> next` and each message `sent "g-next"`.

## Waybar

Vinyl Bar adds one icon: `custom/vinyl`. The icon shows no text.

| State | Glyph (JetBrainsMono Nerd Font) | CSS class |
|---|---|---|
| Playing | `U+F099A` (record player) | `playing` |
| Paused, or nothing playing | `U+F0960` (disc player) | `paused` |
| Player off, or not logged in | `U+F0960` (disc player) | `off` |

The tooltip shows the title, artist, album and `1:23 / 3:45`, or
`Nothing playing`, `Player is not running` or `Not logged in`.

1. In `~/.config/waybar/config`, put `"custom/vinyl"` in `modules-right` and
   copy the block from [contrib/waybar/vinyl-bar.jsonc](contrib/waybar/vinyl-bar.jsonc).
2. In `~/.config/waybar/style.css`, paste
   [contrib/waybar/vinyl-bar.css](contrib/waybar/vinyl-bar.css). Add
   `#custom-vinyl` to your shared padding and hover rules if you have them.
3. Reload Waybar: `pkill -SIGUSR2 waybar`.

If Waybar cannot find `vinyl-bar`, use the full path (for example
`/home/you/.local/bin/vinyl-bar`) in every line of the block.

Waybar starts `vinyl-bar status` once per bar. It prints one JSON line when
something changes and wakes on D-Bus events, not on a timer. With two monitors,
the first helper takes the bar commands; if it stops, the second takes over
within 5 s.

Test the icon without Spotify: `VINYL_BAR_FAKE=1 vinyl-bar status`
(`VINYL_BAR_FAKE_STATE=paused`, `stopped` or `off` for the other states).

## Touchpad controls

| On the bar icon | Result |
|---|---|
| Tap | Open or close the panel |
| Two-finger tap | Play / pause |
| Two-finger swipe left / right | Previous / next song |
| Two-finger swipe up / down | Volume +5 % / −5 % per scroll event (`custom/vinyl`). The native module changes it smoothly instead, in 1 % changes: see [Waybar module (native)](#waybar-module-native) |
| Middle click | Nothing |

- One swipe changes one song: after a song change, more song events are
  ignored for 1.0 s.
- Volume events are ignored for 0.5 s after a song change, because a sideways
  swipe often moves a little up or down.
- Set `swipe_reverse` to swap previous and next.

**Tune `smooth-scrolling-threshold`** (default 5 in the snippet). It sets how
far you must scroll for one event, on both axes.

1. Run Waybar with the debug log: `pkill waybar; VINYL_BAR_DEBUG=1 waybar`.
   Each event prints a line such as `vinyl-bar status: next ignored at 1234.567`.
2. A long up or down swipe should give about 3 to 6 volume steps. If you get
   too many, raise the value (try 8, then 12). If swipes do nothing, lower it
   (try 3).
3. Change the value in the Waybar config and reload Waybar.

## Desktop setup

### Hyprland

**Blur.** Hyprland draws the blur, not GTK. Lua config:

```lua
hl.layer_rule({
    name = "vinyl-bar-glass",
    match = { namespace = "^vinyl-bar$" },
    blur = true,
    blur_popups = true,
    ignore_alpha = 0.2,
})
```

hyprlang config:

```ini
layerrule = blur on, blur_popups on, ignore_alpha 0.2, match:namespace ^vinyl-bar$
```

Do not match `vinyl-bar-catcher`. That surface is fully transparent and only
catches clicks outside the panel.

**4-finger swipe.** [contrib/hyprland/vinyl-bar.lua](contrib/hyprland/vinyl-bar.lua)
adds a 4-finger swipe anywhere on the screen: left = previous song, right =
next song. It uses the Hyprland Lua config. It uses 4 fingers because a
3-finger sideways swipe switches workspaces. After you add it:

1. Run `hyprctl configerrors`. It must not show
   `Gesture will be overshadowed by a previous gesture`.
2. Make sure that a 3-finger swipe still switches workspaces and a 4-finger
   swipe changes the song.

**Placement.** With `panel_anchor` set to `auto`, the panel opens above the
pointer's x position, 15 px or more from the screen edges. `panel_margin`
(default 56 px) is the distance from the bottom of the screen. The default
fits a Waybar 38 px high with a 10 px bottom margin.

### Sway

- The panel opens at the bottom right of the focused output. For a top bar, set
  `panel_anchor` to `top-right` (or another anchor).
- Sway does not blur. The glass is drawn without blur.
- Example keys for `~/.config/sway/config`:

  ```
  bindsym $mod+m exec vinyl-bar toggle
  bindsym XF86AudioPlay exec vinyl-bar ctl play-pause
  bindsym XF86AudioNext exec vinyl-bar ctl next
  bindsym XF86AudioPrev exec vinyl-bar ctl prev
  ```

### KDE Plasma and other layer-shell compositors

- The panel opens at the bottom right of the output that the compositor
  chooses. Use `panel_anchor` and `panel_margin` to move it next to your panel.
- Add keyboard shortcuts in your desktop's settings for the commands in
  [Without Waybar](#without-waybar).
- Not tested on real hardware.

### GNOME and X11

GNOME and X11 have no layer-shell, so the panel opens as a normal window titled
"Vinyl Bar". The window has no title bar and a fixed size of 420 × 600. Esc
closes it, and it closes when it loses focus. On X11 the round corners need a
compositing window manager. Not tested on real hardware.

To always use the window, set `panel_mode` to `window`.

## Without Waybar

Bind keys to these commands:

| Command | Action |
|---|---|
| `vinyl-bar toggle` | Open the panel, or close it if it is open |
| `vinyl-bar panel` | Open the panel, or bring it to the front |
| `vinyl-bar ctl play-pause` | Play / pause (`toggle` does the same) |
| `vinyl-bar ctl next` / `prev` | Next / previous song |
| `vinyl-bar ctl vol-up` / `vol-down` | Volume +5 % / −5 % |

Without Waybar, `vinyl-bar ctl` does the action itself. This is slower than
with the bar helper, because it must load the player first. The 1.0 s song
lock still applies.

Hyprland (hyprlang) example:

```ini
bind = SUPER, M, exec, vinyl-bar toggle
bind = , XF86AudioPlay, exec, vinyl-bar ctl play-pause
```

## The panel

- Seek: click or drag the seek bar.
- Shuffle, Previous, Play/Pause, Next and Repeat (off → all → one). The heart
  adds the song to Liked Songs or removes it.
- Volume: drag the slider, or scroll on it for 5 % steps.
- Devices: click the device name to list devices and move playback.
- Song menu (right-click, two-finger tap, long press, Shift+F10 or Menu):
  Add to queue, Like, Go to album, Go to artist, Open in Spotify. Play next is
  off, because the Web API can only add songs to the end of the queue.
- Library: Liked Songs, Playlists, Albums and Recently played.
- Search: 5 results per group. **More** shows the full list.
- Queue: click a song to skip to it. Vinyl Bar sends Next until it gets there.
  If the queue changes at the same time, it can stop at another song.
- Gear: song-change notices, swipe direction, cover cache size, clear the
  cache, and log out.
- The small Spotify mark opens the current song or page in Spotify.

| Key | Action |
|---|---|
| Space | Play / pause (not while you type in Search) |
| Ctrl+Left / Ctrl+Right | Previous / next |
| Left / Right | Seek −10 / +10 s (not while you type) |
| Ctrl+F or `/` | Search |
| Ctrl+1 / Ctrl+2 / Ctrl+3 | Library / Search / Queue |
| Esc | Back one page, then close |

Click outside the panel to close it. Tap the bar icon again to close it.

## Settings

The settings file is `~/.config/vinyl-bar/settings.json`. Vinyl Bar uses the
default for each missing or bad value. The gear in the panel changes
`notify_on_track_change`, `swipe_reverse` and `cover_cache_mb`.

| Setting | Default | Values |
|---|---|---|
| `device_name` | `"Vinyl"` | The Spotify Connect name of your local player. Not empty. |
| `mpris_bus_prefix` | `"auto"` | `"auto"`: spotifyd, then the official Spotify app, then any MPRIS player named like Spotify. Or a bus name prefix such as `"org.mpris.MediaPlayer2.spotify"`. |
| `notify_on_track_change` | `false` | `true` shows a desktop notice when the song changes. |
| `swipe_reverse` | `false` | `true` swaps previous and next for swipes and the Hyprland gesture. |
| `cover_cache_mb` | `50` | Cover cache size in MB, more than 0. The gear offers 25, 50, 100 and 200. |
| `vinyl_env_path` | `null` | Path to a `.env` file for a plain `vinyl-bar login`. |
| `panel_mode` | `"auto"` | `"auto"` (layer panel if possible, else a window), `"layer"`, `"window"`. |
| `panel_anchor` | `"auto"` | `"auto"`, `"bottom-right"`, `"bottom-left"`, `"top-right"`, `"top-left"`, `"bottom-center"`, `"top-center"`. |
| `panel_margin` | `56` | Distance in px from the bottom (or top, for top anchors) of the screen, 0 to 1000. |
| `player_watchdog` | `true` | `true`: the bar helper restarts spotifyd when it runs but lost its Spotify connection (see [Troubleshooting](#troubleshooting)). `false` turns this off. |

Example:

```json
{
  "device_name": "Vinyl",
  "panel_anchor": "top-right",
  "panel_margin": 48
}
```

The panel reads the file each time it opens. Restart Waybar after you change
`device_name` or `mpris_bus_prefix`, so the bar helper reads them again.

## vinyl-bar doctor

```sh
vinyl-bar doctor
vinyl-bar doctor --test-playback
```

The doctor prints one line per check: ✓ pass, ✗ fail, – not checked. A `Fix:`
line follows each ✗. It checks:

- Python, PyGObject, GTK 4, libadwaita and gtk4-layer-shell;
- Wayland or X11, and the desktop;
- login, the connection to Spotify and the device named `device_name`;
- the MPRIS player, the spotifyd version and Waybar.

`--test-playback` also tests a single-song play. This starts music on your
player.

The exit code is 0 when these pass: Python 3.11+, PyGObject, GTK 4, libadwaita,
login and Spotify connection. Other ✗ lines do not change the exit code.

## Troubleshooting

Run `vinyl-bar doctor` first.

| Problem | Fix |
|---|---|
| `Port 3000 is busy` during login | Close the program that uses port 3000, then run the login again. |
| Spotify's page shows a redirect URI error | Add `http://127.0.0.1:3000/callback` to your Spotify app exactly. |
| `Not logged in` | Run `vinyl-bar login`. |
| `Spotify Premium is required` | Playback control needs Premium. |
| `Spotify player not found. Start it, or check device_name in the settings` | Start your player. Make sure that its Connect name is the same as `device_name`. The doctor lists the devices that Spotify sees. |
| spotifyd runs (`active (running)`) but Spotify does not list it; the panel says `Spotify player not found` or `Reconnecting the player…`. The spotifyd log shows `Websocket peer does not respond.` | spotifyd lost its Spotify connection and does not reconnect by itself (a librespot bug). The bar helper restarts it for you: when the spotifyd user service is active, no Spotify MPRIS player is present and Spotify has not listed `device_name` for 1 minute, it runs `systemctl --user restart spotifyd`, at most once every 10 minutes. It does nothing while you are offline. To fix it at once: `systemctl --user restart spotifyd`. The doctor shows `spotifyd active but not connected to Spotify`. Turn the watchdog off with `"player_watchdog": false`. Its decisions are in Waybar's log (`vinyl-bar watchdog: …`). |
| `Player is not running` / `spotifyd is stopped.` / `Start your Spotify player.` | Start your player: `systemctl --user start spotifyd`, or open the Spotify app. The Start button shows only for spotifyd with a user service. |
| "This player can't start single songs; playing from the album instead." | Normal on stock spotifyd. See [Single songs on stock spotifyd](#single-songs-on-stock-spotifyd). |
| `Spotify is not answering. Try again in a moment.` | Spotify's servers failed. When your local player is the active device, play, pause, next, previous, seek and volume still work over MPRIS. |
| `Too many requests, try again in N s` | Wait. The panel counts down. |
| A followed playlist shows no songs | In Development Mode, Spotify shows only the songs of playlists you own or collaborate on. Use **Play** on the playlist. |
| The panel opens as a window on Hyprland, Sway or KDE | gtk4-layer-shell is missing or not usable. Check the doctor line for gtk4-layer-shell. |
| The bar icon does not show | Waybar cannot find `vinyl-bar`. Use the full path in the Waybar block. Look in Waybar's output for errors. |
| The icon shows a box, or the fonts look wrong | Install JetBrainsMono Nerd Font and Symbols Nerd Font. |
| A swipe skips too many songs or changes volume too much | Tune `smooth-scrolling-threshold`. See [Touchpad controls](#touchpad-controls). |
| The 4-finger gesture does nothing | Run `hyprctl configerrors`. Another gesture may use 4 fingers sideways. |

## Privacy and data files

Vinyl Bar connects only to Spotify (`accounts.spotify.com`, `api.spotify.com`)
and to the HTTPS image servers that Spotify gives for cover art. It sends no
other data.

| File | Content |
|---|---|
| `~/.config/vinyl-bar/credentials.json` | Client ID, client secret, redirect URI and tokens. Mode 0600, folder 0700. |
| `~/.config/vinyl-bar/settings.json` | Settings. No secrets. |
| `~/.cache/vinyl-bar/covers/` | Cover art cache. |
| `$XDG_RUNTIME_DIR/vinyl-bar.sock` | Control socket of the bar helper. Mode 0600. |
| `$XDG_RUNTIME_DIR/player-watchdog.json` | When the bar helper last restarted spotifyd (for the panel's `Reconnecting the player…`). Mode 0600. |

`XDG_CONFIG_HOME`, `XDG_CACHE_HOME` and `XDG_RUNTIME_DIR` are used when set.
Vinyl Bar does not print or log tokens.

The client secret and the refresh token are stored as plain JSON. Do not put
`~/.config/vinyl-bar` in a dotfiles repository or a backup that is not
encrypted.

`vinyl-bar logout` (or **Log out** in the gear) deletes `credentials.json` and the
whole cache folder. It keeps the settings, an empty lock file and any `.env`
file you imported from. It does not remove access on Spotify's side: to do
that, remove the app under **Manage apps** in your Spotify account.

## Uninstall

1. Run `vinyl-bar logout`.
2. Remove the app:
   - `make install`: `make uninstall PREFIX=$HOME/.local` (the same `PREFIX`).
   - pip: `rm -r ~/.local/share/vinyl-bar-venv`.
   - Arch package: `sudo pacman -R vinyl-bar-git`.
3. Remove the settings: `rm -r ~/.config/vinyl-bar`.
4. Remove the Waybar block, the CSS and the Hyprland or Sway lines that you
   added.
5. Optional: remove the app at <https://developer.spotify.com/dashboard> and
   under **Manage apps** in your Spotify account.

## Development

```sh
make test
```

`make test` runs `python3 -m unittest discover -s tests -v`. Tests that need GTK
and a display skip themselves when there is none. To run them, start a Wayland
compositor with layer-shell first (headless Sway works).

`VINYL_BAR_FAKE=1 vinyl-bar panel` runs the panel with invented data and no
Spotify account.

CI (GitHub Actions) runs on Arch, Debian trixie and Fedora containers. Each job
runs the tests, the GUI tests under headless Sway, `make install`, a pip install
and, on Arch, a PKGBUILD build. See
[packaging/DEPENDENCIES.md](packaging/DEPENDENCIES.md).

Developer notes: [docs/dev/DEVELOPMENT.md](docs/dev/DEVELOPMENT.md) (fake data,
screenshots, panel internals) and [docs/dev/INTERFACE.md](docs/dev/INTERFACE.md)
(module interfaces). Changes: [CHANGELOG.md](CHANGELOG.md).

## License

Public domain: [The Unlicense](LICENSE). Anyone may use, copy, change, sell or
share this code for any purpose, with no conditions.

This covers the Vinyl Bar code in this repository only. The repository contains
no third-party code, fonts or binaries. The screenshots in `docs/images/` show
only Vinyl Bar and invented data. Runtime dependencies are used, not bundled,
and keep their own licenses. spotifyd (GPL-3.0) is a separate program. If you
share a patched spotifyd binary, the GPL requires you to share its source and
patch too. See [THIRD-PARTY.md](THIRD-PARTY.md).

"Spotify" is a trademark of Spotify AB. Vinyl Bar is not made or endorsed by
Spotify.
