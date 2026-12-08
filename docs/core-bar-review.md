# Core and bar security / logic review

Review date: 8 December 2026. Branch: `main`. Starting merge: `13db3de`.
Reviewer model: `gpt-6.1-sol-900k` (OpenAI Codex provider).

Scope: `auth.py`, `api.py`, `player.py`, `status.py`, `ctl.py`, `cli.py`,
shared paths/settings, and their tests. Read `BUILD-BRIEF.md`, `INTERFACE.md`
and the supplied `controls-and-facts.md` research. No host or browser tools,
Spotify credentials, panel worktree changes, README changes, or pushes.

## Findings fixed

Each regression was run and failed before its production fix. Existing tests
were retained; the active-device volume expectation was updated to require an
explicit device ID rather than an implicit account-wide target.

| Fix commit | Finding and correction | Full suite after fix |
| --- | --- | --- |
| `f32bce1` | Fallback next/previous, pause/resume and active volume omitted `device_id`. A phone taking playback between discovery and command could receive it. Pin every fallback command to the freshly selected Vinyl ID. | 259 OK |
| `bc0b0ff` | Credential reads and lock opens followed symlink leaves; saving through a symlink app directory also changed the destination directory mode. Add `private_fs.py`: no-follow opens, owned regular single-link files, private modes, nonblocking FIFO rejection, and no-follow app directory checks. | 262 OK |
| `c4b5103` | Logout did not acquire the refresh lock and unlinked its inode. A concurrent refresh could recreate deleted credentials; a loaded session also kept using a fresh cached token after logout. Serialize deletion with refresh, retain the empty lock inode, and reread credentials before obtaining a token. | 265 OK |
| `95ca254` | Socket startup unconditionally removed any existing path and followed a symlink lock. Preserve regular files, symlinks, foreign-owned sockets, and live listeners even without our lock. Only replace an owned socket whose connect returns connection refused. Require an owned private runtime directory without chmodding a supplied shared directory. | 269 OK |
| `f3ede9c` | Direct ctl used a predictable temporary filename that could overwrite a symlink target, and followed its lock symlink. Use private no-follow locks and random mode-0600 atomic state files; return a short error for unsafe runtime files. | 272 OK |
| `81e1ebf` | Gio imports occurred before the guarded lazy connection, leaking `ModuleNotFoundError` instead of `BusError`. Partial watcher setup also leaked subscriptions on retry. Normalize missing-Gio errors and unwind already-installed subscriptions. | 274 OK |
| `aaf2aba` | Wrong API JSON roots leaked attribute errors; truthy strings in library membership results could falsely mark songs saved. Require object roots (list for library membership), and actual boolean membership values. | 276 OK |
| `bc96e23` | Valid JSON with a non-object settings root crashed; wrong field types could reverse swipes or break device discovery. The predictable settings temporary file also followed symlinks. Validate fields individually, retain valid fields, default corrupt values, and write via private random temporary files. | 279 OK |
| `f9daf56` | Malformed saved expiry/token fields and malformed refresh responses leaked Python exceptions or accepted invalid values. Reject invalid local sessions and bad remote token responses before persisting them. | 282 OK |
| `59dd63d` | Without `XDG_RUNTIME_DIR`, runtime sockets/locks lived in the cache. Logout removed a running helper's socket and ownership lock. Move the fallback into a separately checked per-UID temporary directory, outside the deleted cache. | 283 OK |
| `66036b3` | Deferred Gio imports inside a subcommand and local I/O errors escaped the CLI boundary as tracebacks. Return exit 1 with a short message; continue to expose unrelated programmer import errors. | 285 OK |
| `89a0e98` | Malformed nested images/artists/items/devices/queue collections and playlist owners leaked type/attribute errors. Map these to `ApiError` while retaining support for missing/null collections. | 286 OK |
| `10579f9` | A percent-encoded non-ASCII OAuth state crashed string `compare_digest`, leaving no HTTP response. Compare UTF-8 bytes and return the existing state-mismatch HTTP 400 response. | 287 OK |

## Verification actually run

