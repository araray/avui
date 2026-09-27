"""No-listener evidence for the default, core, and local-disabled profiles.

Two complementary proofs (AVUI-CTL-008/009/020):

- **Python, dynamic:** a socket guard records every ``socket.socket`` /
  ``create_connection`` / ``create_server`` construction across building the
  control plane, registering (but not enabling) the MCP adapter, and serving
  a full stdio session. The local row must open no socket at all.
- **AVUI/C++, static:** the adapter and core archives and the core-only CLI
  binary carry no undefined references to the network syscalls
  (``socket``/``bind``/``listen``/``accept``/``connect``), so no code path
  in the default, core, or local-disabled build can open a network listener;
  and the core-only binary contains no ``avui::mcp`` symbols, proving the
  adapters are independently removable from a minimal build.

The capability-profile corpus row ``adapters-disabled`` (shared B04
artifact, read-only here) is checked as the machine-readable default
posture.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from .parity import BUILD_DIR

PACK_ROOT = Path(__file__).resolve().parent
REPOSITORY_ROOT = PACK_ROOT.parents[2]
CAPABILITY_CORPUS = REPOSITORY_ROOT / "tests" / "control" / "capability_profiles.json"

NETWORK_SYMBOLS = ("socket", "bind", "listen", "accept", "accept4", "connect")

CXX_ARTIFACTS = (
    (
        BUILD_DIR / "cpp" / "libavui_adapters.a",
        BUILD_DIR / "cpp" / "libavui_core.a",
        BUILD_DIR / "cpp" / "avui-run-core-only",
    )
    if BUILD_DIR is not None
    else ()
)


def _nm(path: Path) -> list[str]:
    completed = subprocess.run(
        ["/usr/bin/nm", "-u", str(path)], capture_output=True, text=True, check=False
    )
    if completed.returncode != 0:
        pytest.skip(f"nm could not read {path}: {completed.stderr.strip()}")
    return completed.stdout.splitlines()


def _undefined_symbols(path: Path) -> set[str]:
    symbols: set[str] = set()
    for line in _nm(path):
        # Undefined references look like "                 U socket@GLIBC_2.2.5".
        fields = line.split()
        if len(fields) >= 2 and fields[-2] == "U":
            symbol = fields[-1].split("@")[0]
            symbols.add(symbol)
    return symbols


def test_python_local_row_never_constructs_a_socket() -> None:
    import socket as socket_module

    from .harness import Ac13Harness
    from .transports import probe_stdio

    constructions: list[str] = []
    originals: dict[str, object] = {}
    for name in ("socket", "create_connection", "create_server"):
        original = getattr(socket_module, name, None)
        if original is None:
            continue
        originals[name] = original

        def wrap(bound_name: str, bound_original: object) -> object:
            def wrapped(*args: object, **kwargs: object) -> object:
                constructions.append(bound_name)
                return bound_original(*args, **kwargs)  # type: ignore[operator]

            return wrapped

        setattr(socket_module, name, wrap(name, original))
    try:
        disabled = Ac13Harness()
        disabled.close()
        serving = Ac13Harness()
        serving.start()
        serving.connect("peer-1")
        assert len(probe_stdio(serving).responses) == 2
        serving.close()
    finally:
        for name, original in originals.items():
            setattr(socket_module, name, original)
    assert constructions == []


@pytest.mark.parametrize("artifact", CXX_ARTIFACTS)
def test_cxx_artifacts_reference_no_network_syscalls(artifact: Path) -> None:
    if not artifact.is_file():
        pytest.skip(f"{artifact} not built in this worktree")
    symbols = _undefined_symbols(artifact)
    offenders = sorted(set(NETWORK_SYMBOLS) & symbols)
    assert offenders == [], (
        f"{artifact.name} references network syscalls {offenders}; the "
        "default/core/local-disabled rows must not be able to open a "
        "network listener"
    )


@pytest.mark.skipif(
    BUILD_DIR is None,
    reason="no adapters-enabled native build tree found",
)
def test_core_only_binary_contains_no_adapter_code() -> None:
    binary = BUILD_DIR / "cpp" / "avui-run-core-only"
    if not binary.is_file():
        pytest.skip(f"{binary} not built in this worktree")
    completed = subprocess.run(
        ["/usr/bin/nm", "-C", str(binary)], capture_output=True, text=True, check=False
    )
    if completed.returncode != 0:
        pytest.skip(f"nm could not read {binary}: {completed.stderr.strip()}")
    adapter_symbols = [
        line
        for line in completed.stdout.splitlines()
        if "avui::mcp::" in line or "avui::ahp::" in line
    ]
    assert adapter_symbols == [], (
        "the core-only CLI binary must contain no adapter code (AVUI-CTL-008)"
    )


def test_default_capability_profile_declares_no_transports() -> None:
    corpus = json.loads(CAPABILITY_CORPUS.read_text(encoding="utf-8"))
    row = next(
        entry for entry in corpus["valid"] if entry["name"] == "adapters-disabled"
    )
    document = row["document"]
    assert document["protocols"]["mcp"]["present"] is False
    assert document["protocols"]["mcp"]["transports"] == []
    assert document["protocols"]["ahp"]["present"] is False
