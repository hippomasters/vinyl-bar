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
