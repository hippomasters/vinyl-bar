"""Tests for vinyl_bar.cli and the bin/vinyl-bar launcher."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import vinyl_bar
from vinyl_bar import auth, cli, errors

ROOT = Path(__file__).resolve().parent.parent


def run_cli(*argv, stdin_tty=False):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.object(cli, "_stdin_is_tty", return_value=stdin_tty):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def fake_module(name, **attrs):
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


class BasicTests(unittest.TestCase):
    def test_version(self):
        code, out, _ = run_cli("--version")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), f"vinyl-bar {vinyl_bar.__version__}")

    def test_no_command_is_usage_error(self):
        code, _, err = run_cli()
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())

    def test_unknown_command_is_usage_error(self):
        code, _, err = run_cli("dance")
        self.assertEqual(code, 2)

    def test_help_is_ok(self):
        code, out, _ = run_cli("--help")
        self.assertEqual(code, 0)
        for word in ("login", "logout", "status", "ctl", "panel", "toggle"):
            self.assertIn(word, out)


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.login = mock.patch.object(auth, "login").start()
        self.addCleanup(mock.patch.stopall)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.tmp / "cfg"),
                                     "XDG_CACHE_HOME": str(self.tmp / "cache")}).start()

    def env_file(self, text="SPOTIFY_CLIENT_ID=cid\nSPOTIFY_CLIENT_SECRET=SECRETXYZ\n"
                            "REDIRECT_URI=http://127.0.0.1:3000/callback\n"):
        p = self.tmp / "vinyl.env"
        p.write_text(text)
        return str(p)

    def test_login_import_env(self):
        code, out, err = run_cli("login", "--import-env", self.env_file())
        self.assertEqual(code, 0, err)
        self.login.assert_called_once_with("cid", "SECRETXYZ", "http://127.0.0.1:3000/callback",
                                           open_browser=True)
        self.assertIn("Logged in", out)
        self.assertNotIn("SECRETXYZ", out + err)

    def test_login_no_browser_and_redirect_override(self):
        code, _, _ = run_cli("login", "--import-env", self.env_file(), "--no-browser",
                             "--redirect-uri", "http://localhost:8888/cb")
        self.assertEqual(code, 0)
        self.login.assert_called_once_with("cid", "SECRETXYZ", "http://localhost:8888/cb", open_browser=False)

    def test_login_client_id_prompts_for_secret(self):
        with mock.patch("getpass.getpass", return_value="typed-secret") as gp:
            code, _, _ = run_cli("login", "--client-id", "abc", stdin_tty=True)
        self.assertEqual(code, 0)
        gp.assert_called_once()
        self.login.assert_called_once_with("abc", "typed-secret", auth.DEFAULT_REDIRECT_URI,
                                           open_browser=True)

    def test_login_client_id_empty_secret_is_pkce(self):
        with mock.patch("getpass.getpass", return_value=""):
            run_cli("login", "--client-id", "abc", stdin_tty=True)
        self.assertIsNone(self.login.call_args.args[1])

    def test_login_client_id_without_tty_uses_pkce(self):
        with mock.patch("getpass.getpass") as gp:
            code, _, _ = run_cli("login", "--client-id", "abc", stdin_tty=False)
        self.assertEqual(code, 0)
        gp.assert_not_called()
        self.assertIsNone(self.login.call_args.args[1])

    def test_login_uses_settings_env_path(self):
        from vinyl_bar import settings

        settings.save(settings.Settings(vinyl_env_path=self.env_file()))
        code, _, _ = run_cli("login")
        self.assertEqual(code, 0)
        self.assertEqual(self.login.call_args.args[:2], ("cid", "SECRETXYZ"))

    def test_login_prompts_for_everything_on_tty(self):
        with mock.patch("builtins.input", return_value="  pid  "), \
                mock.patch("getpass.getpass", return_value="psec"):
            code, _, _ = run_cli("login", stdin_tty=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.login.call_args.args[:2], ("pid", "psec"))

    def test_login_without_input_fails(self):
        code, _, err = run_cli("login", stdin_tty=False)
        self.assertEqual(code, 1)
        self.assertIn("--import-env", err)
        self.login.assert_not_called()

    def test_login_bad_env_file(self):
        code, _, err = run_cli("login", "--import-env", str(self.tmp / "missing.env"))
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("vinyl-bar: "))
        self.assertEqual(len(err.strip().splitlines()), 1)

    def test_login_error_is_short(self):
        self.login.side_effect = errors.VinylBarError("Port 3000 is busy")
        code, _, err = run_cli("login", "--import-env", self.env_file())
        self.assertEqual(code, 1)
        self.assertEqual(err.splitlines()[-1], "vinyl-bar: Port 3000 is busy")

    def test_ctrl_c(self):
        self.login.side_effect = KeyboardInterrupt
        code, _, err = run_cli("login", "--import-env", self.env_file())
        self.assertEqual(code, 1)
        self.assertIn("Cancelled", err)


class LogoutTests(unittest.TestCase):
    def test_logout(self):
        with mock.patch.object(auth, "logout") as lo:
            code, out, _ = run_cli("logout")
        self.assertEqual(code, 0)
        lo.assert_called_once_with()
        self.assertIn("Logged out", out)


class DispatchTests(unittest.TestCase):
    def test_doctor_lazy_with_flag(self):
        calls = []
        mod = fake_module("vinyl_bar.doctor", run=lambda argv: calls.append(argv) or 1)
        with mock.patch.dict(sys.modules, {"vinyl_bar.doctor": mod}):
            self.assertEqual(run_cli("doctor")[0], 1)
            self.assertEqual(run_cli("doctor", "--test-playback")[0], 1)
        self.assertEqual(calls, [[], ["--test-playback"]])

    def test_doctor_in_help(self):
        code, out, _ = run_cli("--help")
        self.assertEqual(code, 0)
        self.assertIn("doctor", out)

    def test_status_lazy(self):
        calls = []
        mod = fake_module("vinyl_bar.status", run=lambda argv: calls.append(argv) or 0)
        with mock.patch.dict(sys.modules, {"vinyl_bar.status": mod}):
            code, _, _ = run_cli("status")
        self.assertEqual((code, calls), (0, [[]]))

    def test_ctl_commands(self):
        for cmd in ("next", "prev", "toggle", "vol-up", "vol-down", "play-pause"):
            calls = []
            mod = fake_module("vinyl_bar.ctl", run=lambda argv, calls=calls: calls.append(argv) or 0)
            with self.subTest(cmd=cmd), mock.patch.dict(sys.modules, {"vinyl_bar.ctl": mod}):
                code, _, _ = run_cli("ctl", cmd)
                self.assertEqual((code, calls), (0, [[cmd]]))

    def test_ctl_bad_command_is_usage(self):
        code, _, _ = run_cli("ctl", "louder")
        self.assertEqual(code, 2)

    def test_panel_and_toggle(self):
        calls = []
        mod = fake_module("vinyl_bar.panel", run=lambda argv: calls.append(argv) or 0)
        with mock.patch.dict(sys.modules, {"vinyl_bar.panel": mod}):
            self.assertEqual(run_cli("panel")[0], 0)
            self.assertEqual(run_cli("toggle")[0], 0)
        self.assertEqual(calls, [[], ["--toggle"]])

    def test_part_return_code_passed_through(self):
        mod = fake_module("vinyl_bar.status", run=lambda argv: 3)
        with mock.patch.dict(sys.modules, {"vinyl_bar.status": mod}):
            self.assertEqual(run_cli("status")[0], 3)

    def test_part_raising_vinyl_error(self):
        def boom(argv):
            raise errors.NotLoggedIn()

        mod = fake_module("vinyl_bar.panel", run=boom)
        with mock.patch.dict(sys.modules, {"vinyl_bar.panel": mod}):
            code, _, err = run_cli("panel")
        self.assertEqual(code, 1)
        self.assertEqual(err, 'vinyl-bar: Run "vinyl-bar login" in a terminal\n')

    def test_missing_part_is_friendly(self):
        with mock.patch.dict(sys.modules, {"vinyl_bar.status": None}):
            code, _, err = run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn("not installed", err)

    def test_missing_gi_is_friendly(self):
        def imp(name, *a, **kw):
            if name == "vinyl_bar.panel":
                raise ModuleNotFoundError("No module named 'gi'", name="gi")
            return real_import(name, *a, **kw)

        real_import = cli.importlib.import_module
        with mock.patch.object(cli.importlib, "import_module", side_effect=imp):
            code, _, err = run_cli("panel")
        self.assertEqual(code, 1)
        self.assertIn("PyGObject", err)

    def test_missing_gi_inside_part_run_is_friendly(self):
        def run(argv):
            raise ModuleNotFoundError("No module named gi", name="gi")
        mod = fake_module("vinyl_bar.status", run=run)
        with mock.patch.dict(sys.modules, {"vinyl_bar.status": mod}):
            code, _, err = run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn("PyGObject", err)

    def test_local_io_failure_is_a_short_cli_error(self):
        with mock.patch.object(auth, "logout", side_effect=PermissionError("denied")):
            code, _, err = run_cli("logout")
        self.assertEqual(code, 1)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertTrue(err.startswith("vinyl-bar:"))

    def test_other_import_errors_are_not_hidden(self):
        def imp(name, *a, **kw):
            raise ModuleNotFoundError("No module named 'vinyl_bar.helper'", name="vinyl_bar.helper")

        with mock.patch.object(cli.importlib, "import_module", side_effect=imp):
            with self.assertRaises(ModuleNotFoundError):
                run_cli("panel")


class LauncherTests(unittest.TestCase):
    """Runs bin/vinyl-bar for real, via a symlink like ~/.local/bin/vinyl-bar."""

    def test_launcher_through_symlink(self):
        launcher = ROOT / "bin" / "vinyl-bar"
        self.assertTrue(os.access(launcher, os.X_OK), "bin/vinyl-bar must be executable")
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "bin" / "vinyl-bar"
            link.parent.mkdir()
            link.symlink_to(launcher)
            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            res = subprocess.run([str(link), "--version"], cwd=tmp, env=env,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), f"vinyl-bar {vinyl_bar.__version__}")

    def test_launcher_passes_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            res = subprocess.run([str(ROOT / "bin" / "vinyl-bar"), "nope"], cwd=tmp, env=env,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 2)

    def test_launcher_is_posix_sh(self):
        first = (ROOT / "bin" / "vinyl-bar").read_text().splitlines()[0]
        self.assertEqual(first, "#!/bin/sh")

    def test_module_entry_point(self):
        res = subprocess.run([sys.executable, "-m", "vinyl_bar", "--version"], cwd=ROOT,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
