"""Desktop notice for a song change (org.freedesktop.Notifications, e.g. swaync)."""

from __future__ import annotations

from gi.repository import Gio, GLib

from vinyl_bar.panel.logic import pick_image

_last_id = 0


def track_changed(track, cover_cache=None) -> None:
    """Send (or replace) one notice: title, artist, cover. Never blocks."""
    icon = ""
    if cover_cache is not None and track.album is not None:
        url = pick_image(track.album.images, 64)
        path = cover_cache.cached(url) if url else None
        icon = str(path) if path else ""
    body = ", ".join(a.name for a in track.artists)
    if track.album is not None:
        body += f"\n{track.album.name}"
    hints = {"desktop-entry": GLib.Variant("s", "vinyl-bar"),
             "category": GLib.Variant("s", "x-vinyl-bar.track")}
    if icon:
        hints["image-path"] = GLib.Variant("s", icon)
    # Escape both fields: some daemons (swaync too) render markup in the summary.
    params = GLib.Variant("(susssasa{sv}i)", ("Vinyl Bar", _last_id, icon,
                                               GLib.markup_escape_text(track.name),
                                               GLib.markup_escape_text(body), [], hints, 5000))

    def done(conn, res):
        global _last_id
        try:
            _last_id = conn.call_finish(res).unpack()[0]
        except GLib.Error:
            pass

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except GLib.Error:
        return
    bus.call("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
             "org.freedesktop.Notifications", "Notify", params, GLib.VariantType("(u)"),
             Gio.DBusCallFlags.NONE, 2000, None, done)
