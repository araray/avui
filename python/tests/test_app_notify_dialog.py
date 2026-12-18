"""Application.notify and Application.show_dialog facades (WID-058/059)."""

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from avui import Application, AvuiError
from avui.backend import HeadlessBackend
from avui.runtime import AppState, VirtualClock
from avui.widget import WidgetConfig
from avui.widgets import (
    Dialog,
    DialogCloseResult,
    DialogShowHandle,
    Label,
    NotificationCenter,
    NotificationPostStatus,
    NotificationSeverity,
    Stack,
)

MAX_PENDING = 8


def _compose(center: NotificationCenter | None = None) -> tuple[Application, VirtualClock]:
    clock = VirtualClock()
    app = Application(id="notify-dialog", backend=HeadlessBackend(), clock=clock)
    root = Stack(WidgetConfig("root"))
    root.add_child(Label("hello", id="greeting"))
    if center is not None:
        root.add_child(center)
    app.set_root(root)
    return app, clock


async def _start(app: Application) -> "asyncio.Task[int]":
    task = asyncio.create_task(app.run_until_stopped())
    async with asyncio.timeout(3):
        while app.state is not AppState.RUNNING:
            assert not task.done()
            await asyncio.sleep(0.01)
    return task


async def _wait_open(app: Application, serial: int) -> Dialog:
    async with asyncio.timeout(3):
        while True:
            dialog = app.get(f"root/__app_dialog_{serial}", Dialog)
            if dialog is not None and dialog.is_open:
                return dialog
            await asyncio.sleep(0.01)


