"""Drive the production host through a real socket and controlling PTY."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOST = Path(os.environ.get("AVUI_HOST_BINARY", ROOT / "build/cpp/avui-host"))
APP = ROOT / "tests/fixtures/config/locked/app.yaml"
pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not HOST.is_file(), reason="Linux POSIX host required"
)


def send(peer: socket.socket, kind: int, document: dict[str, object]) -> None:
    data = json.dumps(document).encode()
    peer.sendall(struct.pack(">IBB", len(data) + 2, 0, kind) + data)


def receive(peer: socket.socket, kind: int) -> dict[str, object]:
    header = peer.recv(6, socket.MSG_WAITALL)
    assert len(header) == 6
    size, flags, message = struct.unpack(">IBB", header)
    assert flags == 0 and message == kind and 2 <= size <= 1048576
    return json.loads(peer.recv(size - 2, socket.MSG_WAITALL))


@pytest.mark.parametrize(
    ("headless", "parent_loss"), [(False, False), (True, False), (False, True)]
)
def test_host_handshake_read_and_denial_then_peer_loss(
    headless: bool, parent_loss: bool
) -> None:
    import fcntl
    import pty
    import termios

    master, slave = pty.openpty()
    before = termios.tcgetattr(slave)
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    # Session setup runs in a fresh interpreter, never in a forked pytest thread.
    bootstrap = """
import fcntl, os, sys, termios
if os.environ.pop("TEST_PARENT_LOSS") == "1":
    os.environ["AVUI_HOST_PARENT_PID"] = str(os.getpid())
    if os.fork():
        os.read(0, 1)
        os._exit(0)
os.setsid()
fcntl.ioctl(int(sys.argv[1]), termios.TIOCSCTTY, 0)
os.close(int(sys.argv[1]))
os.execv(sys.argv[2], sys.argv[2:])
"""
    parent, child = socket.socketpair()
    parent.settimeout(8)
    process = subprocess.Popen(
        [sys.executable, "-c", bootstrap, str(slave), str(HOST), str(APP)]
        + (["--headless"] if headless else []),
        env={
            **os.environ,
            "TEST_PARENT_LOSS": str(int(parent_loss)),
            "TERM": "xterm-256color",
            "AVUI_HOST_CHANNEL": "fd",
            "AVUI_HOST_IPC_FD": str(child.fileno()),
            "AVUI_HOST_PARENT_PID": str(os.getpid()),
        },
        pass_fds=(child.fileno(), slave),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    child.close()
    try:
        send(
            parent,
            1,
            {
                "$schema": "avui.ipc.hello/v1",
                "role": "host-client",
                "protocol": "1.0",
                "peer_id": "fixture",
                "pid": os.getpid(),
                "capabilities": [
                    "codec:json",
                    "grant:tree.read",
                    "grant:state.read",
                    "grant:lifecycle.control",
                ],
            },
        )
        welcome = receive(parent, 2)
        assert "grant:lifecycle.control" not in str(welcome["capabilities"])
        assert (before == termios.tcgetattr(slave)) == headless
        for method in ("inspect", "lifecycle.control"):
            send(
                parent,
                0x60,
                {
                    "envelope": "avui.control/v1",
                    "id": method,
                    "method": method,
                    "target": "avui://app/org.avui.jardim",
                    "arguments": {} if method == "inspect" else {"action": "stop"},
                    "traceId": "trace-" + method,
                    "capabilityToken": "host-session",
                },
            )
            outcome = receive(parent, 0x60)
            assert outcome["id"] == method
            if method == "inspect":
                assert "result" in outcome, outcome
            else:
                assert isinstance(outcome.get("error"), dict), outcome
                assert outcome["error"]["code"] == "capability.denied", outcome
        # In the parent-loss case leave the socket open. Closing stdin
        # makes the intermediate parent exit while the host owns the PTY.
        if not parent_loss:
            parent.close()
        stdout, stderr = process.communicate(timeout=8)
        if parent_loss:
            assert parent.recv(1) == b""
        assert process.returncode == 0, stderr
        assert not stdout
        assert termios.tcgetattr(slave) == before
        if not headless:
            os.set_blocking(master, False)
            output = os.read(master, 65536)
            assert b"Jardim do Sul" in output
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        parent.close()
        os.close(slave)
        os.close(master)
