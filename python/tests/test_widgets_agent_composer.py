"""Bounded agent composer editing, adapters, and lifecycle contracts."""

from __future__ import annotations

from dataclasses import dataclass
import gc
import json
import os
from pathlib import Path
from typing import Any
import weakref

import pytest

from avui import ArgumentError
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandContext, CommandRegistry, CommandStatus
from avui.core import Lifecycle, Rect, Size
from avui.data import TransformPlacement, TransformRegistry, TransformResult
from avui.events import EventRouter
from avui.render import FramePipeline, Paintable, Painter
from avui.runtime import (
    AppState,
    Application,
    EventEmitter,
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    RuntimeSession,
    Scheduler,
    VirtualClock,
    lane_capacity,
)
from avui.widget import WidgetConfig, WidgetRegistry, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentCompletionCandidate,
    AgentCompletionRegistration,
    AgentCompletionRegistry,
    AgentCompletionRequest,
    AgentCompletionResult,
    AgentComposer,
    AgentComposerConfig,
    CallbackComposerExternalEditor,
    ComposerExternalEditorService,
    ManagedComposerExternalEditor,
    PromptTemplateAsset,
    PromptTemplateRegistry,
    TextLocation,
    register_agent_profile_widgets,
)


class _TextRoot(Paintable):
    def __init__(self) -> None:
        self.rect = Rect()

    def measure(self, available: Size) -> Size:
        return available

    def arrange(self, final_rect: Rect) -> None:
        self.rect = final_rect

    def paint(self, painter: Painter) -> None:
        painter.write_text(self.rect.origin, "composer session")


@dataclass(slots=True)
class ComposerHarness:
    clock: VirtualClock
    queue: RuntimeQueue
    scheduler: Scheduler
    commands: CommandRegistry
    router: EventRouter
    tree: WidgetTree
    diagnostics: list[str]

    def mount(
        self,
        config: AgentComposerConfig | None = None,
    ) -> AgentComposer:
        composer = AgentComposer(WidgetConfig("composer"), config)
        self.tree.mount_root(composer)
        self.queue.drain()
        return composer


def composer_harness(
    *,
    completions: AgentCompletionRegistry | None = None,
    templates: PromptTemplateRegistry | None = None,
    editor: ComposerExternalEditorService | None = None,
    transforms: TransformRegistry | None = None,
) -> ComposerHarness:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "composer-test")
    commands = CommandRegistry(emitter)
    router = EventRouter(emitter, commands)
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            transform_registry=transforms,
            command_registry=commands,
            router=router,
            diagnostic_sink=diagnostics.append,
            agent_completion_registry=completions,
            prompt_template_registry=templates,
            composer_external_editor=editor,
        )
    )
    return ComposerHarness(clock, queue, scheduler, commands, router, tree, diagnostics)


def test_config_template_and_completion_registries_are_bounded_plain_data() -> None:
    with pytest.raises(ArgumentError, match="paste") as config_failure:
        AgentComposerConfig(max_paste_bytes=1 << 20)
    assert config_failure.value.context == {
        "maximum": (1 << 20) - 1,
        "minimum": 1,
        "parameter": "max_paste_bytes",
        "source": "avui.widgets.AgentComposerConfig",
    }
    with pytest.raises(ValueError, match="stable name"):
        PromptTemplateAsset("bad name", "text")

    templates = PromptTemplateRegistry()
    templates.add(
        PromptTemplateAsset(
            "review.diff",
            "Review {{path}} with severity {{severity}}.",
            ("path", "severity"),
        )
    )
    assert templates.names == ("review.diff",)
    assert (
        templates.expand("review.diff", {"path": "src/main.cpp", "severity": 2})
        == "Review src/main.cpp with severity 2."
    )
    with pytest.raises(ValueError, match="missing"):
        templates.expand("review.diff", {"path": "src/main.cpp"})

    completions = AgentCompletionRegistry()
    registration = AgentCompletionRegistration(
        "local.words", "local", lambda _request, _sink: None
    )
    completions.add(registration)
    assert completions.lookup("local.words") is registration
    with pytest.raises(ValueError, match="duplicate"):
        completions.add(registration)


