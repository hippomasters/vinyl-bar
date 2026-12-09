"""A tiny Wayland virtual pointer for tests (wlr-virtual-pointer-unstable-v1).

Pure Python: it speaks the Wayland wire protocol on the compositor socket, so
tests need no extra tool. One connection stays open for the whole test, so the
pointer keeps its focus between a move and a click (short-lived clients lose it
on headless sway).

    with VirtualPointer() as vp:
        vp.move(100, 100, 1280, 800)   # absolute, in output-layout pixels
        vp.click()
        vp.scroll(-15)                 # finger scroll (touchpad swipe)
"""

from __future__ import annotations

import os
import socket
import struct
import time

BTN_LEFT = 0x110
_DISPLAY, _REGISTRY, _SYNC = 1, 2, 3
_SEAT, _MANAGER, _POINTER = 4, 5, 6


def _string(s: str) -> bytes:
    raw = s.encode() + b"\0"
    return struct.pack("<I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


def _fixed(v: float) -> bytes:
    return struct.pack("<i", int(round(v * 256)))


class VirtualPointer:
    def __init__(self):
        runtime = os.environ["XDG_RUNTIME_DIR"]
        name = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
        path = name if name.startswith("/") else os.path.join(runtime, name)
        self._buf = b""
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.connect(path)
            self._setup()
        except Exception:
            self.sock.close()
            raise

    # ---- wire protocol
    def _send(self, obj: int, opcode: int, payload: bytes = b"") -> None:
        size = 8 + len(payload)
        self.sock.sendall(struct.pack("<II", obj, (size << 16) | opcode) + payload)

    def _events_until_sync(self):
        """Read events until the wl_display.sync callback fires."""
        while True:
            while len(self._buf) >= 8:
                obj, word = struct.unpack_from("<II", self._buf)
                size, opcode = word >> 16, word & 0xFFFF
                if len(self._buf) < size:
                    break
                body, self._buf = self._buf[8:size], self._buf[size:]
                if obj == _SYNC:  # wl_callback.done
                    return
                if obj == _DISPLAY and opcode == 0:  # wl_display.error
                    raise RuntimeError("Wayland protocol error")
                yield obj, opcode, body
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("compositor closed the connection")
            self._buf += chunk

    def _setup(self) -> None:
        self._send(_DISPLAY, 1, struct.pack("<I", _REGISTRY))  # get_registry
        self._send(_DISPLAY, 0, struct.pack("<I", _SYNC))      # sync
        globals_ = {}
        for obj, opcode, body in self._events_until_sync():
            if obj == _REGISTRY and opcode == 0:  # global(name, interface, version)
                gname, slen = struct.unpack_from("<II", body)
                iface = body[8:8 + slen - 1].decode()
                globals_.setdefault(iface, gname)
        manager = "zwlr_virtual_pointer_manager_v1"
        if manager not in globals_ or "wl_seat" not in globals_:
            raise RuntimeError(f"compositor has no {manager}")
        for iface, new_id in (("wl_seat", _SEAT), (manager, _MANAGER)):
            self._send(_REGISTRY, 0, struct.pack("<I", globals_[iface]) + _string(iface)
                       + struct.pack("<II", 1, new_id))  # bind(name, iface, v1, id)
        # create_virtual_pointer(seat, id)
        self._send(_MANAGER, 0, struct.pack("<II", _SEAT, _POINTER))
        self._sync()

    def _sync(self) -> None:
        self._send(_DISPLAY, 0, struct.pack("<I", _SYNC))
        for _ in self._events_until_sync():
            pass

    @staticmethod
    def _ms() -> int:
        return int(time.monotonic() * 1000) & 0xFFFFFFFF

    # ---- pointer actions
    def move(self, x: int, y: int, width: int, height: int) -> None:
        """Move to (x, y) in a layout of width x height pixels."""
        self._send(_POINTER, 1, struct.pack("<IIIII", self._ms(), x, y, width, height))
        self._send(_POINTER, 4)  # frame
        self._sync()

    def click(self, button: int = BTN_LEFT) -> None:
        for state in (1, 0):
            self._send(_POINTER, 2, struct.pack("<III", self._ms(), button, state))
            self._send(_POINTER, 4)
            self._sync()
            time.sleep(0.05)

    def scroll(self, dy: float) -> None:
        """A vertical finger scroll (what a touchpad swipe sends), then its stop."""
        self._send(_POINTER, 5, struct.pack("<I", 1))  # axis_source(finger)
        self._send(_POINTER, 3, struct.pack("<II", self._ms(), 0) + _fixed(dy))  # axis
        self._send(_POINTER, 4)
        self._send(_POINTER, 5, struct.pack("<I", 1))
        self._send(_POINTER, 6, struct.pack("<II", self._ms(), 0))  # axis_stop
        self._send(_POINTER, 4)
        self._sync()

    def close(self) -> None:
        try:
            self._send(_POINTER, 8)  # destroy
        except OSError:
            pass
        self.sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
