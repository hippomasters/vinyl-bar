# Vinyl Bar — build brief (approved decisions, 8 Dec 2026)

Owner: Aditya Gadwal (GitHub `hippomasters`). Public repo `hippomasters/vinyl-bar` (not created yet; the coordinator creates and pushes it after review).
Commits: author `Aditya Gadwal <237522030+hippomasters@users.noreply.github.com>` (already the git global config). Never push. Never commit secrets, tokens or a Client ID.

## Source documents (read all before coding)
- Spec: `/workspace/hermes/spotify-menu/SPEC.md` (sections 1–13; section 13 lists final decisions and overrides earlier sections).
- Approved look: `/workspace/hermes/spotify-menu/mockups/B/*.png` and `mockups/B/README.md` (exact sizes, colours, fonts, positions). Implement this look; do not redesign.
- Research with sources: `/workspace/hermes/spotify-menu/research/controls-and-facts.md`.
- Interface contract: `docs/INTERFACE.md` in this repo. Follow it exactly so the parts fit together.

## Final decisions (override anything older)
1. Name **Vinyl Bar**, command `vinyl-bar`. Python package `vinyl_bar`.
2. **Start on tap**: no background service for the panel. The only long-running process is the Waybar status helper (`vinyl-bar status`), started by Waybar itself.
3. Panel: GTK4 + libadwaita + gtk4-layer-shell (Python, PyGObject). Load `libgtk4-layer-shell.so` with `ctypes.CDLL` **before** importing `gi`. Anchored bottom-right, 8 px above the bar, horizontally centred on the bar icon (x from `hyprctl cursorpos` at tap time and monitor geometry from `hyprctl -j monitors`; handle scale), at least 15 px from screen edge. Keyboard mode EXCLUSIVE while open (Esc works). Click outside closes: transparent full-screen layer below the panel. A second tap on the icon closes it (single instance via `Gtk.Application` id `io.github.hippomasters.VinylBar`).
4. Look: minimal glass, fuzzel cream `#f0e8d8`, fonts per mockup README. No Vinyl web-app colours/fonts.
5. Compact Now Playing while Search has focus or a list is scrolled (approved).
6. Bar icon glyphs (JetBrainsMono Nerd Font): playing `U+F099A` (md-record_player) white `#FFFFFF`; paused `U+F0960` (md-disc_player) grey `#888888`; player off / not logged in `U+F0960` dark grey `#555555`. No text on the bar. Module name `custom/vinyl`, first item of `modules-right`.
7. Bar controls (touchpad):
   | Action | Result |
   |---|---|
   | Tap (left click) | Open / close panel |
   | Two-finger tap (right click) | Play / pause |
   | Two-finger swipe left / right | Previous / next song; one swipe = one song (lock 1.0 s) |
   | Two-finger swipe up / down | Volume +5 % / −5 % of the Vinyl device; ignore volume events for 0.5 s after a song change |
   | Middle click | Nothing |
   | Hover | Tooltip: title, artist, album, `m:ss / m:ss`; or `Nothing playing`; or `Player is not running`; or `Not logged in` |
   Waybar spawns a process per event, so `vinyl-bar ctl <cmd>` must send the command to the running status helper over a UNIX socket; the helper owns the debounce locks. Waybar options: `on-scroll-left/right/up/down`, `smooth-scrolling-threshold` (start at 5, document how to tune), `exec-on-event: false`.
8. Hyprland: 4-finger swipe left/right anywhere = previous/next (Lua gesture snippet; must not clash with the existing 3-finger workspace swipe). Ship as `contrib/hyprland/vinyl-bar.lua` snippet; the coordinator installs it.
9. Search pick: "same as Spotify" = play only that song; spotifyd `autoplay = true` continues with similar songs (coordinator sets this on the host).
10. spotifyd device name becomes `Vinyl` (coordinator changes the host config). Always find the device by **name** (`Vinyl`, configurable), never store its ID.
11. Login: reuse the Vinyl app's Spotify credentials. `vinyl-bar login --import-env <path>` reads `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `REDIRECT_URI` from a `.env` file (default path configurable; on the owner's laptop `~/Projects_Archive/03_Applications/vinyl/.env`), or `--client-id`/prompt. Redirect URI `http://127.0.0.1:3000/callback` (already registered). Authorization Code flow (with secret) — or PKCE if no secret given. Store everything in `$XDG_CONFIG_HOME/vinyl-bar/credentials.json` mode 0600 (dir 0700). Refresh automatically.
12. Spotify Development Mode limits (research §5): no artist top tracks (artist page = albums only); search ≤10 per type per request (show 5, "More" pages by 10); playlist items may fail for followed playlists → show a clear message; like/save via `PUT/DELETE /me/library` and `GET /me/library/contains`; 429 may carry `QUOTA_EXCEEDED`; Premium cannot be read from `/me` → detect from player errors (403 `PREMIUM_REQUIRED`).
13. Spotify policy: Spotify attribution in the panel (small "Spotify" mark/text per policy), "Open in Spotify" link on items, `vinyl-bar logout` deletes all local user data (credentials, cache).
14. Independence: no Hermes files, tools or processes.
15. Dependencies: only what the owner's Arch host already has: Python 3.14 (code must also run on 3.13), python-requests, PyGObject 3.58, GTK 4.24, libadwaita 1.10, gtk4-layer-shell 1.3, playerctl (optional). D-Bus via `Gio` (GDBus). Tests use stdlib `unittest` only.
16. Cover art cache `$XDG_CACHE_HOME/vinyl-bar/covers`, max 50 MB, oldest removed first.

## Process rules
- Test first (red → green) for logic. UI: snapshot/structure tests where practical, plus rendered screenshots compared to the mockups.
- Small clear commits on your branch only. Do not touch other agents' files except where INTERFACE.md says.
- Work only in the sandbox. **Do not touch the owner's host** (no browser/host tools, no `/home/Master` writes). The coordinator does all host installs and real-laptop tests.
- Plain, short English in README/docs/comments/errors. No AI filler.
- Final answer: branch, commits, files, test command + real output, what is not verified, model name.
