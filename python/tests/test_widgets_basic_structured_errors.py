"""Structured-error boundary tests for the B00-P7 basic/status widgets.

Every public/observable bare ``TypeError``/``ValueError`` raise in the P7
modules (``widgets/text.py``, ``label.py``, ``button.py``,
``form_controls.py``, ``progress_bar.py``, ``status_surfaces.py``,
``dialog.py``) must now surface as the structured, catch-compatible
``ArgumentError`` record (or :class:`WidgetError` for the contained
confirmation-service contract) with the offending parameter and stable
source context.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from avui.commands import (
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.core import Rect, Size
from avui.errors import ArgumentError, AvuiError, WidgetError
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import EllipsisPlacement
from avui.runtime import (
    EventEmitter,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
)
from avui.widget import (
    ConfirmationRequest,
    PresentationState,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    Button,
    ButtonVariant,
    Checkbox,
    Dialog,
    DialogConfirmationService,
    Label,
    LabelAlign,
    MarqueeMode,
    NotificationRequest,
    NotificationSeverity,
    NotificationCenter,
    ProgressBar,
    ProgressClampPolicy,
    RadioGroup,
    RadioOption,
    StatusBar,
    Toggle,
)
from avui.widgets.text import cell_window, ellipsize, first_line, truncate_graphemes


def assert_structured_argument(
    excinfo: pytest.ExceptionInfo[BaseException],
    *,
    parameter: str,
    source: str,
) -> None:
    error = excinfo.value
    assert isinstance(error, ArgumentError)
    assert isinstance(error, AvuiError)
    # Catch compatibility with the previous bare built-ins.
    assert isinstance(error, TypeError)
    assert isinstance(error, ValueError)
    assert error.code == "validation.failed"
    assert error.context["parameter"] == parameter
    assert error.context["source"] == source
    assert error.remediation


def test_text_helpers_reject_malformed_input_with_structured_context() -> None:
    with pytest.raises(ArgumentError) as excinfo:
        first_line(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="text", source="avui.widgets.text.first_line"
    )

    with pytest.raises(ArgumentError) as excinfo:
        truncate_graphemes(123, 4)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="text", source="avui.widgets.text.truncate_graphemes"
    )
    with pytest.raises(ArgumentError) as excinfo:
        truncate_graphemes("abc", -1)
    assert_structured_argument(
        excinfo, parameter="maximum", source="avui.widgets.text.truncate_graphemes"
    )
    with pytest.raises(ArgumentError) as excinfo:
        truncate_graphemes("abc", True)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="maximum", source="avui.widgets.text.truncate_graphemes"
    )

    with pytest.raises(ArgumentError) as excinfo:
        ellipsize(123, 4, None)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="text", source="avui.widgets.text.ellipsize"
    )
    with pytest.raises(ArgumentError) as excinfo:
        ellipsize("abc", "4", None)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="max_cells", source="avui.widgets.text.ellipsize"
    )
    with pytest.raises(ArgumentError) as excinfo:
        ellipsize("abc", 4, "end")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="placement", source="avui.widgets.text.ellipsize"
    )

    with pytest.raises(ArgumentError) as excinfo:
        cell_window(123, 0, 1)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="text", source="avui.widgets.text.cell_window"
    )
    with pytest.raises(ArgumentError) as excinfo:
        cell_window("abc", -1, 1)
    assert_structured_argument(
        excinfo, parameter="start", source="avui.widgets.text.cell_window"
    )
    with pytest.raises(ArgumentError) as excinfo:
        cell_window("abc", 0, -1)
    assert_structured_argument(
        excinfo, parameter="cells", source="avui.widgets.text.cell_window"
    )


def test_label_boundaries_raise_structured_arguments() -> None:
    with pytest.raises(ArgumentError) as excinfo:
        Label(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="config", source="avui.widgets.label.Label.__init__"
    )

    label = Label("ready")
    with pytest.raises(ArgumentError) as excinfo:
        label.set_align("left")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="value", source="avui.widgets.label.Label.set_align"
    )
    with pytest.raises(ArgumentError) as excinfo:
        label.set_ellipsis(1)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="value", source="avui.widgets.label.Label.set_ellipsis"
    )
    with pytest.raises(ArgumentError) as excinfo:
        label.set_marquee_speed("fast")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="value",
        source="avui.widgets.label.Label.set_marquee_speed",
    )
    with pytest.raises(ArgumentError) as excinfo:
        label.set_marquee_mode("loop")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="value",
        source="avui.widgets.label.Label.set_marquee_mode",
    )

    assert label.set_align(LabelAlign.CENTER)
    assert label.set_ellipsis(EllipsisPlacement.START)
    assert label.set_marquee_speed(8)
    assert label.set_marquee_mode(MarqueeMode.BOUNCE)


def test_button_boundaries_raise_structured_arguments() -> None:
    with pytest.raises(ArgumentError) as excinfo:
        Button(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="config", source="avui.widgets.button._button_config"
    )

    button = Button(WidgetConfig("action"))
    with pytest.raises(ArgumentError) as excinfo:
        button.set_command(5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="command", source="avui.widgets.button.Button.set_command"
    )
    with pytest.raises(ArgumentError) as excinfo:
        button.set_variant("primary")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="variant", source="avui.widgets.button.Button.set_variant"
    )
    with pytest.raises(ArgumentError) as excinfo:
        button.set_busy("yes")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="busy", source="avui.widgets.button.Button.set_busy"
    )

    assert button.set_variant(ButtonVariant.DANGER)
    button.set_busy(True)
    assert button.busy


def test_form_control_boundaries_raise_structured_arguments() -> None:
    with pytest.raises(ArgumentError) as excinfo:
        Checkbox(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="config",
        source="avui.widgets.form_controls._boolean_control_config",
    )
    with pytest.raises(ArgumentError) as excinfo:
        Toggle(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="config",
        source="avui.widgets.form_controls._boolean_control_config",
    )
    with pytest.raises(ArgumentError) as excinfo:
        RadioGroup(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="config",
        source="avui.widgets.form_controls._radio_config",
    )

    group = RadioGroup(WidgetConfig("group"))
    with pytest.raises(ArgumentError) as excinfo:
        group.set_options("abc")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="values",
        source="avui.widgets.form_controls.RadioGroup.set_options",
    )
    with pytest.raises(ArgumentError) as excinfo:
        group.set_options([RadioOption("a", "A"), "b"])  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="values",
        source="avui.widgets.form_controls._canonical_radio_options",
    )

    assert group.set_options([RadioOption("a", "A", True)])
    assert group.radio_options[0].disabled


def test_progress_bar_boundaries_raise_structured_arguments() -> None:
    with pytest.raises(ArgumentError) as excinfo:
        ProgressBar(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="config",
        source="avui.widgets.progress_bar._progress_config",
    )

    bar = ProgressBar(WidgetConfig("bar"))
    with pytest.raises(ArgumentError) as excinfo:
        bar.set_min("low")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="min",
        source="avui.widgets.progress_bar._number",
    )
    with pytest.raises(ArgumentError) as excinfo:
        bar.set_value(object())  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="value",
        source="avui.widgets.progress_bar._number",
    )
    with pytest.raises(ArgumentError) as excinfo:
        bar.set_clamp_policy("clamp")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="value",
        source="avui.widgets.progress_bar.ProgressBar.set_clamp_policy",
    )

    assert bar.set_min(10)
    assert bar.set_value(50)
    assert bar.set_clamp_policy(ProgressClampPolicy.ERROR)


def test_notification_request_validates_fields_atomically() -> None:
    with pytest.raises(ArgumentError) as excinfo:
        NotificationRequest(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="message",
        source="avui.widgets.status_surfaces.NotificationRequest",
    )
    with pytest.raises(ArgumentError) as excinfo:
        NotificationRequest("hello", "info")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="severity",
        source="avui.widgets.status_surfaces.NotificationRequest",
    )
    with pytest.raises(ArgumentError) as excinfo:
        NotificationRequest("hello", assertive="yes")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="assertive",
        source="avui.widgets.status_surfaces.NotificationRequest",
    )
    with pytest.raises(ArgumentError) as excinfo:
        NotificationRequest("hello", requires_decision="yes")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="requires_decision",
        source="avui.widgets.status_surfaces.NotificationRequest",
    )

    request = NotificationRequest(
        "hello", NotificationSeverity.WARNING, assertive=True
    )
    assert request.severity is NotificationSeverity.WARNING


def test_status_bar_boundaries_raise_structured_arguments() -> None:
    with pytest.raises(ArgumentError) as excinfo:
        StatusBar(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="config", source="avui.widgets.status_surfaces._status_config"
    )

    bar = StatusBar(WidgetConfig("status"))
    bar.set_fields([{"id": "mode", "text": "ok"}])
    with pytest.raises(ArgumentError) as excinfo:
        bar.set_field_text(5, "x")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="identifier",
        source="avui.widgets.status_surfaces.StatusBar.set_field_text",
    )
    with pytest.raises(ArgumentError) as excinfo:
        bar.set_field_text("mode", 5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="value",
        source="avui.widgets.status_surfaces.StatusBar.set_field_text",
    )
    with pytest.raises(ArgumentError) as excinfo:
        bar.set_field_presentation(5, PresentationState.NORMAL)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="identifier",
        source="avui.widgets.status_surfaces.StatusBar.set_field_presentation",
    )
    with pytest.raises(ArgumentError) as excinfo:
        bar.set_field_presentation("mode", PresentationState.NORMAL, 5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="detail",
        source="avui.widgets.status_surfaces.StatusBar.set_field_presentation",
    )
    with pytest.raises(ArgumentError) as excinfo:
        bar.set_field_presentation("mode", "normal")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="state",
        source="avui.widgets.status_surfaces.StatusBar.set_field_presentation",
    )
    with pytest.raises(ArgumentError) as excinfo:
        bar.resolved_widths("5")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="available",
        source="avui.widgets.status_surfaces.StatusBar.resolved_widths",
    )

    assert bar.set_field_text("mode", "degraded")
    assert bar.set_field_presentation("mode", PresentationState.ERROR, "boom")
    widths = bar.resolved_widths(20)
    assert len(widths) == 1 and widths[0] >= 1


def test_notification_center_boundaries_raise_structured_arguments() -> None:
    with pytest.raises(ArgumentError) as excinfo:
        NotificationCenter(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="config",
        source="avui.widgets.status_surfaces._center_config",
    )

    center = NotificationCenter(WidgetConfig("notes"))
    with pytest.raises(ArgumentError) as excinfo:
        center.set_duration("5")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="value",
        source="avui.widgets.status_surfaces.NotificationCenter.set_duration",
    )
    with pytest.raises(ArgumentError) as excinfo:
        center.post("hello")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="request",
        source="avui.widgets.status_surfaces.NotificationCenter.post",
    )
    with pytest.raises(ArgumentError) as excinfo:
        center.acknowledge(5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="identifier",
        source="avui.widgets.status_surfaces.NotificationCenter.acknowledge",
    )
    with pytest.raises(ArgumentError) as excinfo:
        center.acknowledge("n1", 5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="reason",
        source="avui.widgets.status_surfaces.NotificationCenter.acknowledge",
    )

    assert center.set_duration(2.5)
    result = center.post(NotificationRequest("hello"))
    assert not result.accepted  # unmounted centers reject delivery, not raise


def test_dialog_boundaries_raise_structured_arguments() -> None:
    with pytest.raises(ArgumentError) as excinfo:
        Dialog(123)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="config", source="avui.widgets.dialog._dialog_config"
    )

    dialog = Dialog(WidgetConfig("dialog"))
    with pytest.raises(ArgumentError) as excinfo:
        dialog.set_body_widget(5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="widget",
        source="avui.widgets.dialog.Dialog.set_body_widget",
    )
    with pytest.raises(ArgumentError) as excinfo:
        dialog.set_auto_open("yes")  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="enabled",
        source="avui.widgets.dialog.Dialog.set_auto_open",
    )
    with pytest.raises(ArgumentError) as excinfo:
        dialog.set_close_callback(5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="callback",
        source="avui.widgets.dialog.Dialog.set_close_callback",
    )
    with pytest.raises(ArgumentError) as excinfo:
        dialog.open(trace_id=5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo, parameter="trace_id", source="avui.widgets.dialog.Dialog.open"
    )
    with pytest.raises(ArgumentError) as excinfo:
        dialog.accept(5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="trace_id",
        source="avui.widgets.dialog.Dialog._control_context",
    )

    assert dialog.set_auto_open(False) is True
    dialog.set_close_callback(lambda result: None)


def test_dialog_confirmation_service_boundaries_raise_structured_arguments() -> None:
    service = DialogConfirmationService()
    with pytest.raises(ArgumentError) as excinfo:
        service.attach(5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="tree",
        source="avui.widgets.dialog.DialogConfirmationService.attach",
    )
    with pytest.raises(ArgumentError) as excinfo:
        service.request("confirm", lambda confirmed: None)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="request",
        source="avui.widgets.dialog.DialogConfirmationService.request",
    )
    with pytest.raises(ArgumentError) as excinfo:
        service.request(
            ConfirmationRequest("owner", "prompt", "command", {}),
            "not-callable",  # type: ignore[arg-type]
        )
    assert_structured_argument(
        excinfo,
        parameter="resolution",
        source="avui.widgets.dialog.DialogConfirmationService.request",
    )
    with pytest.raises(ArgumentError) as excinfo:
        service.cancel(5)  # type: ignore[arg-type]
    assert_structured_argument(
        excinfo,
        parameter="owner_id",
        source="avui.widgets.dialog.DialogConfirmationService.cancel",
    )


class _NonBooleanConfirmations:
    def request(
        self, request: ConfirmationRequest, resolution: Callable[[bool], None]
    ) -> Any:
        return "yes"

    def cancel(self, owner_id: str) -> bool:
        return False


def test_button_contains_non_boolean_confirmation_service_contract() -> None:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "structured-boundary-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            router=router,
            confirmation_service=_NonBooleanConfirmations(),
        )
    )
    button = Button(WidgetConfig("confirm"))
    tree.mount_root(button)
    button.measure(Size(20, 1))
    button.arrange(Rect.from_xywh(0, 0, 20, 1))
    focus.push_scope(ScopeConfig("main", button))
    queue.drain()

    assert commands.register_command("app.save", "Save")
    commands.add_handler(
        "app.save",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.completed(),
    )
    button.set_command("app.save", {"count": 1})
    button.set_confirm("Proceed?")

    # The service contract violation is converted to the structured
    # WidgetError internally and contained as a failed command result with
    # the bounded, unmodified message.
    result = button.activate()
    assert result.status is CommandStatus.FAILED
    assert result.error == (
        "modal confirmation failed: modal confirmation request must return a boolean"
    )
    queue.drain()
    assert not button.confirmation_pending and not button.busy

    with pytest.raises(WidgetError) as excinfo:
        raise WidgetError("probe", source="avui.widgets.button")
    assert isinstance(excinfo.value, AvuiError)
    assert excinfo.value.scope.value == "widget"
