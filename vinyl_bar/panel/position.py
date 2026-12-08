"""Where the panel goes on screen (pure maths + hyprctl parsing).

The panel is a layer surface anchored BOTTOM | RIGHT. We centre it over the
bar icon, which is where the pointer is when Waybar runs `vinyl-bar toggle`.
Layer-shell margins are in logical pixels, so monitor sizes from hyprctl
(physical pixels) are divided by the monitor scale.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass

PANEL_WIDTH = 420
EDGE_GAP = 15
# Bar bottom margin 10 + bar height 38 + gap 8 (mock-up README).
BOTTOM_MARGIN = 56


@dataclass(frozen=True)
class Monitor:
    name: str
    x: int
    y: int
    width: int  # logical pixels
    height: int
    focused: bool = False


@dataclass(frozen=True)
class Placement:
    monitor: str | None
    margin_right: int
    margin_bottom: int


def parse_monitors(text: str) -> list[Monitor]:
    """Parse `hyprctl -j monitors` output."""
    out = []
    for m in json.loads(text):
        scale = float(m.get("scale") or 1.0) or 1.0
        w, h = int(m["width"]), int(m["height"])
        if int(m.get("transform", 0)) % 2 == 1:  # rotated 90 or 270 degrees
            w, h = h, w
        out.append(Monitor(m.get("name", ""), int(m.get("x", 0)), int(m.get("y", 0)),
                           round(w / scale), round(h / scale), bool(m.get("focused"))))
    return out


def parse_cursor(text: str) -> tuple[float, float]:
    """Parse `hyprctl cursorpos` ("1390, 1062") or its -j form."""
    text = text.strip()
    if text.startswith("{"):
        d = json.loads(text)
        return float(d["x"]), float(d["y"])
    x, y = text.split(",")
    return float(x), float(y)


def monitor_at(monitors: list[Monitor], x: float, y: float) -> Monitor | None:
    for m in monitors:
        if m.x <= x < m.x + m.width and m.y <= y < m.y + m.height:
            return m
    for m in monitors:
        if m.focused:
            return m
    return monitors[0] if monitors else None


def compute_placement(cursor: tuple[float, float] | None, monitors: list[Monitor],
                      panel_width: int = PANEL_WIDTH, edge: int = EDGE_GAP,
                      bottom: int = BOTTOM_MARGIN) -> Placement:
    """Centre the panel on the cursor x, keeping `edge` px from both sides."""
    if not monitors:
        return Placement(None, edge, bottom)
    if cursor is None:
        mon = monitor_at(monitors, float("nan"), float("nan"))
        return Placement(mon.name, edge, bottom)
    mon = monitor_at(monitors, *cursor)
    local_x = cursor[0] - mon.x
    left = round(local_x - panel_width / 2)
    left = min(left, mon.width - edge - panel_width)
    left = max(left, edge)
    return Placement(mon.name, int(mon.width - left - panel_width), bottom)


def _hyprctl(*args: str) -> str | None:
    exe = shutil.which("hyprctl")
    if not exe:
        return None
    try:
        res = subprocess.run([exe, *args], capture_output=True, text=True, timeout=1.0,
                             check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.returncode == 0 else None


def placement_from_hyprland(panel_width: int = PANEL_WIDTH) -> Placement:
    """Ask Hyprland for the pointer and monitors. Falls back to the right edge."""
    mons_text = _hyprctl("-j", "monitors")
    cur_text = _hyprctl("cursorpos")
    try:
        monitors = parse_monitors(mons_text) if mons_text else []
    except (ValueError, KeyError, TypeError):
        monitors = []
    try:
        cursor = parse_cursor(cur_text) if cur_text else None
    except (ValueError, KeyError):
        cursor = None
    return compute_placement(cursor, monitors, panel_width)
