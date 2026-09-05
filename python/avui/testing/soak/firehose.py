"""Deterministic streaming firehose generator for the DAT-027 soak scenario.

The generator writes the fixed-width JSONL firehose of
:mod:`avui.testing.soak.wire` to stdout without ever retaining more than one
chunk of the source in memory. Run it as
``python -m avui.testing.soak.firehose --bytes N [--rate-mibps R]``.
This is a fixture for the local acceptance harness, not a production source.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time

from .wire import LINE_WIDTH, line_bytes

DEFAULT_CHUNK_LINES = 512
MIN_RATE_MIBPS = 0.0
MAX_RATE_MIBPS = 4096.0
MIN_CHUNK_LINES = 1
MAX_CHUNK_LINES = 8192


def _monotonic() -> float:
    return time.monotonic()


def _exit_quietly(_signum: int, _frame: object) -> None:
    raise SystemExit(0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m avui.testing.soak.firehose",
        description="Stream a deterministic fixed-width JSONL firehose.",
    )
    parser.add_argument("--bytes", type=int, required=True)
    parser.add_argument("--rate-mibps", type=float, default=0.0)
    parser.add_argument("--chunk-lines", type=int, default=DEFAULT_CHUNK_LINES)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    total_bytes = args.bytes
    if type(total_bytes) is not int or total_bytes < 0:
        parser.error("--bytes must be a non-negative integer")
    if total_bytes % LINE_WIDTH:
        parser.error(f"--bytes must be a multiple of {LINE_WIDTH}")
    rate = args.rate_mibps
    if not MIN_RATE_MIBPS <= rate <= MAX_RATE_MIBPS:
        parser.error(f"--rate-mibps must be in [{MIN_RATE_MIBPS}, {MAX_RATE_MIBPS}]")
    chunk_lines = args.chunk_lines
    if not MIN_CHUNK_LINES <= chunk_lines <= MAX_CHUNK_LINES:
        parser.error(f"--chunk-lines must be in [{MIN_CHUNK_LINES}, {MAX_CHUNK_LINES}]")

    try:
        signal.signal(signal.SIGTERM, _exit_quietly)
    except (OSError, ValueError):  # pragma: no cover - non-POSIX hosts
        pass

    total_lines = total_bytes // LINE_WIDTH
    rate_bps = rate * 1024.0 * 1024.0
    started = _monotonic()
    next_deadline = started
    written_bytes = 0
    chunks = 0
    cancelled = False
    try:
        for start in range(0, total_lines, chunk_lines):
            stop = min(start + chunk_lines, total_lines)
            payload = b"".join(line_bytes(index) for index in range(start, stop))
            sys.stdout.buffer.write(payload)
            sys.stdout.buffer.flush()
            written_bytes += len(payload)
            chunks += 1
            if rate_bps > 0.0:
                next_deadline += len(payload) / rate_bps
                delay = next_deadline - _monotonic()
                if delay > 0.0:
                    time.sleep(delay)
    except BrokenPipeError:
        # The consumer cancelled the stream (soak shutdown-under-load).
        # Terminate quietly so the soak evidence records an intentional
        # cancellation, not a generator failure.
        cancelled = True
    if not cancelled and not args.quiet:
        finished = _monotonic()
        report = json.dumps(
            {
                "lines": total_lines,
                "bytes": written_bytes,
                "chunks": chunks,
                "duration_ms": int((finished - started) * 1000),
            },
            separators=(",", ":"),
            sort_keys=True,
        )
        try:
            sys.stderr.write(report + "\n")
            sys.stderr.flush()
        except (BrokenPipeError, OSError):
            cancelled = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
