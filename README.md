# Vinyl Bar

A Spotify mini player for Waybar on Hyprland. It plays through spotifyd.

## Install

You need Python 3.13 or newer, `python-requests`, `python-gobject`, GTK 4,
libadwaita, `gtk4-layer-shell` and a running `spotifyd` user service with
MPRIS on (`use_mpris = true`). On Arch:

```sh
sudo pacman -S --needed python-requests python-gobject gtk4 libadwaita gtk4-layer-shell spotifyd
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

This deletes all local user data: the credentials file and the whole cache
folder (cover art). Your settings file stays.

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
| Paused, or nothing playing | `U+F0960` | `paused` | `#888888` |
| Player off, or not logged in | `U+F0960` | `off` | `#555555` |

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

Hover keeps the state colour (grey stays grey) and only adds the glow.
Otherwise a paused icon would turn white on hover and look like it is playing.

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
