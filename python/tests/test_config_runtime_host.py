"""End-to-end Python declarative runtime host tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import (
    CommandContext,
    CommandResult,
    CommandStatus,
    HandlerTier,
    KeyContext,
)
from avui.control import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRequest,
    ApprovalRisk,
    ApprovalScope,
    ApprovalVerdict,
    CapabilityGrant,
    ClientIdentity,
    ControlEnvelope,
    ControlErrorCode,
    ControlOutcome,
    GrantId,
    SessionAdapter,
)
from avui.config import (
    DeclarativeRuntimeHost,
    RuntimeHostConfig,
    RuntimeHostError,
    RuntimeProviderServices,
    SecurityValidationOptions,
    TrustStance,
    core_provider_registry,
    core_widget_registry,
    load_fully_validated_app,
)
from avui.core import Size
from avui.data import (
    CommandStreamProvider,
    Provider,
    ProviderConfig,
    ProviderFactoryServices,
    ProviderManager,
    ProviderMode,
    ProviderRegistration,
    ProviderState,
)
from avui.events import ChannelHub
from avui.focus import ScopeConfig
from avui.input import make_chord
from avui.layout import OscillationDiagnostic
from avui.persistence import (
    ApplicationRecorder,
    RedactionResult,
    SnapshotEnvelope,
    SnapshotSection,
    decode_snapshot,
    encode_snapshot,
    load_recording,
    verify_recording,
)
from avui.runtime import (
    AppState,
    Event,
    InterruptPolicyConfig,
    Lane,
    Message,
    PostResult,
    RuntimeSessionConfig,
    Scope,
    ScopeKind,
    SuspendFramePolicy,
    ThreadExecutor,
    ViewState,
    lane_capacity,
)
from avui.secrets import SecretProbeResult, SecretProvider, SecretResult
from avui.widget import ConfirmationRequest, ItemRendererRegistry, TextValidatorRegistry
from avui.widgets import (
    AgentCompletionRegistry,
    AgentComposer,
    AgentTranscript,
    Button,
    CanvasRendererRegistry,
    Dialog,
    PromptTemplateRegistry,
    SplitPane,
    Table,
    TranscriptRole,
)
import avui.config.runtime_host as runtime_host_module
from avui.errors import AvuiError


EXAMPLES = Path(__file__).parents[2] / "examples"

# Plugin-backed documents register their provider/widget types through a
# plugin (loaded by their own app tests with the plugin path); they are
# not standalone-validatable and are skipped here by name.
PLUGIN_BACKED = {"reference/hybrid_application/shell.yaml"}
FIXTURE_DOCS = {"trust-command.yaml"}


class AsyncLifecycleProbe(Provider):
    def __init__(
        self,
        config: ProviderConfig,
        manager: ProviderManager,
        backend: HeadlessBackend,
    ) -> None:
        super().__init__(config)
        self._manager = manager
        self._backend = backend
        self.start_task: asyncio.Task[object] | None = None
        self.stop_task: asyncio.Task[object] | None = None
        self.start_scope: Scope | None = None
        self.stop_scope: Scope | None = None

    def on_start(self) -> None:
        self.start_task = asyncio.current_task()
        self.start_scope = self._manager.application.async_runtime.current_scope
        self._backend.request_shutdown()

    def on_stop(self) -> None:
        self.stop_task = asyncio.current_task()
        self.stop_scope = self._manager.application.async_runtime.current_scope


class RecordingPathSecrets(SecretProvider):
    def __init__(self, path: Path) -> None:
        self.path = path
        self.thread_id = 0

    def resolve(self, provider: str, path: str) -> SecretResult:
        assert (provider, path) == ("vault", "file")
        self.thread_id = threading.get_ident()
        return SecretResult.success(str(self.path))

    def configured_providers(self) -> tuple[str, ...]:
        return ("vault",)

    def probe(self, provider: str) -> SecretProbeResult:
        del provider
        return SecretProbeResult.reachable_result()


class RejectingConfirmations:
    def __init__(self) -> None:
        self.requests: list[ConfirmationRequest] = []

    def request(
        self,
        request: ConfirmationRequest,
        _resolution: Callable[[bool], None],
    ) -> bool:
        self.requests.append(request)
        return False

    def cancel(self, _owner_id: str) -> bool:
        return False


class MemoryClipboard:
    def __init__(self) -> None:
        self.text: str | None = None

    def write(self, text: str) -> bool:
        self.text = text
        return True

    def read(self) -> str | None:
        return self.text


def host_at(
    path: Path,
    *,
    activate_providers: bool,
    provider_services: RuntimeProviderServices | None = None,
    composer_editor_activity: Callable[[str], str | None] | None = None,
) -> DeclarativeRuntimeHost:
    loaded = load_fully_validated_app(path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    return DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        path,
        RuntimeHostConfig(
            activate_providers=activate_providers,
            force_ascii=True,
            persistence_enabled=False,
            provider_services=provider_services,
            composer_editor_activity=composer_editor_activity,
        ),
        HeadlessBackend(HeadlessConfig(Size(100, 30))),
    )


def async_lifecycle_host() -> tuple[DeclarativeRuntimeHost, AsyncLifecycleProbe]:
    path = EXAMPLES / "hello.yaml"
    loaded = load_fully_validated_app(path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    declaration = loaded.plan.value["declarations"]["providers"]["greeting"]
    assert isinstance(declaration, dict)
    declaration["type"] = "async-lifecycle-probe"
    registry = core_provider_registry()
    backend = HeadlessBackend(HeadlessConfig(Size(100, 30)))
    created: list[AsyncLifecycleProbe] = []

    def create_probe(
        config: ProviderConfig,
        _declaration: dict[str, object],
        services: ProviderFactoryServices,
    ) -> Provider:
        assert services.provider_manager is not None
        provider = AsyncLifecycleProbe(
            config,
            services.provider_manager,
            backend,
        )
        created.append(provider)
        return provider

    registration = registry.add(
        ProviderRegistration(
            "async-lifecycle-probe",
            ProviderMode.PULL,
            "replace",
            create_probe,
            origin="test:async-lifecycle",
        )
    )
    assert registration.ok
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        path,
        RuntimeHostConfig(
            activate_providers=True,
            force_ascii=True,
            persistence_enabled=False,
            provider_services=RuntimeProviderServices(registry=registry),
        ),
        backend,
    )
    assert len(created) == 1
    return host, created[0]


def invoke_outcome(host: DeclarativeRuntimeHost, command: str) -> str:
    result = host.commands.invoke(command, None, CommandContext())
    assert result.status is CommandStatus.COMPLETED
    assert isinstance(result.value, dict)
    outcome = result.value.get("outcome")
    assert isinstance(outcome, str)
    return outcome


def wait_for_executor(executor: ThreadExecutor, completed: int) -> None:
    deadline = time.monotonic() + 2
    while executor.counters.completed < completed and time.monotonic() < deadline:
        time.sleep(0.001)
    assert executor.counters.completed >= completed


def runtime_theme_source(name: str, color: int) -> str:
    return (
        "schema: avui.theme/v1\n"
        f"name: {name}\n"
        "version: 1.0.0\n"
        f"defaults: {{fg: {{n: {color}}}}}\n"
        "glyphs: {requested: light, sets: [ascii, light]}\n"
    )


def test_starts_and_paints_every_example_without_activating_commands() -> None:
    for path in sorted(EXAMPLES.glob("**/*.yaml")):
        relative = str(path.relative_to(EXAMPLES))
        if relative in PLUGIN_BACKED or path.name in FIXTURE_DOCS:
            continue
        host = host_at(path, activate_providers=False)
        host.start()
        assert host.running
        assert host.pipeline.frames_committed == 1
        assert host.backend.plain_text().strip()  # type: ignore[attr-defined]
        host.close()
        assert host.application.state is AppState.TERMINATED
        assert host.models.closed


def test_declarative_run_owns_provider_lifecycle_in_asyncio_scope() -> None:
    host, provider = async_lifecycle_host()
    try:
        host.run()
        assert host.application.state is AppState.TERMINATED
        assert not host.providers.started
        assert host.workers.closed
        assert provider.start_task is not None
        assert provider.stop_task is provider.start_task
        assert provider.start_scope is provider.stop_scope
        assert provider.start_scope is not None
        assert provider.start_scope.kind is ScopeKind.PROVIDER
        assert provider.start_scope.torn_down
    finally:
        host.close()


@pytest.mark.asyncio
async def test_declarative_run_async_uses_the_calling_loop() -> None:
    host, provider = async_lifecycle_host()
    loop = asyncio.get_running_loop()
    try:
        await host.run_async()
        assert provider.start_task is not None
        assert provider.start_task.get_loop() is loop
        assert provider.stop_task is provider.start_task
        assert host.application.state is AppState.TERMINATED
        assert host.workers.closed
    finally:
        host.close()


def test_declarative_file_provider_uses_host_blocking_workers(
    tmp_path: Path,
) -> None:
    data_path = tmp_path / "records.log"
    data_path.write_text("declarative file\n", encoding="utf-8")
    config_path = tmp_path / "file-app.yaml"
    config_path.write_text(
        "schema: avui.app/v1\n"
        "application: {name: File, id: com.example.async-file, profile: core}\n"
        "providers:\n"
        "  records:\n"
        "    type: file\n"
        "    path: '${secret:vault/file}'\n"
        "    parser: {kind: lines}\n"
        "views:\n"
        "  main:\n"
        "    children:\n"
        "      - {type: label, id: root, text: Waiting}\n",
        encoding="utf-8",
    )
    config_path.chmod(0o600)
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    backend = HeadlessBackend(HeadlessConfig(Size(80, 12)))
    secrets = RecordingPathSecrets(data_path)
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config_path,
        RuntimeHostConfig(
            activate_providers=True,
            force_ascii=True,
            persistence_enabled=False,
            provider_services=RuntimeProviderServices(
                factories=ProviderFactoryServices(secret_provider=secrets)
            ),
        ),
        backend,
    )
    provider = host.providers.manager.lookup("records")
    assert provider is not None
    scopes: list[Scope] = []

    def stop_after_sample(_sample: object) -> None:
        scopes.append(provider.provider_scope)
        backend.request_shutdown()

    host.providers.manager.subscribe("records", stop_after_sample)
    writer_thread = threading.get_ident()
    try:
        host.run()
        assert secrets.thread_id not in {0, writer_thread}
        assert host.workers.counters.submitted == 1
        assert host.workers.counters.completed == 1
        assert provider.state is ProviderState.STOPPED
        assert len(scopes) == 1 and scopes[0].torn_down
    finally:
        host.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX asyncio process contract")
def test_declarative_command_stream_uses_provider_scoped_asyncio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path = tmp_path / "command-stream-app.json"
    config_path.write_text(
        json.dumps(
            {
                "schema": "avui.app/v1",
                "application": {
                    "name": "Command stream",
                    "id": "com.example.async-command-stream",
                    "profile": "core",
                },
                "providers": {
                    "events": {
                        "type": "command-stream",
                        "argv": [
                            sys.executable,
                            "-c",
                            (
                                "import time;"
                                'print(\'{"state":"ready"}\',flush=True);'
                                "time.sleep(30)"
                            ),
                        ],
                        "timeout": 60,
                        "parser": {"kind": "jsonl"},
                    }
                },
                "views": {
                    "main": {
                        "children": [{"type": "label", "id": "root", "text": "Waiting"}]
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    config_path.chmod(0o600)
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    backend = HeadlessBackend(HeadlessConfig(Size(80, 12)))
    spawned_tasks: list[asyncio.Task[object] | None] = []
    original_spawn = asyncio.create_subprocess_exec

    async def observe_spawn(
        *argv: object,
        **options: object,
    ) -> asyncio.subprocess.Process:
        spawned_tasks.append(asyncio.current_task())
        return await original_spawn(*argv, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", observe_spawn)
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config_path,
        RuntimeHostConfig(
            activate_providers=True,
            force_ascii=True,
            persistence_enabled=False,
        ),
        backend,
    )
    provider = host.providers.manager.lookup("events")
    assert isinstance(provider, CommandStreamProvider)
    observed_scopes: list[Scope] = []

    def stop_after_sample(_sample: object) -> None:
        observed_scopes.append(provider.provider_scope)
        backend.request_shutdown()

    host.providers.manager.subscribe("events", stop_after_sample)
    try:
        host.run()
        assert len(spawned_tasks) == 1 and spawned_tasks[0] is not None
        assert provider.stream_counters.records == 1
        assert host.workers.counters.submitted == 0
        assert provider.state is ProviderState.STOPPED
        assert len(observed_scopes) == 1 and observed_scopes[0].torn_down
    finally:
        host.close()


def test_static_provider_reaches_first_frame_and_quit_terminates() -> None:
    host = host_at(EXAMPLES / "hello.yaml", activate_providers=True)
    host.start()
    assert host.providers.started
    root = host.tree.find("root")
    assert root is not None
    shutdown_observations: dict[str, object] = {}
    host.application.set_step_hook(
        "cancel_providers_workers",
        lambda _application: shutdown_observations.update(
            providers_started=host.providers.started
        ),
    )
    host.application.set_step_hook(
        "unmount_tree",
        lambda _application: shutdown_observations.update(
            command_graph=host.command_graph,
            focus_depth=host.focus.scope_depth,
            mounted_widgets=host.tree.preorder(),
        ),
    )

    frame = host.backend.plain_text()  # type: ignore[attr-defined]
    assert "Hello from a declarative AVUI application." in frame
    result = host.commands.invoke("quit", None, CommandContext())
    assert result.status is CommandStatus.COMPLETED
    host.session.run_cycle()
    assert host.application.state is AppState.TERMINATED
    assert shutdown_observations == {
        "providers_started": False,
        "command_graph": None,
        "focus_depth": 0,
        "mounted_widgets": (),
    }
    assert root.tree is None


def test_runtime_host_records_real_provider_input_capability_clock_and_frame_streams(
    tmp_path: Path,
) -> None:
    config_path = EXAMPLES / "hello.yaml"
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    recorder = ApplicationRecorder(
        application_id="com.example.avui-hello",
        application_version="0",
        configuration=loaded.source.document.value,
    )
    backend = HeadlessBackend(HeadlessConfig(Size(100, 30)))
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config_path,
        RuntimeHostConfig(
            activate_providers=True,
            force_ascii=True,
            persistence_enabled=False,
            recording=recorder,
        ),
        backend,
    )
    try:
        host.start()
        backend.push_event(
            Event(
                "input.text",
                source="backend:headless",
                payload={"text": "z"},
            )
        )
        host.session.run_cycle()
    finally:
        host.close()

    path = tmp_path / "runtime-recording.json"
    recorder.finalize(path)
    recording = load_recording(path)
    assert len(recording.inputs) == 1
    assert recording.inputs[0].type == "input.text"
    assert len(recording.providers) == 1
    assert recording.providers[0].value == (
        "Hello from a declarative AVUI application."
    )
    assert len(recording.capabilities) == 1
    assert recording.capabilities[0][1].backend.name == "headless"
    assert len(recording.clock) == len(recording.display) == 1
    assert verify_recording(recording).ok is True

    host.close()
    assert host.backend.shutdown_called  # type: ignore[attr-defined]


def test_host_exposes_live_queue_mediated_control_inspection() -> None:
    host = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    try:
        host.start()
        outcomes: list[ControlOutcome] = []
        envelope = ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": "host-inspect",
                "method": "inspect",
                "target": ("avui://app/com.example.avui-hello/view/main/widget/root"),
                "arguments": {},
                "traceId": "trace-host-inspect",
            }
        )
        assert host.control.submit(envelope, outcomes.append)
        assert outcomes == []
        host.application.queue.drain(4096)
        assert len(outcomes) == 1
        assert outcomes[0].ok
        assert outcomes[0].to_json()["result"] == {
            "class": "widget",
            "id": "root",
            "summary": "Stack widget root [MOUNTED]",
            "childAddresses": [
                "avui://app/com.example.avui-hello/view/main/widget/title",
                "avui://app/com.example.avui-hello/view/main/widget/greeting",
                "avui://app/com.example.avui-hello/view/main/widget/quit",
            ],
        }

        host.selections.freeze("labels", "label")

        def inspect(target: str) -> dict[str, object]:
            selected: list[ControlOutcome] = []
            request = ControlEnvelope.from_json(
                {
                    "envelope": "avui.control/v1",
                    "id": f"inspect-{target.rsplit('/', 1)[-1]}",
                    "method": "inspect",
                    "target": target,
                    "arguments": {},
                    "traceId": f"trace-{target.rsplit('/', 1)[-1]}",
                }
            )
            assert host.control.submit(request, selected.append)
            host.application.queue.drain(4096)
            assert len(selected) == 1 and selected[0].ok
            result = selected[0].to_json()["result"]
            assert isinstance(result, dict)
            return result

        def get_state(target: str) -> dict[str, object]:
            selected: list[ControlOutcome] = []
            request = ControlEnvelope.from_json(
                {
                    "envelope": "avui.control/v1",
                    "id": f"get-{target.rsplit('/', 1)[-1]}",
                    "method": "get",
                    "target": target,
                    "arguments": {},
                    "capabilityToken": "internal",
                    "sessionId": "internal",
                    "traceId": f"trace-get-{target.rsplit('/', 1)[-1]}",
                }
            )
            assert host.control.submit(request, selected.append)
            host.application.queue.drain(4096)
            assert len(selected) == 1 and selected[0].ok
            result = selected[0].to_json()["result"]
            assert isinstance(result, dict)
            state = result["state"]
            assert isinstance(state, dict)
            return state

        def watch_state(target: str) -> dict[str, object]:
            selected: list[ControlOutcome] = []
            token = f"cancel-{target.rsplit('/', 1)[-1]}"
            request = ControlEnvelope.from_json(
                {
                    "envelope": "avui.control/v1",
                    "id": f"watch-{target.rsplit('/', 1)[-1]}",
                    "method": "watch",
                    "target": target,
                    "arguments": {},
                    "capabilityToken": "internal",
                    "sessionId": "internal",
                    "traceId": f"trace-watch-{target.rsplit('/', 1)[-1]}",
                    "cancellationToken": token,
                }
            )
            assert host.control.submit(request, selected.append)
            host.application.queue.drain(4096)
            assert len(selected) == 1 and selected[0].ok
            result = selected[0].to_json()["result"]
            assert isinstance(result, dict)
            assert result["kind"] == "snapshot"
            value = result["diff"]["value"]
            assert isinstance(value, dict)
            state = value["state"]
            assert isinstance(state, dict)
            assert host.control.cancel(token)
            host.application.queue.drain(4096)
            return state

        app = "avui://app/com.example.avui-hello"
        host.approvals.create(
            ApprovalRequest(
                identifier="host-apr",
                capability="filesystem.write",
                operation="command.invoke",
                target=f"{app}/command/quit",
                arguments={"value": "[redacted]"},
                origin=ApprovalOrigin(ApprovalOriginKind.LOCAL, "host-test"),
                risk=ApprovalRisk.MODERATE,
                trace_id="trace-host-apr",
                consequences="Exercises host approval inspection.",
            )
        )
        host.control_sessions.connect(
            "host-session",
            SessionAdapter.HOST,
            ClientIdentity("host-client", "1", "in-process", "same-user"),
            "trace-host-session",
        )
        assert inspect(f"{app}/provider/greeting") == {
            "class": "provider",
            "id": "greeting",
            "summary": "provider greeting [CREATED]",
            "childAddresses": [],
        }
        assert inspect(f"{app}/binding/greeting-text")["class"] == "binding"
        assert inspect(f"{app}/command/quit")["summary"] == "command quit [quit]"
        assert inspect(f"{app}/session/host-session")["summary"] == (
            "host session host-session [CONNECTING; 0 grants; client host-client]"
        )
        assert inspect(f"{app}/tag/label")["childAddresses"] == [
            f"{app}/view/main/widget/title",
            f"{app}/view/main/widget/greeting",
        ]
        assert inspect(f"{app}/selection/labels")["childAddresses"] == [
            f"{app}/view/main/widget/title",
            f"{app}/view/main/widget/greeting",
        ]
        assert inspect(f"{app}/approval/host-apr")["summary"] == (
            "approval host-apr [REQUESTED; risk moderate]"
        )
        assert get_state(f"{app}/view/main/widget/root")["id"] == "root"
        assert get_state(f"{app}/provider/greeting")["status"] == "CREATED"
        assert get_state(f"{app}/binding/greeting-text")["declaration"]["id"] == (
            "greeting-text"
        )
        assert get_state(f"{app}/command/quit")["target"] == "app.quit"
        assert get_state(f"{app}/command/app.quit")["kind"] == "command"
        assert get_state(f"{app}/selection/labels")["$schema"] == ("avui.selection/v1")
        assert get_state(f"{app}/approval/host-apr")["request"]["arguments"] == {
            "value": "[redacted]"
        }
        assert get_state(f"{app}/semantree/main")["nodeCount"] == 4
        assert watch_state(f"{app}/view/main")["selected"] is True
        assert watch_state(f"{app}/view/main/widget/root")["id"] == "root"
        assert watch_state(f"{app}/provider/greeting")["status"] == "CREATED"
        assert watch_state(f"{app}/selection/labels")["$schema"] == (
            "avui.selection/v1"
        )
        assert watch_state(f"{app}/tag/label")["memberAddresses"] == [
            f"{app}/view/main/widget/title",
            f"{app}/view/main/widget/greeting",
        ]
        assert watch_state(f"{app}/semantree/main")["nodeCount"] == 4
        listed: list[ControlOutcome] = []
        assert host.control.submit(
            ControlEnvelope.from_json(
                {
                    "envelope": "avui.control/v1",
                    "id": "list-label-tag",
                    "method": "list",
                    "target": f"{app}/tag/label",
                    "arguments": {"pageSize": 10},
                    "traceId": "trace-list-label-tag",
                }
            ),
            listed.append,
        )
        host.application.queue.drain(4096)
        assert listed[0].to_json()["result"] == {
            "addresses": [
                f"{app}/view/main/widget/greeting",
                f"{app}/view/main/widget/title",
            ],
            "cursor": None,
        }
        root_report = inspect(app)
        root_children = root_report["childAddresses"]
        assert isinstance(root_children, list)
        assert f"{app}/provider/greeting" in root_children
        assert f"{app}/binding/greeting-text" in root_children
        assert f"{app}/command/quit" in root_children
        assert f"{app}/tag/label" in root_children
        assert f"{app}/selection/labels" in root_children
        assert f"{app}/approval/host-apr" in root_children
        assert host.control_audit.count > 0
        assert any(
            record.event == "operation.invoke" for record in host.control_audit.records
        )
    finally:
        host.close()


def test_control_get_reads_typed_model_state() -> None:
    host = host_at(
        EXAMPLES / "declarative/user_accounts.yaml",
        activate_providers=False,
    )
    try:
        host.start()
        outcomes: list[ControlOutcome] = []
        assert host.control.submit(
            ControlEnvelope.from_json(
                {
                    "envelope": "avui.control/v1",
                    "id": "get-account-model",
                    "method": "get",
                    "target": (
                        "avui://app/com.example.avui-user-accounts/model/account-rows"
                    ),
                    "arguments": {},
                    "capabilityToken": "internal",
                    "sessionId": "internal",
                    "traceId": "trace-get-account-model",
                }
            ),
            outcomes.append,
        )
        host.application.queue.drain(4096)
        assert len(outcomes) == 1 and outcomes[0].ok
        result = outcomes[0].to_json()["result"]
        assert isinstance(result, dict)
        assert result["class"] == "model"
        state = result["state"]
        assert isinstance(state, dict)
        assert state["kind"] == "table"
        assert isinstance(state["revision"], int) and state["revision"] >= 0
        assert isinstance(state["value"], dict)
        watched: list[ControlOutcome] = []
        assert host.control.submit(
            ControlEnvelope.from_json(
                {
                    "envelope": "avui.control/v1",
                    "id": "watch-account-model",
                    "method": "watch",
                    "target": (
                        "avui://app/com.example.avui-user-accounts/model/account-rows"
                    ),
                    "arguments": {},
                    "capabilityToken": "internal",
                    "sessionId": "internal",
                    "traceId": "trace-watch-account-model",
                    "cancellationToken": "cancel-account-model",
                }
            ),
            watched.append,
        )
        host.application.queue.drain(4096)
        assert len(watched) == 1 and watched[0].ok
        watched_result = watched[0].to_json()["result"]
        assert isinstance(watched_result, dict)
        assert watched_result["diff"]["value"]["class"] == "model"
        assert host.control.cancel("cancel-account-model")
        host.application.queue.drain(4096)
    finally:
        host.close()


def test_lifecycle_transitions_use_the_direct_event_route() -> None:
    host = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    journal: list[Event] = []
    host.router.set_journal(journal.append)
    host.start()
    result = host.commands.invoke("app.quit", None, CommandContext())
    assert result.status is CommandStatus.COMPLETED
    host.session.run_cycle()

    lifecycle = [
        event
        for event in journal
        if getattr(event, "type", None) == "app.lifecycle.changed"
    ]
    assert [(event.payload["from"], event.payload["to"]) for event in lifecycle] == [
        ("CREATED", "VALIDATING"),
        ("VALIDATING", "STARTING"),
        ("STARTING", "RUNNING"),
        ("RUNNING", "STOPPING"),
        ("STOPPING", "TERMINATED"),
    ]
    assert all(
        event.phase.value == "direct"
        and event.target == "avui://app/com.example.avui-hello"
        and event.payload["lifecycle_sequence"] < event.seq
        for event in lifecycle
    )
    view_lifecycle = [event for event in journal if event.type.startswith("view.")]
    assert [event.type for event in view_lifecycle] == [
        "view.state.changed",
        "view.activated",
        "view.state.changed",
        "view.terminated",
    ]
    assert all(
        event.phase.value == "direct"
        and event.target == "avui://app/com.example.avui-hello/view/main"
        and event.payload["sequence"] == event.seq
        for event in view_lifecycle
    )
    assert view_lifecycle[0].payload["from"] == "INACTIVE"
    assert view_lifecycle[0].payload["to"] == "ACTIVE"
    assert view_lifecycle[-2].payload["from"] == "ACTIVE"
    assert view_lifecycle[-2].payload["to"] == "TERMINATED"
    host.close()


def test_close_detaches_lifecycle_and_view_observers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    application = host.application
    view_id = host.view.id
    published: list[Event] = []

    def record(event: Event, _origin: object = None) -> Event:
        published.append(event)
        return event

    monkeypatch.setattr(host, "_publish_direct", record)
    host.close()

    assert host._lifecycle_observer == 0
    assert host._view_event_observer == 0
    assert not application._observers
    assert not application.views._observers
    application.transition(AppState.VALIDATING, "post-close validation")
    assert application.views.activate(view_id, "post-close activation")
    assert published == []


def test_close_attempts_both_observer_detaches_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    lifecycle_calls = 0
    view_calls = 0
    remove_lifecycle_observer = host.application.remove_lifecycle_observer
    remove_event_observer = host.application.views.remove_event_observer

    def hostile_lifecycle(identifier: int) -> bool:
        nonlocal lifecycle_calls
        lifecycle_calls += 1
        remove_lifecycle_observer(identifier)
        raise RuntimeError("lifecycle observer cleanup failed")

    def hostile_view(identifier: int) -> bool:
        nonlocal view_calls
        view_calls += 1
        remove_event_observer(identifier)
        raise ValueError("view observer cleanup failed")

    monkeypatch.setattr(
        host.application,
        "remove_lifecycle_observer",
        hostile_lifecycle,
    )
    monkeypatch.setattr(
        host.application.views,
        "remove_event_observer",
        hostile_view,
    )

    with pytest.raises(BaseExceptionGroup) as caught:
        host.close()

    assert [str(error) for error in caught.value.exceptions] == [
        "lifecycle observer cleanup failed",
        "view observer cleanup failed",
    ]
    assert lifecycle_calls == 1
    assert view_calls == 1
    assert not host.application._observers
    assert not host.application.views._observers
    assert host.forest.closed

    host.close()
    assert lifecycle_calls == 1
    assert view_calls == 1


def test_declarative_focus_commands_move_between_disco_controls() -> None:
    host = host_at(
        EXAMPLES / "declarative/studio/disco.yaml", activate_providers=False
    )
    try:
        host.start()
        for command, source, destination in (
            ("focus.next", "shuffle", "fade"),
            ("focus.previous", "fade", "shuffle"),
        ):
            target = host.tree.find(source)
            assert target is not None and host.focus.focused is target
            result = host.commands.invoke(command, None, CommandContext(target=target))
            assert result.status is CommandStatus.COMPLETED
            assert host.focus.focused is host.tree.find(destination)
    finally:
        host.close()


def test_close_detaches_host_callbacks_and_preserves_caller_replacements() -> None:
    host = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    handler_ids = set(host._application_command_handlers)
    assert len(handler_ids) == 11
    host.close()

    assert host._application_command_handlers == []
    assert host._router_view_id_provider is None
    assert host._layout_oscillation_sink is None
    assert host._layout_collapse_sink is None
    assert host._host_focus_delivery is None
    assert host._host_command_event_sink is None
    assert host.router._view_id is None
    assert host.layout_engine._oscillation_sink is None
    assert host.layout_engine._collapse_sink is None
    assert host.focus._delivery is None
    assert host.commands._sink is None
    assert all(
        entry.id not in handler_ids for _command, entry in host.commands._handlers
    )

    replacement = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    calls: list[str] = []

    def view_id() -> str:
        return "replacement"

    def oscillation(_diagnostic: OscillationDiagnostic) -> None:
        calls.append("oscillation")

    def collapse(_identifier: str, _epoch: int) -> None:
        calls.append("collapse")

    def focus_delivery(_event: Event, _node: object | None) -> bool:
        return False

    command_events: list[Event] = []
    command_sink = command_events.append

    replacement.router.set_view_id_provider(view_id)
    replacement.layout_engine.set_oscillation_sink(oscillation)
    replacement.layout_engine.set_collapse_sink(collapse)
    replacement.focus.set_delivery(focus_delivery)
    replacement.commands.set_event_sink(command_sink)
    external_handler = replacement.commands.add_handler(
        "app.quit",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.completed("external"),
    )
    replacement.close()

    assert replacement.router._view_id is view_id
    assert replacement.layout_engine._oscillation_sink is oscillation
    assert replacement.layout_engine._collapse_sink is collapse
    assert replacement.focus._delivery is focus_delivery
    assert replacement.commands._sink is command_sink
    assert any(
        entry.id == external_handler
        for _command, entry in replacement.commands._handlers
    )
    result = replacement.commands.invoke("app.quit", None, CommandContext())
    assert result.status is CommandStatus.COMPLETED
    assert result.value == "external"
    assert [event.type for event in command_events] == [
        "command.invoked",
        "command.completed",
    ]
    assert calls == []


def test_close_attempts_every_host_callback_cleanup_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    handler_ids = tuple(reversed(host._application_command_handlers))
    calls: list[str] = []
    remove_handler = host.commands.remove_handler
    clear_view = host.router.clear_view_id_provider_if
    clear_oscillation = host.layout_engine.clear_oscillation_sink_if
    clear_collapse = host.layout_engine.clear_collapse_sink_if
    clear_command_sink = host.commands.clear_event_sink_if
    clear_focus_delivery = host.focus.clear_delivery_if

    def hostile_handler(identifier: int) -> bool:
        calls.append(f"handler:{identifier}")
        remove_handler(identifier)
        raise RuntimeError(f"handler {identifier} cleanup failed")

    def hostile_view(callback: object) -> bool:
        calls.append("view")
        clear_view(callback)  # type: ignore[arg-type]
        raise ValueError("view provider cleanup failed")

    def hostile_oscillation(callback: object) -> bool:
        calls.append("oscillation")
        clear_oscillation(callback)  # type: ignore[arg-type]
        raise LookupError("oscillation sink cleanup failed")

    def hostile_collapse(callback: object) -> bool:
        calls.append("collapse")
        clear_collapse(callback)  # type: ignore[arg-type]
        raise OSError("collapse sink cleanup failed")

    def hostile_command_sink(callback: object) -> bool:
        removed = clear_command_sink(callback)  # type: ignore[arg-type]
        if not removed:
            return False
        calls.append("command-sink")
        raise EOFError("command sink cleanup failed")

    def hostile_focus_delivery(callback: object) -> bool:
        removed = clear_focus_delivery(callback)  # type: ignore[arg-type]
        if not removed:
            return False
        calls.append("focus-delivery")
        raise ArithmeticError("focus delivery cleanup failed")

    monkeypatch.setattr(host.commands, "remove_handler", hostile_handler)
    monkeypatch.setattr(
        host.router,
        "clear_view_id_provider_if",
        hostile_view,
    )
    monkeypatch.setattr(
        host.layout_engine,
        "clear_oscillation_sink_if",
        hostile_oscillation,
    )
    monkeypatch.setattr(
        host.layout_engine,
        "clear_collapse_sink_if",
        hostile_collapse,
    )
    monkeypatch.setattr(
        host.commands,
        "clear_event_sink_if",
        hostile_command_sink,
    )
    monkeypatch.setattr(
        host.focus,
        "clear_delivery_if",
        hostile_focus_delivery,
    )

    with pytest.raises(BaseExceptionGroup) as caught:
        host.close()

    assert len(caught.value.exceptions) == len(handler_ids) + 5
    assert calls == [
        *(f"handler:{identifier}" for identifier in handler_ids),
        "command-sink",
        "focus-delivery",
        "view",
        "oscillation",
        "collapse",
    ]
    assert not host.commands._handlers
    assert host.router._view_id is None
    assert host.layout_engine._oscillation_sink is None
    assert host.layout_engine._collapse_sink is None
    assert host.commands._sink is None
    assert host.focus._delivery is None
    assert host.forest.closed
    host.close()
    assert len(calls) == len(handler_ids) + 5


def test_layout_diagnostics_use_the_direct_event_route() -> None:
    host = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    journal: list[Event] = []
    host.router.set_journal(journal.append)
    host.start()

    host._publish_layout_oscillation(OscillationDiagnostic(7, 4, ()))
    host._publish_widget_collapsed("root", 7)

    diagnostics = [
        event
        for event in journal
        if event.type in {"layout.oscillation", "widget.collapsed"}
    ]
    assert [event.type for event in diagnostics] == [
        "layout.oscillation",
        "widget.collapsed",
    ]
    assert all(event.phase.value == "direct" for event in diagnostics)
    assert diagnostics[0].target is None
    assert diagnostics[0].payload == {
        "epoch": 7,
        "passes": 4,
        "participants": [],
    }
    assert diagnostics[1].target == (
        "avui://app/com.example.avui-hello/view/main/widget/root"
    )
    assert diagnostics[1].payload == {
        "widget_id": "root",
        "geometry_epoch": 7,
    }
    host.close()


def test_lifecycle_overflow_publishes_normalized_queue_diagnostic() -> None:
    channels = ChannelHub()
    host = host_at(
        EXAMPLES / "hello.yaml",
        activate_providers=False,
        provider_services=RuntimeProviderServices(
            factories=ProviderFactoryServices(channel_hub=channels)
        ),
    )
    host.start()
    delivered: list[Event] = []
    subscribed = channels.subscribe(
        host.application.root_scope,
        "runtime.queue.overflow",
        host.tags.types,
        lambda event, _origin: delivered.append(event),
    )
    assert subscribed.ok, subscribed.diagnostics

    queue = host.application.queue
    for _index in range(lane_capacity(Lane.LIFECYCLE)):
        assert queue.post(Message(Lane.LIFECYCLE, lambda: None)) is PostResult.ACCEPTED
    assert (
        queue.post(
            Message(
                Lane.LIFECYCLE,
                lambda: None,
                coalesce_key="suspend",
            )
        )
        is PostResult.OVERFLOW_COLLAPSED
    )
    assert not delivered

    queue.drain()
    assert len(delivered) == 1
    event = delivered[0]
    assert event.phase.value == "direct"
    assert event.target is None
    assert event.payload == {
        "lane": 0,
        "collapsed_intent": "suspend",
        "collapsed_count": 1,
    }
    assert any("runtime.queue.overflow" in item for item in host.diagnostics)
    host.close()


def test_host_events_publish_through_the_shared_channel_hub() -> None:
    channels = ChannelHub()
    host = host_at(
        EXAMPLES / "hello.yaml",
        activate_providers=False,
        provider_services=RuntimeProviderServices(
            factories=ProviderFactoryServices(channel_hub=channels)
        ),
    )
    journal: list[Event] = []
    delivered: list[tuple[Event, object | None]] = []
    host.router.set_journal(journal.append)
    for selector in (
        "view.activated",
        "focus.in@#quit",
        "command.invoked",
        "widget.activated@#root",
    ):
        subscribed = channels.subscribe(
            host.application.root_scope,
            selector,
            host.tags.types,
            lambda event, origin: delivered.append((event, origin)),
        )
        assert subscribed.ok, subscribed.diagnostics

    host.start()
    root = host.tree.find("root")
    assert root is not None
    assert root.emit_event("widget.activated", {"source": "test"})
    result = host.commands.invoke("app.quit", None, CommandContext())
    assert result.status is CommandStatus.COMPLETED

    assert [event.type for event, _origin in delivered] == [
        "view.activated",
        "focus.in",
        "widget.activated",
        "command.invoked",
    ]
    assert delivered[0][1] is None
    assert delivered[1][1] is host.tree.find("quit")
    assert delivered[2][1] is root
    assert delivered[3][1] is None
    for channel_event, _origin in delivered:
        journal_event = next(
            event for event in journal if event.seq == channel_event.seq
        )
        assert channel_event is journal_event
    assert host.channels is channels
    assert host.provider_services.factories.channel_hub is channels
    host.close()


def test_close_attempts_every_owner_and_aggregates_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = host_at(
        EXAMPLES / "hello.yaml",
        activate_providers=False,
        composer_editor_activity=lambda draft: draft,
    )
    host.start()
    calls: list[str] = []
    editor = host.composer_external_editor
    assert isinstance(editor, runtime_host_module.CallbackComposerExternalEditor)
    close_interrupts = host.interrupts.close
    close_bindings = host.bindings.close
    close_providers = host.providers.close
    close_tree = host.tree.close
    close_editor = editor.close

    def fail_interrupts() -> None:
        calls.append("interrupts")
        close_interrupts()
        raise LookupError("interrupt cleanup failed")

    def fail_bindings() -> None:
        calls.append("bindings")
        close_bindings()
        raise RuntimeError("binding cleanup failed")

    def fail_providers() -> None:
        calls.append("providers")
        close_providers()
        raise ValueError("provider cleanup failed")

    def record_tree() -> object:
        calls.append("tree")
        return close_tree()

    def fail_editor() -> None:
        calls.append("editor")
        close_editor()
        raise OSError("editor cleanup failed")

    monkeypatch.setattr(host.interrupts, "close", fail_interrupts)
    monkeypatch.setattr(host.bindings, "close", fail_bindings)
    monkeypatch.setattr(host.providers, "close", fail_providers)
    monkeypatch.setattr(host.tree, "close", record_tree)
    monkeypatch.setattr(editor, "close", fail_editor)

    with pytest.raises(BaseExceptionGroup) as captured:
        host.close()
    assert [str(error) for error in captured.value.exceptions] == [
        "interrupt cleanup failed",
        "binding cleanup failed",
        "provider cleanup failed",
        "editor cleanup failed",
    ]
    assert calls == ["interrupts", "bindings", "providers", "tree", "editor"]
    assert host.application.state is AppState.TERMINATED
    assert host.backend.shutdown_called  # type: ignore[attr-defined]
    assert host.forest.closed
    assert host.models.closed
    assert host.composer_external_editor is None
    assert editor.closed
    host.close()
    assert calls == ["interrupts", "bindings", "providers", "tree", "editor"]


def test_restores_builder_and_mounted_state_before_first_frame(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "app.yaml"
    config_path.write_text(
        """
