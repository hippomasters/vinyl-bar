"""Command line entry point: `vinyl-bar <command>`.

Exit codes: 0 ok, 1 error (one short line on stderr), 2 usage.

The status, ctl and panel parts are imported only when their command runs,
so a missing or broken part does not break the other commands. Each part
exposes `run(argv: list[str]) -> int`:
  vinyl-bar status [ARGS]      -> status.run([ARGS])
  vinyl-bar ctl CMD            -> ctl.run([CMD])
  vinyl-bar panel [ARGS]       -> panel.run([ARGS])
  vinyl-bar toggle [ARGS]      -> panel.run(["--toggle", ARGS])
  vinyl-bar doctor [--test-playback] -> doctor.run([...])
"""

from __future__ import annotations

import argparse
import importlib
import os
import sys

from vinyl_bar import __version__, errors

CTL_COMMANDS = ("next", "prev", "toggle", "vol-up", "vol-down", "play-pause")


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"vinyl-bar: {message}", file=sys.stderr)
        raise _UsageError()


def _stdin_is_tty() -> bool:
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="vinyl-bar", description="Spotify mini player for Waybar.")
    p.add_argument("--version", action="version", version=f"vinyl-bar {__version__}")
    sub = p.add_subparsers(dest="command", metavar="COMMAND", parser_class=_Parser)

    login = sub.add_parser("login", help="log in to Spotify (opens the browser)")
    login.add_argument("--import-env", metavar="PATH",
                       help="read SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, REDIRECT_URI from a .env file")
    login.add_argument("--client-id", metavar="ID", help="Spotify app Client ID (asks for the secret)")
    login.add_argument("--redirect-uri", metavar="URI",
                       help="loopback redirect URI (default http://127.0.0.1:3000/callback)")
    login.add_argument("--no-browser", action="store_true", help="only print the login link")

    sub.add_parser("logout", help="log out and delete credentials and cache")

    status = sub.add_parser("status", help="Waybar status helper (run by Waybar)")
    status.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)

    ctl = sub.add_parser("ctl", help="send a command to the status helper")
    ctl.add_argument("cmd", choices=CTL_COMMANDS)

    panel = sub.add_parser("panel", help="open the player panel")
    panel.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    toggle = sub.add_parser("toggle", help="open the panel, or close it if open")
    toggle.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)

    doctor = sub.add_parser("doctor", help="check this computer and print fixes")
    doctor.add_argument("--test-playback", action="store_true",
                        help="also test single-song play (starts music on your player)")
    return p


def _load_part(module: str):
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name == module:
            raise errors.VinylBarError(f"This part is not installed ({module})") from None
        if exc.name and (exc.name == "gi" or exc.name.startswith("gi.")):
            raise errors.VinylBarError("PyGObject (python-gobject) is not installed") from None
        raise


def _login_inputs(args) -> tuple[str, str | None, str]:
    from vinyl_bar import auth, settings

    redirect = auth.DEFAULT_REDIRECT_URI
    if args.import_env:
        client_id, secret, redirect = auth.import_env(args.import_env)
    elif args.client_id:
        client_id = args.client_id
        secret = None
        if _stdin_is_tty():
            import getpass

            secret = getpass.getpass("Client secret (leave empty to use PKCE): ") or None
    else:
        env_path = settings.load().vinyl_env_path
        if env_path and os.path.isfile(os.path.expanduser(env_path)):
            client_id, secret, redirect = auth.import_env(env_path)
        elif _stdin_is_tty():
            import getpass

            client_id = input("Spotify Client ID: ").strip()
            secret = getpass.getpass("Client secret (leave empty to use PKCE): ") or None
        else:
            raise errors.VinylBarError("Give --import-env PATH or --client-id ID")
    if args.redirect_uri:
        redirect = args.redirect_uri
    return client_id, secret, redirect


def _cmd_login(args) -> int:
    from vinyl_bar import auth

    client_id, secret, redirect = _login_inputs(args)
    print("Log in to Spotify in your browser (waiting up to 2 minutes).", file=sys.stderr)
    auth.login(client_id, secret, redirect, open_browser=not args.no_browser)
    print("Logged in.")
    return 0


def _cmd_logout(_args) -> int:
    from vinyl_bar import auth

    auth.logout()
    print("Logged out. Credentials and cache deleted.")
    return 0


def _run_part(module: str, argv: list[str]) -> int:
    code = _load_part(module).run(argv)
    return int(code or 0)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except _UsageError:
        return 2
    except SystemExit as exc:  # --help / --version
        return int(exc.code or 0)
    if not args.command:
        parser.print_usage(sys.stderr)
        return 2
    try:
        if args.command == "login":
            return _cmd_login(args)
        if args.command == "logout":
            return _cmd_logout(args)
        if args.command == "status":
            return _run_part("vinyl_bar.status", list(args.args))
        if args.command == "ctl":
            return _run_part("vinyl_bar.ctl", [args.cmd])
        if args.command == "panel":
            return _run_part("vinyl_bar.panel", list(args.args))
        if args.command == "toggle":
            return _run_part("vinyl_bar.panel", ["--toggle", *args.args])
        if args.command == "doctor":
            return _run_part("vinyl_bar.doctor", ["--test-playback"] if args.test_playback else [])
    except errors.VinylBarError as exc:
        print(f"vinyl-bar: {exc.user_message}", file=sys.stderr)
        return 1
    except ModuleNotFoundError as exc:
        if exc.name and (exc.name == "gi" or exc.name.startswith("gi.")):
            print("vinyl-bar: PyGObject (python-gobject) is not installed", file=sys.stderr)
            return 1
        raise
    except OSError:
        print("vinyl-bar: Cannot access local files or services", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("vinyl-bar: Cancelled", file=sys.stderr)
        return 1
    return 2
