"""AC-13 wire parity: one script, both implementations, retained diffs.

Drives the pinned MCP 2026-07-28 flows of Table 16.7 row AC-13 through the
Python ``avui.mcp`` adapter (via :class:`~ac13_mcp.harness.Ac13Harness`)
and the AVUI/C++ ``avui_adapters`` build (via the committed
``cpp_probe/wire_probe.cpp`` binary), journals both transcripts in one
canonical record shape, and diffs them. Differences are retained as
committed fixtures under ``fixtures/``; every surviving difference must be
machine-declared with a cause class and remediation horizon (AVUI-MCP-015,
in the spirit of AVUI-TEST-036).
"""

from __future__ import annotations

import json
import os
import subprocess

import pytest
from pathlib import Path
from typing import Any

from .harness import (
    APP_ADDRESS,
    IDENTITY,
    NO_GRANT_IDENTITY,
    Ac13Harness,
    consenting_policy,
)

PACK_ROOT = Path(__file__).resolve().parent
FIXTURES = PACK_ROOT / "fixtures"
PROBE_SOURCE = PACK_ROOT / "cpp_probe" / "wire_probe.cpp"
REPOSITORY_ROOT = PACK_ROOT.parents[2]
def _resolve_build_dir() -> Path | None:
    """Locate an adapters-enabled native build tree.

    ``AVUI_BUILD_DIR`` wins; otherwise any ``build*`` directory holding the
    adapter archives qualifies. ``None`` means no such tree exists and the
    native wire-parity rows skip with that reason instead of failing.
    """
    candidates: list[Path] = []
    from_env = os.environ.get("AVUI_BUILD_DIR")
    if from_env:
        candidates.append(Path(from_env))
    candidates.extend(
        sorted(entry for entry in REPOSITORY_ROOT.glob("build*") if entry.is_dir())
    )
    for candidate in candidates:
        if (candidate / "cpp" / "libavui_adapters.a").is_file() and (
            candidate / "cpp" / "libavui_core.a"
        ).is_file():
            return candidate
    return None


BUILD_DIR: Path | None = _resolve_build_dir()
PROBE_BINARY: Path | None = (
    BUILD_DIR / "avui_ac13_wire_probe" if BUILD_DIR is not None else None
)


def native_build_available() -> bool:
    return BUILD_DIR is not None
CPP_INCLUDE = REPOSITORY_ROOT / "cpp" / "include"

STATUS_WIDGET = "avui://app/demo/view/main/widget/status"
VIEW = "avui://app/demo/view/main"

# Known, machine-declared wire differences between the two adapter
# implementations. Each entry names the cause class and the remediation
# horizon, exactly as the parity gate requires. Undeclared differences fail
# the parity run.
DECLARED_DIFFERENCES: tuple[dict[str, str], ...] = (
    {
        "id": "AC13-WD-1",
        "site": "resources/read contents[].text (nested JSON-in-text)",
        "statement": (
            "Resource content text embeds the control-plane result as JSON; "
            "the two runtimes serialize object members in different orders "
            "(Python insertion order vs nlohmann sorted keys). The parsed "
            "documents are equal."
        ),
        "cause": "platform",
        "semanticEqual": "true",
        "horizon": "AVUI 1.0 conformance corpus normalization pass",
    },
    {
        "id": "AC13-WD-2",
        "site": "resources/subscribe on a class-mismatched target (script main, response id 18)",
        "statement": (
            "Python validates the resolver's watch snapshot against the "
            "target class and answers the structured control error "
            "address.unresolvable (JSON-RPC -32000, data.code preserved, "
            "retryable false). The AVUI/C++ resolver throws on the same "
            "input; the exception escapes the dispatcher and the MCP core's "
            "fail-closed catch answers JSON-RPC -32603 with the exception "
            "text in data.reason. Loss-free error mapping (AVUI-MCP-007) and "
            "bounded structured failure (file 00 invariant 3) diverge on "
            "this path; reported to the control-plane subsystem owner."
        ),
        "cause": "deferred-feature",
        "semanticEqual": "false",
        "horizon": "B07 integration scoped repair (control-plane dispatcher exception containment)",
    },
)