def test_composer_plain_data_and_registry_arguments_fail_structurally() -> None:
    with pytest.raises(ArgumentError) as candidate_failure:
        AgentCompletionCandidate("ok", detail="x" * ((4 << 10) + 1))
    assert candidate_failure.value.context == {
        "maximum_bytes": 4 << 10,
        "parameter": "detail",
        "source": "avui.widgets.AgentCompletionCandidate",
    }

    with pytest.raises(ArgumentError) as request_failure:
        AgentCompletionRequest(1, "draft", object())  # type: ignore[arg-type]
    assert request_failure.value.context == {
        "parameter": "cursor",
        "source": "avui.widgets.AgentCompletionRequest",
    }

    with pytest.raises(ArgumentError) as result_failure:
        AgentCompletionResult(True, [])  # type: ignore[arg-type]
    assert result_failure.value.context == {
        "maximum_items": 1_000,
        "parameter": "candidates",
        "source": "avui.widgets.AgentCompletionResult",
    }

    templates = PromptTemplateRegistry()
    completions = AgentCompletionRegistry()
    with pytest.raises(ArgumentError) as template_remove:
        templates.remove([])  # type: ignore[arg-type]
    assert template_remove.value.context == {
        "parameter": "name",
        "source": "avui.widgets.PromptTemplateRegistry.remove",
    }
    with pytest.raises(ArgumentError) as completion_remove:
        completions.remove([])  # type: ignore[arg-type]
    assert completion_remove.value.context == {
        "parameter": "name",
        "source": "avui.widgets.AgentCompletionRegistry.remove",
    }


def test_history_import_is_validated_atomically_and_paste_metadata_is_typed() -> None:
    composer = AgentComposer(WidgetConfig("composer-errors"))
    composer.import_history(["existing"])

    with pytest.raises(ArgumentError) as history_failure:
        composer.import_history(["would-have-been-added", object()])  # type: ignore[list-item]
    assert history_failure.value.context == {
        "address": "avui://app/avui/view/main/widget/composer-errors",
        "index": 1,
        "parameter": "entries[1]",
        "source": "avui.widgets.agent_composer.AgentComposer.import_history",
    }
    assert composer.history == ("existing",)

    with pytest.raises(ArgumentError) as paste_failure:
        composer.paste("safe", source_bytes=-1)
    assert paste_failure.value.context == {
        "address": "avui://app/avui/view/main/widget/composer-errors",
        "parameter": "source_bytes",
        "source": "avui.widgets.agent_composer.AgentComposer.paste",
    }
    assert composer.value == "" and composer.paste_region is None


def test_external_editor_contract_failures_are_structured() -> None:
    with pytest.raises(ArgumentError) as callback_failure:
        CallbackComposerExternalEditor(object())  # type: ignore[arg-type]
    assert callback_failure.value.context == {
        "parameter": "callback",
        "source": "avui.widgets.CallbackComposerExternalEditor",
    }

    editor = CallbackComposerExternalEditor(lambda _draft: object())  # type: ignore[arg-type,return-value]
    with pytest.raises(ArgumentError) as return_failure:
        editor.edit("draft")
    assert return_failure.value.context == {
        "parameter": "callback.return",
        "source": "avui.widgets.CallbackComposerExternalEditor.edit",
    }


def test_hostile_adapter_failures_are_bounded_without_str_cascades() -> None:
    class HostileFailure(Exception):
        def __str__(self) -> str:
            raise AssertionError("diagnostic conversion failed")

    completions = AgentCompletionRegistry()

    def fail_completion(_request: Any, _sink: Any) -> None:
        raise HostileFailure()

    completions.add(
        AgentCompletionRegistration("hostile.complete", "test", fail_completion)
    )
    harness = composer_harness(completions=completions)
    composer = harness.mount(AgentComposerConfig(completion_adapter="hostile.complete"))
    assert not composer.request_completion()
    assert not composer.completion_pending
    assert any(
        "external callback failed: internal" in item for item in harness.diagnostics
    )

    def fail_submission(_draft: str, _done: Any) -> None:
        raise HostileFailure()

    composer.set_submission_handler(fail_submission)
    composer.insert("draft")
    assert not composer.submit()
    assert not composer.submission_pending and composer.value == "draft"
    assert any(
        "external callback failed: internal" in item for item in harness.diagnostics
    )


