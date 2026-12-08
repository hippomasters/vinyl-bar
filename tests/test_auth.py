"""Tests for vinyl_bar.auth. No network: HTTP is faked at the requests.Session level."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

import requests

from vinyl_bar import auth, errors, paths


def make_response(status: int, body=None, headers: dict | None = None) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status
    resp.headers.update(headers or {})
    if body is None:
        resp._content = b""
    elif isinstance(body, (bytes, str)):
        resp._content = body.encode() if isinstance(body, str) else body
    else:
        resp._content = json.dumps(body).encode()
        resp.headers.setdefault("Content-Type", "application/json")
    return resp


class FakeHTTP(requests.Session):
    """requests.Session that records calls and returns queued responses."""

    def __init__(self, responses=()):
        super().__init__()
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):  # noqa: D401 - requests API
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError(f"unexpected request {method} {url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class TempHome(unittest.TestCase):
    """Points XDG config/cache dirs at a temp dir for each test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        patcher = mock.patch.dict(
            os.environ,
            {"XDG_CONFIG_HOME": str(root / "config"), "XDG_CACHE_HOME": str(root / "cache")},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_creds(self, **over):
        data = {
            "client_id": "cid",
            "client_secret": "secret",
            "redirect_uri": "http://127.0.0.1:3000/callback",
            "refresh_token": "rt-1",
            "access_token": "at-1",
            "expires_at": time.time() + 3600,
            "scope": " ".join(auth.SCOPES),
        }
        data.update(over)
        auth.save_credentials(data)
        return data


# ---------------------------------------------------------------- .env parsing


class ImportEnvTests(unittest.TestCase):
    def write(self, text: str) -> str:
        fd, path = tempfile.mkstemp(suffix=".env")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        Path(path).write_text(text, encoding="utf-8")
        return path

    def test_reads_plain_values(self):
        path = self.write(
            "SPOTIFY_CLIENT_ID=abc123\nSPOTIFY_CLIENT_SECRET=s3cr3t\n"
            "REDIRECT_URI=http://127.0.0.1:3000/callback\n"
        )
        self.assertEqual(
            auth.import_env(path), ("abc123", "s3cr3t", "http://127.0.0.1:3000/callback")
        )

    def test_quotes_comments_export_and_spaces(self):
        path = self.write(
            "# Vinyl app\n"
            "\n"
            "export SPOTIFY_CLIENT_ID = \"abc 123\"\n"
            "SPOTIFY_CLIENT_SECRET='has#hash'  # trailing comment\n"
            "REDIRECT_URI=http://127.0.0.1:3000/callback # comment\n"
            "OTHER=1\n"
            "not a valid line\n"
        )
        self.assertEqual(
            auth.import_env(path), ("abc 123", "has#hash", "http://127.0.0.1:3000/callback")
        )

    def test_unquoted_hash_without_space_is_kept(self):
        path = self.write("SPOTIFY_CLIENT_ID=ab#c\n")
        self.assertEqual(auth.import_env(path)[0], "ab#c")

    def test_missing_secret_and_redirect_use_defaults(self):
        path = self.write("SPOTIFY_CLIENT_ID=abc\n")
        self.assertEqual(auth.import_env(path), ("abc", None, auth.DEFAULT_REDIRECT_URI))

    def test_empty_secret_is_none(self):
        path = self.write("SPOTIFY_CLIENT_ID=abc\nSPOTIFY_CLIENT_SECRET=\n")
        self.assertIsNone(auth.import_env(path)[1])

    def test_spotify_redirect_uri_key_also_works(self):
        path = self.write("SPOTIFY_CLIENT_ID=abc\nSPOTIFY_REDIRECT_URI=http://localhost:8888/cb\n")
        self.assertEqual(auth.import_env(path)[2], "http://localhost:8888/cb")

    def test_missing_client_id_is_an_error(self):
        path = self.write("SPOTIFY_CLIENT_SECRET=x\n")
        with self.assertRaises(errors.VinylBarError) as cm:
            auth.import_env(path)
        self.assertIn("SPOTIFY_CLIENT_ID", cm.exception.user_message)

    def test_missing_file_is_an_error(self):
        with self.assertRaises(errors.VinylBarError) as cm:
            auth.import_env("/nonexistent/dir/.env")
        self.assertIn("not found", cm.exception.user_message.lower())

    def test_error_never_contains_secret(self):
        path = self.write("SPOTIFY_CLIENT_SECRET=topsecretvalue\n")
        with self.assertRaises(errors.VinylBarError) as cm:
            auth.import_env(path)
        self.assertNotIn("topsecretvalue", str(cm.exception))


# ---------------------------------------------------------------- redirect URI


class RedirectUriTests(unittest.TestCase):
    def test_valid_loopback_uris(self):
        self.assertEqual(
            auth.validate_redirect_uri("http://127.0.0.1:3000/callback"),
            ("127.0.0.1", 3000, "/callback"),
        )
        self.assertEqual(
            auth.validate_redirect_uri("http://localhost:8888/cb"), ("localhost", 8888, "/cb")
        )
        self.assertEqual(auth.validate_redirect_uri("http://[::1]:3000/x"), ("::1", 3000, "/x"))

    def test_rejects_non_loopback_or_https_or_no_port(self):
        for bad in (
            "https://127.0.0.1:3000/callback",
            "http://example.com:3000/callback",
            "http://192.168.1.2:3000/callback",
            "http://127.0.0.1/callback",
            "ftp://127.0.0.1:3000/callback",
            "http://127.0.0.1:3000",
            "not a uri",
            "",
        ):
            with self.subTest(bad=bad), self.assertRaises(errors.VinylBarError):
                auth.validate_redirect_uri(bad)


# ---------------------------------------------------------------- URL + PKCE


class AuthorizeUrlTests(unittest.TestCase):
    def test_scopes_match_spec(self):
        self.assertEqual(
            set(auth.SCOPES),
            {
                "user-read-playback-state",
                "user-modify-playback-state",
                "user-read-currently-playing",
                "user-library-read",
                "user-library-modify",
                "playlist-read-private",
                "playlist-read-collaborative",
                "user-read-recently-played",
            },
        )

    def test_url_with_secret_has_no_pkce(self):
        url = auth.authorize_url("cid", "http://127.0.0.1:3000/callback", "st")
        parts = urllib.parse.urlsplit(url)
        self.assertEqual(parts.netloc, "accounts.spotify.com")
        q = dict(urllib.parse.parse_qsl(parts.query))
        self.assertEqual(q["client_id"], "cid")
        self.assertEqual(q["response_type"], "code")
        self.assertEqual(q["redirect_uri"], "http://127.0.0.1:3000/callback")
        self.assertEqual(q["state"], "st")
        self.assertEqual(q["scope"].split(), list(auth.SCOPES))
        self.assertNotIn("code_challenge", q)

    def test_url_with_pkce(self):
        url = auth.authorize_url("cid", "http://127.0.0.1:3000/callback", "st", "chal")
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.assertEqual(q["code_challenge"], "chal")
        self.assertEqual(q["code_challenge_method"], "S256")

    def test_pkce_pair(self):
        verifier, challenge = auth.make_pkce()
        self.assertTrue(43 <= len(verifier) <= 128)
        expected = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        self.assertEqual(challenge, expected)
        self.assertNotEqual(auth.make_pkce()[0], verifier)


# ---------------------------------------------------------------- credentials file


class CredentialPathReviewTests(TempHome):
    def test_read_rejects_symlink_credentials(self):
        self.write_creds()
        target = paths.config_dir() / "elsewhere.json"
        paths.credentials_file().rename(target)
        paths.credentials_file().symlink_to(target)
        with self.assertRaises(errors.NotLoggedIn):
            auth.read_credentials()

    def test_save_rejects_symlink_config_directory(self):
        target = Path(self.tmp.name) / "elsewhere"
        target.mkdir(mode=0o755)
        paths.config_dir().parent.mkdir(parents=True)
        paths.config_dir().symlink_to(target, target_is_directory=True)
        with self.assertRaises(errors.VinylBarError):
            self.write_creds()
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)
        self.assertFalse((target / "credentials.json").exists())

    def test_refresh_rejects_symlink_lock(self):
        self.write_creds(expires_at=0)
        target = Path(self.tmp.name) / "victim"
        target.write_text("untouched")
        (paths.config_dir() / auth._LOCK_NAME).symlink_to(target)
        with self.assertRaises(errors.VinylBarError):
            auth.load_session(http=FakeHTTP()).access_token()
        self.assertEqual(target.read_text(), "untouched")


