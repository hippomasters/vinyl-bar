# Focused integrated review

Review date: 8 December 2026. Branch: `main`. Starting commit: `5ab40b8`.
Scope: remaining panel/core integration, not a repeat of `core-bar-review.md`.
This agent used only the container repository and its headless Wayland session;
it did not access the host, browser, credentials or OAuth flow, and did not push.

## Outcome

**Local integration checks pass; do not call the app production-ready or claim
successful selected-track playback yet.** The coordinator reports successful real
OAuth, library reads, transfer, MPRIS state and pause, but a one-track playback
request is rejected by Spotify with a 403 restriction. Large URI-list playback
remains an independent unresolved compatibility check.

## Complete focused checklist

| Area | Result and evidence | Remaining limitation |
| --- | --- | --- |
| Play next versus Add to queue | Fixed misleading success: Play next is disabled and explains the missing insertion operation; Add to queue remains functional. GTK test activates the latter. | No emulated queue-reordering feature was added. |
| Queue jump | Source reviewed; index + 1 consecutive Next commands, one freshly resolved explicit device ID, no context replacement. Added actual-client/HTTP-double test: a second-call 429 stops remaining skips, emits an error, and emits no success. Existing GTK jump test passes. | Best-effort, not atomic. Queue changes, other controls, or remote execution ordering can change the selected destination. Completed skips cannot be undone. Real queue jumping is not verified. |
| Liked Songs pagination | Fixed offsets derived from filtered item counts. Track-list pages and the play worker now use server offset + limit. An empty filtered page no longer prematurely ends the play scan; the list advances through empty pages. New GTK regressions exercise these paths. | Reading the full library precedes playback and can take time or encounter rate limits. No cancellation of already-running HTTP calls is claimed. |
| Liked Songs >100 URIs | Existing fake GTK test submits 248 URIs; it passes. Reviewed the actual client: it submits the URI array in one request, without chunking or a client-side length limit. | **Not a live limit test.** No verified maximum, >100 live acceptance, full-library acceptance or continuation protocol is established. Do not invent a 100-URI cap, silently truncate, or send successive Play calls (which would replace playback). |
| Real signatures/device targets | `make_real` constructs lazily without login/network. Existing actual-client transport tests cover explicit target IDs on panel playback writes; added saved-track URI-to-play-payload check. Transfer remains an explicit device-ID operation. | A fresh name lookup is not a guarantee against duplicate device names. Host multi-device behavior remains a separate check. |
| URI parsing and observed 403 | `_track` copies the saved track's `uri` string unchanged; `saved_tracks` unwraps `items[].track`. Added a fixture using this shape and the coordinator's reported 403 error shape, passed through the actual client and controller. | No captured live saved-track JSON/URI was supplied to this agent. This establishes local mapping/payload behavior, not the validity or playability of the coordinator's particular URI. |
| Error propagation/no false success | Fixed the observed playback-restriction error being reduced to a vague Forbidden message. Player-path 403 restriction responses now display a specific safe message. The new actual-client test confirms the old displayed track remains and no success info is emitted. Existing optimistic rollback, login, Premium, network and rate-limit tests pass. | The restriction message does not diagnose its remote cause. No bypass, automatic repeated play or unsupported payload workaround was added. |
| Startup/single instance/close | Ran real subprocess probe against container headless Wayland and private D-Bus: second toggle closes; exclusive-keyboard Esc closes; transparent-catcher outside click closes. All three returned true, exit 0, no panel traceback. Startup/cleanup and worker-result suppression were source reviewed. | Not Hyprland/real-hardware validation. A running HTTP request is not forcibly aborted; executor workers can outlive surface destruction briefly. |
| Image transport | Fixed HTTPS-to-HTTP redirect downgrade. A real urllib opener with mocked transport responses now rejects the redirect before an HTTP request. Timeout and bounded image-byte reads remain. No Spotify auth header is attached to image downloads. | HTTPS URLs are not a hostname allowlist or SSRF sandbox. No real image-server fetch is claimed by this regression. |
| Image files/logout | Retained earlier random private temporary files and symlink rejection. Fixed a remaining close/preparation race: cache directory creation/cache-hit handling now holds the same lock as close, so a worker cannot prepare a directory after close returns. New threaded regression failed first, then passed. Existing late-download-close regression passes. | XDG ancestors are trusted; hostile same-UID/root access is outside this protection. CLI logout alone cannot recall an already-sent remote request. |
| Logout errors | Public CLI helper tests cover command, nonzero exit and timeout; panel closes only on successful helper completion. Source reviewed quiescing of controller and cover workers before local deletion. | Live logout/re-login is not exercised here. If the logout helper fails, the panel reports the error but its polling/covers have already stopped; close/reopen to resume. |
| README/public readiness | Corrected queue semantics, large-library claims, fake-only evidence, Cairo install dependency, logout retention/revocation wording, HTTPS redirects and development status. Removed stale pre-merge fake-player wording. Tracked filenames contain no `.env`/credentials file. Compile and whitespace checks pass. | No tracked LICENSE/COPYING file exists. A license must be chosen before presenting an openly reusable public release (done later: The Unlicense). No exhaustive secret-history audit or clean-machine package installation is claimed. |
| Visual/host scope | Prior rendered-screen path was supplied as context only; no new screenshots or visual reapproval were performed. | Blur, fractional scaling, physical touchpad behavior, actual audio and host placement remain coordinator/user checks. |

## Fixes and test-first evidence

Each production fix below had a focused failing regression before its change:

1. `PanelGtkTest.test_song_menu_actions`: failed because Play next was enabled;
   passed after disabling the unsupported operation and retaining Add to queue.
