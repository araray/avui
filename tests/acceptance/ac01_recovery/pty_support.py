"""Real pseudo-terminal pair plus a restoration-subset VT parser.

This reuses the proven B06 R2 harness shapes from
``python/tests/test_backend_posix_terminal.py`` (``PtyPair``/``VtScreen``) so
the acceptance pack observes the same wire bytes the backend conformance
suite observes: alternate-screen and cursor-visibility state transitions and
the byte offsets of the fixed restoration sequence (AVUI-BCK-002).
"""

from __future__ import annotations

import fcntl
import os
import pty
import struct
import termios
from pathlib import Path
from typing import Any, Self

# ANSI/VT fragments of the fixed restore sequence (avui.backend.ansi_vt).
ENTER_ALTERNATE = b"\x1b[?1049h"
LEAVE_ALTERNATE = b"\x1b[?1049l"
SHOW_CURSOR = b"\x1b[?25h"
HIDE_CURSOR = b"\x1b[?25l"

# Shared with exit_driver.py: the sentinel the driver prints to stderr only
# after restoration completed, so wire byte ordering proves AVUI-REL-012.
DIAGNOSTICS_SENTINEL = "AVUI-AC01-DIAGNOSTICS-AFTER-RESTORE"


class PtyPair:
    """One master/slave pseudo-terminal with an adjustable window size."""

    def __init__(self, columns: int = 40, rows: int = 12) -> None:
        self.master, self.slave = pty.openpty()
        self.set_size(columns, rows)

    def set_size(self, columns: int, rows: int) -> None:
        fcntl.ioctl(
            self.slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", rows, columns, 0, 0),
        )

    def size(self) -> tuple[int, int]:
        packed = fcntl.ioctl(self.slave, termios.TIOCGWINSZ, b"\x00" * 8)
        rows, columns = struct.unpack("HHHH", packed)[:2]
        return columns, rows

    def sane_attributes(self) -> list[Any]:
        return termios.tcgetattr(self.slave)

    def write_master(self, payload: bytes) -> None:
        os.write(self.master, payload)

    def drain(self) -> bytes:
        """Non-blocking read of every buffered master byte."""

        flags = fcntl.fcntl(self.master, fcntl.F_GETFL)
        fcntl.fcntl(self.master, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        collected = bytearray()
        while True:
            try:
                chunk = os.read(self.master, 4096)
            except (BlockingIOError, OSError):
                break
            if not chunk:
                break
            collected.extend(chunk)
        return bytes(collected)

    def read_all(self) -> bytes:
        """Blocking read until the master hits EOF (all slaves closed)."""

        collected = bytearray()
        while True:
            try:
                chunk = os.read(self.master, 4096)
            except OSError:
                break
            if not chunk:
                break
            collected.extend(chunk)
        return bytes(collected)

    def drain_until_quiet(self, quiet_s: float = 0.4, timeout_s: float = 5.0) -> bytes:
        """Non-blocking drain until no new bytes arrive for ``quiet_s``."""

        import time

        collected = bytearray()
        deadline = time.monotonic() + timeout_s
        last = time.monotonic()
        while time.monotonic() < deadline:
            chunk = self.drain()
            if chunk:
                collected.extend(chunk)
                last = time.monotonic()
            elif time.monotonic() - last >= quiet_s:
                break
            else:
                time.sleep(0.01)
        return bytes(collected)

    def close(self) -> None:
        for name in ("master", "slave"):
            descriptor = getattr(self, name)
            if descriptor >= 0:
                os.close(descriptor)
                setattr(self, name, -1)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


class VtScreen:
    """Conformance-subset VT parser for the restoration contract.

    Tracks alternate-screen membership, cursor visibility, and the plain text
    painted into the primary screen so scenarios can assert the exact
    observable terminal state after an exit path (AVUI-REL-011).
    """

    def __init__(self, width: int, height: int) -> None:
        self.cells = [[" " for _x in range(width)] for _y in range(height)]
        self.width = width
        self.height = height
        self.x = 0
        self.y = 0
        self.alternate = False
        self.cursor_visible = True

    def feed(self, data: bytes) -> None:
        offset = 0
        while offset < len(data):
            if data[offset] != 0x1B:
                byte = data[offset]
                offset += 1
                if (
                    0x20 <= byte <= 0x7E
                    and 0 <= self.x < self.width
                    and 0 <= self.y < self.height
                ):
                    self.cells[self.y][self.x] = chr(byte)
                    self.x += 1
                continue
            if offset + 1 >= len(data):
                return
            if data[offset + 1] == ord("["):
                final = offset + 2
                while final < len(data) and not 0x40 <= data[final] <= 0x7E:
                    final += 1
                if final >= len(data):
                    return
                self._csi(data[offset + 2 : final], chr(data[final]))
                offset = final + 1
                continue
            if data[offset + 1] == ord("]"):
                end = data.find(b"\x1b\\", offset + 2)
                if end < 0:
                    return
                offset = end + 2
                continue
            offset += 2

    def _csi(self, parameters: bytes, final: str) -> None:
        if final == "H" and parameters.count(b";") == 1:
            row, column = parameters.split(b";", 1)
            self.y = int(row) - 1
            self.x = int(column) - 1
        elif final in ("h", "l") and parameters.startswith(b"?"):
            enabled = final == "h"
            if parameters == b"?1049":
                self.alternate = enabled
            elif parameters == b"?25":
                self.cursor_visible = enabled

    def text(self) -> str:
        return "\n".join("".join(row).rstrip() for row in self.cells)


def await_file(path: Path, timeout_s: float) -> bool:
    """Bounded wait until a driver rendezvous file appears."""

    import time

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.005)
    return False


__all__ = [
    "DIAGNOSTICS_SENTINEL",
    "ENTER_ALTERNATE",
    "HIDE_CURSOR",
    "LEAVE_ALTERNATE",
    "SHOW_CURSOR",
    "PtyPair",
    "VtScreen",
    "await_file",
]