_DECLARED_SITES: tuple[dict[str, object], ...] = (
    {"kind": "nested-text", "script": "*", "responseId": None},
    {"kind": "subscribe-mismatch", "script": "main", "responseId": 18},
)


def canonical_line(record: dict[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _rpc(mid: int | str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "method": method, "params": params}


def _notify(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": params}


def wire_scripts() -> dict[str, dict[str, Any]]:
    """The shared script corpus driving both implementations."""

    initialize_params = {
        "protocolVersion": "2026-07-28",
        "capabilities": {},
        "clientInfo": {"name": "ac13-parity", "version": "1"},
    }
    main: list[dict[str, Any]] = [
        {"op": "open", "peer": "p1"},
        {"op": "send", "peer": "p1", "message": _rpc(0, "initialize", initialize_params)},
        {"op": "send", "peer": "p1", "message": _rpc(3, "server/discover", {})},
        {"op": "send", "peer": "p1", "message": _rpc(4, "ping", {})},
        {"op": "send", "peer": "p1", "message": _rpc(1, "tools/list", {})},
        {"op": "send", "peer": "p1", "message": _rpc(5, "tools/list", {"pageSize": 2})},
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                6, "tools/list", {"pageSize": 2, "cursor": "avui-mcp-1:1:2"}
            ),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                7, "tools/call", {"name": "note.append", "arguments": {"text": "héllo"}}
            ),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(8, "tools/call", {"name": "nope", "arguments": {}}),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                9,
                "tools/call",
                {
                    "name": "avui:property.set",
                    "arguments": {
                        "target": STATUS_WIDGET,
                        "property": "text",
                        "value": "wire",
                    },
                },
            ),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                10, "tools/call", {"name": "avui:focus.set", "arguments": {"target": STATUS_WIDGET}}
            ),
        },
        {"op": "send", "peer": "p1", "message": _rpc(11, "resources/list", {})},
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(12, "resources/read", {"uri": STATUS_WIDGET}),
        },
        {"op": "send", "peer": "p1", "message": _rpc(13, "resources/read", {"uri": VIEW})},
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                14, "resources/read", {"uri": f"{APP_ADDRESS}/snapshot/latest"}
            ),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                15, "resources/read", {"uri": "avui://app/other/view/main"}
            ),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(16, "resources/subscribe", {"uri": STATUS_WIDGET}),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(17, "resources/subscribe", {"uri": STATUS_WIDGET}),
        },
        {"op": "send", "peer": "p1", "message": _rpc(18, "resources/subscribe", {"uri": VIEW})},
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(19, "resources/unsubscribe", {"uri": STATUS_WIDGET}),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(20, "resources/unsubscribe", {"uri": STATUS_WIDGET}),
        },
        {"op": "send", "peer": "p1", "message": _rpc(21, "prompts/list", {})},
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                22,
                "prompts/get",
                {
                    "name": "triage-provider",
                    "arguments": {"provider": "prov-1", "limit": "3"},
                },
            ),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(23, "prompts/get", {"name": "triage-provider", "arguments": {}}),
        },
        {"op": "sendRaw", "peer": "p1", "text": "not json at all"},
        {
            "op": "sendRaw",
            "peer": "p1",
            "text": '[{"jsonrpc":"2.0","id":1,"method":"ping","params":{}}]',
        },
        {"op": "send", "peer": "p1", "message": _rpc(24, "tasks/list", {})},
        {"op": "open", "peer": "p2"},
        {"op": "send", "peer": "p2", "message": _rpc(1, "tools/list", {})},
        {"op": "open", "peer": "p3", "identity": "nogrants"},
        {"op": "send", "peer": "p3", "message": _rpc(0, "initialize", initialize_params)},
        {"op": "send", "peer": "p3", "message": _rpc(1, "tools/list", {})},
        {
            "op": "send",
            "peer": "p3",
            "message": _rpc(
                2, "tools/call", {"name": "note.append", "arguments": {"text": "x"}}
            ),
        },
        {"op": "closePeer", "peer": "p1", "reason": "probe close"},
    ]
    compat: list[dict[str, Any]] = [
        {"op": "open", "peer": "p1"},
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                0, "initialize", {**initialize_params, "protocolVersion": "2025-06-18"}
            ),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                0, "initialize", {**initialize_params, "protocolVersion": "2025-11-25"}
            ),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                5, "server/discover", {"_meta": {"Mcp-Session-Id": "legacy-handshake"}}
            ),
        },
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                2, "initialize", {**initialize_params, "protocolVersion": "2025-11-25"}
            ),
        },
        {
            "op": "sendRaw",
            "peer": "p1",
            "text": '[{"jsonrpc":"2.0","id":3,"method":"ping","params":{}}]',
        },
    ]
    cancel: list[dict[str, Any]] = [
        {"op": "open", "peer": "p1"},
        {"op": "send", "peer": "p1", "message": _rpc(0, "initialize", initialize_params)},
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                7, "tools/call", {"name": "note.append", "arguments": {"text": "hi"}}
            ),
        },
        {"op": "notifications"},
        {
            "op": "send",
            "peer": "p1",
            "message": _notify(
                "notifications/cancelled", {"requestId": 7, "reason": "user asked"}
            ),
        },
        {"op": "drainReady"},
        {"op": "notifications"},
    ]
    consent: list[dict[str, Any]] = [
        {"op": "open", "peer": "p1"},
        {"op": "send", "peer": "p1", "message": _rpc(0, "initialize", initialize_params)},
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                1,
                "tools/call",
                {
                    "name": "avui:property.set",
                    "arguments": {
                        "target": STATUS_WIDGET,
                        "property": "text",
                        "value": "allowed",
                    },
                    "_meta": {"avuiTraceId": "trace-consent-1"},
                },
            ),
        },
        {"op": "notifications"},
        {"op": "approve"},
        {"op": "drainReady"},
        {"op": "notifications"},
        {
            "op": "send",
            "peer": "p1",
            "message": _rpc(
                2,
                "tools/call",
                {
                    "name": "avui:property.set",
                    "arguments": {
                        "target": STATUS_WIDGET,
                        "property": "text",
                        "value": "denied",
                    },
                },
            ),
        },
        {"op": "notifications"},
        {"op": "deny"},
        {"op": "drainReady"},
        {"op": "notifications"},
    ]
    return {
        "main": {"allowCompat": False, "pendingCommand": False, "consentPolicy": False, "script": main},
        "compat": {"allowCompat": True, "pendingCommand": False, "consentPolicy": False, "script": compat},
        "cancel": {"allowCompat": False, "pendingCommand": True, "consentPolicy": False, "script": cancel},
        "consent": {"allowCompat": False, "pendingCommand": False, "consentPolicy": True, "script": consent},
    }