schema: avui.app/v1
application: {name: Persistence Host, id: com.example.persistence-host, profile: core, version: 1.0.0}
settings: {target_fps: 60}
models:
  rows:
    type: table
    key: id
    values:
      - {id: a, name: Alpha}
      - {id: b, name: Beta}
    columns:
      - {key: id, name: ID, type: string}
      - {key: name, name: Name, type: string}
persistence:
  fields:
    - {key: rows-table.columns, type: column-widths, default: auto, sensitivity: public}
    - {key: rows-table.selection_keys, type: array, default: [], sensitivity: sensitive}
views:
  main:
    children:
      - {type: table, id: rows-table, model: model:rows, row_key: id, selection: multi_row}
""",
        encoding="utf-8",
    )
    state_path = tmp_path / "state.json"
    state_path.write_bytes(
        encode_snapshot(
            SnapshotEnvelope(
                "snapshot-restore",
                "com.example.persistence-host",
                1,
                "1.0.0",
                {
                    "widgets": SnapshotSection(
                        "avui.widgets/v1",
                        1,
                        {
                            "rows-table": {
                                "columns": {"name": 17},
                                "selection_keys": ["b"],
                            },
                            "old-table": {"columns": {"name": 99}},
                        },
                    )
                },
            )
        )
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config_path,
        RuntimeHostConfig(
            activate_providers=False,
            state_path=state_path,
            persistence_instance_id="python-test",
            persistence_redactor=lambda _context, _value: RedactionResult.keep(
                ["redacted"]
            ),
        ),
        HeadlessBackend(HeadlessConfig(Size(60, 12))),
    )
    table = host.forest.find("rows-table")
    assert isinstance(table, Table)
    assert table.capture_persistence_field("columns") == {"name": 17}
    assert table.capture_persistence_field("selection_keys") == []
    snapshot_outcomes: list[ControlOutcome] = []
    assert host.control.submit(
        ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": "inspect-restored-snapshot",
                "method": "inspect",
                "target": (
                    "avui://app/com.example.persistence-host/snapshot/snapshot-restore"
                ),
                "arguments": {},
                "traceId": "trace-inspect-restored-snapshot",
            }
        ),
        snapshot_outcomes.append,
    )
    host.application.queue.drain(4096)
    assert snapshot_outcomes[0].to_json()["result"] == {
        "class": "snapshot",
        "id": "snapshot-restore",
        "summary": "snapshot snapshot-restore [created 1; 1 sections]",
        "childAddresses": [],
    }

    host.start()

    assert host.pipeline.frames_committed == 1
    assert table.capture_persistence_field("selection_keys") == ["b"]
    inspection = host.persistence_inspection()
    restore = inspection["restore"]
    assert isinstance(restore, dict)
    assert restore["stale_count"] == 1
    assert restore["stale_ids"] == ["old-table"]
    assert restore["diagnostics"] == [
        {
            "code": "stale-id",
            "section": "widgets",
            "stable_id": "old-table",
            "field": "",
            "message": "stale snapshot id 'old-table' in section 'widgets'",
        }
    ]
    assert inspection["write_interval_ms"] == 5_000
    assert inspection["primary_path"] == str(state_path)
    audit_inspection = host.audit_inspection()
    assert audit_inspection["durable"] is True
    assert audit_inspection["directory"] == str(tmp_path / "audit")
    assert isinstance(audit_inspection["durable_count"], int)
    assert table.resize_column("name", 23)
    assert host.persistence_coalescer is not None
    assert host.persistence_coalescer.pending
    host.close()

    assert list((tmp_path / "audit").glob("seg_*.jsonl"))

    saved = decode_snapshot(
        state_path.read_bytes(),
        expected_app="com.example.persistence-host",
    )
    assert saved.sections["widgets"].fields["rows-table"]["columns"] == {"name": 23}
    assert saved.sections["widgets"].fields["rows-table"]["selection_keys"] == [
        "redacted"
    ]


def test_remembered_approvals_persist_reload_and_stay_revocable(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "approval.yaml"
    config_path.write_text(
        """