Baseline:

```text
/usr/bin/python3 -m unittest discover -s tests -q
Ran 258 tests in 8.549s
OK
```

Final code suite, before this documentation-only commit:

```text
/usr/bin/python3 -m unittest discover -s tests -q
ctl best of 5: import 8.2 ms, send 0.04 ms, whole process 16.7 ms (incl. Python start)
Ran 287 tests in 7.691s
OK
```

No skips were reported. Every fix also passed `git diff --check` before commit.
The suite includes real local HTTP callback requests, a private `dbus-daemon`
with a **fake** spotifyd service, real UNIX datagram sockets, and subprocess
status/ctl tests with a real GLib loop and a fake player. Token requests and
Spotify Web API responses are HTTP test doubles. These are not real Spotify
authentication or playback tests.

An optional compound compile/static-tool-discovery command requested approval
and did not execute. No compileall, Ruff, or Bandit result is claimed here.

## Other reviewed behavior

- State generation and PKCE S256 verifier/challenge construction have existing
  tests. Login requests the playback, library, playlist-read and recent-history
  scopes defined by the contract. Scope grants are not confirmed against a real
  account in this review.
- Refreshes use both a per-session thread lock and cross-process flock, reload
  saved tokens after acquiring the lock, and retain a rotated refresh token.
- HTTP requests have timeouts; one 401 refresh/retry is allowed. Network errors,
  403 Premium/forbidden, 404 player-device and 429/quota failures have tests.
- Endpoint paths and payloads were checked against the supplied research and
  interface: playlist `/items` with old/new item field parsing, unified library
  writes/contains, search cap 10, no removed artist-top-tracks endpoint. This
  is a source/contract check, **not** a live endpoint compatibility result.
- MPRIS discovery accepts spotifyd's instance names, not arbitrary media
  players. Watchers cover both spotifyd name families, PropertiesChanged and
  Seeked, filtering property/seek senders against the current spotifyd owner.
- The bar's one-second track debounce and half-second post-track volume guard
  remain covered in helper and cross-process direct-ctl tests. Socket takeover,
  stale cleanup, private socket mode, and replacement-inode cleanup are tested.

## Real Spotify status and remaining checks

**Real Spotify integration is NOT verified.** The coordinator's supplied host
observation was `spotifyd_running=True`, `mpris_name=None`, state `Stopped`,
and no Vinyl Bar credentials. That only establishes local idle discovery; it
cannot prove login, refresh, a successful API call, playback, volume, or audio.
No host was accessed by this review agent. The coordinator owns the real login
and real-account integration pass.

Required host/account checks before claiming working Spotify integration:

1. Complete consent using the registered redirect and imported credentials;
   inspect permissions without printing credentials. Exercise real refresh and
   logout/re-login, including a running panel/helper.
2. Discover Vinyl by name and test idle-to-active transfer, selected track,
   pause/resume, next/previous and volume. With a phone playing, confirm commands
   never go to the phone accidentally. Explicit transfer to Vinyl may stop the
   previous active Connect device by design.
3. Check this Client ID's actual endpoint access: search, library save/remove
   and contains, playlists owned versus followed, and the reported error text.
   Test Premium-required and real quota handling only when those conditions
   occur; do not manufacture a live success claim from simulated responses.
4. Verify real spotifyd name ownership/property/seek changes across activation,
   disconnect and restart; check bar output and controls while credentials are
   absent and after login/logout.
5. Tune physical touchpad scroll thresholds, confirm one swipe/one track,
   verify the post-track volume guard, multi-monitor takeover, and actual audio
   output. Autoplay after a single selected song remains a separate live check.

Limitations: local filesystem protections assume user-selected XDG ancestors
are trusted. They do not sandbox a hostile same-UID process or root. An already
sent HTTP request cannot be recalled by logout; local deletion is not Spotify
server-side token revocation. The retained credential lock contains no tokens.
Panel code and the later panel merge were outside this review; run the complete
suite again after that merge. This report is not a claim that every malformed
remote field or every Spotify account policy variation has been exhausted.
