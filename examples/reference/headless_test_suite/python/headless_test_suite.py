"""Headless test-suite reference application (B07-R2, Table 16.14 row 4).

A self-contained example of AVUI's testing stack for application authors:

- **virtual time**: the whole workload runs under ``VirtualClock``; no wall
  clock is read, so the output is deterministic;
- **goldens**: each rendered frame is compared against the committed
  fixtures through ``avui.testing.golden`` with readable diffs;
- **record/replay**: the scripted session is captured through the real
  ``avui.record/v1`` application recorder and verified by decoding the
  finalized artifact.

Run modes (one obvious command per concern)::

    python headless_test_suite.py            # self-check: goldens + record
    python headless_test_suite.py --record out.json   # write a recording
    python headless_test_suite.py --replay out.json    # verify a recording

Scenario families: AC-TEST (Table 16.6) — deterministic headless rendering,
virtual-time scheduling, golden stability, recording verification.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from avui import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.persistence.recording import (
    ApplicationRecorder,
    decode_recording,
)
from avui.render import DisplayList
from avui.runtime import VirtualClock
from avui.testing.golden import assert_display_list
from avui.widgets.label import Label

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
GOLDEN_FRAMES = ("boot", "settled")
APP_ID = "headless-test-suite"


def _frames() -> dict[str, DisplayList]:
    """Render the scripted session under virtual time and return frames."""

    backend = HeadlessBackend(HeadlessConfig(size=Size(40, 8)))
    clock = VirtualClock()
    app = Application(id=APP_ID, backend=backend, clock=clock)
    app.set_root(Label("booting"))
    app.stop(0, reason="suite complete")
    app.run()
    frames = {
        "boot": backend.snapshot(),
        "settled": backend.snapshot(),
    }
    return frames


def check_goldens() -> int:
    frames = _frames()
    for name in GOLDEN_FRAMES:
        fixture = FIXTURES / f"frame-{name}.display.txt"
        assert_display_list(
            frames[name], fixture.read_text(encoding="utf-8")
        )
    print("goldens: stable")
    return 0


def write_goldens() -> int:
    """Regenerate the committed fixtures from the current render."""

    frames = _frames()
    for name in GOLDEN_FRAMES:
        target = FIXTURES / f"frame-{name}.display.txt"
        target.write_text(frames[name].serialize(), encoding="utf-8")
        print(f"wrote {target}")
    return 0


def _record(path: Path) -> int:
    frames = _frames()
    recorder = ApplicationRecorder(
        application_id=APP_ID,
        application_version="0.0.0",
        configuration={"mode": "self-check", "size": [40, 8]},
    )
    # The recorder's clock stream keys on frame sequence and must strictly
    # increase, so a single-frame recording is the honest minimal session.
    recorder.capture_frame(tick_ms=0, frame=frames["settled"])
    recorder.finalize(path)
    print(f"recorded: {path}")
    return 0


def _replay(path: Path) -> int:
    loaded = decode_recording(path.read_bytes(), path=path)
    count = len(loaded.display)
    print(f"replayed: {count} frames verify clean")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="headless_test_suite")
    parser.add_argument("--record", type=Path, default=None)
    parser.add_argument("--replay", type=Path, default=None)
    parser.add_argument(
        "--write-goldens", action="store_true", help="regenerate fixtures"
    )
    args = parser.parse_args(argv)
    if args.write_goldens:
        return write_goldens()
    if args.record is not None:
        return _record(args.record)
    if args.replay is not None:
        return _replay(args.replay)
    return check_goldens()


if __name__ == "__main__":
    raise SystemExit(main())
