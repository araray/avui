"""Application FSM, ordered startup/shutdown, and shared sequence domain."""

from __future__ import annotations

import pytest

from avui.errors import LifecycleError as StructuredLifecycleError
from avui.runtime import (
    SHUTDOWN_STEPS,
    STARTUP_STEPS,
    AppState,
    Application,
    Lane,
    LifecycleError,
    LifecycleNotification,
    Message,
    PostResult,
    VirtualClock,
)


def assert_state(application: Application, expected: AppState) -> None:
    assert application.state is expected


def enable_first_frame(application: Application) -> None:
    application.set_step_hook(
        "commit_first_frame",
        lambda owner: owner.confirm_first_frame_committed(),
    )


# Covers AVUI-BCK-001: acquire_backend/restore_terminal run only as the
# fixed, single-writer runtime startup/shutdown steps.
def test_construction_is_inert_and_startup_order_is_fixed() -> None:
    application = Application("test-app")
    assert application.state is AppState.CREATED
    enable_first_frame(application)
    application.run_startup()
    assert_state(application, AppState.RUNNING)
    assert application.executed_steps == STARTUP_STEPS


def test_construction_and_callbacks_reject_empty_inputs() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        Application("")
    application = Application("test-app")
    with pytest.raises(TypeError, match="observer must be callable"):
        application.add_lifecycle_observer(None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="non-empty"):
        application.set_step_hook("", lambda _owner: None)
    with pytest.raises(TypeError, match="hook must be callable"):
        application.set_step_hook("validate_config", None)  # type: ignore[arg-type]


def test_lifecycle_observer_registration_uses_a_stable_snapshot() -> None:
    application = Application("test-app")
    late_calls = 0
    installed = False

    def late(_note: LifecycleNotification) -> None:
        nonlocal late_calls
        late_calls += 1

    def first(_note: LifecycleNotification) -> None:
        nonlocal installed
        if not installed:
            installed = True
            application.add_lifecycle_observer(late)

    application.add_lifecycle_observer(first)
    application.transition(AppState.VALIDATING, "validate")
    assert late_calls == 0
    application.transition(AppState.STARTING, "validated")
    assert late_calls == 1


def test_lifecycle_observer_removal_is_idempotent_and_snapshot_owned() -> None:
    application = Application("test-app")
    seen: list[str] = []
    first_id = 0
    second_id = 0

    def first(_note: LifecycleNotification) -> None:
        seen.append("first")
        assert application.remove_lifecycle_observer(first_id)
        assert application.remove_lifecycle_observer(second_id)

    def second(_note: LifecycleNotification) -> None:
        seen.append("second")

    first_id = application.add_lifecycle_observer(first)
    second_id = application.add_lifecycle_observer(second)
    assert first_id != second_id

    application.transition(AppState.VALIDATING, "validate")
    assert seen == ["first", "second"]
    application.transition(AppState.STARTING, "validated")
    assert seen == ["first", "second"]
    assert not application.remove_lifecycle_observer(first_id)
    assert not application.remove_lifecycle_observer(second_id)
    with pytest.raises(TypeError, match="id must be an integer"):
        application.remove_lifecycle_observer(True)


def test_step_hook_mutation_uses_a_stable_snapshot() -> None:
    application = Application("test-app")
    removed_calls = 0
    late_calls = 0
    removed = 0

    def late(_owner: Application) -> None:
        nonlocal late_calls
        late_calls += 1

    def first(owner: Application) -> None:
        assert owner.remove_step_hook(removed)
        owner.set_step_hook("validate_config", late)

    def second(_owner: Application) -> None:
        nonlocal removed_calls
        removed_calls += 1

    application.set_step_hook("validate_config", first)
    removed = application.set_step_hook("validate_config", second)
    enable_first_frame(application)
    application.run_startup()
    assert removed_calls == 1
    assert late_calls == 0
    application.run_shutdown("done")