2. `CoverDownloadSafetyTest.test_https_redirect_cannot_downgrade_to_http`:
   failed because the downgrade succeeded; passed after HTTPS-only redirects.
3. `CoverFileSafetyTest.test_close_waits_for_directory_preparation_before_logout_deletes_it`:
   failed because close returned during preparation; passed after serialization.
4. `DeviceIntegrationTest.test_saved_track_uri_is_sent_unchanged_and_restriction_is_reported`:
   payload/URI assertions passed, then failed on the missing restriction detail;
   passed after the narrow error-message mapping.
5. `PanelGtkTest.test_liked_playback_advances_by_server_page_not_filtered_count`:
   failed with offsets `[0]` instead of `[0, 50]`; passed after worker pagination fix.
6. `PanelGtkTest.test_liked_list_pages_use_server_offsets_after_filtered_tracks`:
   failed with offsets `[0, 1]` instead of `[0, 50]`; passed after list pagination fix.

The queue partial-failure test is added coverage of existing behavior, not a new
production fix. Prior selected-device and cover-symlink fixes from `5ab40b8` were
retained, not rewritten. No broad core refactoring was performed.

## Exact verification

Focused test commands used `PYTHONPATH=/usr/lib/python3/dist-packages:$PWD:tests`
for integrated/GTK tests and `PYTHONPATH=$PWD:tests` for pure cover safety tests.
GTK commands additionally used `XDG_RUNTIME_DIR=/tmp/xdg-rt`,
`WAYLAND_DISPLAY=wayland-1` and `dbus-run-session -- /usr/bin/python3 -m unittest`.
The test names above identify each red/green run. Integrated coverage also passed:

```sh
PYTHONPATH=/usr/lib/python3/dist-packages:$PWD:tests /usr/bin/python3 -m unittest test_integrated_review -q
# Ran 6 tests; OK
```

Final full suite after all production/test changes:

```sh
XDG_RUNTIME_DIR=/tmp/xdg-rt WAYLAND_DISPLAY=wayland-1 \
  PYTHONPATH=/usr/lib/python3/dist-packages:$PWD \
  dbus-run-session -- /usr/bin/python3 -m unittest discover -s tests -q
# Ran 385 tests in 37.087s
# OK (no skips reported)
```

Process probe:

```sh
XDG_RUNTIME_DIR=/tmp/xdg-rt WAYLAND_DISPLAY=wayland-1 \
  VINYL_BAR_TEST_POINTER=<pointer-helper> \
  PYTHONPATH=/usr/lib/python3/dist-packages:$PWD \
  dbus-run-session -- /usr/bin/python3 tests/panel_process_probe.py
# second_toggle_closes: true
# exclusive_keyboard_escape_closes: true
# transparent_catcher_outside_click_closes: true
```

The existing pointer helper's source was inspected. Running it from its first
temporary location failed with permission denied despite its executable mode.
A copy installed with `install -m 700` into a container-local path
provided a container-local executable for the successful rerun; no host input
was generated. First-frame probe timings were 350/370/320 ms on that rerun;
these are process-start/container measurements, not real-hardware performance claims.

Also run successfully: `/usr/bin/python3 -m compileall -q vinyl_bar tests` and
`git diff --check`. No independent second reviewer, Ruff or Bandit result is
claimed. External documentation extraction failed because its configured backend
was search-only; a subsequent research request required approval and did not run.
No unsupported external limit claim is based on those attempts.

## Coordinator-supplied live results (not run by this agent)

The coordinator reported during this review:

- OAuth success; the actual API lists the account's playlists and liked tracks
  (a library of several hundred liked tracks).
- spotifyd renamed to Vinyl, autoplay enabled, service active.
- `transfer(Vinyl, false)` succeeded; readback unexpectedly showed an old track
  playing. This is not evidence of a successful selected-track start.
- A one-liked-track `play(uris=[...], device_id=...)` returned HTTP 403:
  message `Player command failed: Restriction violated`, reason `UNKNOWN`.
  A raw request with only URIs also failed, excluding `position_ms` alone as a
  demonstrated explanation. This is a single-URI failure, not evidence for a
  >100-URI limit.
- Device reported active, unrestricted and volume-capable. Those flags do not
  establish that a particular Play request will be accepted.
- An MPRIS name `org.mpris.MediaPlayer2.spotifyd.instance<pid>` appeared;
  `Player.state` reported Playing. Explicit pause succeeded and API readback
  confirmed `is_playing=False`.

These reports strengthen the real discovery/read/pause evidence but do not prove
selected-track playback, resume, refresh, logout/re-login, queue operations,
autoplay continuation or actual audio. The fixture replay is explicitly not live.

## Release blockers / required follow-up

1. Resolve or characterize the live single-track 403 restriction; inspect the
   exact live saved-track URI/availability and compare another playable track or
   context on the same account/device. Confirm actual selected-track readback
   and audio. No speculative parser rewrite is justified by current evidence.
2. Once a single track works, establish URI-list limits with controlled live
   boundary requests (including 100/101) before claiming all-liked playback.
   Choose an explicit supported continuation strategy if a limit is confirmed;
   test failures without silent truncation or replacement of existing playback.
3. Complete host/account checks listed in `core-bar-review.md`, especially
   multi-device targeting, real queue best-effort behavior, refresh/logout,
   Hyprland blur/scale/placement, gestures and audio. Do not equate fake screens
   or the headless compositor probe with those checks.
4. Choose/add a license and verify a clean-machine install and repository URL
   before publishing release instructions as validated public onboarding.