# ---------------------------------------------------------------------------
# Python side
# ---------------------------------------------------------------------------


def python_transcript(script: dict[str, Any]) -> list[dict[str, Any]]:
    """Run one script through the Python adapter and journal the wire."""

    harness = Ac13Harness(
        allow_compat=script.get("allowCompat", False),
        pending_command=script.get("pendingCommand", False),
        policy=consenting_policy() if script.get("consentPolicy") else None,
    )
    harness.start()
    core = harness.core()
    identities = {"nogrants": NO_GRANT_IDENTITY}
    try:
        for directive in script["script"]:
            op = directive["op"]
            peer = directive.get("peer", "")
            if op == "open":
                core.open_peer(
                    peer, identities.get(directive.get("identity"), IDENTITY)
                )
            elif op == "send":
                message = directive["message"]
                harness.request(peer, message)
            elif op == "sendRaw":
                harness.send_raw(peer, directive.get("text", ""))
            elif op == "notifications":
                harness.flush_notifications()
            elif op == "drainReady":
                harness.drain_ready()
            elif op == "approve":
                from avui.control import ApprovalVerdict

                harness.decide(ApprovalVerdict.ALLOW)
            elif op == "deny":
                from avui.control import ApprovalVerdict

                harness.decide(ApprovalVerdict.DENY)
            elif op == "closePeer":
                core.close_peer(peer, directive.get("reason", "probe close"))
            else:
                raise ValueError(f"unknown directive {op!r}")
    finally:
        harness.close()
    return harness.journal.transcript()