@pytest.mark.asyncio
async def test_async_step_hooks_require_async_startup_and_use_a_stable_snapshot() -> None:
    application = Application("async-hooks")
    calls: list[str] = []
    removed = 0

    async def late(_owner: Application) -> None:
        calls.append("late")

    async def first(owner: Application) -> None:
        calls.append("first")
        assert owner.remove_step_hook(removed)
        owner.set_async_step_hook("validate_config", late)

    async def second(_owner: Application) -> None:
        calls.append("second")

    application.set_async_step_hook("validate_config", first)
    removed = application.set_async_step_hook("validate_config", second)
    enable_first_frame(application)

    with pytest.raises(StructuredLifecycleError) as failure:
        application.run_startup()
    assert failure.value.code == "runtime.async_startup_required"
    assert application.state is AppState.CREATED
    assert application.executed_steps == ()

    await application.run_startup_async()
    assert_state(application, AppState.RUNNING)
    assert calls == ["first", "second"]
    await application.run_shutdown_async("done")
    assert application.state is AppState.TERMINATED


def test_running_is_guarded_by_first_successful_frame() -> None:
    application = Application("test-app")
    with pytest.raises(LifecycleError):
        application.run_startup()
    assert_state(application, AppState.FAILED)
    application.run_shutdown("failed startup cleanup")
    assert_state(application, AppState.TERMINATED)


# Covers AVUI-RUN-030: shutdown follows the §4.3.3 step order with an
# immutable reason, rejects new work, and tears down the root scope.
def test_shutdown_order_rejects_work_and_tears_down_root_scope() -> None:
    application = Application("test-app")
    enable_first_frame(application)
    application.run_startup()
    application.run_shutdown("user quit")
    assert application.state is AppState.TERMINATED
    assert application.shutdown_reason == "user quit"
    assert application.executed_steps[11:] == SHUTDOWN_STEPS
    assert application.root_scope.torn_down
    assert application.queue.post(Message(Lane.INPUT)) is PostResult.REJECTED


def test_shutdown_before_acquisition_skips_terminal_steps() -> None:
    application = Application("test-app")
    cleaned = False

    def cleanup() -> None:
        nonlocal cleaned
        cleaned = True

    application.root_scope.on_cleanup(cleanup)
    assert application.queue.post(Message(Lane.INPUT)) is PostResult.ACCEPTED
    application.run_shutdown("never started")
    assert application.state is AppState.TERMINATED
    assert application.executed_steps == ("record_shutdown_reason",)
    assert application.cleanup_errors == ()
    assert cleaned and application.root_scope.torn_down
    assert application.queue.depth(Lane.INPUT) == 0
    assert application.queue.post(Message(Lane.INPUT)) is PostResult.REJECTED


def test_shutdown_during_validation_also_closes_runtime_ownership() -> None:
    application = Application("test-app")
    cleaned = False

    def cleanup() -> None:
        nonlocal cleaned
        cleaned = True

    application.root_scope.on_cleanup(cleanup)
    application.transition(AppState.VALIDATING, "validate")
    application.run_shutdown("validation abandoned")

    assert application.state is AppState.TERMINATED
    assert cleaned and application.root_scope.torn_down
    assert application.queue.shutdown_admission


def test_transition_matrix_and_typed_errors() -> None:
    application = Application("test-app")
    assert application.can_transition(AppState.VALIDATING)
    assert not application.can_transition(AppState.RUNNING)
    with pytest.raises(LifecycleError) as caught:
        application.transition(AppState.RUNNING, "skip")
    assert caught.value.current_state is AppState.CREATED
    assert caught.value.app_id == "test-app"
    application.transition(AppState.TERMINATED, "abandon")
    with pytest.raises(LifecycleError):
        application.transition(AppState.RUNNING, "revive")


def test_full_legal_path_suspends_resumes_fails_and_terminates() -> None:
    application = Application("test-app")
    enable_first_frame(application)
    application.run_startup()
    application.transition(AppState.SUSPENDED, "host suspend")
    application.transition(AppState.RUNNING, "resume")
    application.transition(AppState.FAILED, "fatal")
    application.run_shutdown("cleanup")
    assert application.state is AppState.TERMINATED


def test_suspension_gates_ordinary_queues_and_due_timers_until_resume() -> None:
    clock = VirtualClock()
    application = Application("test-app", clock)
    enable_first_frame(application)
    application.run_startup()
    log: list[str] = []
    application.queue.post(Message(Lane.PROVIDER, lambda: log.append("provider")))
    application.scheduler.call_later(0, lambda: log.append("timer"))
    application.queue.post(Message(Lane.LIFECYCLE, lambda: log.append("lifecycle")))

    application.transition(AppState.SUSPENDED, "managed suspension")
    assert application.queue.runtime_suspended
    assert application.drain_once() == 1
    assert log == ["lifecycle"]
    assert application.queue.depth(Lane.PROVIDER) == 1

    application.transition(AppState.RUNNING, "resume")
    assert not application.queue.runtime_suspended
    assert application.drain_once() == 2
    assert log == ["lifecycle", "provider", "timer"]
    application.run_shutdown("done")


