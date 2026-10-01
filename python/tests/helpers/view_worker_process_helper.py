"""Real child used by isolated-View process transport tests."""

from __future__ import annotations

import os
from pathlib import Path
import sys

from avui.runtime import (


def _descriptor_is_terminal(descriptor: int) -> bool:
    """True only for a real console: Windows os.isatty(NUL) is True."""
    import sys

    if sys.platform != "win32":
        return os.isatty(descriptor)
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=False)
    handle = kernel32.GetStdHandle((-10, -11, -12)[descriptor])
    mode = ctypes.c_uint(0)
    return bool(kernel32.GetConsoleMode(handle, ctypes.byref(mode)))

    IpcFrame,
    IpcHello,
    IpcMessageType,
    IpcPeerRole,
    ViewWorkerChildConnection,
    WindowsViewWorkerChildConnection,
    decode_ipc_json,
    encode_ipc_json,
    ipc_hello_to_json,
)


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "healthy"
    ready_path = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    connection_type = (
        WindowsViewWorkerChildConnection
        if os.name == "nt"
        else ViewWorkerChildConnection
    )
    with connection_type.from_environment() as connection:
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
        while True:
            batch = connection.receive()
            if batch is None:
                return 0
            for frame in batch.frames:
                if frame.message_type is IpcMessageType.WELCOME:
                    connection.send(
                        IpcFrame(
                            IpcMessageType.METRIC,
                            encode_ipc_json(
                                {
                                    "$schema": "avui.test.worker-metric/v1",
                                    "stdio_isatty": [
                                        _descriptor_is_terminal(0),
                                        _descriptor_is_terminal(1),
                                        _descriptor_is_terminal(2),
                                    ],
                                    "view": connection.view_id,
                                    "cwd": os.getcwd(),
                                }
                            ),
                        )
                    )
                    if mode == "exit-after-welcome":
                        return 7
                elif frame.message_type is IpcMessageType.PING:
                    payload = decode_ipc_json(frame.payload)
                    connection.send(
                        IpcFrame(
                            IpcMessageType.PONG,
                            encode_ipc_json(
                                {
                                    "$schema": "avui.ipc.pong/v1",
                                    "nonce": payload["nonce"],
                                    "ts_ms": payload["ts_ms"],
                                }
                            ),
                        )
                    )
                elif frame.message_type is IpcMessageType.CONTROL:
                    payload = decode_ipc_json(frame.payload)
                    if payload.get("operation") == "shutdown":
                        return 0
            if batch.errors:
                return 9


if __name__ == "__main__":
    raise SystemExit(main())
