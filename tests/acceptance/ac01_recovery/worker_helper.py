#!/usr/bin/env python3
"""Real isolated-View worker child for the AC-01 worker exit paths.

Modes:
  linger   — handshake, acknowledge the ready rendezvous, exit 0 on shutdown.
  crash    — handshake, then exit 7 (worker crash after a healthy hello).
  linger   is also the kill-9 target: the parent SIGKILLs the process.

Mirrors the proven helper from ``python/tests/helpers/view_worker_process_helper.py``
(the real ``ViewWorkerChildConnection`` IPC handshake) so the supervisor
observes a genuine worker, not a test double.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from avui.runtime import (
    IpcFrame,
    IpcHello,
    IpcMessageType,
    IpcPeerRole,
    ViewWorkerChildConnection,
    decode_ipc_json,
    encode_ipc_json,
    ipc_hello_to_json,
)


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "linger"
    ready_path = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    with ViewWorkerChildConnection.from_environment() as connection:
        connection.send(
            IpcFrame(
                IpcMessageType.HELLO,
                encode_ipc_json(
                    ipc_hello_to_json(
                        IpcHello(
                            IpcPeerRole.VIEW_WORKER,
                            connection.peer_id,
                            os.getpid(),
                            capabilities=("codec:json", "heartbeat"),
                        )
                    )
                ),
            )
        )
        if ready_path is not None:
            ready_path.write_text(str(os.getpid()), encoding="utf-8")
        if mode == "crash":
            return 7
        while True:
            batch = connection.receive()
            if batch is None:
                return 0
            for frame in batch.frames:
                if frame.message_type is IpcMessageType.CONTROL:
                    payload = decode_ipc_json(frame.payload)
                    if payload.get("operation") == "shutdown":
                        return 0
            if batch.errors:
                return 9


if __name__ == "__main__":
    raise SystemExit(main())
