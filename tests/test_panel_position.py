import json
import unittest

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


if __name__ == "__main__":
    unittest.main()