def test_multiline_grapheme_undo_redo_and_bounded_history_recall() -> None:
    composer = AgentComposer(
        WidgetConfig("composer"),
        AgentComposerConfig(history_capacity=2, undo_capacity=3),
    )
    assert composer.insert("a\u0301\n🙂")
    assert composer.undo() and composer.value == ""
    assert composer.redo() and composer.value == "a\u0301\n🙂"
    assert composer.submit()
    assert composer.insert("second") and composer.submit()
    assert composer.insert("third") and composer.submit()
    assert composer.history == ("second", "third")

    composer.insert("scratch")
    assert composer.history_previous() and composer.value == "third"
    assert composer.history_previous() and composer.value == "second"
    assert not composer.history_previous()
    assert composer.history_next() and composer.value == "third"
    assert composer.history_next() and composer.value == "scratch"
    assert not composer.history_next()

    restored = AgentComposer(
        WidgetConfig("restored"),
        AgentComposerConfig(history_capacity=2, undo_capacity=3),
    )
    restored.restore_persistence_field(
        "history", composer.capture_persistence_field("history")
    )
    restored.restore_persistence_field(
        "draft", composer.capture_persistence_field("draft")
    )
    assert restored.persist_history
    assert not restored.persist_draft
    assert restored.history == composer.history
    assert restored.value == "scratch"
    assert restored.draft_restored
    restored.restore_persistence_field("draft", None)
    assert restored.value == ""
    assert not restored.draft_restored


# Covers AVUI-AGT-007: bracketed paste passes the strict composer
# sanitizer, inserts one atomic marked region, rejects oversize, and
# never submits.
def test_paste_is_atomic_sanitized_marked_never_submitted_and_rejects_oversize() -> (
    None
):
    composer = AgentComposer(
        WidgetConfig("composer"), AgentComposerConfig(max_paste_bytes=64)
    )
    assert composer.paste(
        "\x1b[31mred\x00\tline\nnext",
        bracketed=True,
    )
    # Tabs survive the paste sanitizer and are then expanded by TextBuffer's
    # normal display-text normalization at the active tab stop.
    assert composer.value == "red     line\nnext"
    assert composer.history == ()
    assert composer.undo_depth == 1
    assert composer.paste_region is not None and composer.paste_region.bracketed
    assert composer.stripped_paste_codepoints >= 2
    assert composer.undo() and composer.value == ""

    assert not composer.paste("x" * 65)
    assert not composer.paste("ok", transport_truncated=True, source_bytes=2)
    assert composer.rejected_pastes == 2
    assert composer.value == ""


def test_registered_completion_is_async_bounded_cancellable_and_degrades_on_timeout() -> (
    None
):
    requests: list[Any] = []
    cancelled = 0
    completions = AgentCompletionRegistry()

    def complete(request: Any, sink: Any) -> None:
        requests.append(request)
        sink(
            AgentCompletionResult.success(
                [
                    AgentCompletionCandidate("alpha", "Alpha"),
                    AgentCompletionCandidate("beta", "Beta"),
                    AgentCompletionCandidate("gamma", "Gamma"),
                ]
            )
        )
        return None

    def stall(request: Any, _sink: Any) -> Any:
        requests.append(request)

        def cancel() -> None:
            nonlocal cancelled
            cancelled += 1

        return cancel

    def once(_request: Any, sink: Any) -> None:
        assert completions.remove("local.once")
        sink(AgentCompletionResult.success([AgentCompletionCandidate("once", "Once")]))
        return None

    completions.add(AgentCompletionRegistration("local.complete", "local", complete))
    completions.add(AgentCompletionRegistration("local.stall", "local", stall))
    completions.add(AgentCompletionRegistration("local.once", "local", once))
    harness = composer_harness(completions=completions)
    composer = harness.mount(
        AgentComposerConfig(
            completion_adapter="local.complete", completion_candidates=2
        )
    )
    composer.insert("al")
    assert composer.request_completion() and composer.completion_pending
    assert requests[-1].text == "al" and requests[-1].candidate_limit == 2
    harness.queue.drain()
    assert not composer.completion_pending
    assert [item.insert_text for item in composer.completion_candidates] == [
        "alpha",
        "beta",
    ]
    assert composer.apply_completion(1) and composer.value == "albeta"

    assert composer.properties.assign_config("completion_adapter", "local.once")
    assert composer.request_completion()
    harness.queue.drain()
    assert [item.insert_text for item in composer.completion_candidates] == ["once"]

    assert composer.properties.assign_config("completion_adapter", "local.stall")
    assert composer.properties.assign_config("completion_budget_ms", 10)
    assert composer.request_completion()
    composer.insert("!")
    assert not composer.completion_pending and cancelled == 1
    assert composer.request_completion()
    harness.clock.advance_ms(10)
    harness.scheduler.run_due()
    harness.queue.drain()
    assert not composer.completion_pending and cancelled == 2
    assert any("request timed out" in message for message in harness.diagnostics)


