"""Where the panel goes on screen (pure maths + compositor queries).

In layer mode the panel is a layer surface anchored to two edges (or one
edge for the centre anchors). With `panel_anchor = "auto"`:

- Hyprland: anchored BOTTOM | RIGHT and centred over the bar icon, which is
  where the pointer is when Waybar runs `vinyl-bar toggle` (`hyprctl`).
- Sway: the focused output (`swaymsg -t get_outputs`), bottom-right.
- Other compositors: bottom-right on the compositor's chosen output.

An explicit anchor overrides this. Top anchors measure `panel_margin` from
the top edge (for top bars). Layer-shell margins are in logical pixels, so
monitor sizes from hyprctl (physical pixels) are divided by the scale.
Compositor tools are run with an argv list and a 1 s timeout, never a shell.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass

PANEL_WIDTH = 420
EDGE_GAP = 15
# Bar bottom margin 10 + bar height 38 + gap 8 (mock-up README).
BOTTOM_MARGIN = 56

ANCHORS = ("auto", "bottom-right", "bottom-left", "top-right", "top-left",
           "bottom-center", "top-center")
MODES = ("auto", "layer", "window")
TIMEOUT_S = 1.0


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
    """Layer-shell anchor and margins. Unused margins stay 0."""
    monitor: str | None
    margin_right: int
    margin_bottom: int
    anchor: str = "bottom-right"
    margin_left: int = 0
    margin_top: int = 0

    @property
    def vertical(self) -> str:
        return self.anchor.split("-")[0]

    @property
    def horizontal(self) -> str:
        return self.anchor.split("-")[1]


# ---------------------------------------------------------------- settings
def setting_anchor(settings) -> str:
    value = getattr(settings, "panel_anchor", "auto")
    return value if value in ANCHORS else "auto"


def setting_margin(settings) -> int:
    value = getattr(settings, "panel_margin", BOTTOM_MARGIN)
    if type(value) is not int or value < 0:
        return BOTTOM_MARGIN
    return value


def setting_mode(settings) -> str:
    value = getattr(settings, "panel_mode", "auto")
    return value if value in MODES else "auto"


def choose_mode(panel_mode: str, layer_usable: bool) -> str:
    """'layer' or 'window'. Without layer-shell we always use a window."""
    if panel_mode == "window" or not layer_usable:
        return "window"
    return "layer"


# ---------------------------------------------------------------- compositor
def detect_compositor(env=None) -> str:
    """'hyprland', 'sway', 'gnome', 'kde' or 'other' (from the environment)."""
    env = os.environ if env is None else env
    if env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    if env.get("SWAYSOCK"):
        return "sway"
    desktops = [d.strip().lower() for d in env.get("XDG_CURRENT_DESKTOP", "").split(":")]
    for name, keys in (("hyprland", ("hyprland",)), ("sway", ("sway",)),
                       ("gnome", ("gnome", "ubuntu", "unity")), ("kde", ("kde",))):
        if any(d in keys for d in desktops):
            return name
    return "other"


# ---------------------------------------------------------------- parsing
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


def parse_sway_outputs(text: str) -> list[Monitor]:
    """Parse `swaymsg -t get_outputs` (rect is already in logical pixels)."""
    out = []
    for o in json.loads(text):
        if o.get("active") is False:
            continue
        r = o.get("rect") or {}
        out.append(Monitor(o.get("name", ""), int(r.get("x", 0)), int(r.get("y", 0)),
                           int(r.get("width", 0)), int(r.get("height", 0)),
                           bool(o.get("focused"))))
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
    return focused_monitor(monitors)


def focused_monitor(monitors: list[Monitor]) -> Monitor | None:
    for m in monitors:
        if m.focused:
            return m
    return monitors[0] if monitors else None


# ---------------------------------------------------------------- maths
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


def fixed_placement(anchor: str, monitor: str | None, margin: int = BOTTOM_MARGIN,
                    edge: int = EDGE_GAP) -> Placement:
    """A fixed corner or centre. `margin` counts from the anchored top/bottom edge."""
    if anchor not in ANCHORS or anchor == "auto":
        anchor = "bottom-right"
    vert, horiz = anchor.split("-")
    return Placement(
        monitor,
        margin_right=edge if horiz == "right" else 0,
        margin_bottom=margin if vert == "bottom" else 0,
        anchor=anchor,
        margin_left=edge if horiz == "left" else 0,
        margin_top=margin if vert == "top" else 0,
    )


def layer_edges(L, placement: Placement | None) -> list:
    """[(edge, margin)] to anchor with layer-shell module L for a placement.

    Bottom-right gives BOTTOM then RIGHT, the same calls as v0.1. With
    neither LEFT nor RIGHT anchored, layer-shell centres the panel."""
    if placement is None:
        placement = Placement(None, EDGE_GAP, BOTTOM_MARGIN)
    out = []
    if placement.vertical == "top":
        out.append((L.Edge.TOP, placement.margin_top))
    else:
        out.append((L.Edge.BOTTOM, placement.margin_bottom))
    if placement.horizontal == "right":
        out.append((L.Edge.RIGHT, placement.margin_right))
    elif placement.horizontal == "left":
        out.append((L.Edge.LEFT, placement.margin_left))
    return out


# ---------------------------------------------------------------- queries
def _run(tool: str, *args: str) -> str | None:
    exe = shutil.which(tool)
    if not exe:
        return None
    try:
        res = subprocess.run([exe, *args], capture_output=True, text=True,
                             timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.returncode == 0 else None


def _hyprctl(*args: str) -> str | None:
    return _run("hyprctl", *args)


def _hyprland_state() -> tuple[tuple[float, float] | None, list[Monitor]]:
    mons_text = _hyprctl("-j", "monitors")
    cur_text = _hyprctl("cursorpos")
    try:
        monitors = parse_monitors(mons_text) if mons_text else []
    except (ValueError, KeyError, TypeError, AttributeError):
        monitors = []
    try:
        cursor = parse_cursor(cur_text) if cur_text else None
    except (ValueError, KeyError):
        cursor = None
    return cursor, monitors


def _sway_outputs() -> list[Monitor]:
    text = _run("swaymsg", "-t", "get_outputs")
    try:
        return parse_sway_outputs(text) if text else []
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def placement_from_hyprland(panel_width: int = PANEL_WIDTH,
                            bottom: int = BOTTOM_MARGIN) -> Placement:
    """Ask Hyprland for the pointer and monitors. Falls back to the right edge."""
    cursor, monitors = _hyprland_state()
    return compute_placement(cursor, monitors, panel_width, bottom=bottom)


def resolve(anchor: str = "auto", margin: int = BOTTOM_MARGIN,
            compositor: str | None = None) -> Placement:
    """The placement for this session and these settings."""
    comp = detect_compositor() if compositor is None else compositor
    if anchor not in ANCHORS:
        anchor = "auto"
    if comp == "hyprland":
        if anchor == "auto":
            return placement_from_hyprland(bottom=margin)
        cursor, monitors = _hyprland_state()
        mon = monitor_at(monitors, *cursor) if cursor else focused_monitor(monitors)
        return fixed_placement(anchor, mon.name if mon else None, margin)
    if comp == "sway":
        mon = focused_monitor(_sway_outputs())
        return fixed_placement(anchor, mon.name if mon else None, margin)
    return fixed_placement(anchor, None, margin)


def placement_for(settings, compositor: str | None = None) -> Placement:
    return resolve(setting_anchor(settings), setting_margin(settings), compositor)