class CredentialsFileTests(TempHome):
    def test_save_sets_private_modes(self):
        self.write_creds()
        f = paths.credentials_file()
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(f.parent.stat().st_mode), 0o700)
        self.assertEqual(auth.read_credentials()["refresh_token"], "rt-1")

    def test_save_fixes_loose_dir_mode(self):
        paths.config_dir().mkdir(parents=True, mode=0o755)
        os.chmod(paths.config_dir(), 0o755)
        self.write_creds()
        self.assertEqual(stat.S_IMODE(paths.config_dir().stat().st_mode), 0o700)

    def test_save_is_atomic_no_temp_left(self):
        self.write_creds()
        self.write_creds(access_token="at-2")
        names = sorted(p.name for p in paths.config_dir().iterdir())
        self.assertEqual([n for n in names if n != ".credentials.lock"], ["credentials.json"])

    def test_read_missing_raises_not_logged_in(self):
        with self.assertRaises(errors.NotLoggedIn):
            auth.read_credentials()

    def test_read_corrupt_raises_not_logged_in(self):
        paths.config_dir().mkdir(parents=True)
        paths.credentials_file().write_text("{nope")
        with self.assertRaises(errors.NotLoggedIn):
            auth.read_credentials()

    def test_read_without_refresh_token_raises_not_logged_in(self):
        self.write_creds(refresh_token="")
        with self.assertRaises(errors.NotLoggedIn):
            auth.load_session()