def test_registered_highlighting_templates_and_managed_external_editor_remain_editable() -> (
    None
):
    transforms = TransformRegistry()
    transforms.add(
        "prompt.highlights",
        lambda value, _args: TransformResult.success(
            [{"name": "warning", "needle": "TODO", "case_sensitive": True}]
            if "TODO" in value["text"]
            else []
        ),
    )
    transforms.add(
        "prompt.worker",
        lambda value, _args: TransformResult.success(value),
        placement=TransformPlacement.MANAGED_WORKER,
    )
    templates = PromptTemplateRegistry()
    templates.add(PromptTemplateAsset("fix.todo", "Fix {{item}}", ("item",)))
    editor = CallbackComposerExternalEditor(lambda draft: draft + "\n\x1b[31mTODO\x00")
    harness = composer_harness(
        templates=templates, editor=editor, transforms=transforms
    )
    composer = harness.mount(
        AgentComposerConfig(highlight_transform="prompt.highlights")
    )
    assert composer.expand_template("fix.todo", {"item": "tests"})
    assert composer.insert("!") and composer.value == "Fix tests!"
    assert composer.open_external_editor()
    assert composer.value == "Fix tests!\nTODO"
    assert composer.paste_region is not None
    assert [rule.name for rule in composer.highlights] == ["warning"]

    assert composer.properties.assign_config("highlight_transform", "prompt.worker")
    assert composer.insert("?")
    assert composer.highlights == ()
    assert any("managed-worker" in message for message in harness.diagnostics)


def test_callback_external_editor_close_is_terminal_with_snapshot_delivery() -> None:
    editor: CallbackComposerExternalEditor

    def edit(draft: str) -> str:
        editor.close()
        return f"{draft}!"

    editor = CallbackComposerExternalEditor(edit)
    assert not editor.closed
    assert editor.edit("draft") == "draft!"
    assert editor.closed
    with pytest.raises(RuntimeError, match="editor is closed"):
        editor.edit("late")
    editor.close()
    assert editor.closed


