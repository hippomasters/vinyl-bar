"""Tests for `vinyl-bar doctor` (vinyl_bar/doctor.py). Every probe is faked."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import unittest
from unittest import mock

from vinyl_bar import doctor, errors
from vinyl_bar.fake import FakeSpotify
from vinyl_bar.fake_player import DEMO, FakePlayer
from vinyl_bar.models import LocalState
from vinyl_bar.settings import Settings

GOOD_GUI = {"gi": True, "gtk": "4.24.1", "adw": "1.10.0", "layer_lib": True,
            "layer_gi": True, "layer_supported": True, "display": True}
HYPR_ENV = {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-1",
            "HYPRLAND_INSTANCE_SIGNATURE": "abc", "XDG_CURRENT_DESKTOP": "Hyprland"}


class Runner:
    """Fake subprocess.run for pgrep and spotifyd --version."""

    def __init__(self, waybar=True, spotifyd_version="spotifyd 0.4.2"):
        self.waybar = waybar
        self.spotifyd_version = spotifyd_version
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if os.path.basename(cmd[0]) == "pgrep":
            return subprocess.CompletedProcess(cmd, 0 if self.waybar else 1, "", "")
        if cmd[-1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, self.spotifyd_version + "\n", "")
        raise FileNotFoundError(cmd[0])


def which_all(name):
    return f"/usr/bin/{name}"


def make(**kw):
    client = kw.pop("client", None) or FakeSpotify()
    player = kw.pop("player", None) or FakePlayer(DEMO)
    opts = dict(
        env=HYPR_ENV, run=Runner(), which=which_all, version_info=(3, 14, 0),
        gui_probe=lambda: dict(GOOD_GUI), credentials=lambda: {"client_id": "x"},
        client_factory=lambda: client, player_factory=lambda c, s: player,
        settings=Settings(),
    )
    opts.update(kw)
    return doctor.Doctor(**opts), client, player


def report(doc, test_playback=False):
    out = io.StringIO()
    code = doc.run(test_playback=test_playback, out=out)
    return code, out.getvalue()


def line(text, start):
    """The first check line (not a Fix line) that contains `start`."""
    for ln in text.splitlines():
        if ln[:1] in ("✓", "✗", "–") and start in ln:
            return ln
    raise AssertionError(f"no line with {start!r} in:\n{text}")


class AllGoodTest(unittest.TestCase):
    def test_everything_passes(self):
        code, text = report(make()[0])
        self.assertEqual(code, 0, text)
        for item in ("Python 3.14", "PyGObject", "GTK 4.24.1", "libadwaita 1.10.0",
                     "gtk4-layer-shell", "Wayland", "Hyprland", "Logged in",
                     "Spotify reachable", 'Device "Vinyl" found', "MPRIS player",
                     "spotifyd 0.4.2", "Waybar is running"):
            self.assertTrue(line(text, item).startswith("✓"), (item, text))
        self.assertTrue(line(text, "Single-song play").startswith("–"))
        self.assertIn("--test-playback", line(text, "Single-song play"))
        self.assertIn("All essentials pass.", text)
        self.assertNotIn("✗", text)

    def test_cli_main_entry(self):
        doc = make()[0]
        with mock.patch.object(doctor, "Doctor", return_value=doc) as cls, \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(doctor.run([]), 0)
            self.assertEqual(doctor.run(["--test-playback"]), 0)
        self.assertEqual(cls.call_count, 2)
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(doctor.run(["--bogus"]), 2)


class EssentialsTest(unittest.TestCase):
    def test_old_python_fails(self):
        code, text = report(make(version_info=(3, 10, 4))[0])
        self.assertEqual(code, 1)
        self.assertTrue(line(text, "Python 3.10").startswith("✗"))
        self.assertIn("Fix:", text)
        self.assertIn("Missing essentials: Python", text)

    def test_missing_pygobject_fails_with_fix(self):
        gui = {"gi": False, "gtk": None, "adw": None, "layer_lib": False, "layer_gi": False,
               "layer_supported": None, "display": False}
        code, text = report(make(gui_probe=lambda: gui)[0])
        self.assertEqual(code, 1)
        self.assertTrue(line(text, "PyGObject").startswith("✗"))
        self.assertIn("python-gobject", text)
        self.assertTrue(line(text, "GTK 4").startswith("✗"))
        self.assertTrue(line(text, "libadwaita").startswith("✗"))

    def test_missing_gtk_or_adw_fails(self):
        for key, label in (("gtk", "GTK 4"), ("adw", "libadwaita")):
            with self.subTest(key=key):
                gui = dict(GOOD_GUI, **{key: None})
                code, text = report(make(gui_probe=lambda gui=gui: gui)[0])
                self.assertEqual(code, 1)
                self.assertTrue(line(text, label).startswith("✗"))

    def test_probe_crash_is_reported_not_raised(self):
        def boom():
            raise OSError("no python")

        code, text = report(make(gui_probe=boom)[0])
        self.assertEqual(code, 1)
        self.assertTrue(line(text, "PyGObject").startswith("✗"))

    def test_not_logged_in(self):
        def creds():
            raise errors.NotLoggedIn()

        code, text = report(make(credentials=creds)[0])
        self.assertEqual(code, 1)
        self.assertTrue(line(text, "Not logged in").startswith("✗"))
        self.assertIn('Fix: Run "vinyl-bar login"', text)
        self.assertTrue(line(text, "Spotify reachable").startswith("–"))
        self.assertTrue(line(text, "Device").startswith("–"))
        self.assertIn("Missing essentials: login", text)

    def test_spotify_unreachable(self):
        client = FakeSpotify()
        client.fail("devices", errors.NoConnection())
        code, text = report(make(client=client)[0])
        self.assertEqual(code, 1)
        self.assertTrue(line(text, "Spotify reachable").startswith("✗"))
        self.assertIn("No connection", text)


class OptionalTest(unittest.TestCase):
    def test_no_layer_shell_library_is_not_essential(self):
        gui = dict(GOOD_GUI, layer_lib=False, layer_gi=False, layer_supported=None)
        code, text = report(make(gui_probe=lambda: gui)[0])
        self.assertEqual(code, 0)
        ln = line(text, "gtk4-layer-shell")
        self.assertTrue(ln.startswith("✗"))
        self.assertIn("normal window", text)

    def test_layer_shell_not_supported_on_gnome(self):
        gui = dict(GOOD_GUI, layer_supported=False)
        env = {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0",
               "XDG_CURRENT_DESKTOP": "GNOME"}
        code, text = report(make(gui_probe=lambda: gui, env=env)[0])
        self.assertEqual(code, 0)
        self.assertTrue(line(text, "gtk4-layer-shell").startswith("✗"))
        self.assertTrue(line(text, "GNOME").startswith("✗"))

    def test_no_display_skips_layer_check(self):
        gui = dict(GOOD_GUI, display=False, layer_supported=None)
        code, text = report(make(gui_probe=lambda: gui, env={})[0])
        self.assertEqual(code, 0)
        self.assertTrue(line(text, "gtk4-layer-shell").startswith("–"))
        self.assertTrue(line(text, "No graphical session").startswith("✗"))

    def test_x11_session(self):
        env = {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "XFCE"}
        code, text = report(make(env=env)[0])
        self.assertEqual(code, 0)
        self.assertTrue(line(text, "X11").startswith("✗"))
        self.assertIn("normal window", line(text, "X11") + text)

    def test_compositor_detection(self):
        cases = [
            ({"HYPRLAND_INSTANCE_SIGNATURE": "x"}, "Hyprland", "✓"),
            ({"SWAYSOCK": "/run/sway.sock"}, "Sway", "✓"),
            ({"XDG_CURRENT_DESKTOP": "KDE"}, "KDE Plasma", "✓"),
            ({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, "GNOME", "✗"),
            ({"XDG_CURRENT_DESKTOP": "niri"}, "niri", "✓"),
            ({}, "unknown", "✓"),
        ]
        for env, name, mark in cases:
            with self.subTest(name=name):
                self.assertEqual(doctor.compositor(env), name)
                env = dict(env, XDG_SESSION_TYPE="wayland", WAYLAND_DISPLAY="w")
                _, text = report(make(env=env)[0])
                self.assertTrue(line(text, f"Desktop: {name}").startswith(mark), text)

    def test_device_missing_lists_devices(self):
        code, text = report(make(settings=Settings(device_name="Kitchen"))[0])
        self.assertEqual(code, 0)
        ln = line(text, 'Device "Kitchen"')
        self.assertTrue(ln.startswith("✗"))
        self.assertIn("Vinyl", text)
        self.assertIn("device_name", text)

    def test_no_devices_at_all(self):
        client = FakeSpotify()
        client._devices = []
        _, text = report(make(client=client)[0])
        self.assertIn("Spotify sees no devices", text)

    def test_no_mpris_player(self):
        code, text = report(make(player=FakePlayer(LocalState(status="Off")))[0])
        self.assertEqual(code, 0)
        self.assertTrue(line(text, "MPRIS player").startswith("✗"))
        self.assertIn("Web API", text)

    def test_player_error_is_not_fatal(self):
        p = FakePlayer(DEMO)
        p.fail["mpris_name"] = RuntimeError("bus broke")
        code, text = report(make(player=p)[0])
        self.assertEqual(code, 0)
        self.assertTrue(line(text, "MPRIS player").startswith("✗"))

    def test_spotifyd_not_installed(self):
        _, text = report(make(which=lambda n: None if n == "spotifyd" else f"/usr/bin/{n}")[0])
        self.assertTrue(line(text, "spotifyd:").startswith("–"))
        self.assertIn("not installed", line(text, "spotifyd:"))

    def test_waybar_not_running(self):
        code, text = report(make(run=Runner(waybar=False))[0])
        self.assertEqual(code, 0)
        self.assertTrue(line(text, "Waybar").startswith("✗"))
        self.assertIn("contrib/waybar", text)

    def test_no_pgrep(self):
        _, text = report(make(which=lambda n: None if n == "pgrep" else f"/usr/bin/{n}")[0])
        self.assertTrue(line(text, "Waybar").startswith("–"))


class PlaybackTestTest(unittest.TestCase):
    def test_single_song_works(self):
        client = FakeSpotify(scenario="paused")
        code, text = report(make(client=client)[0], test_playback=True)
        self.assertEqual(code, 0)
        self.assertTrue(line(text, "Single-song play").startswith("✓"))
        plays = [c for c in client.calls if c[0] == "play"]
        self.assertEqual(len(plays), 1)
        self.assertEqual(len(plays[0][2]["uris"]), 1)
        self.assertFalse(client.playback_state().is_playing)  # paused again

    def test_stock_spotifyd_is_reported(self):
        client = FakeSpotify(uris_restricted=True)
        code, text = report(make(client=client)[0], test_playback=True)
        self.assertEqual(code, 0)
        ln = line(text, "Single-song play")
        self.assertTrue(ln.startswith("✗"))
        self.assertIn("album", text)
        self.assertIn("1870", text)

    def test_leaves_music_playing_if_it_was_playing(self):
        client = FakeSpotify(scenario="playing")
        report(make(client=client)[0], test_playback=True)
        self.assertTrue(client.playback_state().is_playing)
        self.assertEqual([c for c in client.calls if c[0] == "pause"], [])

    def test_skipped_without_device(self):
        code, text = report(make(settings=Settings(device_name="Kitchen"))[0], test_playback=True)
        self.assertTrue(line(text, "Single-song play").startswith("–"))

    def test_other_error(self):
        client = FakeSpotify()
        client.fail("play", errors.PremiumRequired())
        _, text = report(make(client=client)[0], test_playback=True)
        ln = line(text, "Single-song play")
        self.assertTrue(ln.startswith("✗"))
        self.assertIn("Premium", text)


class RealProbeTest(unittest.TestCase):
    def test_gui_probe_runs_in_a_child_process(self):
        info = doctor.gui_probe()
        for key in ("gi", "gtk", "adw", "layer_lib", "layer_gi", "layer_supported", "display"):
            self.assertIn(key, info)
        self.assertIs(info["gi"], True)  # the test suite itself needs PyGObject

    @unittest.skipUnless(os.environ.get("WAYLAND_DISPLAY"), "needs a Wayland display")
    def test_gui_probe_sees_the_display(self):
        info = doctor.gui_probe()
        self.assertTrue(info["display"])
        self.assertRegex(info["gtk"] or "", r"^4\.")


if __name__ == "__main__":
    unittest.main()
