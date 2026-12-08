import json
import subprocess
import unittest
from unittest.mock import patch

from vinyl_bar.panel import position as p

MON = json.dumps([{"name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080,
                   "scale": 1.0, "transform": 0, "focused": True}])


class PositionTest(unittest.TestCase):
    def test_mockup_example(self):
        # README: icon centre x 1390 -> panel x 1180..1600, margin right 320.
        mons = p.parse_monitors(MON)
        pl = p.compute_placement((1390, 1062), mons)
        self.assertEqual(pl, p.Placement("eDP-1", 320, 56))

    def test_clamped_at_right_edge(self):
        pl = p.compute_placement((1900, 1062), p.parse_monitors(MON))
        self.assertEqual(pl.margin_right, 15)

    def test_clamped_at_left_edge(self):
        pl = p.compute_placement((20, 1062), p.parse_monitors(MON))
        self.assertEqual(pl.margin_right, 1920 - 15 - 420)

    def test_scaled_monitor(self):
        mons = p.parse_monitors(json.dumps([
            {"name": "eDP-1", "x": 0, "y": 0, "width": 2880, "height": 1800, "scale": 1.5,
             "transform": 0, "focused": True}]))
        self.assertEqual((mons[0].width, mons[0].height), (1920, 1200))
        pl = p.compute_placement((1500, 1180), mons)
        self.assertEqual(pl.margin_right, 1920 - (1500 - 210) - 420)

    def test_second_monitor_and_rotation(self):
        mons = p.parse_monitors(json.dumps([
            {"name": "A", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1},
            {"name": "B", "x": 1920, "y": 0, "width": 2560, "height": 1440, "scale": 2,
             "transform": 1, "focused": False}]))
        self.assertEqual((mons[1].width, mons[1].height), (720, 1280))
        pl = p.compute_placement((1920 + 400, 1200), mons)
        self.assertEqual(pl.monitor, "B")
        self.assertEqual(pl.margin_right, 720 - 190 - 420)  # local x 400, 720 wide
        pl = p.compute_placement((1920 + 700, 1200), mons)
        self.assertEqual(pl.margin_right, 15)  # clamped to the edge

    def test_no_cursor_uses_focused(self):
        pl = p.compute_placement(None, p.parse_monitors(MON))
        self.assertEqual(pl, p.Placement("eDP-1", 15, 56))

    def test_no_monitors(self):
        self.assertEqual(p.compute_placement((5, 5), []), p.Placement(None, 15, 56))

    def test_parse_cursor(self):
        self.assertEqual(p.parse_cursor("1390, 1062\n"), (1390.0, 1062.0))
        self.assertEqual(p.parse_cursor('{"x": 5.5, "y": 7}'), (5.5, 7.0))

    def test_custom_bottom_margin_keeps_cursor_maths(self):
        pl = p.compute_placement((1390, 1062), p.parse_monitors(MON), bottom=80)
        self.assertEqual(pl, p.Placement("eDP-1", 320, 80))


