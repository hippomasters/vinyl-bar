"""Spotify login and tokens.

Login uses the Authorization Code flow. With a client secret the secret is
sent on the token request; without one, PKCE is used instead. A small HTTP
server on the redirect URI's loopback host and port receives the code.

Tokens are stored in paths.credentials_file() (dir 0700, file 0600) and are
never logged or printed.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import html
import http.server
import json
import math
import os
import secrets
import shutil
import socket
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Callable

import requests

from vinyl_bar import errors, paths
from vinyl_bar.private_fs import ensure_private_dir, open_private_file

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
DEFAULT_REDIRECT_URI = "http://127.0.0.1:3000/callback"
SCOPES = (
    "user-read-playback-state",
    "user-modify-playback-state",
    "user-read-currently-playing",
    "user-library-read",
    "user-library-modify",
    "playlist-read-private",
    "playlist-read-collaborative",
    "user-read-recently-played",
)
REFRESH_MARGIN_S = 60
HTTP_TIMEOUT_S = 10
LOGIN_TIMEOUT_S = 120
CLIENT_READ_TIMEOUT_S = 5

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_LOCK_NAME = ".credentials.lock"


# ------------------------------------------------------------------ .env files


def _parse_env(text: str) -> dict[str, str]:
    """Parse KEY=VALUE lines. Handles comments, `export`, and quoted values."""
    result: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key or not key.replace("_", "").isalnum():
            continue
        value = value.strip()
        if value[:1] in ("'", '"'):
            quote = value[0]
            end = value.find(quote, 1)
            value = value[1:end] if end != -1 else value[1:]
        else:
            # An unquoted value ends at " #" (inline comment).
            for i, ch in enumerate(value):
                if ch == "#" and i > 0 and value[i - 1] in " \t":
                    value = value[:i].rstrip()
                    break
        result[key] = value
    return result


def import_env(path) -> tuple[str, str | None, str]:
    """Read client id, secret and redirect URI from a .env file."""
    p = Path(os.path.expanduser(str(path)))
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise errors.VinylBarError(f"File not found: {p}") from None
    except OSError as exc:
        raise errors.VinylBarError(f"Cannot read {p}: {exc.strerror}") from None
    env = _parse_env(text)
    client_id = env.get("SPOTIFY_CLIENT_ID", "").strip()
    if not client_id:
        raise errors.VinylBarError(f"SPOTIFY_CLIENT_ID is missing in {p}")
    secret = env.get("SPOTIFY_CLIENT_SECRET", "").strip() or None
    redirect = (
        env.get("REDIRECT_URI", "").strip()
        or env.get("SPOTIFY_REDIRECT_URI", "").strip()
        or DEFAULT_REDIRECT_URI
    )
    return client_id, secret, redirect


# ------------------------------------------------------------------ helpers


def validate_redirect_uri(uri: str) -> tuple[str, int, str]:
    """Check the redirect URI is http on a loopback host with a port and path.

    Returns (host, port, path).
    """
    bad = errors.VinylBarError(
        f"Redirect URI must look like {DEFAULT_REDIRECT_URI} (http, loopback host, port, path)"
    )
    try:
        parts = urllib.parse.urlsplit(uri)
        port = parts.port
    except ValueError:
        raise bad from None
    if parts.scheme != "http" or parts.hostname not in _LOOPBACK_HOSTS or not port:
        raise bad
    if not parts.path or parts.query or parts.fragment:
        raise bad
    return parts.hostname, port, parts.path


def make_pkce() -> tuple[str, str]:
    """Return (code_verifier, code_challenge) for PKCE S256."""
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def authorize_url(
    client_id: str, redirect_uri: str, state: str, code_challenge: str | None = None
) -> str:
    query = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "state": state,
        "scope": " ".join(SCOPES),
    }
    if code_challenge:
        query["code_challenge_method"] = "S256"
        query["code_challenge"] = code_challenge
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(query)


def _retry_after(resp: requests.Response) -> int:
    try:
        return max(0, int(resp.headers.get("Retry-After", "1")))
    except ValueError:
        return 1


def _token_request(http: requests.Session, data: dict, basic: tuple[str, str] | None) -> dict:
    """POST to the token endpoint. Maps failures to errors.*."""
    try:
        resp = http.request("POST", TOKEN_URL, data=data, auth=basic, timeout=HTTP_TIMEOUT_S)
    except (requests.ConnectionError, requests.Timeout):
        raise errors.NoConnection() from None
    except requests.RequestException:
        raise errors.NoConnection() from None
    if resp.status_code == 429:
        raise errors.RateLimited(_retry_after(resp))
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if resp.status_code in (400, 401):
        code = str(body.get("error", ""))
        if code == "invalid_client":
            raise errors.NotLoggedIn("Spotify rejected the client ID or secret")
        raise errors.NotLoggedIn()
    if resp.status_code != 200 or not isinstance(body.get("access_token"), str) or not body["access_token"]:
        raise errors.ApiError(resp.status_code, "token request failed")
    try:
        lifetime = int(body.get("expires_in", 3600))
    except (ValueError, TypeError, OverflowError):
        raise errors.ApiError(200, "bad token response from Spotify") from None
    if lifetime <= 0 or ("refresh_token" in body and not isinstance(body["refresh_token"], str)):
        raise errors.ApiError(200, "bad token response from Spotify")
    return body


# ------------------------------------------------------------------ credentials file


def _ensure_private_dir(d: Path) -> None:
    try:
        ensure_private_dir(d)
    except OSError:
        raise errors.VinylBarError("Cannot use the private credentials directory") from None


def save_credentials(data: dict) -> None:
    """Write credentials atomically with mode 0600 in a 0700 dir."""
    path = paths.credentials_file()
    _ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=".credentials-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def read_credentials() -> dict:
    """Load the credentials file. Raises NotLoggedIn if missing or broken."""
    try:
        fd = open_private_file(paths.credentials_file(), os.O_RDONLY)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            data = json.load(stream)
    except (FileNotFoundError, NotADirectoryError):
        raise errors.NotLoggedIn() from None
    except (OSError, ValueError):
        raise errors.NotLoggedIn() from None
    if not isinstance(data, dict):
        raise errors.NotLoggedIn()
    if any(not isinstance(data.get(key), str) or not data[key]
           for key in ("client_id", "refresh_token", "access_token")):
        raise errors.NotLoggedIn()
    try:
        expiry = float(data.get("expires_at", 0))
    except (TypeError, ValueError, OverflowError):
        raise errors.NotLoggedIn() from None
    if not math.isfinite(expiry):
        raise errors.NotLoggedIn()
    return data


@contextlib.contextmanager
def _file_lock():
    """Cross-process lock so two processes do not refresh at the same time."""
    d = paths.config_dir()
    _ensure_private_dir(d)
    try:
        fd = open_private_file(d / _LOCK_NAME, os.O_RDWR | os.O_CREAT)
    except OSError:
        raise errors.VinylBarError("Cannot use the private credentials lock") from None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


# ------------------------------------------------------------------ session


class Session:
    """Holds tokens and refreshes them when needed. Thread safe."""

    def __init__(self, creds: dict, http: requests.Session | None = None):
        if not creds.get("refresh_token") or not creds.get("client_id"):
            raise errors.NotLoggedIn()
        self._creds = dict(creds)
        self.http = http if http is not None else requests.Session()
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return "<vinyl_bar.auth.Session>"

    def _fresh(self, creds: dict) -> bool:
        return bool(creds.get("access_token")) and (
            float(creds.get("expires_at", 0)) - time.time() >= REFRESH_MARGIN_S
        )

    def access_token(self) -> str:
        """Return a valid access token, refreshing if <60 s are left."""
        with self._lock:
            # A long-lived panel/helper must observe logout and re-login too,
            # not keep using a cached token until its expiry.
            self._creds = read_credentials()
            if not self._fresh(self._creds):
                self._refresh_locked(force=False)
            return self._creds["access_token"]

    def refresh(self) -> None:
        """Get a new access token now (used after a 401)."""
        with self._lock:
            self._refresh_locked(force=True)

    def _refresh_locked(self, force: bool) -> None:
        with _file_lock():
            # Another process may have refreshed already.
            try:
                on_disk = read_credentials()
            except errors.NotLoggedIn:
                on_disk = None
            if on_disk is None:
                raise errors.NotLoggedIn()
            if (
                on_disk.get("access_token") != self._creds.get("access_token")
                and self._fresh(on_disk)
            ):
                self._creds = on_disk
                return
            if not force and self._fresh(on_disk):
                self._creds = on_disk
                return
            creds = on_disk
            data = {"grant_type": "refresh_token", "refresh_token": creds["refresh_token"]}
            secret = creds.get("client_secret")
            basic = None
            if secret:
                basic = (creds["client_id"], secret)
            else:
                data["client_id"] = creds["client_id"]
            body = _token_request(self.http, data, basic)
            creds = dict(creds)
            creds["access_token"] = body["access_token"]
            creds["expires_at"] = time.time() + int(body.get("expires_in", 3600))
            if body.get("refresh_token"):
                creds["refresh_token"] = body["refresh_token"]
            if body.get("scope"):
                creds["scope"] = body["scope"]
            save_credentials(creds)
            self._creds = creds


def load_session(http: requests.Session | None = None) -> Session:
    """Session from the saved credentials. Raises NotLoggedIn."""
    return Session(read_credentials(), http=http)


# ------------------------------------------------------------------ logout


def logout() -> None:
    """Delete credentials and the whole cache dir. Settings are kept."""
    # Keep the lock file: unlinking it lets another process lock a new inode
    # while a refresh still holds the old one, then recreate deleted tokens.
    with _file_lock():
        with contextlib.suppress(FileNotFoundError):
            paths.credentials_file().unlink()
        shutil.rmtree(paths.cache_dir(), ignore_errors=True)


# ------------------------------------------------------------------ login


_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Vinyl Bar</title>
<style>
body{{background:#1b1b1b;color:#f0e8d8;font-family:sans-serif;display:flex;
align-items:center;justify-content:center;height:100vh;margin:0}}
div{{text-align:center}} h1{{font-weight:500;font-size:22px}} p{{color:#b8b0a2}}
</style></head>
<body><div><h1>{title}</h1><p>{text}</p></div></body></html>
"""