def _diagnostic_recorder(
    app: Application, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    records: list[str] = []
    tree = app._owners.tree
    original = tree.diagnose

    def record(message: str) -> None:
        records.append(message)
        original(message)

    monkeypatch.setattr(tree, "diagnose", record)
    return records


def _typed_codes(records: list[str]) -> set[str]:
    codes = set()
    for message in records:
        try:
            record = json.loads(message)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("schema") == "avui.error/v1":
            codes.add(str(record["code"]))
    return codes


def test_notify_without_center_is_a_typed_error() -> None:
    app, _clock = _compose()
    with pytest.raises(AvuiError) as raised:
        app.notify("hello")
    assert raised.value.code == "application.notify.no_center"


@pytest.mark.asyncio
async def test_notify_without_center_is_a_typed_error_while_running() -> None:
    app, _clock = _compose()
    task = await _start(app)
    try:
        with pytest.raises(AvuiError) as raised:
            app.notify("hello")
        assert raised.value.code == "application.notify.no_center"
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_notify_visible_result_title_history_and_expiry() -> None:
    center = NotificationCenter(WidgetConfig("notices"))
    app, clock = _compose(center)
    task = await _start(app)
    try:
        result = app.notify(
            "deployment finished",
            title="Build",
            severity=NotificationSeverity.SUCCESS,
        )
        assert result.status is NotificationPostStatus.VISIBLE
        assert result.accepted and result.id
        assert center.active_count == 1
        history = center.history
        assert history[0]["title"] == "Build"
        assert history[0]["status"] == "visible"
        assert "Build: deployment finished [visible]" in center.history_text()

        clock.advance_ms(6000)
        app._runtime.drain(64)
        assert center.active_count == 0
        ended = center.history
        assert ended[0]["status"] == "expired"
        assert ended[0]["title"] == "Build"
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_notify_persists_until_acknowledged_when_duration_is_none() -> None:
    center = NotificationCenter(WidgetConfig("notices"))
    app, clock = _compose(center)
    task = await _start(app)
    try:
        result = app.notify("save your work", duration_ms=None)
        assert result.status is NotificationPostStatus.VISIBLE
        clock.advance_ms(3600_000)
        app._runtime.drain(64)
        assert center.active_count == 1
        assert center.acknowledge(result.id, "test")
        assert center.active_count == 0
        assert center.history[0]["status"] == "acknowledged"
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_notify_duration_ms_override_expires_on_the_virtual_clock() -> None:
    center = NotificationCenter(WidgetConfig("notices"))
    app, clock = _compose(center)
    task = await _start(app)
    try:
        result = app.notify("flash", duration_ms=1200)
        assert result.status is NotificationPostStatus.VISIBLE
        clock.advance_ms(1300)
        app._runtime.drain(64)
        assert center.active_count == 0
        assert center.history[0]["status"] == "expired"
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_notify_title_is_clamped_and_muted_overflow_statuses() -> None:
    center = NotificationCenter(WidgetConfig("notices"))
    app, _clock = _compose(center)
    task = await _start(app)
    try:
        center.set_max_visible(1)
        clamped = app.notify("clamped title", title="T" * 600)
        assert clamped.status is NotificationPostStatus.VISIBLE
        title = center.history[0]["title"]
        assert len(title.encode("utf-8")) == 256

        center.set_muted_severities(["info"])
        muted = app.notify("quiet")
        assert muted.status is NotificationPostStatus.MUTED
        assert muted.accepted

        center.set_muted_severities([])
        first = app.notify("first")
        assert first.status is NotificationPostStatus.VISIBLE
        second = app.notify("second")
        assert second.status is NotificationPostStatus.OVERFLOWED
        assert second.accepted
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_notify_from_a_worker_thread_routes_through_call_in_loop() -> None:
    center = NotificationCenter(WidgetConfig("notices"))
    app, _clock = _compose(center)
    task = await _start(app)
    try:
        future = await asyncio.to_thread(
            app.notify, "from a worker", title="Worker"
        )
        assert isinstance(future, asyncio.Future)
        async with asyncio.timeout(3):
            while not future.done():
                assert not task.done()
                await asyncio.sleep(0.01)
        result = future.result()
        assert result.status is NotificationPostStatus.VISIBLE
        assert center.active_count == 1
        assert center.history[0]["title"] == "Worker"
    finally:
        app.stop()
        assert await task == 0


# Covers AVUI-WID-059: typed single-shot show_dialog/show_dialog_async facades.
def test_show_dialog_before_startup_fails_visibly() -> None:
    app, _clock = _compose()
    handle = app.show_dialog("Not ready", body="no tree yet", id="pre")
    assert handle.completed
    assert handle.correlation_id == "pre"
    with pytest.raises(AvuiError) as raised:
        handle.consume()
    assert raised.value.code == "application.dialog.mount_failed"
    assert app.pending_dialog_count == 0


@pytest.mark.asyncio
async def test_show_dialog_handle_consumes_once_and_records_discard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _clock = _compose()
    task = await _start(app)
    records = _diagnostic_recorder(app, monkeypatch)
    try:
        handle = app.show_dialog("Save changes?", body="Unsaved work", id="q1")
        assert isinstance(handle, DialogShowHandle)
        assert handle.correlation_id == "q1"
        assert app.pending_dialog_count == 1
        assert not handle.completed
        dialog = await _wait_open(app, 1)
        assert dialog.is_open

        dialog.dismiss()
        assert handle.completed
        assert app.pending_dialog_count == 0
        result = handle.consume()
        assert isinstance(result, DialogCloseResult)
        assert result.role == "dismiss"
        assert result.correlation_id == "q1"
        assert handle.consume() is None
        assert "application.dialog.result_discarded" in _typed_codes(records)
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_show_dialog_on_close_callback_consumes_the_result() -> None:
    app, _clock = _compose()
    task = await _start(app)
    try:
        received: list[DialogCloseResult] = []

        def closed(result: DialogCloseResult) -> None:
            received.append(result)

        handle = app.show_dialog("Proceed?", on_close=closed, id="cb")
        dialog = await _wait_open(app, 1)
        dialog.accept()
        assert len(received) == 1
        assert received[0].role == "default"
        assert received[0].correlation_id == "cb"
        assert handle.completed
        assert handle.consume() is None
        assert app.pending_dialog_count == 0
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_show_dialog_actions_validate_and_close() -> None:
    app, _clock = _compose()
    task = await _start(app)
    try:
        handle = app.show_dialog(
            "Delete file?",
            actions=(
                {"label": "Cancel", "role": "cancel"},
                {"label": "Delete", "role": "default", "variant": "danger"},
            ),
        )
        dialog = await _wait_open(app, 1)
        assert [spec.label for spec in dialog.action_specs] == ["Cancel", "Delete"]
        dialog.accept()
        result = handle.consume()
        assert result is not None
        assert result.role == "default"
        assert result.correlation_id == handle.correlation_id
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_show_dialog_async_awaits_close_from_a_task() -> None:
    app, _clock = _compose()
    task = await _start(app)
    try:
        pending = asyncio.create_task(app.show_dialog_async("Restart now?", id="a1"))
        async with asyncio.timeout(3):
            while app.pending_dialog_count != 1:
                assert not task.done() and not pending.done()
                await asyncio.sleep(0.01)
        dialog = await _wait_open(app, 1)
        dialog.dismiss()
        result = await asyncio.wait_for(pending, 3)
        assert isinstance(result, DialogCloseResult)
        assert result.role == "dismiss"
        assert result.correlation_id == "a1"
        assert app.pending_dialog_count == 0
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_show_dialog_async_cancelled_task_discards_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _clock = _compose()
    task = await _start(app)
    records = _diagnostic_recorder(app, monkeypatch)
    try:
        pending = asyncio.create_task(app.show_dialog_async("Hang around"))
        async with asyncio.timeout(3):
            while app.pending_dialog_count != 1:
                assert not pending.done()
                await asyncio.sleep(0.01)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        dialog = app.require("root/__app_dialog_1", Dialog)
        dialog.dismiss()
        assert app.pending_dialog_count == 0
        assert "application.dialog.result_discarded" in _typed_codes(records)
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_show_dialog_async_awaits_from_a_foreign_loop() -> None:
    app, _clock = _compose()
    task = await _start(app)
    outcome: dict[str, object] = {}
    opened = threading.Event()

    async def remote() -> None:
        try:
            outcome["result"] = await app.show_dialog_async("Cross-loop", id="x1")
        except BaseException as error:  # noqa: BLE001 - recorded for the assert
            outcome["error"] = error

    def runner() -> None:
        asyncio.run(remote())

    thread = threading.Thread(target=runner, name="foreign-loop")
    try:
        thread.start()
        async with asyncio.timeout(3):
            while app.pending_dialog_count != 1:
                assert not task.done()
                await asyncio.sleep(0.01)
        opened.set()
        dialog = await _wait_open(app, 1)
        dialog.accept()
        thread.join(3)
        assert not thread.is_alive()
        result = outcome.get("result")
        assert isinstance(result, DialogCloseResult)
        assert result.role == "default"
        assert result.correlation_id == "x1"
    finally:
        if thread.is_alive():
            opened.wait(0)
            thread.join(0.5)
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_show_dialog_pending_bound_is_typed_and_counted() -> None:
    app, _clock = _compose()
    task = await _start(app)
    try:
        for index in range(MAX_PENDING):
            handle = app.show_dialog(f"Dialog {index}")
            assert handle.completed is False
        assert app.pending_dialog_count == MAX_PENDING
        with pytest.raises(AvuiError) as raised:
            app.show_dialog("One too many")
        assert raised.value.code == "application.dialog.pending_overflow"
        assert app.pending_dialog_overflow == 1
        assert app.pending_dialog_count == MAX_PENDING
        for index in range(MAX_PENDING):
            dialog = await _wait_open(app, index + 1)
            dialog.dismiss()
        assert app.pending_dialog_count == 0
        again = app.show_dialog("After cleanup")
        assert again.completed is False
        assert app.pending_dialog_overflow == 1
        (await _wait_open(app, 9)).dismiss()
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_show_dialog_mount_failure_is_typed_and_visible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _clock = _compose()
    task = await _start(app)
    records = _diagnostic_recorder(app, monkeypatch)
    try:
        blocker = Label("occupied", id="root/__app_dialog_1")
        owners = app._owners
        owners.tree.mount_owned_overlay_root(app.require("root"), blocker)

        received: list[DialogCloseResult] = []

        def closed(result: DialogCloseResult) -> None:
            received.append(result)

        handle = app.show_dialog("Blocked", on_close=closed, id="m1")
        assert handle.completed
        assert app.pending_dialog_count == 0
        assert app.pending_dialog_overflow == 0
        with pytest.raises(AvuiError) as raised:
            handle.consume()
        assert raised.value.code == "application.dialog.mount_failed"
        assert len(received) == 1
        assert received[0].role == "failed"
        assert received[0].correlation_id == "m1"
        assert "mount-failed" in received[0].reason
        assert "application.dialog.mount_failed" in _typed_codes(records)
    finally:
        app.stop()
        assert await task == 0


@pytest.mark.asyncio
async def test_application_shutdown_discards_unconsumed_dialogs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _clock = _compose()
    task = await _start(app)
    records = _diagnostic_recorder(app, monkeypatch)
    handle = app.show_dialog("Still open at shutdown", id="late")
    assert app.pending_dialog_count == 1
    app.stop()
    assert await task == 0
    assert app.pending_dialog_count == 0
    assert handle.completed
    with pytest.raises(AvuiError) as raised:
        handle.consume()
    assert raised.value.code == "application.dialog.result_discarded"
    assert "application.dialog.result_discarded" in _typed_codes(records)


@pytest.mark.asyncio
async def test_notify_and_dialog_argument_errors() -> None:
    app, _clock = _compose()
    task = await _start(app)
    try:
        with pytest.raises(AvuiError) as raised:
            app.notify(b"bytes")  # type: ignore[arg-type]
        assert raised.value.code.startswith("application.")
        with pytest.raises(AvuiError):
            app.show_dialog("Bad actions", actions=[{"label": 5}])  # type: ignore[list-item]
        with pytest.raises(AvuiError):
            app.show_dialog("Bad dismiss", dismiss_policy="nope")
        with pytest.raises(AvuiError):
            app.show_dialog("Bad id", id="")
        with pytest.raises(AvuiError):
            app.show_dialog("Bad callback", on_close=object())  # type: ignore[arg-type]
        assert app.pending_dialog_count == 0
    finally:
        app.stop()
        assert await task == 0


def test_show_dialog_rejects_off_writer_threads() -> None:
    app, _clock = _compose()
    error_box: list[BaseException] = []

    def off_writer() -> None:
        try:
            app.show_dialog("Off writer")
        except BaseException as error:  # noqa: BLE001 - recorded for the assert
            error_box.append(error)

    async def scenario() -> None:
        task = await _start(app)
        try:
            thread = threading.Thread(target=off_writer, name="off-writer")
            thread.start()
            thread.join(3)
            assert len(error_box) == 1
            assert "writer" in str(error_box[0])
            assert app.pending_dialog_count == 0
        finally:
            app.stop()
            assert await task == 0

    asyncio.run(scenario())