schema: avui.app/v1
application: {name: Approval Host, id: com.example.approval-host, profile: trusted, version: 1.0.0}
settings:
  target_fps: 60
  persist: true
  approvals:
    remembered: true
    remembered_ttl_ms: 60000
    timeouts:
      model.export: {timeout_ms: 12000, on_timeout: allow}
models:
  items:
    type: table
    key: id
    values: [{id: 1, name: one}]
    columns:
      - {key: id, name: ID, type: int}
      - {key: name, name: Name, type: string}
views:
  main:
    children:
      - {type: label, id: root, text: Approval policy}
""",
        encoding="utf-8",
    )
    state_path = tmp_path / "approval-state.json"
    state_path.write_bytes(
        encode_snapshot(
            SnapshotEnvelope(
                "approval-initial",
                "com.example.approval-host",
                1,
                "1.0.0",
                {
                    "widgets": SnapshotSection("avui.widgets/v1", 1, {}),
                    "agent-session": SnapshotSection(
                        "avui.session/v1",
                        3,
                        {
                            "transcript": {"cursor": 4},
                            "approvals": {"remembered": []},
                        },
                    ),
                },
            )
        )
    )
    loaded = load_fully_validated_app(
        config_path,
        security_options=SecurityValidationOptions(trust=TrustStance.TRUSTED),
    )
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None

    def make_host() -> DeclarativeRuntimeHost:
        return DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            config_path,
            RuntimeHostConfig(
                activate_providers=False,
                state_path=state_path,
                persistence_instance_id="remembered-approval-test",
                approval_trusted=True,
            ),
            HeadlessBackend(HeadlessConfig(Size(60, 12))),
        )

    host = make_host()
    host.start()
    host.control_sessions.connect(
        "timeout-client",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect-timeout-client",
    )
    host.control_sessions.authenticate("timeout-client", "trace-auth-timeout-client")
    timeout_token = host.control_sessions.activate(
        "timeout-client",
        ("2026-07-28",),
        (),
        "trace-active-timeout-client",
    ).token.value
    timeout_outcomes: list[ControlOutcome] = []
    assert host.control.submit(
        ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": "configured-timeout",
                "method": "model.export",
                "target": "avui://app/com.example.approval-host/model/items",
                "arguments": {
                    "format": "json",
                    "destination": str(tmp_path / "blocked.json"),
                    "scope": "export-all",
                    "force": False,
                },
                "sessionId": "timeout-client",
                "capabilityToken": timeout_token,
                "traceId": "trace-configured-timeout",
            }
        ),
        timeout_outcomes.append,
    )
    host.application.queue.drain(4096)
    assert len(timeout_outcomes) == 1
    assert timeout_outcomes[0].error is not None
    assert timeout_outcomes[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    configured = host.approvals.find("control-1")
    assert configured is not None
    assert configured.request.timeout_ms == 12_000
    assert configured.request.timeout_default is ApprovalVerdict.ALLOW
    host.approvals.present("control-1")
    host.approvals.decide_operator("control-1", ApprovalVerdict.DENY)
    host.application.queue.drain(4096)
    host.approvals.create(
        ApprovalRequest(
            "remember-export",
            "data.export",
            "model.export",
            "avui://app/com.example.approval-host/model/items",
            {"format": "json"},
            ApprovalOrigin(
                ApprovalOriginKind.LOCAL,
                "host-test",
                transport="internal",
            ),
            ApprovalRisk.HIGH,
            "trace-remember-export",
            "Exports application data.",
            capability_resource=("avui://app/com.example.approval-host/model/items"),
        )
    )
    host.approvals.present("remember-export")
    decided = host.approvals.decide_operator(
        "remember-export",
        ApprovalVerdict.ALLOW,
        ApprovalScope.REMEMBERED,
    )
    assert decided.remembered_policy_id is not None
    policy_id = decided.remembered_policy_id
    assert host.approvals.remembered_policy_inspection()["count"] == 1
    host.close()

    saved = decode_snapshot(
        state_path.read_bytes(), expected_app="com.example.approval-host"
    )
    session = saved.sections["agent-session"].fields
    assert session["transcript"] == {"cursor": 4}
    remembered = session["approvals"]["remembered"]
    assert isinstance(remembered, list)
    assert len(remembered) == 1
    assert remembered[0]["id"] == policy_id

    reloaded = make_host()
    assert reloaded.approvals.remembered_policy_inspection()["count"] == 1
    reloaded.start()
    assert reloaded.approvals.revoke_remembered_policy(policy_id)
    assert reloaded.approvals.remembered_policy_inspection()["count"] == 0
    reloaded.close()

    after_revoke = make_host()
    assert after_revoke.approvals.remembered_policy_inspection()["count"] == 0
    after_revoke.close()


# Covers AVUI-SER-020: the resumable session ID stays stable
# across restarts and rotates only on explicit session.new.
def test_agent_session_id_survives_restart_and_session_new_rotates_it(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "agent-session.yaml"
    config_path.write_text(
        """\