def test_notifications_and_queue_share_one_monotonic_sequence_domain() -> None:
    application = Application("test-app")
    notes: list[LifecycleNotification] = []
    application.add_lifecycle_observer(notes.append)
    accepted = Message(Lane.INTERNAL)
    assert application.queue.post(accepted) is PostResult.ACCEPTED
    application.transition(AppState.VALIDATING, "go")
    assert accepted.sequence == 1
    assert notes[0].sequence == 2


def test_repeated_shutdown_is_idempotent_and_reason_is_immutable() -> None:
    application = Application("test-app")
    enable_first_frame(application)
    notes: list[LifecycleNotification] = []
    application.add_lifecycle_observer(notes.append)
    application.run_startup()
    application.run_shutdown("first")
    application.run_shutdown("second")
    assert application.shutdown_reason == "first"
    shutdown_notes = [
        note
        for note in notes
        if note.to_state in {AppState.STOPPING, AppState.TERMINATED}
    ]
    assert len(shutdown_notes) == 2


def test_cleanup_errors_are_aggregated_without_skipping_restoration_tail() -> None:
    application = Application("test-app")
    enable_first_frame(application)
    application.run_startup()

    def fail(_application: Application) -> None:
        raise RuntimeError("unmount exploded")

    application.set_step_hook("unmount_tree", fail)
    application.run_shutdown("quit")
    assert application.state is AppState.TERMINATED
    assert len(application.cleanup_errors) == 1
    assert "unmount_tree" in application.cleanup_errors[0]
    assert application.executed_steps[-1] == "apply_exit_policy"


def test_unmount_hooks_run_before_view_and_root_scope_finalization() -> None:
    application = Application("test-app")
    application.views.add("main")
    view_scope = application.views.lifecycle_scope("main")
    enable_first_frame(application)
    application.run_startup()
    hook_saw_live_scopes = False

    def inspect_scopes(owner: Application) -> None:
        nonlocal hook_saw_live_scopes
        hook_saw_live_scopes = (
            not owner.root_scope.torn_down
            and not view_scope.torn_down
            and owner.views.contains("main")
        )

    application.set_step_hook("unmount_tree", inspect_scopes)
    application.run_shutdown("quit")

    assert hook_saw_live_scopes
    assert application.root_scope.torn_down
    assert not application.views.contains("main")


def test_shutdown_observer_failure_cannot_skip_cleanup() -> None:
    application = Application("test-app")
    enable_first_frame(application)

    def hostile_observer(note: LifecycleNotification) -> None:
        if note.to_state is AppState.STOPPING:
            raise RuntimeError("observer exploded")

    application.add_lifecycle_observer(hostile_observer)
    application.run_startup()
    application.run_shutdown("quit")
    assert_state(application, AppState.TERMINATED)
    assert application.root_scope.torn_down
    assert any("transition observer" in error for error in application.cleanup_errors)


def test_scope_cleanup_aggregate_retains_every_failure() -> None:
    application = Application("test-app")
    enable_first_frame(application)
    application.run_startup()
    restored = False

    def fail_first() -> None:
        raise RuntimeError("first cleanup")

    def fail_second() -> None:
        raise ValueError("second cleanup")

    def restore(_application: Application) -> None:
        nonlocal restored
        restored = True

    application.root_scope.on_cleanup(fail_first)
    application.root_scope.on_cleanup(fail_second)
    application.set_step_hook("restore_terminal", restore)
    application.run_shutdown("quit")

    assert application.state is AppState.TERMINATED
    assert restored
    assert len(application.cleanup_errors) == 2
    assert "second cleanup" in application.cleanup_errors[0]
    assert "first cleanup" in application.cleanup_errors[1]


def test_drain_drives_input_and_virtual_clock_timers() -> None:
    clock = VirtualClock()
    application = Application("test-app", clock)
    log: list[str] = []
    application.queue.post(Message(Lane.INPUT, lambda: log.append("input")))
    application.scheduler.call_later(50, lambda: log.append("timer"))
    assert application.drain_once() == 1
    assert log == ["input"]
    clock.advance(50)
    assert application.drain(100) == 1
    assert log == ["input", "timer"]
