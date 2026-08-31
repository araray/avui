"""End-to-end Python declarative runtime host tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import subprocess

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandContext, CommandStatus, KeyContext
from avui.config import (
    DeclarativeRuntimeHost,
    RuntimeHostConfig,
    RuntimeProviderServices,
    core_provider_registry,
    core_widget_registry,
    load_fully_validated_app,
)
from avui.core import Size
from avui.data import ProviderFactoryServices
from avui.events import ChannelHub
from avui.input import make_chord
from avui.runtime import (
    AppState,
    Event,
    InterruptPolicyConfig,
    RuntimeSessionConfig,
    ScopeKind,
    SuspendFramePolicy,
)
from avui.widget import ConfirmationRequest, ItemRendererRegistry, TextValidatorRegistry
from avui.widgets import (
    AgentCompletionRegistry,
    AgentComposer,
    CanvasRendererRegistry,
    Dialog,
    PromptTemplateRegistry,
)
import avui.config.runtime_host as runtime_host_module


EXAMPLES = Path(__file__).parents[2] / "examples"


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
        ),
        HeadlessBackend(HeadlessConfig(Size(100, 30))),
    )


def invoke_outcome(host: DeclarativeRuntimeHost, command: str) -> str:
    result = host.commands.invoke(command, None, CommandContext())
    assert result.status is CommandStatus.COMPLETED
    assert isinstance(result.value, dict)
    outcome = result.value.get("outcome")
    assert isinstance(outcome, str)
    return outcome


def test_starts_and_paints_every_example_without_activating_commands() -> None:
    for path in sorted(EXAMPLES.glob("**/*.yaml")):
        host = host_at(path, activate_providers=False)
        host.start()
        assert host.running
        assert host.pipeline.frames_committed == 1
        assert host.backend.plain_text().strip()  # type: ignore[attr-defined]
        host.close()
        assert host.application.state is AppState.TERMINATED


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

    host.close()
    assert host.backend.shutdown_called  # type: ignore[attr-defined]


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
    assert [
        (event.payload["from"], event.payload["to"])
        for event in lifecycle
    ] == [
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
    host.close()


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
    assert (
        invoke_outcome(confirming, "app.interrupt")
        == "confirmation-requested"
    )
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
    assert (
        invoke_outcome(host, "app.force_quit_confirmation")
        == "shutdown-requested"
    )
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
        RuntimeHostConfig(activate_providers=False, force_ascii=True),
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
            interrupt_policy=InterruptPolicyConfig(enabled=True),
        ),
        HeadlessBackend(HeadlessConfig(Size(80, 20))),
    )
    assert overridden.interrupts.config.enabled is True
    overridden.close()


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


def test_windows_default_suspension_launches_comspec(monkeypatch: pytest.MonkeyPatch) -> None:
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