schema: avui.app/v1
application:
  name: Agent session
  id: com.example.agent-session
  profile: agent-repl
views:
  main:
    children:
      - {type: agent-transcript, id: transcript}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    state_path = tmp_path / "state.json"
    generated = iter(("sess_first", "sess_second"))

    def make_host() -> DeclarativeRuntimeHost:
        return DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            config_path,
            RuntimeHostConfig(
                activate_providers=False,
                force_ascii=True,
                state_path=state_path,
                persistence_instance_id="agent-session-test",
                agent_session_id_factory=lambda: next(generated),
            ),
            HeadlessBackend(HeadlessConfig(Size(60, 12))),
        )

    first = make_host()
    assert first.agent_session_id == "sess_first"
    first.start()
    first.close()
    saved = decode_snapshot(
        state_path.read_bytes(), expected_app="com.example.agent-session"
    )
    identity = saved.sections["agent-session"].fields["session"]
    assert isinstance(identity, dict)
    assert identity["id"] == "sess_first"

    resumed = make_host()
    assert resumed.agent_session_id == "sess_first"
    resumed.start()
    result = resumed.commands.invoke("session.new", None, CommandContext())
    assert result.status is CommandStatus.COMPLETED
    assert result.value == {
        "session_id": "sess_second",
        "previous_session_id": "sess_first",
        "persisted": True,
    }
    assert resumed.agent_session_id == "sess_second"
    resumed.close()

    restarted = make_host()
    assert restarted.agent_session_id == "sess_second"
    restarted.close()