# ---------------------------------------------------------------- session / refresh


class SessionTests(TempHome):
    def token_ok(self, **over):
        body = {"access_token": "at-new", "token_type": "Bearer", "expires_in": 3600}
        body.update(over)
        return make_response(200, body)

    def test_corrupt_required_token_fields_raise_not_logged_in(self):
        for fields in ({"client_id": []}, {"refresh_token": 4}, {"access_token": ["x"]}):
            with self.subTest(fields=fields):
                self.write_creds(**fields)
                with self.assertRaises(errors.NotLoggedIn):
                    auth.load_session(http=FakeHTTP()).access_token()

    def test_corrupt_expiry_raises_not_logged_in_without_network(self):
        for expiry in ("not a time", {}, float("inf"), float("nan")):
            with self.subTest(expiry=expiry):
                self.write_creds(expires_at=expiry)
                with self.assertRaises(errors.NotLoggedIn):
                    auth.load_session(http=FakeHTTP()).access_token()

    def test_malformed_token_response_is_api_error(self):
        for fields in ({"expires_in": []}, {"expires_in": -1},
                       {"access_token": 123}, {"refresh_token": ["bad"]}):
            with self.subTest(fields=fields):
                self.write_creds(expires_at=0)
                http = FakeHTTP([self.token_ok(**fields)])
                with self.assertRaises(errors.ApiError):
                    auth.load_session(http=http).access_token()
                self.assertEqual(auth.read_credentials()["access_token"], "at-1")

    def test_fresh_token_is_used_without_refresh(self):
        self.write_creds()
        http = FakeHTTP()
        s = auth.load_session(http=http)
        self.assertEqual(s.access_token(), "at-1")
        self.assertEqual(http.calls, [])
        self.assertIs(s.http, http)

    def test_refresh_when_less_than_60s_left_with_secret(self):
        self.write_creds(expires_at=time.time() + 59)
        http = FakeHTTP([self.token_ok()])
        s = auth.load_session(http=http)
        self.assertEqual(s.access_token(), "at-new")
        method, url, kw = http.calls[0]
        self.assertEqual((method, url), ("POST", auth.TOKEN_URL))
        self.assertEqual(kw["data"], {"grant_type": "refresh_token", "refresh_token": "rt-1"})
        self.assertEqual(kw["auth"], ("cid", "secret"))
        self.assertTrue(kw["timeout"])
        saved = auth.read_credentials()
        self.assertEqual(saved["access_token"], "at-new")
        self.assertEqual(saved["refresh_token"], "rt-1")  # kept when not rotated
        self.assertGreater(saved["expires_at"], time.time() + 3000)

    def test_refresh_pkce_sends_client_id_and_stores_rotated_token(self):
        self.write_creds(client_secret=None, expires_at=0)
        http = FakeHTTP([self.token_ok(refresh_token="rt-2")])
        s = auth.load_session(http=http)
        self.assertEqual(s.access_token(), "at-new")
        _, _, kw = http.calls[0]
        self.assertEqual(
            kw["data"], {"grant_type": "refresh_token", "refresh_token": "rt-1", "client_id": "cid"}
        )
        self.assertIsNone(kw.get("auth"))
        self.assertEqual(auth.read_credentials()["refresh_token"], "rt-2")

    def test_forced_refresh(self):
        self.write_creds()
        http = FakeHTTP([self.token_ok()])
        s = auth.load_session(http=http)
        s.refresh()
        self.assertEqual(s.access_token(), "at-new")

    def test_refresh_adopts_token_written_by_other_process(self):
        self.write_creds(expires_at=0)
        http = FakeHTTP()
        s = auth.load_session(http=http)
        # Another process refreshed in the meantime.
        self.write_creds(access_token="at-other", expires_at=time.time() + 3600)
        self.assertEqual(s.access_token(), "at-other")
        self.assertEqual(http.calls, [])

    def test_invalid_grant_raises_not_logged_in(self):
        self.write_creds(expires_at=0)
        http = FakeHTTP([make_response(400, {"error": "invalid_grant"})])
        with self.assertRaises(errors.NotLoggedIn):
            auth.load_session(http=http).access_token()

    def test_connection_error_raises_no_connection(self):
        self.write_creds(expires_at=0)
        http = FakeHTTP([requests.ConnectionError("boom")])
        with self.assertRaises(errors.NoConnection):
            auth.load_session(http=http).access_token()

    def test_timeout_raises_no_connection(self):
        self.write_creds(expires_at=0)
        http = FakeHTTP([requests.Timeout("slow")])
        with self.assertRaises(errors.NoConnection):
            auth.load_session(http=http).access_token()

    def test_429_raises_rate_limited(self):
        self.write_creds(expires_at=0)
        http = FakeHTTP([make_response(429, {}, {"Retry-After": "7"})])
        with self.assertRaises(errors.RateLimited) as cm:
            auth.load_session(http=http).access_token()
        self.assertEqual(cm.exception.retry_after, 7)

    def test_server_error_raises_api_error(self):
        self.write_creds(expires_at=0)
        http = FakeHTTP([make_response(503, "down")])
        with self.assertRaises(errors.ApiError):
            auth.load_session(http=http).access_token()

    def test_tokens_not_in_repr(self):
        self.write_creds()
        s = auth.load_session(http=FakeHTTP())
        self.assertNotIn("at-1", repr(s))
        self.assertNotIn("rt-1", repr(s))
        self.assertNotIn("secret", repr(s))


