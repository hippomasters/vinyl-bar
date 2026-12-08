-- Vinyl Bar: 4-finger swipe left / right anywhere = previous / next song.
-- For Hyprland 0.57 Lua config. Paste into your hyprland.lua (or load this file
-- from it), then reload Hyprland.
--
-- Why 4 fingers: the 3-finger horizontal swipe already switches workspaces, and
-- Hyprland refuses a second gesture with the same finger count and mods on the
-- same axis. 4-finger left / right is free.
--
-- One swipe = one song: a plain Lua function runs once, when the gesture ends.
-- `vinyl-bar ctl` sends the command to the bar helper (same 1 s song lock as
-- the bar). Without Waybar it does the action itself.
--
-- Note: the swipe_reverse setting swaps prev / next here too. If you turn it
-- on for the bar but this gesture then feels wrong, swap the two words below.
--
-- If Hyprland cannot find `vinyl-bar`, use the full path, e.g.
-- os.getenv("HOME") .. "/.local/bin/vinyl-bar".

local vinyl_bar = "vinyl-bar"

hl.gesture({
    fingers = 4,
    direction = "left",
    action = function() hl.exec_cmd(vinyl_bar .. " ctl prev") end,
})

hl.gesture({
    fingers = 4,
    direction = "right",
    action = function() hl.exec_cmd(vinyl_bar .. " ctl next") end,
})