# Covers AVUI-AGT-020: resume restores persisted fields exactly, marks
# absent opt-in content distinctly, and never fabricates history.
def test_agent_transcript_snapshot_defaults_to_metadata_only_and_restores_honestly(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "agent-transcript-session.yaml"
    config_path.write_text(
        """\
schema: avui.app/v1
application: {name: Transcript session, id: com.example.transcript-session, profile: agent-repl}
views:
  main:
    children:
      - {type: agent-transcript, id: transcript}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    state_path = tmp_path / "transcript-state.json"

    def make_host() -> DeclarativeRuntimeHost:
        return DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            config_path,
            RuntimeHostConfig(
                activate_providers=False,
                force_ascii=True,
                state_path=state_path,
                persistence_instance_id="transcript-session-test",
                agent_session_id_factory=lambda: "sess_transcript",
                persistence_redactor=lambda _context, value: RedactionResult.keep(
                    value
                ),
            ),
            HeadlessBackend(HeadlessConfig(Size(60, 12))),
        )

    first = make_host()
    first.start()
    transcript = first.tree.find("transcript")
    assert isinstance(transcript, AgentTranscript)
    transcript.model.append_block(TranscriptRole.USER, "not persisted", 1000)
    first.application.drain(4096)
    first.close()

    saved = decode_snapshot(
        state_path.read_bytes(), expected_app="com.example.transcript-session"
    )
    persisted = saved.sections["agent-session"].fields["transcript"]
    assert persisted["persist_content"] is False
    assert persisted["meta"]["block_count"] == 1
    assert "content" not in persisted

    resumed = make_host()
    resumed.start()
    restored = resumed.tree.find("transcript")
    assert isinstance(restored, AgentTranscript)
    assert len(restored.model.blocks) == 1
    assert restored.model.blocks[0].content == ""
    assert not restored.model.blocks[0].content_available
    assert "[content unavailable]" in restored.export_text
    resumed.close()


# Covers AVUI-AGT-019: content persistence stays default-off and
# redacted, audited at every enable edge.
def test_agent_transcript_opt_in_content_is_saved_restored_and_audited(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "agent-transcript-content.yaml"
    config_path.write_text(
        """\
schema: avui.app/v1
application: {name: Transcript content, id: com.example.transcript-content, profile: agent-repl}
views:
  main:
    children:
      - {type: agent-transcript, id: transcript, persist_content: true}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    state_path = tmp_path / "transcript-content-state.json"

    def make_host() -> DeclarativeRuntimeHost:
        return DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            config_path,
            RuntimeHostConfig(
                activate_providers=False,
                force_ascii=True,
                state_path=state_path,
                persistence_instance_id="transcript-content-test",
                agent_session_id_factory=lambda: "sess_content",
                persistence_redactor=lambda _context, value: RedactionResult.keep(
                    value
                ),
            ),
            HeadlessBackend(HeadlessConfig(Size(60, 12))),
        )

    first = make_host()
    first.start()
    transcript = first.tree.find("transcript")
    assert isinstance(transcript, AgentTranscript)
    assert any(
        record.operation == "transcript.persistence.enable"
        and record.target == transcript.address
        for record in first.control_audit.records
    )
    transcript.model.append_block(TranscriptRole.ASSISTANT, "saved answer", 1000)
    first.application.drain(4096)
    first.close()

    saved = decode_snapshot(
        state_path.read_bytes(), expected_app="com.example.transcript-content"
    )
    persisted = saved.sections["agent-session"].fields["transcript"]
    assert persisted["persist_content"] is True
    assert persisted["content"] == [{"id": 1, "text": "saved answer"}]

    resumed = make_host()
    resumed.start()
    restored = resumed.tree.find("transcript")
    assert isinstance(restored, AgentTranscript)
    assert restored.model.blocks[0].content == "saved answer"
    assert restored.model.blocks[0].content_available
    resumed.close()


def test_agent_composer_history_defaults_on_and_draft_defaults_off(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "agent-composer-session.yaml"
    config_path.write_text(
        """\
schema: avui.app/v1
application: {name: Composer session, id: com.example.composer-session, profile: agent-repl}
views:
  main:
    children:
      - {type: agent-composer, id: composer}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    state_path = tmp_path / "composer-state.json"

    def make_host() -> DeclarativeRuntimeHost:
        return DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            config_path,
            RuntimeHostConfig(
                activate_providers=False,
                force_ascii=True,
                state_path=state_path,
                persistence_instance_id="composer-session-test",
                agent_session_id_factory=lambda: "sess_composer",
                persistence_redactor=lambda _context, value: RedactionResult.keep(
                    value
                ),
            ),
            HeadlessBackend(HeadlessConfig(Size(60, 12))),
        )

    first = make_host()
    first.start()
    composer = first.tree.find("composer")
    assert isinstance(composer, AgentComposer)
    assert composer.persist_history and not composer.persist_draft
    assert composer.insert("remembered prompt") and composer.submit()
    assert composer.insert("unsaved draft")
    first.application.drain(4096)
    first.close()

    saved = decode_snapshot(
        state_path.read_bytes(), expected_app="com.example.composer-session"
    )
    persisted = saved.sections["agent-session"].fields["composer"]
    assert persisted == {"history": ["remembered prompt"]}

    resumed = make_host()
    resumed.start()
    restored = resumed.tree.find("composer")
    assert isinstance(restored, AgentComposer)
    assert restored.history == ("remembered prompt",)
    assert restored.value == ""
    assert not restored.draft_restored
    resumed.close()


def test_agent_composer_history_can_be_disabled_and_draft_opted_in(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "agent-composer-draft.yaml"
    config_path.write_text(
        """\
schema: avui.app/v1
application: {name: Composer draft, id: com.example.composer-draft, profile: agent-repl}
views:
  main:
    children:
      - {type: agent-composer, id: composer, persist_history: false, persist_draft: true}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    state_path = tmp_path / "composer-draft-state.json"

    def make_host() -> DeclarativeRuntimeHost:
        return DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            config_path,
            RuntimeHostConfig(
                activate_providers=False,
                force_ascii=True,
                state_path=state_path,
                persistence_instance_id="composer-draft-test",
                agent_session_id_factory=lambda: "sess_draft",
                persistence_redactor=lambda _context, value: RedactionResult.keep(
                    value
                ),
            ),
            HeadlessBackend(HeadlessConfig(Size(60, 12))),
        )

    first = make_host()
    first.start()
    composer = first.tree.find("composer")
    assert isinstance(composer, AgentComposer)
    assert composer.insert("old prompt") and composer.submit()
    assert composer.insert("restored draft")
    first.application.drain(4096)
    first.close()

    saved = decode_snapshot(
        state_path.read_bytes(), expected_app="com.example.composer-draft"
    )
    persisted = saved.sections["agent-session"].fields["composer"]
    assert persisted == {"draft": "restored draft"}

    resumed = make_host()
    resumed.start()
    restored = resumed.tree.find("composer")
    assert isinstance(restored, AgentComposer)
    assert restored.history == ()
    assert restored.value == "restored draft"
    assert restored.draft_restored
    resumed.close()


def test_agent_layout_and_transcript_viewport_restore_before_first_frame(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "agent-layout.yaml"
    config_path.write_text(
        """\
schema: avui.app/v1
application: {name: Agent layout, id: com.example.agent-layout, profile: agent-repl}
settings:
  agent_model:
    provider: provider:agent-primary
    parameters: {temperature: 0.2, max_tokens: 1024}
providers:
  agent-primary: {type: static, value: primary}
  agent-backup: {type: static, value: backup}
views:
  main:
    focus: transcript
    children:
      - type: split
        id: session-split
        weights: [1, 1]
        children:
          - {type: agent-transcript, id: transcript}
          - {type: label, id: status, text: Status}
  secondary:
    children:
      - {type: label, id: secondary-label, text: Secondary}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    state_path = tmp_path / "agent-layout-state.json"

    def make_host() -> DeclarativeRuntimeHost:
        return DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            config_path,
            RuntimeHostConfig(
                activate_providers=False,
                force_ascii=True,
                state_path=state_path,
                persistence_instance_id="agent-layout-test",
                agent_session_id_factory=lambda: "sess_layout",
                persistence_redactor=lambda _context, value: RedactionResult.keep(
                    value
                ),
            ),
            HeadlessBackend(HeadlessConfig(Size(60, 12))),
        )

    first = make_host()
    first.start()
    assert first.agent_model_settings == {
        "provider": "provider:agent-primary",
        "parameters": {"temperature": 0.2, "max_tokens": 1024},
    }
    with pytest.raises(ValueError, match="unknown provider"):
        first.set_agent_model_settings("provider:missing", {})
    with pytest.raises(ValueError, match="do not match"):
        first.set_agent_model_settings("provider:agent-backup", {"temperature": "hot"})
    assert first.set_agent_model_settings("provider:agent-backup", {"temperature": 0.7})
    assert not first.set_agent_model_settings(
        "provider:agent-backup", {"temperature": 0.7}
    )
    assert first.agent_model_settings == {
        "provider": "provider:agent-backup",
        "parameters": {"temperature": 0.7, "max_tokens": 1024},
    }
    transcript = first.tree.find("transcript")
    split = first.tree.find("session-split")
    assert isinstance(transcript, AgentTranscript)
    assert isinstance(split, SplitPane)
    for index in range(3):
        transcript.model.append_block(
            TranscriptRole.ASSISTANT, f"block {index + 1}", 1000 + index
        )
    transcript.restore_viewport_state({"anchor_block": 2, "following": False})
    assert split.set_weights([3, 1])
    switched = first.commands.invoke("view.next", None, CommandContext())
    assert switched.status is CommandStatus.COMPLETED
    assert first.view.id == "secondary"
    first.application.drain(4096)
    first.close()

    saved = decode_snapshot(
        state_path.read_bytes(), expected_app="com.example.agent-layout"
    )
    fields = saved.sections["agent-session"].fields
    assert fields["layout"] == {
        "active_view": "secondary",
        "splits": [{"id": "session-split", "weights": [3, 1]}],
    }
    assert fields["viewport"] == {"anchor_block": 2, "following": False}
    assert fields["model"] == {
        "provider": "provider:agent-backup",
        "parameters": {"temperature": 0.7, "max_tokens": 1024},
    }

    retained_fields = dict(fields)
    retained_layout = dict(retained_fields["layout"])
    retained_layout["splits"] = [
        *retained_layout["splits"],
        {"id": "removed-split", "weights": [1, 1]},
    ]
    retained_fields["layout"] = retained_layout
    state_path.write_bytes(
        encode_snapshot(
            SnapshotEnvelope(
                "agent-layout-with-stale-split",
                saved.app,
                saved.created_ms,
                saved.app_version,
                {
                    **saved.sections,
                    "agent-session": SnapshotSection(
                        "avui.session/v1", 3, retained_fields
                    ),
                },
            )
        )
    )

    resumed = make_host()
    resumed.start()
    restored_transcript = resumed.tree.find("transcript")
    restored_split = resumed.tree.find("session-split")
    assert resumed.pipeline.frames_committed == 1
    assert resumed.view.id == "secondary"
    assert resumed.application.views.active_view == "secondary"
    assert resumed.agent_model_settings == {
        "provider": "provider:agent-backup",
        "parameters": {"temperature": 0.7, "max_tokens": 1024},
    }
    assert isinstance(restored_split, SplitPane)
    assert restored_split.weights == (3, 1)
    assert isinstance(restored_transcript, AgentTranscript)
    assert restored_transcript.viewport_state() == {
        "anchor_block": 2,
        "following": False,
    }
    restore = resumed.persistence_inspection()["restore"]
    assert isinstance(restore, dict)
    assert restore["stale_count"] == 1
    assert restore["stale_ids"] == ["removed-split"]
    assert restore["diagnostics"] == [
        {
            "code": "stale-id",
            "section": "agent-session",
            "stable_id": "removed-split",
            "field": "",
            "message": ("stale snapshot id 'removed-split' in section 'agent-session'"),
        }
    ]
    resumed.close()

    fallback_saved = decode_snapshot(
        state_path.read_bytes(), expected_app="com.example.agent-layout"
    )
    fallback_fields = dict(fallback_saved.sections["agent-session"].fields)
    fallback_fields["model"] = {
        "provider": "provider:removed",
        "parameters": {},
    }
    state_path.write_bytes(
        encode_snapshot(
            SnapshotEnvelope(
                "agent-layout-with-removed-provider",
                fallback_saved.app,
                fallback_saved.created_ms,
                fallback_saved.app_version,
                {
                    **fallback_saved.sections,
                    "agent-session": SnapshotSection(
                        "avui.session/v1", 3, fallback_fields
                    ),
                },
            )
        )
    )
    fallback = make_host()
    fallback.start()
    assert fallback.agent_model_settings == {
        "provider": "provider:agent-primary",
        "parameters": {"temperature": 0.2, "max_tokens": 1024},
    }
    assert any(
        "model settings fell back to current defaults" in item
        for item in fallback.diagnostics
    )
    fallback.close()


def test_agent_session_v2_migrates_in_memory_then_rewrites_on_save(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "agent-migration.yaml"
    config_path.write_text(
        """\
schema: avui.app/v1
application: {name: Agent migration, id: com.example.agent-migration, profile: agent-repl}
views:
  main:
    children: [{type: agent-transcript, id: transcript}]
  secondary:
    children: [{type: label, id: secondary-label, text: Secondary}]
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    state_path = tmp_path / "agent-migration-state.json"
    state_path.write_bytes(
        encode_snapshot(
            SnapshotEnvelope(
                "agent-session-v2",
                "com.example.agent-migration",
                1,
                "1.0.0",
                {
                    "agent-session": SnapshotSection(
                        "avui.session/v1",
                        2,
                        {
                            "session": {
                                "id": "sess_migrated",
                                "created_ms": 1,
                                "last_active_ms": 2,
                            },
                            "layout": {
                                "active_view": "secondary",
                                "splits": [],
                            },
                        },
                    )
                },
            )
        )
    )
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config_path,
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            state_path=state_path,
            persistence_instance_id="agent-migration-test",
            persistence_redactor=lambda _context, value: RedactionResult.keep(value),
        ),
        HeadlessBackend(HeadlessConfig(Size(60, 12))),
    )
    host.start()
    assert host.pipeline.frames_committed == 1
    assert host.agent_session_id == "sess_migrated"
    assert host.view.id == "secondary"
    transcript = host.tree.find("transcript")
    assert isinstance(transcript, AgentTranscript)
    assert transcript.viewport_state() == {
        "anchor_block": None,
        "following": True,
    }
    assert host.persistence_inspection()["migration_diagnostics"] == []
    assert (
        decode_snapshot(
            state_path.read_bytes(), expected_app="com.example.agent-migration"
        )
        .sections["agent-session"]
        .version
        == 2
    )
    host.close()

    rewritten = decode_snapshot(
        state_path.read_bytes(), expected_app="com.example.agent-migration"
    ).sections["agent-session"]
    assert rewritten.version == 3
    assert rewritten.fields["viewport"] == {
        "anchor_block": None,
        "following": True,
    }


def test_session_new_is_queryably_disabled_outside_agent_profile() -> None:
    host = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    enablement = host.commands.query_enablement("session.new", CommandContext())
    assert not enablement.enabled
    assert enablement.reason == "agent/REPL profile is not active"
    result = host.commands.invoke("session.new", None, CommandContext())
    assert result.status is CommandStatus.DISABLED
    assert host.agent_session_id is None
    host.close()


def test_control_snapshot_capture_and_restore_use_live_persistence(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "app.yaml"
    config_path.write_text(
        """
schema: avui.app/v1
application: {name: Persistence Host, id: com.example.persistence-host, profile: core, version: 1.0.0}
settings: {target_fps: 60}
models:
  rows:
    type: table
    key: id
    values:
      - {id: a, name: Alpha}
      - {id: b, name: Beta}
    columns:
      - {key: id, name: ID, type: string}
      - {key: name, name: Name, type: string}
persistence:
  fields:
    - {key: rows-table.columns, type: column-widths, default: auto, sensitivity: public}
views:
  main:
    children:
      - {type: table, id: rows-table, model: model:rows, row_key: id, selection: multi_row}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    state_path = tmp_path / "state.json"
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config_path,
        RuntimeHostConfig(
            activate_providers=False,
            state_path=state_path,
            persistence_instance_id="control-snapshot-test",
        ),
        HeadlessBackend(HeadlessConfig(Size(60, 12))),
    )
    host.start()
    table = host.forest.find("rows-table")
    assert isinstance(table, Table)
    assert table.resize_column("name", 23)
    application = "avui://app/com.example.persistence-host"

    def await_outcomes(results: list[ControlOutcome], count: int, stage: str) -> None:
        # Writer delivery may follow a worker fsync or an approval callback.
        deadline = time.monotonic() + 15
        while len(results) < count and time.monotonic() < deadline:
            if not host.application.queue.drain(4096):
                time.sleep(0.001)
        host.application.queue.drain(4096)
        assert len(results) == count, stage

    captured: list[ControlOutcome] = []
    assert host.control.submit(
        ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": "capture-live-snapshot",
                "method": "snapshot.capture",
                "target": application,
                "arguments": {},
                "capabilityToken": "internal",
                "sessionId": "internal",
                "traceId": "trace-capture-live-snapshot",
                "cancellationToken": "cancel-capture-live-snapshot",
            }
        ),
        captured.append,
    )
    await_outcomes(captured, 1, "captured")
    assert captured[0].result is not None
    snapshot = captured[0].result["snapshot"]
    assert isinstance(snapshot, str)
    assert state_path.exists()

    assert table.resize_column("name", 31)
    restored: list[ControlOutcome] = []
    assert host.control.submit(
        ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": "restore-live-snapshot",
                "method": "snapshot.restore",
                "target": application,
                "arguments": {"snapshot": snapshot},
                "capabilityToken": "internal",
                "sessionId": "internal",
                "traceId": "trace-restore-live-snapshot",
                "cancellationToken": "cancel-restore-live-snapshot",
            }
        ),
        restored.append,
    )
    await_outcomes(restored, 1, "restored")
    assert restored[0].to_json()["result"] == {
        "snapshot": snapshot,
        "generation": 1,
    }
    assert table.capture_persistence_field("columns") == {"name": 23}

    view = f"{application}/view/main"
    assert table.resize_column("name", 37)
    view_captured: list[ControlOutcome] = []
    assert host.control.submit(
        ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": "capture-view-snapshot",
                "method": "snapshot.capture",
                "target": view,
                "arguments": {},
                "capabilityToken": "internal",
                "sessionId": "internal",
                "traceId": "trace-capture-view-snapshot",
            }
        ),
        view_captured.append,
    )
    await_outcomes(view_captured, 1, "view_captured")
    assert view_captured[0].result is not None
    view_snapshot = view_captured[0].result["snapshot"]
    assert isinstance(view_snapshot, str)

    assert table.resize_column("name", 41)
    view_restored: list[ControlOutcome] = []
    assert host.control.submit(
        ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": "restore-view-snapshot",
                "method": "snapshot.restore",
                "target": view,
                "arguments": {"snapshot": view_snapshot},
                "capabilityToken": "internal",
                "sessionId": "internal",
                "traceId": "trace-restore-view-snapshot",
            }
        ),
        view_restored.append,
    )
    await_outcomes(view_restored, 1, "view_restored")
    assert view_restored[0].result is not None
    assert view_restored[0].result["generation"] == 2
    assert table.capture_persistence_field("columns") == {"name": 37}

    wrong_scope: list[ControlOutcome] = []
    assert host.control.submit(
        ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": "restore-view-snapshot-as-app",
                "method": "snapshot.restore",
                "target": application,
                "arguments": {"snapshot": view_snapshot},
                "capabilityToken": "internal",
                "sessionId": "internal",
                "traceId": "trace-restore-view-snapshot-as-app",
            }
        ),
        wrong_scope.append,
    )
    host.application.queue.drain(4096)
    assert len(wrong_scope) == 1
    assert wrong_scope[0].error is not None
    assert wrong_scope[0].error.code is ControlErrorCode.VALIDATION_FAILED
    assert table.capture_persistence_field("columns") == {"name": 37}

    host.control_sessions.connect(
        "snapshot-agent",
        SessionAdapter.MCP,
        ClientIdentity("snapshot-agent", "1", "stdio", "same-user"),
        "trace-connect-snapshot-agent",
    )
    host.control_sessions.authenticate(
        "snapshot-agent", "trace-authenticate-snapshot-agent"
    )
    token = host.control_sessions.activate(
        "snapshot-agent",
        ("2026-07-28",),
        (),
        "trace-activate-snapshot-agent",
    ).token.value
    host.control_sessions.grant(
        "snapshot-agent", CapabilityGrant(GrantId.DATA_EXPORT, application)
    )
    host.control_sessions.grant(
        "snapshot-agent", CapabilityGrant(GrantId.LIFECYCLE_CONTROL, application)
    )
    assert table.resize_column("name", 53)
    external_capture: list[ControlOutcome] = []
    assert host.control.submit(
        ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": "external-capture",
                "method": "snapshot.capture",
                "target": application,
                "arguments": {},
                "capabilityToken": token,
                "sessionId": "snapshot-agent",
                "traceId": "trace-external-capture",
            }
        ),
        external_capture.append,
    )
    await_outcomes(external_capture, 1, "external_capture")
    assert external_capture[0].result is not None
    external_snapshot = external_capture[0].result["snapshot"]
    assert isinstance(external_snapshot, str)

    assert table.resize_column("name", 59)
    external_restore: list[ControlOutcome] = []
    assert host.control.submit(
        ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": "external-restore",
                "method": "snapshot.restore",
                "target": application,
                "arguments": {"snapshot": external_snapshot},
                "capabilityToken": token,
                "sessionId": "snapshot-agent",
                "traceId": "trace-external-restore",
            }
        ),
        external_restore.append,
    )
    host.application.queue.drain(4096)
    assert len(external_restore) == 1
    assert external_restore[0].error is not None
    assert external_restore[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    restore_approval = host.approvals.find("control-1")
    assert restore_approval is not None
    assert restore_approval.request.capability == "lifecycle.control"
    host.approvals.present("control-1")
    host.approvals.decide_operator(
        "control-1", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
    )
    await_outcomes(external_restore, 2, "external_restore")
    assert external_restore[-1].result is not None
    assert external_restore[-1].result["generation"] == 3
    assert table.capture_persistence_field("columns") == {"name": 53}

    events = [record.event for record in host.control_audit.records]
    assert "snapshot.capture" in events
    assert "snapshot.restore" in events
    host.close()


def test_late_construction_failure_unwinds_every_acquired_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded = load_fully_validated_app(EXAMPLES / "hello.yaml")
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    backend = HeadlessBackend(HeadlessConfig(Size(80, 20)))
    calls: list[str] = []
    applications: list[object] = []
    interrupt_controllers: list[object] = []
    focus_managers: list[object] = []
    command_registries: list[object] = []
    composer_editors: list[object] = []

    set_step_hook = runtime_host_module.Application.set_step_hook
    clear_focus_delivery = runtime_host_module.FocusManager.clear_delivery_if
    clear_command_sink = runtime_host_module.CommandRegistry.clear_event_sink_if
    close_session = runtime_host_module.RuntimeSession.close
    close_interrupts = runtime_host_module.InterruptController.close
    detach_confirmation = runtime_host_module.DialogConfirmationService.detach
    close_tree = runtime_host_module.WidgetTree.close
    close_forest = runtime_host_module.RuntimeWidgetForest.close
    close_editor = runtime_host_module.CallbackComposerExternalEditor.close
    close_bindings = runtime_host_module.RuntimeBindingGraph.close
    close_providers = runtime_host_module.RuntimeProviderGraph.close
    close_models = runtime_host_module.RuntimeModelGraph.close
    shutdown_application = runtime_host_module.Application.run_shutdown

    def reject_late_hook(owner: object, name: str, callback: object) -> int:
        if name == "init_providers_bindings":
            raise RuntimeError("late host construction failed")
        return set_step_hook(owner, name, callback)

    def record_session(owner: object, reason: str = "runtime session closed") -> None:
        calls.append("session")
        close_session(owner, reason)

    def record_focus_delivery(owner: object, callback: object) -> bool:
        removed = clear_focus_delivery(owner, callback)  # type: ignore[arg-type]
        if removed:
            calls.append("focus-delivery")
            focus_managers.append(owner)
        return removed

    def record_command_sink(owner: object, callback: object) -> bool:
        removed = clear_command_sink(owner, callback)  # type: ignore[arg-type]
        if removed:
            calls.append("command-sink")
            command_registries.append(owner)
        return removed

    def record_interrupts(owner: object) -> None:
        calls.append("interrupts")
        interrupt_controllers.append(owner)
        close_interrupts(owner)

    def record_confirmation(owner: object) -> None:
        calls.append("confirmation")
        detach_confirmation(owner)

    def record_tree(owner: object) -> object:
        calls.append("tree")
        return close_tree(owner)

    def record_forest(owner: object) -> None:
        calls.append("forest")
        close_forest(owner)

    def record_editor(owner: object) -> None:
        calls.append("editor")
        composer_editors.append(owner)
        close_editor(owner)

    def record_bindings(owner: object) -> None:
        calls.append("bindings")
        close_bindings(owner)

    def fail_providers(owner: object) -> None:
        calls.append("providers")
        close_providers(owner)
        raise ValueError("provider unwind failed")

    def record_models(owner: object) -> None:
        calls.append("models")
        close_models(owner)

    def record_application(owner: object, reason: str) -> None:
        calls.append("application")
        applications.append(owner)
        shutdown_application(owner, reason)

    monkeypatch.setattr(
        runtime_host_module.Application,
        "set_step_hook",
        reject_late_hook,
    )
    monkeypatch.setattr(
        runtime_host_module.RuntimeSession,
        "close",
        record_session,
    )
    monkeypatch.setattr(
        runtime_host_module.FocusManager,
        "clear_delivery_if",
        record_focus_delivery,
    )
    monkeypatch.setattr(
        runtime_host_module.CommandRegistry,
        "clear_event_sink_if",
        record_command_sink,
    )
    monkeypatch.setattr(
        runtime_host_module.InterruptController,
        "close",
        record_interrupts,
    )
    monkeypatch.setattr(
        runtime_host_module.DialogConfirmationService,
        "detach",
        record_confirmation,
    )
    monkeypatch.setattr(runtime_host_module.WidgetTree, "close", record_tree)
    monkeypatch.setattr(
        runtime_host_module.RuntimeWidgetForest,
        "close",
        record_forest,
    )
    monkeypatch.setattr(
        runtime_host_module.CallbackComposerExternalEditor,
        "close",
        record_editor,
    )
    monkeypatch.setattr(
        runtime_host_module.RuntimeBindingGraph,
        "close",
        record_bindings,
    )
    monkeypatch.setattr(
        runtime_host_module.RuntimeProviderGraph,
        "close",
        fail_providers,
    )
    monkeypatch.setattr(
        runtime_host_module.RuntimeModelGraph,
        "close",
        record_models,
    )
    monkeypatch.setattr(
        runtime_host_module.Application,
        "run_shutdown",
        record_application,
    )

    with pytest.raises(BaseExceptionGroup) as captured:
        DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            EXAMPLES / "hello.yaml",
            RuntimeHostConfig(
                activate_providers=False,
                force_ascii=True,
                composer_editor_activity=lambda draft: draft,
            ),
            backend,
        )

    assert [str(error) for error in captured.value.exceptions] == [
        "late host construction failed",
        "provider unwind failed",
    ]
    assert calls == [
        "command-sink",
        "focus-delivery",
        "session",
        "interrupts",
        "confirmation",
        "tree",
        "bindings",
        "providers",
        "forest",
        "editor",
        "models",
        "application",
    ]
    assert len(applications) == 1
    assert len(interrupt_controllers) == 1
    assert len(focus_managers) == 1
    assert len(command_registries) == 1
    assert len(composer_editors) == 1
    focus_manager = focus_managers[0]
    command_registry = command_registries[0]
    assert isinstance(focus_manager, runtime_host_module.FocusManager)
    assert isinstance(command_registry, runtime_host_module.CommandRegistry)
    assert focus_manager._delivery is None
    assert command_registry._sink is None
    composer_editor = composer_editors[0]
    assert isinstance(
        composer_editor,
        runtime_host_module.CallbackComposerExternalEditor,
    )
    assert composer_editor.closed
    interrupt_controller = interrupt_controllers[0]
    assert isinstance(interrupt_controller, runtime_host_module.InterruptController)
    assert interrupt_controller.closed
    application = applications[0]
    assert isinstance(application, runtime_host_module.Application)
    assert application.state is AppState.TERMINATED
    assert application.root_scope.torn_down
    assert application.views.size == 0
    assert not application._observers
    assert not application.views._observers
    assert all(not entries for entries in application._step_hooks.values())
    assert not application._runtime_session_bound
    assert not backend.initialized
    assert not backend.shutdown_called


def test_interrupt_commands_cancel_foreground_and_confirm_shutdown() -> None:
    cancelling = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    cancelling.start()
    foreground = cancelling.application.root_scope.create_child(
        ScopeKind.COMMAND, "foreground"
    )
    marked: list[str] = []
    cancelling.interrupts.register_foreground(
        foreground, "foreground command", lambda: marked.append("cancelled")
    )
    assert invoke_outcome(cancelling, "app.interrupt") == "foreground-cancelled"
    assert foreground.cancel_requested
    assert marked == ["cancelled"]
    cancelling.close()

    confirming = host_at(EXAMPLES / "hello.yaml", activate_providers=False)
    confirming.start()
    assert invoke_outcome(confirming, "app.interrupt") == "idle-hint"
    assert confirming.diagnostics[-1] == confirming.interrupts.config.idle_hint
    assert invoke_outcome(confirming, "app.interrupt") == "confirmation-requested"
    confirming.application.drain(4096)
    dialog = confirming.tree.find("root/__confirmation_dialog")
    assert isinstance(dialog, Dialog)
    assert dialog.body == confirming.interrupts.config.confirmation_prompt
    assert dialog.accept("test-confirmation")
    for _ in range(4):
        if confirming.application.state is AppState.TERMINATED:
            break
        confirming.session.run_cycle()
    assert confirming.application.state is AppState.TERMINATED
    assert confirming.interrupts.counters.shutdown_requests == 1
    confirming.close()


def test_force_quit_uses_last_resort_when_confirmation_is_unavailable() -> None:
    loaded = load_fully_validated_app(EXAMPLES / "hello.yaml")
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    confirmations = RejectingConfirmations()
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        EXAMPLES / "hello.yaml",
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            confirmation_service=confirmations,
        ),
        HeadlessBackend(HeadlessConfig(Size(80, 20))),
    )
    host.start()
    assert invoke_outcome(host, "app.force_quit_confirmation") == "shutdown-requested"
    assert len(confirmations.requests) == 1
    host.session.run_cycle()
    assert host.application.state is AppState.TERMINATED
    host.close()


def test_plan_interrupt_policy_and_agent_force_quit_binding(tmp_path: Path) -> None:
    config = tmp_path / "agent-interrupt.yaml"
    config.write_text(
        """\
schema: avui.app/v1
application:
  name: Agent interrupt
  id: com.example.agent-interrupt
  profile: agent-repl
settings:
  target_fps: 47
  interrupt:
    enabled: false
    double_press_window_ms: 4321
    idle_hint: Nothing active.
    confirmation_prompt: Stop this session?
    last_resort_shutdown_when_confirmation_unavailable: false
views:
  main:
    focus: root
    children:
      - {type: agent-transcript, id: root}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config,
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            persistence_enabled=False,
        ),
        HeadlessBackend(HeadlessConfig(Size(80, 20))),
    )
    assert host.interrupts.config == InterruptPolicyConfig(
        enabled=False,
        double_press_window_ms=4321,
        idle_hint="Nothing active.",
        confirmation_prompt="Stop this session?",
        last_resort_shutdown_when_confirmation_unavailable=False,
    )
    assert host.pipeline.target_fps == 47
    assert invoke_outcome(host, "app.interrupt") == "disabled"
    binding = host.router.keymap.effective(
        make_chord("\\", ("ctrl",)),
        KeyContext(view_id="main"),
    )
    assert binding is not None
    assert binding.command == "app.force_quit_confirmation"
    host.close()

    overridden = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config,
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            persistence_enabled=False,
            interrupt_policy=InterruptPolicyConfig(enabled=True),
        ),
        HeadlessBackend(HeadlessConfig(Size(80, 20))),
    )
    assert overridden.interrupts.config.enabled is True
    overridden.close()


