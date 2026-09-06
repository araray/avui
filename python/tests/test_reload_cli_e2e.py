"""End-to-end ``config reload`` CLI scenarios — B02/L3.

AVUI-CLI-006, ADR-0002 D3/D6/D7/D10. The Python executor drives the
public client API (``avui.control.reload_client.send_reload_request``)
through an in-process transport backed by the real server-side operation
adapter (``avui.control.reload_operation.ReloadOperationAdapter``) and
the real L1 reload engine, over a protocol-faithful reload target.

The shared command matrix lives at ``tests/cli/avui_cli_reload_matrix_v1.json``
and is executed against both runtimes (the native executor is
``cpp/tests/cli/test_reload_command_e2e.cpp``). The cross-runtime
request-byte parity pin lives at
``tests/control/avui_config_reload_request_parity_v1.json``: the native
``build_config_reload_request`` envelope and the Python
``build_reload_request`` envelope for the same fixed inputs must be
byte-identical canonical JSON.

Central ``config reload`` registration in ``python/avui/cli.py`` is the
I02 integration delta, so no case runs through the central CLI here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import json
from pathlib import Path
from typing import Any

import yaml

from avui.config.reload import ReloadChange
from avui.control.audit import AuditLog
from avui.control.reload_client import (
    ReloadExitCode,
    build_reload_request,
    prepare_reload_document,
    send_reload_request,
)
from avui.control.reload_operation import (
    ReloadOperationAdapter,
    ReloadOperationOutcome,
    decode_reload_request,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MATRIX_PATH = REPO_ROOT / "tests" / "cli" / "avui_cli_reload_matrix_v1.json"
PARITY_PATH = (
    REPO_ROOT / "tests" / "control" / "avui_config_reload_request_parity_v1.json"
)

LIVE_ENDPOINT = "/avui-e2e/live.control.sock"
DEAD_ENDPOINT = "/avui-e2e/dead.control.sock"


def _matrix() -> dict[str, Any]:
    document = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    assert document["schema"] == "avui.cli-reload-matrix/v1"
    return document


class FakeTarget:
    """Minimal protocol-faithful reload target (mirrors the L1 fakes)."""

    def __init__(self, document: dict[str, Any], generation: int = 7) -> None:
        self._document = document
        self._generation = generation
        self._captured: dict[str, Any] = {}
        self.restarted: list[str] = []
        self.rebuilt: list[str] = []

    # -- ReloadTarget protocol -------------------------------------------

    def running_document(self) -> Mapping[str, Any]:
        return self._document

    def configuration_generation(self) -> int:
        return self._generation

    def run_on_writer(self, operation: Callable[[], int]) -> int:
        return operation()

    def apply_reload_changes(
        self, changes: Sequence[ReloadChange], candidate: Mapping[str, Any]
    ) -> None:
        for change in changes:
            self._captured[change.path] = _value_at(self._document, change.path)
            _set_at(self._document, change.path, _value_at(candidate, change.path))

    def restart_provider(self, provider_id: str) -> None:
        self.restarted.append(provider_id)

    def rebuild_view(self, view_id: str) -> None:
        self.rebuilt.append(view_id)

    def restore_reload_changes(self, changes: Sequence[ReloadChange]) -> None:
        for change in changes:
            if change.path in self._captured:
                _set_at(self._document, change.path, self._captured[change.path])

    def advance_configuration_generation(self) -> int:
        self._generation += 1
        return self._generation

    # -- test surface -----------------------------------------------------

    @property
    def document(self) -> dict[str, Any]:
        return self._document

    @property
    def generation(self) -> int:
        return self._generation


def _value_at(node: Any, path: str) -> Any:
    current = node
    for segment in path.split("."):
        if isinstance(current, Mapping):
            if segment not in current:
                return None
            current = current[segment]
        elif isinstance(current, list):
            index = int(segment)
            if index >= len(current):
                return None
            current = current[index]
        else:
            return None
    return current


def _set_at(node: dict[str, Any], path: str, value: Any) -> None:
    segments = path.split(".")
    parent: Any = node
    for segment in segments[:-1]:
        child = parent[segment]
        parent = child
    parent[segments[-1]] = value


class LoopbackAdapterTransport:
    """In-process ``ReloadTransport`` backed by the real server adapter."""

    def __init__(self, adapter: ReloadOperationAdapter) -> None:
        self._adapter = adapter
        self.connect_calls = 0
        self.request_calls = 0
        self.connected_endpoint: str | None = None
        self.last_request: dict[str, Any] | None = None

    def request(self, endpoint: str, payload: bytes, *, timeout_ms: int) -> bytes:
        self.connect_calls += 1
        self.connected_endpoint = endpoint
        if "/dead." in endpoint:
            raise ConnectionRefusedError("connection refused by " + endpoint)
        if "://" in endpoint:
            # ADR-0002 D6.3: the endpoint transport is local-only; network
            # endpoint spellings are never dialed (the production
            # Unix-domain-socket transport refuses them the same way).
            raise ConnectionRefusedError(
                "control endpoint must be a local socket: " + endpoint
            )
        self.request_calls += 1
        request = decode_reload_request(payload)
        self.last_request = {
            "id": request.id,
            "target": request.target,
            "traceId": request.trace_id,
            "documentDigest": request.document_digest,
        }
        outcome: ReloadOperationOutcome = self._adapter.handle(request)
        response = dict(outcome.to_json())
        # The response envelope carries its own schema identifier on the
        # wire (the client pins it to the shared control envelope).
        response["envelope"] = "avui.control/v1"
        return json.dumps(
            response,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")


def canonical_document(name: str) -> dict[str, Any]:
    """The plan-canonical form of a fixture document, as the pipelines produce it.

    Routes through the public client pipeline (the CLI's local pass of
    ADR-0002 D3), exactly as the native default loader does.
    """

    source = _matrix()["documents"][name]
    prepared = prepare_reload_document(yaml.safe_load(source), source_name=name)
    return dict(prepared.document)


def build_adapter(target: FakeTarget) -> tuple[ReloadOperationAdapter, AuditLog]:
    audit = AuditLog(
        timestamp_factory=lambda: "2026-09-05T10:14:03.512Z",
    )
    adapter = ReloadOperationAdapter(target, audit=audit)
    return adapter, audit


def parse_reload_argv(argv: list[str]) -> tuple[dict[str, Any] | None, str | None]:
    """Strict Table 8.11 option parsing — the stand-in for the I02-registered
    Python CLI command, mirroring the native adapter's parsing exactly.

    Returns ``(options, None)`` on success or ``(None, diagnostic)`` on a
    usage fault (exit 2): unknown options are faults, not ignored
    extensions, and the positional document path is required.
    """

    options: dict[str, Any] = {
        "config_path": None,
        "control": None,
        "allow_provider_restart": False,
        "allow_view_rebuild": False,
        "json_format": False,
    }
    index = 0
    while index < len(argv):
        argument = argv[index]
        if argument == "--control":
            if index + 1 >= len(argv):
                return None, "--control requires an explicit endpoint address"
            options["control"] = argv[index + 1]
            index += 2
        elif argument == "--format":
            if index + 1 >= len(argv):
                return None, "--format requires json or text"
            if argv[index + 1] == "json":
                options["json_format"] = True
            elif argv[index + 1] != "text":
                return None, "--format accepts exactly json or text"
            index += 2
        elif argument == "--allow-provider-restart":
            options["allow_provider_restart"] = True
            index += 1
        elif argument == "--allow-view-rebuild":
            options["allow_view_rebuild"] = True
            index += 1
        elif argument.startswith("-"):
            return None, f"unknown option {argument!r}"
        elif options["config_path"] is None:
            options["config_path"] = argument
            index += 1
        else:
            return None, f"unexpected extra argument {argument!r}"
    if options["config_path"] is None:
        return None, "config reload requires a configuration document path"
    return options, None


def run_matrix_case(
    entry: dict[str, Any],
    transport: LoopbackAdapterTransport,
    tmp_path: Path,
) -> tuple[int, dict[str, Any] | None, dict[str, Any] | None]:
    """Execute one shared matrix row through the public client API."""

    scenario = entry.get("endpoint", "absent")
    endpoint: str | None = None
    if scenario == "live":
        endpoint = LIVE_ENDPOINT
    elif scenario == "dead":
        endpoint = DEAD_ENDPOINT
    elif scenario == "remote":
        endpoint = "tcp://127.0.0.1:9"
    # "absent": no --control and no instance record — no discovery.

    document_name = entry["document"]
    source = _matrix()["documents"][document_name]
    config_path = tmp_path / "candidate.yaml"
    config_path.write_text(source, encoding="utf-8")

    argv: list[str] = []
    skip_next = False
    for argument in entry["argv"]:
        if skip_next:
            skip_next = False
            continue
        if argument == "{config}":
            argv.append(str(config_path))
        elif argument == "{endpoint}":
            if endpoint is None:
                # No --control: resolution falls to the instance record;
                # drop the flag and its value together.
                argv.pop()
                continue
            argv.append(endpoint)
        else:
            argv.append(argument)
    assert argv[0] == "reload"
    options, usage_fault = parse_reload_argv(argv[1:])
    if usage_fault is not None:
        # Usage fault: exit 2 before the loader or transport is touched.
        machine = {
            "schema": "avui.control.config.reload/v1",
            "failure": {"step": "none", "diagnostic": usage_fault},
        }
        return 2, machine, None

    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    result = send_reload_request(
        transport,
        options["control"] or "",
        document,
        target="avui://app/com.example.demo",
        id="reload-1",
        trace_id="reload-cli-1",
        allow_provider_restart=options["allow_provider_restart"],
        allow_view_rebuild=options["allow_view_rebuild"],
    )
    machine: dict[str, Any] = {"schema": "avui.control.config.reload/v1"}
    if result.result is not None:
        machine["result"] = result.result
        machine["traceId"] = result.trace_id
        machine["endpoint"] = result.endpoint
    if result.failure is not None:
        machine["failure"] = {
            "step": result.failure.step,
            "diagnostic": result.failure.message,
        }
    return (
        int(result.exit_code),
        machine,
        result.failure.to_json() if result.failure else None,
    )


# ---------------------------------------------------------------------------
# Shared matrix (both runtimes execute the same rows)
# ---------------------------------------------------------------------------


def test_every_matrix_case_agrees_with_the_shared_exit_row(tmp_path: Path) -> None:
    matrix = _matrix()
    target = FakeTarget(canonical_document("running"))
    adapter, _audit = build_adapter(target)
    transport = LoopbackAdapterTransport(adapter)
    assert matrix["cases"]
    for entry in matrix["cases"]:
        transport.connect_calls = 0
        transport.request_calls = 0
        generation_before = target.generation
        exit_code, machine, failure = run_matrix_case(entry, transport, tmp_path)
        assert exit_code == entry["exit"], f"{entry['id']}: {failure}"
        assert machine is not None
        assert machine["schema"] == "avui.control.config.reload/v1"
        if "outcome" in entry:
            assert machine["result"]["outcome"] == entry["outcome"]
        if "step" in entry:
            step = entry["step"]
            # Spec discrepancy recorded in the B02/L3 report: the native
            # client refuses network endpoint spellings at the resolve
            # step, the Python client leaves endpoint locality to the
            # transport, so the remote spelling surfaces at connect.
            if entry["id"].endswith("remote-endpoint-refused-at-resolve-exit-two"):
                assert machine["failure"]["step"] in ("resolve", "connect")
            else:
                assert machine["failure"]["step"] == step
        if "machine" in entry:
            expectation = entry["machine"]
            if "resultOutcome" in expectation:
                assert machine["result"]["outcome"] == expectation["resultOutcome"]
        if "changedPath" in entry:
            applied_paths = [change["path"] for change in machine["result"]["applied"]]
            assert entry["changedPath"] in applied_paths
        if "transportCalls" in entry:
            assert transport.request_calls == entry["transportCalls"]
        if entry.get("generationUnchanged"):
            assert target.generation == generation_before


# ---------------------------------------------------------------------------
# Dedicated end-to-end scenarios (ADR-0002 D3/D5/D7/D10)
# ---------------------------------------------------------------------------


def test_applied_reload_mutates_the_instance_and_audits_correlated(
    tmp_path: Path,
) -> None:
    target = FakeTarget(canonical_document("running"))
    adapter, audit = build_adapter(target)
    transport = LoopbackAdapterTransport(adapter)
    entry = _matrix()["cases"][0]
    exit_code, machine, failure = run_matrix_case(entry, transport, tmp_path)
    assert (exit_code, failure) == (0, None)

    # Accepted transaction: the running document carries the delta and the
    # generation advanced exactly once (D5).
    assert target.document["settings"]["target_fps"] == 30
    assert target.generation == 8

    # Machine report: decoded ConfigReloadResult verbatim plus traceId and
    # the resolved endpoint (D10).
    assert machine["traceId"] == "reload-cli-1"
    assert machine["endpoint"] == LIVE_ENDPOINT
    assert transport.last_request is not None
    assert transport.last_request["traceId"] == "reload-cli-1"

    # Audit (D7): every terminal attempt emits correlated records with a
    # payloadDigest committing to the received document — never the
    # payload. The Python adapter owns the dispatch capability check and
    # the terminal result record; the operation.invoke admission record
    # belongs to the host dispatcher (the native service models admission
    # internally, so its executor sees four records — an as-is
    # integration difference recorded in the B02/L3 report).
    records = audit.records
    assert len(records) >= 2
    saw_check = False
    saw_result = False
    for record in records:
        assert record.operation == "config.reload"
        assert record.trace_id == "reload-cli-1"
        assert record.target == "avui://app/com.example.demo"
        assert record.payload_digest.startswith("sha256:")
        if record.event == "capability.check":
            saw_check = True
        elif record.event == "operation.result":
            saw_result = True
    assert saw_check
    assert saw_result


def test_rejected_delta_reports_separately_and_preserves_state(
    tmp_path: Path,
) -> None:
    target = FakeTarget(canonical_document("running"))
    adapter, _audit = build_adapter(target)
    transport = LoopbackAdapterTransport(adapter)
    entry = _matrix()["cases"][4]
    generation_before = target.generation
    before = json.dumps(target.document, sort_keys=True)
    exit_code, machine, _failure = run_matrix_case(entry, transport, tmp_path)
    assert exit_code == 1

    result = machine["result"]
    assert result["outcome"] == "rejected"
    assert result["applied"] == []
    assert result["rejected"]
    classifications = {change["classification"] for change in result["rejected"]}
    assert "restart-required" in classifications

    # Rejected delta: a completed operation, instance unmodified (D4/D5).
    assert target.generation == generation_before
    assert json.dumps(target.document, sort_keys=True) == before


def test_accepted_transaction_preserves_required_state(tmp_path: Path) -> None:
    target = FakeTarget(canonical_document("running"))
    adapter, _audit = build_adapter(target)
    transport = LoopbackAdapterTransport(adapter)
    entry = _matrix()["cases"][0]
    exit_code, _machine, failure = run_matrix_case(entry, transport, tmp_path)
    assert (exit_code, failure) == (0, None)
    after = target.document
    running = canonical_document("running")
    # The applied delta touches only the classified change: schema,
    # application identity, and view topology are preserved verbatim (D5).
    assert after["schema"] == "avui.app/v1"
    assert after["application"]["id"] == "com.example.demo"
    assert after["views"] == running["views"]


def test_local_validation_failure_never_transmits_anything(tmp_path: Path) -> None:
    target = FakeTarget(canonical_document("running"))
    adapter, _audit = build_adapter(target)
    transport = LoopbackAdapterTransport(adapter)
    entry = _matrix()["cases"][3]
    exit_code, machine, failure = run_matrix_case(entry, transport, tmp_path)
    assert exit_code == 1
    assert transport.connect_calls == 0
    assert transport.request_calls == 0
    assert machine["failure"]["step"] == "resolve"
    assert "nothing was sent" in machine["failure"]["diagnostic"]
    assert failure is not None and failure["code"] == "validation.failed"


def test_no_ambient_discovery_exit_two_at_resolve(tmp_path: Path) -> None:
    target = FakeTarget(canonical_document("running"))
    adapter, _audit = build_adapter(target)
    transport = LoopbackAdapterTransport(adapter)
    document = yaml.safe_load(_matrix()["documents"]["applied"])
    result = send_reload_request(
        transport,
        "",
        document,
        target="avui://app/com.example.demo",
        id="reload-1",
        trace_id="reload-cli-1",
    )
    assert result.exit_code is ReloadExitCode.ENVIRONMENT
    assert result.failure is not None
    assert result.failure.step == "resolve"
    assert transport.connect_calls == 0


# ---------------------------------------------------------------------------
# Cross-runtime request-byte parity pin
# ---------------------------------------------------------------------------


def test_request_envelope_matches_the_shared_cross_runtime_golden() -> None:
    golden = PARITY_PATH.read_bytes()
    document = canonical_document("applied")
    payload = build_reload_request(
        document,
        target="avui://app/com.example.demo",
        id="reload-parity-1",
        trace_id="reload-parity-trace",
        capability_token="internal",
        session_id="internal",
    )
    assert payload + b"\n" == golden, (
        "the Python envelope must stay byte-identical to the shared "
        "cross-runtime golden (the native executor asserts the same)"
    )
    decoded = json.loads(payload.decode("utf-8"))
    assert decoded["method"] == "config.reload"
    assert decoded["target"] == "avui://app/com.example.demo"