SWAY = json.dumps([
    {"name": "HDMI-A-1", "active": True, "focused": False, "scale": 1.0,
     "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}},
    {"name": "eDP-1", "active": True, "focused": True, "scale": 2.0,
     "rect": {"x": 1920, "y": 0, "width": 1280, "height": 800}},
    {"name": "DP-2", "active": False, "focused": False,
     "rect": {"x": 0, "y": 0, "width": 0, "height": 0}},
])


class CompositorTest(unittest.TestCase):
    def test_detect(self):
        cases = [
            ({"HYPRLAND_INSTANCE_SIGNATURE": "abc"}, "hyprland"),
            ({"HYPRLAND_INSTANCE_SIGNATURE": "abc", "SWAYSOCK": "/s"}, "hyprland"),
            ({"SWAYSOCK": "/run/user/1000/sway-ipc.sock"}, "sway"),
            ({"XDG_CURRENT_DESKTOP": "Hyprland"}, "hyprland"),
            ({"XDG_CURRENT_DESKTOP": "sway"}, "sway"),
            ({"XDG_CURRENT_DESKTOP": "GNOME"}, "gnome"),
            ({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, "gnome"),
            ({"XDG_CURRENT_DESKTOP": "KDE"}, "kde"),
            ({"XDG_CURRENT_DESKTOP": "river"}, "other"),
            ({"HYPRLAND_INSTANCE_SIGNATURE": "", "SWAYSOCK": ""}, "other"),
            ({}, "other"),
        ]
        for env, want in cases:
            with self.subTest(env=env):
                self.assertEqual(p.detect_compositor(env), want)

    def test_parse_sway_outputs(self):
        mons = p.parse_sway_outputs(SWAY)
        self.assertEqual([m.name for m in mons], ["HDMI-A-1", "eDP-1"])  # inactive dropped
        self.assertEqual((mons[1].width, mons[1].height), (1280, 800))  # logical already
        self.assertEqual(p.focused_monitor(mons).name, "eDP-1")


class FixedPlacementTest(unittest.TestCase):
    def test_every_anchor(self):
        want = {
            "bottom-right": p.Placement("M", 15, 56, "bottom-right", 0, 0),
            "bottom-left": p.Placement("M", 0, 56, "bottom-left", 15, 0),
            "top-right": p.Placement("M", 15, 0, "top-right", 0, 56),
            "top-left": p.Placement("M", 0, 0, "top-left", 15, 56),
            "bottom-center": p.Placement("M", 0, 56, "bottom-center", 0, 0),
            "top-center": p.Placement("M", 0, 0, "top-center", 0, 56),
        }
        self.assertEqual(set(want) | {"auto"}, set(p.ANCHORS))
        for anchor, pl in want.items():
            with self.subTest(anchor=anchor):
                self.assertEqual(p.fixed_placement(anchor, "M"), pl)
                self.assertEqual(pl.vertical, anchor.split("-")[0])
                self.assertEqual(pl.horizontal, anchor.split("-")[1])

    def test_top_anchor_uses_margin_from_top(self):
        pl = p.fixed_placement("top-right", None, margin=40)
        self.assertEqual((pl.margin_top, pl.margin_bottom, pl.margin_right), (40, 0, 15))

    def test_unknown_anchor_is_bottom_right(self):
        self.assertEqual(p.fixed_placement("middle", None).anchor, "bottom-right")
        self.assertEqual(p.fixed_placement("auto", None), p.Placement(None, 15, 56))


class SettingsValuesTest(unittest.TestCase):
    class S:
        pass

    def test_defaults_without_new_fields(self):
        s = self.S()  # Settings from before the v0.2 fields existed
        self.assertEqual((p.setting_anchor(s), p.setting_margin(s), p.setting_mode(s)),
                         ("auto", 56, "auto"))

    def test_bad_values_fall_back(self):
        s = self.S()
        s.panel_anchor, s.panel_margin, s.panel_mode = "middle", -3, "popup"
        self.assertEqual((p.setting_anchor(s), p.setting_margin(s), p.setting_mode(s)),
                         ("auto", 56, "auto"))
        s.panel_margin = True  # bool is not an int here
        self.assertEqual(p.setting_margin(s), 56)

    def test_good_values(self):
        s = self.S()
        s.panel_anchor, s.panel_margin, s.panel_mode = "top-left", 0, "window"
        self.assertEqual((p.setting_anchor(s), p.setting_margin(s), p.setting_mode(s)),
                         ("top-left", 0, "window"))

    def test_choose_mode(self):
        self.assertEqual(p.choose_mode("auto", True), "layer")
        self.assertEqual(p.choose_mode("layer", True), "layer")
        self.assertEqual(p.choose_mode("window", True), "window")
        self.assertEqual(p.choose_mode("auto", False), "window")
        self.assertEqual(p.choose_mode("layer", False), "window")  # fallback, not exit


class ResolveTest(unittest.TestCase):
    """resolve() with the compositor tools replaced by recorded output."""

    def setUp(self):
        self.calls = []
        self.outputs = {}

        def fake_run(argv, **kw):
            self.calls.append((argv, kw))
            out = self.outputs.get(tuple(argv[1:]))
            return subprocess.CompletedProcess(argv, 0 if out is not None else 1,
                                               out or "", "")

        self.run = patch.object(p.subprocess, "run", side_effect=fake_run)
        self.which = patch.object(p.shutil, "which", side_effect=lambda t: f"/usr/bin/{t}")
        self.run.start()
        self.which.start()

    def tearDown(self):
        self.run.stop()
        self.which.stop()

    def test_hyprland_auto_is_cursor_maths(self):
        self.outputs = {("-j", "monitors"): MON, ("cursorpos",): "1390, 1062"}
        self.assertEqual(p.resolve("auto", 56, "hyprland"), p.Placement("eDP-1", 320, 56))
        for argv, kw in self.calls:
            self.assertIsInstance(argv, list)
            self.assertEqual(kw.get("timeout"), 1.0)
            self.assertNotIn("shell", kw)

    def test_hyprland_explicit_anchor_overrides(self):
        self.outputs = {("-j", "monitors"): MON, ("cursorpos",): "1390, 1062"}
        self.assertEqual(p.resolve("top-right", 40, "hyprland"),
                         p.Placement("eDP-1", 15, 0, "top-right", 0, 40))

    def test_sway_uses_focused_output_bottom_right(self):
        self.outputs = {("-t", "get_outputs"): SWAY}
        self.assertEqual(p.resolve("auto", 56, "sway"), p.Placement("eDP-1", 15, 56))
        argv, kw = self.calls[0]
        self.assertEqual(argv, ["/usr/bin/swaymsg", "-t", "get_outputs"])
        self.assertEqual(kw.get("timeout"), 1.0)
        self.assertEqual(p.resolve("top-center", 30, "sway"),
                         p.Placement("eDP-1", 0, 0, "top-center", 0, 30))

    def test_sway_without_swaymsg_output(self):
        self.assertEqual(p.resolve("auto", 56, "sway"), p.Placement(None, 15, 56))

    def test_hyprland_tool_timeout(self):
        self.run.stop()
        with patch.object(p.subprocess, "run",
                          side_effect=subprocess.TimeoutExpired(["hyprctl"], 1.0)):
            self.assertEqual(p.resolve("auto", 56, "hyprland"), p.Placement(None, 15, 56))
        self.run.start()

    def test_other_compositors_bottom_right_without_tools(self):
        for comp in ("kde", "gnome", "other"):
            with self.subTest(comp=comp):
                self.assertEqual(p.resolve("auto", 56, comp), p.Placement(None, 15, 56))
                self.assertEqual(p.resolve("bottom-left", 56, comp).anchor, "bottom-left")
        self.assertEqual(self.calls, [])

    def test_placement_for_reads_settings(self):
        s = SettingsValuesTest.S()
        s.panel_anchor, s.panel_margin = "top-left", 12
        self.assertEqual(p.placement_for(s, "other"), p.Placement(None, 0, 0, "top-left", 15, 12))
        self.assertEqual(p.placement_for(object(), "other"), p.Placement(None, 15, 56))


if __name__ == "__main__":
    unittest.main()