def test_semantic_view_commands_switch_top_level_views_and_restore_focus(
    tmp_path: Path,
) -> None:
    config = tmp_path / "view-switch.yaml"
    config.write_text(
        """\
schema: avui.app/v1
application: {name: View switch, id: com.example.view-switch, profile: core}
views:
  main:
    focus: main-first
    children:
      - type: stack
        id: main-root
        children:
          - {type: button, id: main-first, text: First}
          - {type: button, id: main-second, text: Second}
  settings:
    focus: settings-button
    children:
      - type: stack
        id: settings-root
        children:
          - {type: button, id: settings-button, text: Settings}
""",
        encoding="utf-8",
    )
    host = host_at(config, activate_providers=False)
    host.start()

    main_second = host.tree.find("main-second")
    settings_button = host.tree.find("settings-button")
    assert isinstance(main_second, Button)
    assert isinstance(settings_button, Button)
    assert settings_button.mounted
    settings_root = host.tree.find("settings-root")
    assert settings_root is not None and settings_root.widget_scope is not None
    assert settings_root.widget_scope.parent is host.application.views.lifecycle_scope(
        "settings"
    )
    main_root = host.tree.find("main-root")
    assert main_root is not None
    assert host.focus.request_focus(main_second, "test-main-history")
    host.focus.push_scope(
        ScopeConfig(
            "main-modal",
            main_root,
            default_target=main_second,
            modal=True,
        ),
        "test-nested-view-scope",
    )
    assert host.focus.scope_depth == 2
    assert [root.identifier for root in host.tree.base_roots] == ["main-root"]

    switched = host.commands.invoke(
        "view.next", None, CommandContext(target=main_second)
    )
    assert switched.status is CommandStatus.COMPLETED
    assert switched.value == {"view_id": "settings"}
    assert host.view.id == "settings"
    assert host.application.views.state("main") is ViewState.INACTIVE
    assert host.application.views.state("settings") is ViewState.ACTIVE
    assert [root.identifier for root in host.tree.base_roots] == ["settings-root"]
    assert [root.identifier for root in host.router.roots] == ["settings-root"]
    assert host.pipeline.layout_root is settings_root.layout_node()
    assert host.focus.focused is settings_button
    assert host.focus.scope_depth == 1
    assert host.tree.address_prefix.endswith("/view/settings/widget/")
    assert settings_button.address.endswith("/view/settings/widget/settings-button")
    report = host.control_resolver.inspect(
        "avui://app/com.example.view-switch/view/settings"
    )
    assert report is not None
    assert report.child_addresses == (
        "avui://app/com.example.view-switch/view/settings/widget/settings-root",
    )

    restored = host.commands.invoke("view.previous", None, CommandContext())
    assert restored.status is CommandStatus.COMPLETED
    assert host.view.id == "main"
    assert host.focus.focused is main_second
    assert host.focus.scope_depth == 2
    assert [root.identifier for root in host.tree.base_roots] == ["main-root"]
    host.close()

    loaded = load_fully_validated_app(config)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    selected_second = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config,
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            view_id="settings",
        ),
        HeadlessBackend(HeadlessConfig(Size(80, 20))),
    )
    selected_second.start()
    assert selected_second.view.id == "settings"
    assert [root.identifier for root in selected_second.tree.base_roots] == [
        "settings-root"
    ]
    assert selected_second.focus.focused is selected_second.tree.find("settings-button")
    selected_second.close()