def python_transcript_bytes(script_name: str = "main") -> bytes:
    records = python_transcript(wire_scripts()[script_name])
    return "".join(canonical_line(record) + "\n" for record in records).encode("utf-8")


# ---------------------------------------------------------------------------
# C++ side
# ---------------------------------------------------------------------------


def ensure_probe_binary() -> Path:
    """Locate or compile the C++ wire probe against the adapters build."""

    if BUILD_DIR is None:
        pytest.skip(
            "no adapters-enabled native build tree found; configure one "
            "(cmake -S . -B build-s6 -DCMAKE_BUILD_TYPE=Debug "
            "-DAVUI_BUILD_ADAPTERS=ON) to run the native wire-parity rows"
        )
    assert PROBE_BINARY is not None
    if PROBE_BINARY.is_file():
        return PROBE_BINARY
    archives = [BUILD_DIR / "cpp" / "libavui_adapters.a", BUILD_DIR / "cpp" / "libavui_core.a"]
    brew = Path("/home/linuxbrew/.linuxbrew/include")
    include = ["-isystem", str(brew)] if brew.is_dir() else []
    compiler = os.environ.get("CXX", "/usr/bin/c++")
    command = [
        env_stripped("CXX", compiler),
        "-std=c++17",
        "-g",
        *include,
        f"-I{CPP_INCLUDE}",
        str(PROBE_SOURCE),
        *(str(archive) for archive in archives),
        "-o",
        str(PROBE_BINARY),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=600)
    return PROBE_BINARY