# ---------------------------------------------------------------- logout


class LogoutTests(TempHome):
    def test_logout_waits_for_refresh_and_does_not_resurrect_credentials(self):
        self.write_creds(expires_at=0)
        entered, release, logout_started = threading.Event(), threading.Event(), threading.Event()
        failures = []

        class DelayedHTTP(FakeHTTP):
            def request(self, *args, **kwargs):
                entered.set()
                if not release.wait(3):
                    raise AssertionError("refresh did not get released")
                return make_response(200, {"access_token": "new", "expires_in": 3600})

        session = auth.load_session(http=DelayedHTTP())

        def refresh():
            try:
                session.access_token()
            except Exception as exc:  # noqa: BLE001 - the test records any failure
                failures.append(exc)

        def logout():
            logout_started.set()
            auth.logout()

        refresher = threading.Thread(target=refresh)
        refresher.start()
        self.assertTrue(entered.wait(2))
        quitter = threading.Thread(target=logout)
        quitter.start()
        self.assertTrue(logout_started.wait(2))
        quitter.join(0.1)
        release.set()
        refresher.join(3)
        quitter.join(3)
        self.assertFalse(refresher.is_alive() or quitter.is_alive())
        self.assertEqual(failures, [])
        self.assertFalse(paths.credentials_file().exists())

    def test_loaded_session_stops_using_cached_token_after_logout(self):
        self.write_creds()
        session = auth.load_session(http=FakeHTTP())
        auth.logout()
        with self.assertRaises(errors.NotLoggedIn):
            session.access_token()

    def test_logout_keeps_the_lock_inode(self):
        self.write_creds()
        with auth._file_lock():
            inode = (paths.config_dir() / auth._LOCK_NAME).stat().st_ino
        auth.logout()
        self.assertTrue((paths.config_dir() / auth._LOCK_NAME).exists())
        self.assertEqual((paths.config_dir() / auth._LOCK_NAME).stat().st_ino, inode)

    def test_logout_keeps_fallback_runtime_socket_and_ownership_lock(self):
        from vinyl_bar.status import ControlServer
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": ""}), \
                mock.patch("tempfile.gettempdir", return_value=self.tmp.name):
            server = ControlServer()
            self.addCleanup(server.close)
            self.assertTrue(server.acquire())
            inode = server.path.stat().st_ino
            auth.logout()
            self.assertTrue(server.path.exists())
            self.assertEqual(server.path.stat().st_ino, inode)
            second = ControlServer()
            self.addCleanup(second.close)
            self.assertFalse(second.acquire())

    def test_logout_removes_credentials_and_cache(self):
        self.write_creds()
        covers = paths.covers_dir()
        covers.mkdir(parents=True)
        (covers / "a.jpg").write_bytes(b"x")
        auth.logout()
        self.assertFalse(paths.credentials_file().exists())
        self.assertFalse(paths.cache_dir().exists())

    def test_logout_keeps_settings(self):
        self.write_creds()
        paths.settings_file().write_text("{}")
        auth.logout()
        self.assertTrue(paths.settings_file().exists())

    def test_logout_when_nothing_exists_is_fine(self):
        auth.logout()


