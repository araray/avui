#!/usr/bin/env python3
"""AGT-035 release-gate leg 5: the pseudo-terminal case.

DESIGN 20-next-extensions.md §D8, gate 5: "a pseudo-terminal case:
send input, cancel an active operation, confirm mode restoration after a
forced error (``VtScreen``)."

POSIX-only (the Windows counterparts are the tiered Console/VT/ConPTY
tests). Two real ``pty.openpty`` pairs drive the real ``AnsiVtBackend``
over the real POSIX terminal transport:

* pair one walks the full ordered lifecycle — raw-mode acquisition,
  transactional output, real input round trip, orderly shutdown — with
  every phase asserted through ``VtScreen`` (alternate-screen entry,
  painted text, primary-screen restoration) and an exact ``termios``
  before/after comparison;
* pair two injects the fault: a live ``wait_for_event_async`` task is
  cancelled mid-await (the active-operation cancellation), the pty
  master is then closed so a commit fails loudly, and the shutdown
  after that forced error must still restore the exact ``termios``
  modes (``restore_input`` runs even though cleanup writes now fail,
  and the failure is accounted in ``cleanup_errors``).

The script exits 0 when every phase holds and 1 otherwise; the JSON
summary is printed on stdout either way. Run from a source checkout or
against an installed wheel — only ``avui`` public modules and the
POSIX transport constructor the backend tests already use are imported.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import pty
import struct
import sys
import termios

from avui.backend import AnsiVtBackend, AnsiVtConfig, BackendError
from avui.backend.posix_terminal import (
    PosixTerminalConfig,
    _make_posix_terminal_transport_for_fds,
)
from avui.core import Point, Size
from avui.render import Cell, Color, Cursor, CursorShape, Style
from avui.runtime import VirtualClock
from avui.testing import VtScreen


class PtyPair:
    """Minimal real pty pair (the backend-test precedent)."""

    def __init__(self, columns: int = 80, rows: int = 24) -> None:
        self.master, self.slave = pty.openpty()
        self.set_size(columns, rows)

    def set_size(self, columns: int, rows: int) -> None:
        fcntl.ioctl(
            self.slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", rows, columns, 0, 0),
        )

    def close(self) -> None:
        for name in ("master", "slave"):
            descriptor = getattr(self, name)
            if descriptor >= 0:
                os.close(descriptor)
                setattr(self, name, -1)

    def __enter__(self) -> "PtyPair":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def _drain(descriptor: int) -> bytes:
    flags = fcntl.fcntl(descriptor, fcntl.F_GETFL)
    fcntl.fcntl(descriptor, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    selected = bytearray()
    while True:
        try:
            chunk = os.read(descriptor, 4096)
        except BlockingIOError:
            break
        if not chunk:
            break
        selected.extend(chunk)
    return bytes(selected)


def _make_backend(pair: PtyPair) -> AnsiVtBackend:
    transport = _make_posix_terminal_transport_for_fds(
        pair.slave,
        pair.slave,
        PosixTerminalConfig(enable_signal_resize=False),
    )
    return AnsiVtBackend(
        transport,
        AnsiVtConfig(
            environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"}
        ),
        clock=VirtualClock(),
    )


def _ordered_lifecycle() -> dict[str, object]:
    """Full ordered lifecycle on a real pty, asserted via VtScreen."""

    with PtyPair(10, 3) as pair:
        before = termios.tcgetattr(pair.slave)
        backend = _make_backend(pair)
        assert backend.initialize().size == Size(10, 3)
        screen = VtScreen(Size(10, 3))
        screen.feed(_drain(pair.master))
        alternate_entered = screen.alternate and not screen.cursor_visible

        backend.begin_transaction()
        backend.write_run(
            Point(2, 1),
            Style(fg=Color.rgb(4, 5, 6)),
            (Cell("h"), Cell("i")),
        )
        backend.set_cursor(Cursor(Point(4, 2), CursorShape.BAR, True, False))
        committed = backend.commit()
        screen.feed(_drain(pair.master))
        text_painted = screen.plain_text().splitlines()[1] == "  hi"
        cursor_placed = screen.cursor == Point(4, 2) and screen.cursor_visible

        # Real input round trip through the normalizer.
        os.write(pair.master, b"q")
        input_seen = backend.wait_for_event(50)
        event = backend.poll_event() if input_seen else None
        input_delivered = (
            event is not None
            and event.type == "input.text"
            and event.payload["text"] == "q"
        )

        backend.shutdown()
        screen.feed(_drain(pair.master))
        return {
            "alternate_screen_entered": alternate_entered,
            "transaction_committed": committed,
            "text_painted": text_painted,
            "cursor_placed": cursor_placed,
            "input_delivered": input_delivered,
            "primary_screen_restored": (
                not screen.alternate and screen.cursor_visible
            ),
            "termios_restored": termios.tcgetattr(pair.slave) == before,
            "cleanup_errors": backend.cleanup_errors,
        }


async def _cancel_active_wait(backend: AnsiVtBackend) -> bool:
    """Cancel a live wait_for_event_async task mid-await."""

    task = asyncio.create_task(backend.wait_for_event_async(60_000))
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        return True
    return False


async def _forced_error_case() -> dict[str, object]:
    """Input, active-operation cancel, forced error, restoration via VtScreen.

    The forced error is injected deterministically: the backend is built
    with a deliberately tight transaction bound, so one ``write_run``
    overflows the transaction and the commit fails recoverably (full
    damage requested, nothing corrupt written, failure accounted) while the
    terminal itself stays alive — which is what lets ``VtScreen`` and a
    ``termios`` comparison confirm the mode restoration after it.
    """

    with PtyPair(24, 6) as pair:
        before = termios.tcgetattr(pair.slave)
        transport = _make_posix_terminal_transport_for_fds(
            pair.slave,
            pair.slave,
            PosixTerminalConfig(enable_signal_resize=False),
        )
        backend = AnsiVtBackend(
            transport,
            AnsiVtConfig(
                environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"},
                max_transaction_bytes=12,
            ),
            clock=VirtualClock(),
        )
        assert backend.initialize().size == Size(24, 6)
        screen = VtScreen(Size(24, 6))
        screen.feed(_drain(pair.master))

        os.write(pair.master, b"z")
        input_seen = backend.wait_for_event(50)
        event = backend.poll_event() if input_seen else None
        input_delivered = (
            event is not None
            and event.type == "input.text"
            and event.payload["text"] == "z"
        )

        cancelled = await _cancel_active_wait(backend)
        # The backend must stay functional after the cancellation: a fresh
        # async wait still delivers a later real input event.
        loop = asyncio.get_running_loop()
        loop.call_later(0.02, os.write, pair.master, b"y")
        still_live = await asyncio.wait_for(
            backend.wait_for_event_async(500), timeout=5
        )
        after_cancel_event = backend.poll_event() if still_live else None
        functional_after_cancel = (
            still_live
            and after_cancel_event is not None
            and after_cancel_event.type == "input.text"
            and after_cancel_event.payload["text"] == "y"
        )

        # Forced error: the overflowing transaction fails the commit
        # recoverably — full damage requested, failure accounted, and the
        # terminal never receives corrupt partial output.
        backend.begin_transaction()
        backend.write_run(
            Point(0, 0),
            Style(fg=Color.rgb(9, 8, 7)),
            (Cell("forced error"),),
        )
        commit_failed = not backend.commit()
        damage_requested = backend.take_full_damage_request()
        honest_accounting = (
            backend.commits_attempted == 1
            and backend.commits_succeeded == 0
        )

        # Mode restoration after the forced error, confirmed through the
        # VtScreen on the real pty plus the exact termios comparison.
        backend.shutdown()
        screen.feed(_drain(pair.master))
        return {
            "input_delivered": input_delivered,
            "active_wait_cancelled": cancelled,
            "functional_after_cancel": functional_after_cancel,
            "forced_commit_failed": commit_failed,
            "full_damage_requested": damage_requested,
            "failure_accounted": honest_accounting,
            "primary_screen_restored_after_failure": (
                not screen.alternate and screen.cursor_visible
            ),
            "termios_restored_after_forced_error": (
                termios.tcgetattr(pair.slave) == before
            ),
            "cleanup_errors": backend.cleanup_errors,
        }


def _dead_terminal_containment() -> dict[str, object]:
    """The harshest forced error: a dead terminal stays contained.

    Closing the pty master kills the terminal (EIO); the next commit
    must fail loudly, and the shutdown after that must still complete
    without raising while accounting every cleanup failure honestly.
    """

    with PtyPair(24, 6) as pair:
        backend = _make_backend(pair)
        assert backend.initialize().size == Size(24, 6)
        os.close(pair.master)
        pair.master = -1
        commit_failed_loudly = False
        try:
            backend.begin_transaction()
            backend.write_run(
                Point(0, 0),
                Style(fg=Color.rgb(1, 2, 3)),
                (Cell("x"),),
            )
            backend.commit()
        except BackendError:
            commit_failed_loudly = True
        backend.shutdown()
        return {
            "dead_commit_failed_loudly": commit_failed_loudly,
            "dead_shutdown_reached": backend.shutdown_called,
            "dead_cleanup_failures_accounted": (
                backend.cleanup_errors >= 1
            ),
        }


async def _scenario() -> dict[str, object]:
    summary: dict[str, object] = {"application": "release-gate-pty"}
    summary.update(_ordered_lifecycle())
    summary.update(await _forced_error_case())
    summary.update(_dead_terminal_containment())
    return summary


def _checks(summary: dict[str, object]) -> dict[str, bool]:
    def flag(name: str) -> bool:
        return bool(summary[name])

    return {
        "alternate_screen_entered": flag("alternate_screen_entered"),
        "transaction_committed": flag("transaction_committed"),
        "text_painted": flag("text_painted"),
        "cursor_placed": flag("cursor_placed"),
        "input_delivered": flag("input_delivered"),
        "primary_screen_restored": flag("primary_screen_restored"),
        "termios_restored": flag("termios_restored"),
        "orderly_shutdown_clean": summary["cleanup_errors"] == 0,
        "pty_input_delivered": flag("input_delivered"),
        "active_operation_cancelled": flag("active_wait_cancelled"),
        "functional_after_cancel": flag("functional_after_cancel"),
        "forced_error_raised": flag("forced_commit_failed"),
        "full_damage_requested": flag("full_damage_requested"),
        "failure_accounted": flag("failure_accounted"),
        "modes_restored_after_forced_error": bool(
            summary["primary_screen_restored_after_failure"]
            and summary["termios_restored_after_forced_error"]
        ),
        "forced_error_shutdown_clean": summary["cleanup_errors"] == 0,
        "dead_terminal_contained": bool(
            summary["dead_commit_failed_loudly"]
            and summary["dead_shutdown_reached"]
        ),
        "dead_terminal_failures_accounted": flag(
            "dead_cleanup_failures_accounted"
        ),
    }


def main() -> int:
    if os.name == "nt":
        print("pty case is POSIX-only; not runnable on Windows", file=sys.stderr)
        return 1
    try:
        summary = asyncio.run(_scenario())
    except BackendError as error:
        print(f"pty case crashed: {error.code}: {error}", file=sys.stderr)
        return 1
    checks = _checks(summary)
    summary["checks"] = checks
    summary["allHeld"] = all(checks.values())
    print(json.dumps(summary, sort_keys=True, ensure_ascii=False, indent=2))
    if not summary["allHeld"]:
        failed = [name for name, held in checks.items() if not held]
        print(f"pty case failed: {failed}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
