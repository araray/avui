"""User-visible error surfaces render summary + code only (AVUI-REL-009).

Proof with hostile payloads: a structured failure whose message, detail, and
context carry escape sequences, OSC injection, traceback-shaped text, and
secret values still reaches the user surface as a sanitized, single-line,
secret-free summary. The presentation state machine and the status bar
then render that summary (only). The raw structured error retains the
full payload as the technical channel (``error.detail`` for logs and
``error.context`` for the inspector); the boundary wrap never echoes the
payload — its record carries the stable containment summary plus the
preserved code — and no user surface ever renders the technical channel.
"""

from __future__ import annotations

from avui.errors import AvuiError
from avui.runtime.boundary import (
    BoundaryKind,
    BoundaryPolicy,
    BoundaryStatus,
    ErrorBoundary,
    make_boundary_site,
)
from avui.widget.presentation import (
    ERROR_MARKER,
    PresentationState,
    PresentationStateMachine,
)
from avui.widgets.status_surfaces import _bounded_safe_text

SECRET = "secret-token-123"
REDACTION_MASK = "***REDACTED***"


def _hostile_error() -> AvuiError:
    return AvuiError(
        "widget render failed \x1b]0;pwn\x07",
        code="runtime.widget_error",
        detail=(
            "Traceback (most recent call last):\n"
            "  File 'hostile.py', line 7, in render\n"
            f"    raise ValueError('boom {SECRET}')\n"
            "trailing control junk \x1b]0;osc\x07"
        ),
        context={"token": SECRET, "nested": {"token": SECRET}},
        secret_values=[SECRET],
    )


def test_summary_is_single_line_sanitized_and_secret_free() -> None:
    summary = _hostile_error().summary
    assert summary != ""
    assert "\n" not in summary
    assert "\x1b" not in summary
    assert "\x07" not in summary
    assert SECRET not in summary
    # SECRET lives only in detail/context, never in the message the
    # summary derives from — so the redaction mask cannot appear here.
    assert len(summary.encode("utf-8")) <= 512


def test_detail_keeps_payload_for_logs_but_redacts_secrets() -> None:
    detail = _hostile_error().detail
    # The technical channel keeps the multi-line traceback-shaped payload
    # (AVUI-REL-008 sanitization still strips control sequences).
    assert "\n" in detail
    assert "Traceback (most recent call last)" in detail
    assert "\x1b" not in detail
    assert "\x07" not in detail
    assert SECRET not in detail
    assert REDACTION_MASK in detail


def test_context_stays_the_raw_technical_channel() -> None:
    # By design the context mapping is bounded-but-unsanitized: it is the
    # technical channel for logs/inspector, never rendered by a user
    # surface (spec 14 §15.1.2).
    context = _hostile_error().context
    assert context["token"] == SECRET
    assert context["nested"]["token"] == SECRET


def test_presentation_state_renders_marker_plus_summary() -> None:
    error = _hostile_error()
    machine = PresentationStateMachine()
    # The machine stores the message raw by design (caller duty); the
    # surface passes the already-safe summary.
    assert machine.set(PresentationState.ERROR, error.summary) is True
    rendered = machine.placeholder_text()
    assert rendered == f"{ERROR_MARKER} {error.summary}"
    assert "\n" not in rendered
    assert "\x1b" not in rendered
    assert SECRET not in rendered


def test_status_bar_field_text_is_sanitized_and_bounded() -> None:
    raw = "line one\nline two \x1b]0;pwn\x07 end"
    bounded = _bounded_safe_text(raw, 128)
    assert "\n" not in bounded
    assert "\x1b" not in bounded
    assert "\x07" not in bounded
    assert len(bounded.encode("utf-8")) <= 128
    # The surface layer bounds and sanitizes; redaction already happened
    # at the error layer, so the safe summary passes through intact.
    summary = _hostile_error().summary
    assert _bounded_safe_text(summary, 512) == summary


def test_boundary_record_contrasts_surface_and_diagnostics() -> None:
    site = make_boundary_site(BoundaryKind.CONTAINER, "box")
    diagnostics: list[AvuiError] = []
    boundary = ErrorBoundary(
        site,
        decide=lambda error: BoundaryPolicy.REPLACE,
        on_diagnostic=diagnostics.append,
    )

    def hostile_operation() -> bool:
        raise _hostile_error()

    result = boundary.run(hostile_operation)
    assert result.status is BoundaryStatus.CONTAINED
    assert result.completed is False
    error = result.error
    assert error is not None
    # The wrap preserves the stable code (AVUI-REL-012 provenance) but
    # never echoes the hostile payload: summary and detail both become
    # the stable single-line containment message.
    assert error.code == "runtime.widget_error"
    assert error.summary == "container boundary 'box' contained a failure"
    assert SECRET not in error.serialize()
    assert "Traceback" not in error.serialize()
    assert "\x1b" not in error.serialize()
    record = result.record
    # The user-visible surface projection carries the safe summary plus
    # the stable code (AVUI-REL-009) — and nothing else.
    assert record["code"] == error.code
    assert record["summary"] == error.summary
    assert "\n" not in record["detail"]
    assert SECRET not in record["detail"]
    # The audit sink saw exactly one diagnostic, before the policy
    # dispatch, with the same preserved code and no payload echo.
    assert len(diagnostics) == 1
    assert diagnostics[0].code == "runtime.widget_error"
    assert SECRET not in diagnostics[0].serialize()
    assert "Traceback" not in diagnostics[0].serialize()