def _page(title: str, text: str) -> bytes:
    return _PAGE.format(title=html.escape(title), text=html.escape(text)).encode("utf-8")


class _CallbackServer(http.server.HTTPServer):
    allow_reuse_address = True

    def __init__(self, host: str, port: int, path: str, state: str):
        self.address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
        self.expected_path = path
        self.expected_state = state
        self.result: tuple[str, str] | None = None  # ("code", value) or ("error", message)
        super().__init__((host, port), _CallbackHandler)


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    server: _CallbackServer

    def setup(self):
        # A client that connects and sends nothing must not block the login.
        self.timeout = CLIENT_READ_TIMEOUT_S
        super().setup()

    def log_message(self, format, *args):  # noqa: A002 - base class name
        # The URL holds the auth code; never log it.
        pass

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - base class name
        parts = urllib.parse.urlsplit(self.path)
        if parts.path != self.server.expected_path or self.server.result is not None:
            self._send(404, _page("Not found", "This page is not part of the login."))
            return
        q = dict(urllib.parse.parse_qsl(parts.query))
        if not secrets.compare_digest(q.get("state", "").encode("utf-8"),
                                      self.server.expected_state.encode("utf-8")):
            self.server.result = ("error", "Login failed: state did not match. Try again.")
            self._send(400, _page("Login failed", "Security check failed. Run the login again."))
            return
        if q.get("error"):
            if q["error"] == "access_denied":
                msg = "Login denied in the browser"
            else:
                msg = "Login failed: Spotify returned an error"
            self.server.result = ("error", msg)
            self._send(400, _page("Login failed", msg + ". You can close this tab."))
            return
        code = q.get("code", "")
        if not code:
            self.server.result = ("error", "Login failed: no code from Spotify")
            self._send(400, _page("Login failed", "No code from Spotify. Run the login again."))
            return
        self.server.result = ("code", code)
        self._send(200, _page("Logged in", "Vinyl Bar is logged in. You can close this tab."))