# ---------------------------------------------------------------- full login flow


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read().decode()


class CallbackStateReviewTests(unittest.TestCase):
    def test_non_ascii_state_is_rejected_with_http_400(self):
        server = auth._CallbackServer("127.0.0.1", 0, "/callback", "expected")
        self.addCleanup(server.server_close)
        server.timeout = 2
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        url = f"http://127.0.0.1:{server.server_port}/callback?state=%E2%98%83&code=no"
        code, _ = get(url)
        self.assertEqual(code, 400)
        self.assertEqual(server.result[0], "error")


class LoginTests(TempHome):
    def setUp(self):
        super().setUp()
        self.port = free_port()
        self.redirect = f"http://127.0.0.1:{self.port}/callback"
        self.pages = []
        self.threads = []

    def browser(self, make_query):
        """Fake browser: reads state from the URL and calls the callback in a thread."""

        def open_url(url):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            self.opened = q

            def visit():
                self.pages.append(get(f"{self.redirect}?{make_query(q)}"))

            t = threading.Thread(target=visit, daemon=True)
            self.threads.append(t)
            t.start()
            return True

        return open_url

    def join(self):
        for t in self.threads:
            t.join(5)

    def token_http(self):
        return FakeHTTP(
            [
                make_response(
                    200,
                    {
                        "access_token": "at-x",
                        "refresh_token": "rt-x",
                        "expires_in": 3600,
                        "scope": " ".join(auth.SCOPES),
                        "token_type": "Bearer",
                    },
                )
            ]
        )

    def test_login_with_secret(self):
        http = self.token_http()
        opener = self.browser(
            lambda q: urllib.parse.urlencode({"code": "the-code", "state": q["state"]})
        )
        auth.login("cid", "secret", self.redirect, http=http, opener=opener, show_url=lambda u: None)
        method, url, kw = http.calls[0]
        self.assertEqual((method, url), ("POST", auth.TOKEN_URL))
        self.assertEqual(
            kw["data"],
            {"grant_type": "authorization_code", "code": "the-code", "redirect_uri": self.redirect},
        )
        self.assertEqual(kw["auth"], ("cid", "secret"))
        self.assertNotIn("code_challenge", self.opened)
        creds = auth.read_credentials()
        self.assertEqual(creds["refresh_token"], "rt-x")
        self.assertEqual(creds["client_secret"], "secret")
        self.assertEqual(creds["redirect_uri"], self.redirect)
        self.join()
        self.assertEqual(self.pages[0][0], 200)
        self.assertIn("Logged in", self.pages[0][1])

    def test_login_pkce_without_secret(self):
        http = self.token_http()
        opener = self.browser(
            lambda q: urllib.parse.urlencode({"code": "c2", "state": q["state"]})
        )
        auth.login("cid", None, self.redirect, http=http, opener=opener, show_url=lambda u: None)
        _, _, kw = http.calls[0]
        self.assertEqual(kw["data"]["client_id"], "cid")
        verifier = kw["data"]["code_verifier"]
        expected = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        self.assertEqual(self.opened["code_challenge"], expected)
        self.assertIsNone(kw.get("auth"))
        self.assertIsNone(auth.read_credentials()["client_secret"])

    def test_state_mismatch_fails_and_saves_nothing(self):
        http = FakeHTTP()
        opener = self.browser(lambda q: urllib.parse.urlencode({"code": "c", "state": "evil"}))
        with self.assertRaises(errors.VinylBarError) as cm:
            auth.login("cid", "s", self.redirect, http=http, opener=opener, show_url=lambda u: None)
        self.assertIn("state", cm.exception.user_message.lower())
        self.assertEqual(http.calls, [])
        self.assertFalse(paths.credentials_file().exists())
        self.join()
        self.assertEqual(self.pages[0][0], 400)

    def test_user_denied(self):
        opener = self.browser(
            lambda q: urllib.parse.urlencode({"error": "access_denied", "state": q["state"]})
        )
        with self.assertRaises(errors.VinylBarError) as cm:
            auth.login("cid", "s", self.redirect, http=FakeHTTP(), opener=opener, show_url=lambda u: None)
        self.assertIn("denied", cm.exception.user_message.lower())

    def test_other_paths_are_ignored(self):
        http = self.token_http()

        def opener(url):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))

            def visit():
                self.pages.append(get(f"http://127.0.0.1:{self.port}/favicon.ico"))
                self.pages.append(get(f"{self.redirect}?code=c&state={q['state']}"))

            t = threading.Thread(target=visit, daemon=True)
            self.threads.append(t)
            t.start()
            return True

        auth.login("cid", "s", self.redirect, http=http, opener=opener, show_url=lambda u: None)
        self.join()
        self.assertEqual(self.pages[0][0], 404)
        self.assertEqual(self.pages[1][0], 200)

    def test_silent_client_does_not_block_login(self):
        http = self.token_http()
        idle = socket.socket()
        self.addCleanup(idle.close)

        def opener(url):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))

            def visit():
                idle.connect(("127.0.0.1", self.port))  # connects, never sends
                time.sleep(0.2)
                self.pages.append(get(f"{self.redirect}?code=c&state={q['state']}"))

            t = threading.Thread(target=visit, daemon=True)
            self.threads.append(t)
            t.start()
            return True

        with mock.patch.object(auth, "CLIENT_READ_TIMEOUT_S", 0.5):
            auth.login("cid", "s", self.redirect, http=http, opener=opener,
                       show_url=lambda u: None, timeout=10)
        self.join()
        self.assertEqual(self.pages[-1][0], 200)

    def test_timeout(self):
        start = time.monotonic()
        with self.assertRaises(errors.VinylBarError) as cm:
            auth.login(
                "cid", "s", self.redirect, http=FakeHTTP(), opener=lambda u: True,
                show_url=lambda u: None, timeout=0.5,
            )
        self.assertLess(time.monotonic() - start, 5)
        self.assertIn("timed out", cm.exception.user_message.lower())

    def test_port_busy(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", self.port))
            s.listen()
            with self.assertRaises(errors.VinylBarError) as cm:
                auth.login("cid", "s", self.redirect, http=FakeHTTP(), opener=lambda u: True,
                           show_url=lambda u: None, timeout=0.5)
        self.assertIn(str(self.port), cm.exception.user_message)

    def test_bad_redirect_uri_rejected_before_anything(self):
        with self.assertRaises(errors.VinylBarError):
            auth.login("cid", "s", "http://example.com:3000/cb", http=FakeHTTP(),
                       opener=lambda u: self.fail("browser opened"), show_url=lambda u: None)

    def test_no_browser_shows_url(self):
        shown = []
        http = self.token_http()

        def show(url):
            shown.append(url)
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            threading.Thread(
                target=lambda: self.pages.append(
                    get(f"{self.redirect}?code=c&state={q['state']}")
                ),
                daemon=True,
            ).start()

        auth.login("cid", "s", self.redirect, open_browser=False, http=http,
                   opener=lambda u: self.fail("browser opened"), show_url=show)
        self.assertTrue(shown[0].startswith(auth.AUTHORIZE_URL))

    def test_code_exchange_failure(self):
        http = FakeHTTP([make_response(400, {"error": "invalid_client"})])
        opener = self.browser(lambda q: urllib.parse.urlencode({"code": "c", "state": q["state"]}))
        with self.assertRaises(errors.VinylBarError) as cm:
            auth.login("cid", "s", self.redirect, http=http, opener=opener, show_url=lambda u: None)
        self.assertIn("client", cm.exception.user_message.lower())
        self.assertFalse(paths.credentials_file().exists())


if __name__ == "__main__":
    unittest.main()