def test_managed_suspension_pauses_and_restores_declarative_host() -> None:
    loaded = load_fully_validated_app(EXAMPLES / "hello.yaml")
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    hosts: list[DeclarativeRuntimeHost] = []
    activity_observations: list[str] = []

    def activity() -> None:
        host = hosts[0]
        activity_observations.append(host.application.state.value)
        assert host.application.state is AppState.SUSPENDED
        assert host.focus.scope_depth == 0
        assert not host.backend.initialized  # type: ignore[attr-defined]
        assert getattr(host.tree.find("title"), "_suspended") is True
        host.backend.resize(Size(92, 26))  # type: ignore[attr-defined]

    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        EXAMPLES / "hello.yaml",
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            suspension_activity=activity,
        ),
        HeadlessBackend(HeadlessConfig(Size(80, 20))),
    )
    hosts.append(host)
    host.start()
    assert host.focus.scope_depth == 1
    assert host.focus.focused is host.tree.find("quit")
    assert getattr(host.tree.find("title"), "_suspended") is False

    result = host.commands.invoke("app.suspend", None, CommandContext())
    assert result.status is CommandStatus.COMPLETED
    assert activity_observations == ["SUSPENDED"]
    assert host.application.state is AppState.RUNNING
    assert host.focus.scope_depth == 1
    assert host.focus.focused is host.tree.find("quit")
    assert getattr(host.tree.find("title"), "_suspended") is False
    assert host.session.capabilities is not None
    assert host.session.capabilities.size == Size(92, 26)
    assert host.pipeline.viewport == Size(92, 26)
    assert host.backend.current_title == "AVUI Hello"  # type: ignore[attr-defined]
    host.close()