def test_commands_and_builtin_registration_attach_and_detach_exactly_once() -> None:
    templates = PromptTemplateRegistry()
    templates.add(PromptTemplateAsset("hello", "Hello"))
    harness = composer_harness(templates=templates)
    composer = harness.mount()
    context = CommandContext(target=composer)
    assert harness.commands.is_registered("composer.submit")
    result = harness.commands.invoke(
        "composer.template.expand", {"name": "hello"}, context
    )
    assert result.status is CommandStatus.COMPLETED and composer.value == "Hello"
    assert (
        harness.commands.invoke("composer.submit", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert composer.history == ("Hello",)

    assert harness.tree.unmount("composer") is composer
    harness.queue.drain()
    assert (
        harness.commands.invoke("composer.undo", {}, context).status
        is CommandStatus.DISABLED
    )
    assert harness.tree.dispose(composer)

    registry = WidgetRegistry()
    assert register_agent_profile_widgets(registry).ok
    metadata = registry.lookup("agent-composer")
    assert metadata is not None and metadata.focusable
    assert isinstance(
        registry.create("agent-composer", WidgetConfig("created")), AgentComposer
    )


def test_shutdown_exhausts_composer_and_inherited_text_area_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    completion_done: Any = None
    submission_done: Any = None
    completions = AgentCompletionRegistry()

    def complete(_request: Any, sink: Any) -> Any:
        nonlocal completion_done
        completion_done = sink

        def cancel() -> None:
            calls.append("completion:cancel")
            raise OSError("completion cancellation failed")

        return cancel

    completions.add(AgentCompletionRegistration("local.stall", "local", complete))
    harness = composer_harness(completions=completions)
    composer = harness.mount(
        AgentComposerConfig(
            completion_adapter="local.stall",
            completion_budget_ms=50,
            submission_timeout_ms=75,
        )
    )

    def submit(_draft: str, done: Any) -> Any:
        nonlocal submission_done
        submission_done = done

        def cancel() -> None:
            calls.append("submission:cancel")
            raise AssertionError("submission cancellation failed")

        return cancel

    composer.set_submission_handler(submit)
    assert composer.insert("pending draft")
    assert composer.request_completion() and composer.completion_pending
    assert composer.submit() and composer.submission_pending
    completion_timer = composer._completion_timer
    submission_timer = composer._submission_timer
    composer_handlers = tuple(composer._composer_command_handlers)
    text_handlers = tuple(composer._command_handlers)
    router_handlers = tuple(composer._router_handlers)
    assert completion_timer and submission_timer
    assert composer_handlers and text_handlers and router_handlers
    cancel_timer = harness.scheduler.cancel
    remove_command = harness.commands.remove_handler
    remove_router = harness.router.remove_handler

    def hostile_timer(identifier: int) -> bool:
        calls.append(f"timer:{identifier}")
        cancel_timer(identifier)
        raise RuntimeError(f"timer {identifier} cleanup failed")

    def hostile_command(identifier: int) -> bool:
        calls.append(f"command:{identifier}")
        remove_command(identifier)
        raise ValueError(f"command {identifier} cleanup failed")

    def hostile_router(identifier: int) -> bool:
        calls.append(f"router:{identifier}")
        remove_router(identifier)
        raise LookupError(f"router {identifier} cleanup failed")

    monkeypatch.setattr(harness.scheduler, "cancel", hostile_timer)
    monkeypatch.setattr(harness.commands, "remove_handler", hostile_command)
    monkeypatch.setattr(harness.router, "remove_handler", hostile_router)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        harness.tree.shutdown_unmount_all()

    assert calls == [
        f"timer:{completion_timer}",
        "completion:cancel",
        f"timer:{submission_timer}",
        "submission:cancel",
        *(f"command:{identifier}" for identifier in composer_handlers),
        *(f"command:{identifier}" for identifier in text_handlers),
        *(f"router:{identifier}" for identifier in router_handlers),
    ]
    assert harness.scheduler._timers == {}
    assert harness.commands._handlers == []
    assert harness.router._handlers == []
    assert composer._completion_timer == 0
    assert composer._completion_cancel is None
    assert composer._pending_completion_id is None
    assert composer.completion_candidates == ()
    assert composer._submission_timer == 0
    assert composer._submission_cancel is None
    assert not composer._submission_pending
    assert composer._pending_submission_id == 0
    assert composer._pending_submission_draft == ""
    assert composer._submission_handler is None
    assert composer._composer_command_handlers == []
    assert composer._composer_commands is None
    assert composer._completions is None
    assert composer._templates is None
    assert composer._editor is None
    assert composer._scheduler is None
    assert composer._command_handlers == []
    assert composer._router_handlers == []
    assert composer._commands is None
    assert composer._router is None
    assert composer._clipboard is None
    assert composer._buffer_observer == 0
    assert composer.buffer._observers == []
    assert composer.lifecycle is Lifecycle.DISPOSED

    completion_done(
        AgentCompletionResult.success([AgentCompletionCandidate("late", "Late")])
    )
    submission_done(True, "")
    harness.queue.drain()
    assert composer.completion_candidates == ()
    assert composer.history == ()
    assert composer.value == "pending draft"


def test_inline_submission_retires_the_draft_before_the_next_input() -> None:
    harness = composer_harness()
    composer = harness.mount()

    def submit(_draft: str, done: Any) -> None:
        done(True, "")

    composer.set_submission_handler(submit)
    assert composer.insert("/tower status") and composer.submit()
    assert not composer.submission_pending and composer.value == ""
    assert composer.insert("/tower teardown") and composer.submit()
    assert composer.history == ("/tower status", "/tower teardown")
    assert composer.value == ""


def test_async_submission_keeps_the_exact_submitted_snapshot_and_never_loses_new_edits() -> (
    None
):
    harness = composer_harness()
    composer = harness.mount()
    completions: list[Any] = []
    cancelled = 0

    def submit(_draft: str, done: Any) -> Any:
        completions.append(done)

        def cancel() -> None:
            nonlocal cancelled
            cancelled += 1

        return cancel

    composer.set_submission_handler(submit)
    composer.insert("first")
    assert composer.submit() and composer.submission_pending
    composer.insert(" plus-new-edit")
    completions[-1](True, "")
    harness.queue.drain()
    assert composer.history == ("first",)
    assert composer.value == "first plus-new-edit"

    assert composer.submit() and composer.submission_pending
    assert composer.cancel_or_clear()
    assert not composer.submission_pending and cancelled == 1
    assert composer.value == "first plus-new-edit"


def test_submission_handler_may_replace_itself_during_delivery() -> None:
    harness = composer_harness()
    composer = harness.mount()
    calls = 0

    def submit(_draft: str, _done: Any) -> None:
        nonlocal calls
        calls += 1
        composer.set_submission_handler(None)

    composer.set_submission_handler(submit)
    assert composer.insert("draft")
    assert composer.submit()
    assert calls == 1 and composer.submission_pending
    assert composer.cancel_or_clear()
    assert not composer.submission_pending and composer.value == "draft"


def test_evicted_submission_completion_times_out_without_losing_the_draft() -> None:
    harness = composer_harness()
    composer = harness.mount(AgentComposerConfig(submission_timeout_ms=25))
    completion: Any = None
    cancelled = 0

    def submit(_draft: str, done: Any) -> Any:
        nonlocal completion
        completion = done

        def cancel() -> None:
            nonlocal cancelled
            cancelled += 1

        return cancel

    composer.set_submission_handler(submit)
    composer.insert("keep this draft")
    assert composer.submit() and completion is not None
    completion(True, "")
    for index in range(lane_capacity(Lane.PROVIDER)):
        assert (
            harness.queue.post(
                Message(
                    Lane.PROVIDER,
                    lambda: None,
                    coalesce_key=f"evict-composer-submission:{index}",
                )
            )
            is not PostResult.REJECTED
        )

    harness.clock.advance_ms(25)
    harness.scheduler.run_due()
    harness.queue.drain()

    assert not composer.submission_pending and cancelled == 1
    assert composer.history == () and composer.value == "keep this draft"
    state = composer.inspect()["agent_composer"]
    assert state["submission_timeouts"] == 1
    assert state["dropped_submission_results"] == 0
    assert any("submission timed out" in message for message in harness.diagnostics)


# Covers AVUI-AGT-008: the external editor runs through managed
# suspension with capability/resize rediscovery and full frame repair,
# and its re-read passes the same strict paste sanitizer.
def test_managed_python_editor_adapter_releases_and_fully_repairs_runtime_session() -> (
    None
):
    clock = VirtualClock()
    application = Application("composer-managed-editor", clock)
    backend = HeadlessBackend(HeadlessConfig(Size(20, 5), backend_version="test"))
    pipeline = FramePipeline(backend, clock)
    pipeline.mount("root", _TextRoot())
    session = RuntimeSession(application, backend, pipeline)
    session.start()
    activity_called = False

    def edit(draft: str) -> str:
        nonlocal activity_called
        activity_called = True
        assert application.state is AppState.SUSPENDED
        assert application.queue.runtime_suspended
        assert not backend.initialized
        backend.resize(Size(24, 6))
        return draft + "\nmanaged"

    editor = ManagedComposerExternalEditor(session, edit)
    harness = composer_harness(editor=editor)
    composer = harness.mount()
    composer.insert("draft")
    assert composer.open_external_editor()
    assert activity_called and composer.value == "draft\nmanaged"
    assert application.state is AppState.RUNNING and backend.initialized
    assert session.capabilities is not None
    assert session.capabilities.size == Size(24, 6)
    assert pipeline.viewport == Size(24, 6)
    assert backend.commits_succeeded == 2

    assert session.request_shutdown("done") is PostResult.ACCEPTED
    session.run_cycle()
    session.close()


def test_managed_editor_close_releases_session_and_callback_owner() -> None:
    clock = VirtualClock()
    application = Application("composer-managed-editor-close", clock)
    backend = HeadlessBackend(HeadlessConfig(Size(20, 5), backend_version="test"))
    pipeline = FramePipeline(backend, clock)
    pipeline.mount("root", _TextRoot())
    session = RuntimeSession(application, backend, pipeline)

    class EditorOwner:
        def edit(self, draft: str) -> str:
            return draft + " edited"

    owner = EditorOwner()
    owner_ref = weakref.ref(owner)
    session_ref = weakref.ref(session)
    editor = ManagedComposerExternalEditor(session, owner.edit)
    assert not editor.closed

    session.close()
    editor.close()
    assert editor.closed
    assert editor._session is None
    assert editor._callback is None
    editor.close()
    with pytest.raises(RuntimeError, match="external editor is closed"):
        editor.edit("late")

    del owner, session
    gc.collect()
    assert owner_ref() is None
    assert session_ref() is None


MENTION_CANDIDATES = (
    AgentCompletionCandidate("@[ada:p-7f3a] ", "Ada", "persona p-7f3a"),
    AgentCompletionCandidate("@[grace:p-9c21] ", "Grace (review)", "persona p-9c21"),
    AgentCompletionCandidate("@[tools.lint:p-0042] ", "lint tool", "tool p-0042"),
)

MENTION_GOLDEN = (
    Path(__file__).resolve().parents[2]
    / "tests/golden/composer-mention/mention_transcript.jsonl"
)


def _canonical(record: dict[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def drive_mention_transcript() -> list[str]:
    """Replay the mention-by-ID flow (AVUI-WID-069) against the current
    AgentCompletionRegistry path and return one canonical JSON record per
    observable step. C++ replays the identical script against the shared
    golden file, so every value here must stay runtime-neutral: cursor
    positions are [line_index, grapheme] (never raw line ids, which differ
    across runtimes) and no paste_region is recorded."""
    records: list[dict[str, Any]] = []
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "composer-test")
    commands = CommandRegistry(emitter)
    router = EventRouter(emitter, commands)
    diagnostics: list[str] = []
    events: list[Any] = []
    completions = AgentCompletionRegistry()
    captured: list[AgentCompletionRequest] = []
    held_sinks: list[Any] = []
    counters = {"cancel": 0}

    def directory_adapter(
        request: AgentCompletionRequest, sink: Any
    ) -> None:
        captured.append(request)
        sink(AgentCompletionResult.success(MENTION_CANDIDATES))
        return None

    def async_adapter(request: AgentCompletionRequest, sink: Any) -> Any:
        captured.append(request)
        held_sinks.append(sink)

        def cancel() -> None:
            counters["cancel"] += 1

        return cancel

    def stall_adapter(request: AgentCompletionRequest, sink: Any) -> Any:
        captured.append(request)

        def cancel() -> None:
            counters["cancel"] += 1

        return cancel

    for name, adapter in (
        ("mention.directory", directory_adapter),
        ("mention.async", async_adapter),
        ("mention.stall", stall_adapter),
    ):
        completions.add(AgentCompletionRegistration(name, "mention", adapter))

    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            router=router,
            diagnostic_sink=diagnostics.append,
            agent_completion_registry=completions,
            event_sink=events.append,
        )
    )
    composer = AgentComposer(
        WidgetConfig("composer"),
        AgentComposerConfig(
            completion_adapter="mention.directory",
            completion_budget_ms=25,
            completion_candidates=2,
        ),
    )
    tree.mount_root(composer)
    queue.drain()
    context = CommandContext(target=composer)

    def invoke(name: str, args: dict[str, Any]) -> bool:
        return (
            commands.invoke(name, args, context).status is CommandStatus.COMPLETED
        )

    def position(location: TextLocation) -> list[int]:
        return [composer.buffer.find_line(location.line_id), location.grapheme]

    def record_draft() -> None:
        records.append(
            {
                "record": "draft",
                "value": composer.value,
                "cursor": position(composer.cursor),
            }
        )

    def record_request(ok: bool) -> None:
        request = captured[-1]
        records.append(
            {
                "record": "request",
                "ok": ok,
                "id": request.id,
                "text": request.text,
                "cursor": position(request.cursor),
                "budget_ms": request.budget_ms,
                "candidate_limit": request.candidate_limit,
            }
        )

    # A: mention request, candidate truncation, apply over a selection, submit.
    composer.insert("@")
    record_draft()
    composer.insert("ad")
    record_draft()
    record_request(invoke("composer.complete", {}))
    queue.drain()
    records.append(
        {
            "record": "candidates",
            "entries": [
                [c.insert_text, c.display, c.detail]
                for c in composer._completion_candidates
            ],
        }
    )
    records.append(
        {
            "record": "apply",
            "index": 9,
            "ok": invoke("composer.completion.apply", {"index": 9}),
        }
    )
    invoke("text.select", {"mode": "all"})
    begin, end = composer.selection
    records.append(
        {"record": "selection", "begin": position(begin), "end": position(end)}
    )
    records.append(
        {
            "record": "apply",
            "index": 0,
            "ok": invoke("composer.completion.apply", {"index": 0}),
        }
    )
    record_draft()
    composer.insert(" please run the suite")
    record_draft()
    invoke("composer.submit", {})
    submitted = [e for e in events if e.type == "text.submitted"]
    records.append({"record": "submitted", "value": submitted[-1].payload["value"]})
    record_draft()

    # B: an edit after the request cancels it; the late result is stale-dropped.
    composer.properties.assign_config("completion_adapter", "mention.async")
    composer.insert("@")
    record_draft()
    record_request(invoke("composer.complete", {}))
    composer.insert("x")
    record_draft()
    records.append({"record": "request_cancelled", "count": counters["cancel"]})
    held_sinks[-1](AgentCompletionResult.success(MENTION_CANDIDATES))
    queue.drain()
    state = composer.inspect()["agent_composer"]
    records.append(
        {
            "record": "stale_dropped",
            "value": composer.value,
            "pending": state["completion_pending"],
            "results": state["completion_results"],
        }
    )

    # C: a stalled adapter times out at the budget and cancels cleanly.
    composer.properties.assign_config("completion_adapter", "mention.stall")
    record_request(invoke("composer.complete", {}))
    clock.advance_ms(25)
    scheduler.run_due()
    queue.drain()
    records.append({"record": "diagnostic", "message": diagnostics[-1]})
    records.append({"record": "request_cancelled", "count": counters["cancel"]})

    # D: an unregistered adapter name is diagnosed, never started.
    composer.properties.assign_config("completion_adapter", "mention.missing")
    records.append({"record": "request", "ok": invoke("composer.complete", {})})
    records.append({"record": "diagnostic", "message": diagnostics[-1]})

    # E: final state, minus paste_region (it embeds runtime-specific line ids).
    state = composer.inspect()["agent_composer"]
    state.pop("paste_region")
    records.append({"record": "state", **state})

    return [_canonical(record) for record in records]


def test_mention_transcript_is_deterministic_and_matches_shared_golden() -> None:
    first = drive_mention_transcript()
    second = drive_mention_transcript()
    assert first == second, "mention transcript must be byte-stable across runs"
    assert len(first) >= 20

    actual = "".join(line + "\n" for line in first)
    if os.environ.get("AVUI_UPDATE_GOLDEN") == "1":
        MENTION_GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        MENTION_GOLDEN.write_text(actual, encoding="utf-8")
    assert MENTION_GOLDEN.exists(), (
        "missing composer mention golden; regenerate with AVUI_UPDATE_GOLDEN=1"
    )
    expected = MENTION_GOLDEN.read_text(encoding="utf-8")
    assert actual == expected, (
        "composer mention transcript diverged from the shared golden "
        f"{MENTION_GOLDEN} (regenerate with AVUI_UPDATE_GOLDEN=1)"
    )