def env_stripped(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value else default


def cpp_transcript(script: dict[str, Any], binary: Path | None = None) -> list[dict[str, Any]]:
    """Run one script through the C++ adapter and parse its transcript."""

    selected = binary if binary is not None else ensure_probe_binary()
    completed = subprocess.run(
        [str(selected)],
        input=json.dumps(script).encode("utf-8"),
        capture_output=True,
        timeout=120,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            "C++ wire probe failed: "
            + completed.stderr.decode("utf-8", "replace")[:512]
        )
    records: list[dict[str, Any]] = []
    for line in completed.stdout.decode("utf-8").splitlines():
        if line:
            records.append(json.loads(line))
    return records


# ---------------------------------------------------------------------------
# Diff
# ---------------------------------------------------------------------------


def _nested_texts_equal(python_text: object, cpp_text: object) -> bool | None:
    """Compare nested JSON-in-text fields semantically.

    Returns ``None`` when either side is not a JSON-in-text string pair;
    returns True/False for the parsed comparison.
    """

    if not isinstance(python_text, str) or not isinstance(cpp_text, str):
        return None
    try:
        return json.loads(python_text) == json.loads(cpp_text)
    except ValueError:
        return None


def _difference_at(record_a: Any, record_b: Any, path: str) -> str | None:
    if type(record_a) is not type(record_b):
        return path
    if isinstance(record_a, dict):
        for key in sorted(set(record_a) | set(record_b)):
            if key not in record_a or key not in record_b:
                return f"{path}.{key}" if path else key
            found = _difference_at(record_a[key], record_b[key], f"{path}.{key}" if path else key)
            if found is not None:
                return found
        return None
    if isinstance(record_a, list):
        if len(record_a) != len(record_b):
            return f"{path}.length"
        for index, (item_a, item_b) in enumerate(zip(record_a, record_b)):
            found = _difference_at(item_a, item_b, f"{path}[{index}]")
            if found is not None:
                return found
        return None
    return None if record_a == record_b else path


def _is_declared_site(path: str) -> bool:
    return ".text" in path and "contents" in path


def _declared_for(
    path: str,
    python_record: dict[str, Any] | None,
    cpp_record: dict[str, Any] | None,
    semantic: bool | None,
    script_name: str,
) -> bool:
    """Match one differing record against the declared-difference catalog."""

    if _is_declared_site(path) and semantic is True:
        return any(
            site["kind"] == "nested-text" and _site_script(site, script_name)
            for site in _DECLARED_SITES
        )
    response_id = None
    for record in (python_record, cpp_record):
        if isinstance(record, dict):
            candidate = record.get("document", {})
            if isinstance(candidate, dict) and "id" in candidate:
                response_id = candidate["id"]
                break
    return any(
        site["kind"] == "subscribe-mismatch"
        and site["responseId"] == response_id
        and _site_script(site, script_name)
        for site in _DECLARED_SITES
    )


def _site_script(site: dict[str, object], script_name: str) -> bool:
    target = site.get("script")
    return target == "*" or target == script_name


def wire_diff(
    python_records: list[dict[str, Any]],
    cpp_records: list[dict[str, Any]],
    *,
    script_name: str = "main",
) -> list[dict[str, Any]]:
    """One entry per differing wire record, with the first difference path."""

    differences: list[dict[str, Any]] = []
    for index in range(max(len(python_records), len(cpp_records))):
        python_record = python_records[index] if index < len(python_records) else None
        cpp_record = cpp_records[index] if index < len(cpp_records) else None
        path = _difference_at(python_record, cpp_record, "")
        if path is None:
            continue
        semantic = None
        if (
            python_record is not None
            and cpp_record is not None
            and _is_declared_site(path)
        ):
            semantic = _nested_texts_equal(
                _extract_text(python_record), _extract_text(cpp_record)
            )
        differences.append(
            {
                "index": index,
                "path": path,
                "python": python_record,
                "cpp": cpp_record,
                "semanticEqual": semantic,
                "declared": _declared_for(
                    path, python_record, cpp_record, semantic, script_name
                ),
            }
        )
    return differences


def _extract_text(record: dict[str, Any] | None) -> object:
    if not isinstance(record, dict):
        return None
    document = record.get("document", {})
    if not isinstance(document, dict):
        return None
    result = document.get("result", {})
    if not isinstance(result, dict):
        return None
    contents = result.get("contents")
    if isinstance(contents, list) and contents and isinstance(contents[0], dict):
        return contents[0].get("text")
    return None


def diff_document(
    python_records: list[dict[str, Any]],
    cpp_records: list[dict[str, Any]],
    *,
    script_name: str = "main",
) -> dict[str, Any]:
    differences = wire_diff(
        python_records, cpp_records, script_name=script_name
    )
    undeclared = [entry for entry in differences if not entry["declared"]]
    return {
        "schema": "avui.ac13-wire-diff/v1",
        "script": script_name,
        "records": {"python": len(python_records), "cpp": len(cpp_records)},
        "declaredDifferences": [dict(entry) for entry in DECLARED_DIFFERENCES],
        "differences": [
            {
                "index": entry["index"],
                "path": entry["path"],
                "semanticEqual": entry["semanticEqual"],
                "declared": entry["declared"],
                "python": entry["python"],
                "cpp": entry["cpp"],
            }
            for entry in differences
        ],
        "undeclaredCount": len(undeclared),
    }


def transcripts_bytes(script_name: str) -> tuple[bytes, bytes, bytes]:
    """(python transcript, cpp transcript, diff document) for one script."""

    script = wire_scripts()[script_name]
    python_records = python_transcript(script)
    cpp_records = cpp_transcript(script)
    python_bytes = "".join(
        canonical_line(record) + "\n" for record in python_records
    ).encode("utf-8")
    cpp_bytes = "".join(
        canonical_line(record) + "\n" for record in cpp_records
    ).encode("utf-8")
    diff_bytes = (
        json.dumps(
            diff_document(python_records, cpp_records, script_name=script_name),
            ensure_ascii=False,
            indent=1,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")
    return python_bytes, cpp_bytes, diff_bytes


__all__ = [
    "BUILD_DIR",
    "DECLARED_DIFFERENCES",
    "FIXTURES",
    "PROBE_BINARY",
    "PROBE_SOURCE",
    "canonical_line",
    "cpp_transcript",
    "diff_document",
    "ensure_probe_binary",
    "python_transcript",
    "python_transcript_bytes",
    "transcripts_bytes",
    "wire_diff",
    "wire_scripts",
]