def test_windows_default_suspension_launches_comspec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launches: list[tuple[list[str], bool]] = []

    def run(command: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        launches.append((command, check))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(runtime_host_module.os, "name", "nt")
    monkeypatch.setenv("COMSPEC", r"C:\\Windows\\System32\\cmd.exe")
    monkeypatch.setattr(subprocess, "run", run)
    runtime_host_module._default_suspension_activity()
    assert launches == [([r"C:\\Windows\\System32\\cmd.exe"], False)]


def test_injected_widget_services_and_managed_composer_editor(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "composer.yaml"
    config_path.write_text(
        """\
schema: avui.app/v1
application:
  name: Managed editor
  id: com.example.managed-editor
  profile: agent-repl
views:
  main:
    focus: composer
    children:
      - {type: agent-composer, id: composer}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    validators = TextValidatorRegistry()
    clipboard = MemoryClipboard()
    item_renderers = ItemRendererRegistry()
    canvas_renderers = CanvasRendererRegistry()
    completions = AgentCompletionRegistry()
    templates = PromptTemplateRegistry()
    widget_registry = core_widget_registry()
    provider_registry = core_provider_registry()
    channel_hub = ChannelHub()
    warnings: list[str] = []
    warning_sink = warnings.append
    provider_services = RuntimeProviderServices(
        registry=provider_registry,
        factories=ProviderFactoryServices(
            channel_hub=channel_hub,
            shell_warning=warning_sink,
        ),
    )
    session_config = RuntimeSessionConfig(
        max_backend_events_per_cycle=1,
        max_idle_wait_ms=0,
        suspend_frame_policy=SuspendFramePolicy.CLEAR,
    )
    hosts: list[DeclarativeRuntimeHost] = []
    edited_drafts: list[str] = []

    def edit(draft: str) -> str:
        host = hosts[0]
        assert host.application.state is AppState.SUSPENDED
        assert host.focus.scope_depth == 0
        assert not host.backend.initialized  # type: ignore[attr-defined]
        assert not host.backend.plain_text().strip()  # type: ignore[attr-defined]
        edited_drafts.append(draft)
        return f"{draft}\nreviewed"

    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config_path,
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            persistence_enabled=False,
            session=session_config,
            widget_registry=widget_registry,
            provider_services=provider_services,
            text_validator_registry=validators,
            clipboard_service=clipboard,
            item_renderer_registry=item_renderers,
            canvas_renderer_registry=canvas_renderers,
            agent_completion_registry=completions,
            prompt_template_registry=templates,
            composer_editor_activity=edit,
        ),
        HeadlessBackend(HeadlessConfig(Size(80, 20))),
    )
    hosts.append(host)
    assert host.widget_registry is widget_registry
    assert host.provider_services.registry is provider_registry
    assert host.provider_services.factories.channel_hub is channel_hub
    assert host.provider_services.factories.tag_types is host.tags.types
    assert host.provider_services.factories.shell_warning is warning_sink
    assert host.session.config is session_config
    assert host.tree.text_validator_registry is validators
    assert host.tree.clipboard_service is clipboard
    assert host.tree.item_renderer_registry is item_renderers
    assert host.tree.canvas_renderer_registry is canvas_renderers
    assert host.tree.agent_completion_registry is completions
    assert host.tree.prompt_template_registry is templates
    assert host.tree.composer_external_editor is host.composer_external_editor

    host.start()
    composer = host.tree.find("composer")
    assert isinstance(composer, AgentComposer)
    composer.set_text("draft")
    result = host.commands.invoke(
        "composer.external_editor",
        None,
        CommandContext(target=composer),
    )
    assert result.status is CommandStatus.COMPLETED
    assert edited_drafts == ["draft"]
    assert composer.value == "draft\nreviewed"
    assert composer.paste_region is not None
    assert host.application.state is AppState.RUNNING
    assert host.focus.focused is composer
    host.close()


def test_external_theme_reload_preserves_recovers_and_stops(
    tmp_path: Path,
) -> None:
    theme_path = tmp_path / "live-theme.yaml"
    theme_path.write_text(runtime_theme_source("initial", 1), encoding="utf-8")
    config_path = tmp_path / "themed-app.yaml"
    config_path.write_text(
        """\
schema: avui.app/v1
application:
  name: Themed application
  id: com.example.themed
  profile: core
themes:
  - {name: live, path: live-theme.yaml}
views:
  main:
    children:
      - {type: label, id: root, text: Theme reload}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    backend = HeadlessBackend(HeadlessConfig(Size(80, 20)))
    executor = ThreadExecutor(1, 1)
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        config_path,
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            theme="live",
            theme_poll_interval_ms=60_000,
            theme_executor=executor,
        ),
        backend,
    )
    assert not backend.initialized
    assert host.theme_path == theme_path
    assert host.style_engine.theme.name == "initial"
    assert host.style_engine.theme.requested_glyph_set.value == "ascii"
    assert host.theme_watcher is not None and not host.theme_watcher.running

    host.start()
    assert host.theme_watcher.running
    initial_frames = host.pipeline.frames_committed

    theme_path.write_text(
        "schema: wrong/v1\nname: invalid\nversion: 1\n",
        encoding="utf-8",
    )
    host.theme_watcher.poll_now()
    wait_for_executor(executor, 1)
    host.session.run_cycle()
    assert host.application.state is AppState.RUNNING
    assert host.style_engine.theme.name == "initial"
    assert host.style_engine.theme_epoch == 0
    assert any("AVC-THEME-STRUCTURE" in message for message in host.diagnostics)

    theme_path.write_text(runtime_theme_source("recovered", 2), encoding="utf-8")
    host.theme_watcher.poll_now()
    wait_for_executor(executor, 2)
    host.session.run_cycle()
    assert host.style_engine.theme.name == "recovered"
    assert host.style_engine.theme.requested_glyph_set.value == "ascii"
    assert host.style_engine.theme_epoch == 1
    assert host.pipeline.frames_committed >= initial_frames
    assert host.theme_watcher.counters.reloads_applied == 1
    assert host.theme_watcher.counters.reload_failures == 1

    result = host.commands.invoke("app.quit", None, CommandContext())
    assert result.status is CommandStatus.COMPLETED
    host.session.run_cycle()
    assert not host.theme_watcher.running
    host.close()
    assert not executor.stopping
    executor.shutdown()


def test_missing_initial_external_theme_fails_before_backend_acquisition(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "app.yaml"
    config_path.write_text(
        """\
schema: avui.app/v1
application: {name: Missing theme, id: com.example.missing-theme, profile: core}
views:
  main:
    children:
      - {type: label, id: root, text: Missing theme}
""",
        encoding="utf-8",
    )
    loaded = load_fully_validated_app(config_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    backend = HeadlessBackend(HeadlessConfig(Size(80, 20)))
    with pytest.raises(RuntimeHostError) as captured:
        DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            config_path,
            RuntimeHostConfig(theme=str(tmp_path / "missing-theme.yaml")),
            backend,
        )
    assert captured.value.environment_error
    assert not backend.initialized


def test_print_above_command_emits_through_host_sinks() -> None:
    loaded = load_fully_validated_app(EXAMPLES / "hello.yaml")
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None

    written: list[str] = []
    failures: list[AvuiError] = []
    hosts: list[DeclarativeRuntimeHost] = []

    def activity() -> None:
        host = hosts[0]
        emitted = host.commands.invoke(
            "app.print_above", {"text": "agent says hello"}, CommandContext()
        )
        assert emitted.status is CommandStatus.COMPLETED

    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        EXAMPLES / "hello.yaml",
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            session=RuntimeSessionConfig(
                print_above_sink=written.append,
                print_above_failure_sink=failures.append,
            ),
            suspension_activity=activity,
        ),
        HeadlessBackend(HeadlessConfig(Size(80, 20))),
    )
    hosts.append(host)
    host.start()
    assert host.application.state is AppState.RUNNING

    # Outside a managed suspension the command fails structured, performs
    # zero terminal writes, and reports exactly one failure (AVUI-CMD-007).
    denied = host.commands.invoke(
        "app.print_above", {"text": "orphan line"}, CommandContext()
    )
    assert denied.status is CommandStatus.FAILED
    assert written == []
    assert len(failures) == 1
    assert failures[0].code == "runtime.print_above.wrong_context"
    assert any(
        diagnostic.startswith("print-above failure runtime.print_above.wrong_context")
        for diagnostic in host.diagnostics
    )

    # Inside the managed suspension the line reaches the injected sink.
    resumed = host.commands.invoke("app.suspend", None, CommandContext())
    assert resumed.status is CommandStatus.COMPLETED
    assert written == ["agent says hello"]
    assert len(failures) == 1
    assert host.application.state is AppState.RUNNING
    host.close()