def _start_server(host: str, port: int, path: str, state: str) -> _CallbackServer:
    try:
        return _CallbackServer(host, port, path, state)
    except OSError:
        raise errors.VinylBarError(
            f"Port {port} is busy. Close the app using it (for example Vinyl) and try again"
        ) from None


def _wait_for_code(server: _CallbackServer, timeout: float) -> str:
    deadline = time.monotonic() + timeout
    while server.result is None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise errors.VinylBarError("Login timed out. Run it again")
        server.timeout = min(0.25, left)
        server.handle_request()
    kind, value = server.result
    if kind == "error":
        raise errors.VinylBarError(value)
    return value


def _default_show_url(url: str) -> None:
    import sys

    print("Open this link to log in to Spotify:\n" + url, file=sys.stderr)


def login(
    client_id: str,
    client_secret: str | None,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    open_browser: bool = True,
    *,
    http: requests.Session | None = None,
    opener: Callable[[str], bool] | None = None,
    show_url: Callable[[str], None] | None = None,
    timeout: float = LOGIN_TIMEOUT_S,
) -> None:
    """Run the browser login and save the tokens.

    `opener`, `show_url` and `http` exist for tests. The login URL is always
    passed to `show_url` (default: printed to stderr) so it can be opened by
    hand if no browser starts.
    """
    client_id = (client_id or "").strip()
    if not client_id:
        raise errors.VinylBarError("Client ID is empty")
    client_secret = (client_secret or "").strip() or None
    host, port, path = validate_redirect_uri(redirect_uri)
    http = http if http is not None else requests.Session()
    opener = opener or webbrowser.open
    show_url = show_url or _default_show_url

    state = secrets.token_urlsafe(24)
    verifier = challenge = None
    if not client_secret:
        verifier, challenge = make_pkce()
    url = authorize_url(client_id, redirect_uri, state, challenge)

    server = _start_server(host, port, path, state)
    try:
        show_url(url)
        if open_browser:
            with contextlib.suppress(Exception):
                opener(url)
        code = _wait_for_code(server, timeout)
    finally:
        server.server_close()

    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
    basic = None
    if client_secret:
        basic = (client_id, client_secret)
    else:
        data["client_id"] = client_id
        data["code_verifier"] = verifier
    body = _token_request(http, data, basic)
    if not body.get("refresh_token"):
        raise errors.ApiError(200, "no refresh token from Spotify")
    save_credentials(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "refresh_token": body["refresh_token"],
            "access_token": body["access_token"],
            "expires_at": time.time() + int(body.get("expires_in", 3600)),
            "scope": body.get("scope", " ".join(SCOPES)),
        }
    )
