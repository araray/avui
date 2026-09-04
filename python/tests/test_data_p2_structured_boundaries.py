"""Structured public-error boundaries for parsers, transforms, and redaction.

Focused boundary coverage for the P2 packet (AVUI-PY-007): every public
argument rejection in ``avui/data/{redaction,parsers,transforms,
transform_expression,transform_executor,regex_lite}.py`` is a structured
``ArgumentError`` (catch-compatible with both ``TypeError`` and
``ValueError``), carries a stable ``parameter``/``source`` context, and never
replaces process-fatal propagation or the total parser/run-error diagnostics.
"""

from __future__ import annotations

import threading

import pytest

from avui.data import (
    BudgetRegex,
    ExplicitValueStreamRedactor,
    ParseOutcome,
    ParserPipeline,
    ParserSpec,
    RedactionPolicy,
    Redactor,
    RegexCompileError,
    TransformExecutor,
    TransformGrammarLimits,
    TransformRegistry,
    TransformResult,
    compile_transform_expression,
    eval_transform_expression,
    parse_bytes,
    sanitize_for_parsing,
)
from avui.data.transform_expression import TransformCompileError
from avui.errors import ArgumentError, ErrorCategory, ErrorScope, LifecycleError


def _assert_argument_error(
    error: ArgumentError,
    *,
    parameter: str,
    source: str,
) -> None:
    assert error.code == "validation.failed"
    assert error.category is ErrorCategory.CONFIG
    assert error.scope is ErrorScope.PROPERTY
    assert error.retry_safe is True
    assert error.context["parameter"] == parameter
    assert error.context["source"] == source


def test_redaction_policy_arguments_are_structured() -> None:
    with pytest.raises(ArgumentError) as extra_keys:
        RedactionPolicy(extra_keys=("k", 1))  # type: ignore[arg-type]
    _assert_argument_error(
        extra_keys.value, parameter="extra_keys", source="avui.data.RedactionPolicy"
    )
    with pytest.raises(ArgumentError) as secret_values:
        RedactionPolicy(secret_values="secret")  # type: ignore[arg-type]
    _assert_argument_error(
        secret_values.value,
        parameter="secret_values",
        source="avui.data.RedactionPolicy",
    )
    with pytest.raises(ArgumentError) as mask:
        RedactionPolicy(mask="")
    _assert_argument_error(
        mask.value, parameter="mask", source="avui.data.RedactionPolicy"
    )
    with pytest.raises(ArgumentError) as resolved:
        RedactionPolicy().with_secret_values(["s"])  # type: ignore[arg-type]
    _assert_argument_error(
        resolved.value,
        parameter="values",
        source="avui.data.RedactionPolicy.with_secret_values",
    )


def test_redaction_argument_errors_stay_catch_compatible() -> None:
    with pytest.raises(TypeError):
        Redactor().key_is_sensitive(1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        RedactionPolicy(mask="")


def test_redactor_payload_and_text_arguments_are_structured() -> None:
    redactor = Redactor(RedactionPolicy(secret_values=("hunter2",)))
    with pytest.raises(ArgumentError) as payload:
        redactor.redact({"a": float("nan")})
    _assert_argument_error(
        payload.value, parameter="value", source="avui.data.Redactor"
    )
    with pytest.raises(ArgumentError) as text:
        redactor.redact_explicit_text(b"secret")  # type: ignore[arg-type]
    _assert_argument_error(
        text.value,
        parameter="text",
        source="avui.data.Redactor.redact_explicit_text",
    )
    with pytest.raises(ArgumentError) as key:
        redactor.key_is_sensitive(1)  # type: ignore[arg-type]
    _assert_argument_error(
        key.value,
        parameter="key",
        source="avui.data.Redactor.key_is_sensitive",
    )
    assert redactor.redact({"token": "hunter2"})["token"] == "***REDACTED***"


def test_stream_redactor_arguments_and_lifecycle_are_structured() -> None:
    with pytest.raises(ArgumentError) as encodable:
        ExplicitValueStreamRedactor(
            RedactionPolicy(secret_values=("café",)), encoding="ascii"
        )
    _assert_argument_error(
        encodable.value,
        parameter="policy",
        source="avui.data.ExplicitValueStreamRedactor",
    )
    redactor = ExplicitValueStreamRedactor(RedactionPolicy(secret_values=("secret",)))
    with pytest.raises(ArgumentError) as chunk:
        redactor.push("secret")  # type: ignore[arg-type]
    _assert_argument_error(
        chunk.value,
        parameter="chunk",
        source="avui.data.ExplicitValueStreamRedactor.push",
    )
    assert redactor.push(b"hook: secret\n") == b"hook: ***REDACTED***"
    assert redactor.finish() == b"\n"
    redactor.finish()
    with pytest.raises(LifecycleError) as closed:
        redactor.push(b"later")
    assert closed.value.code == "runtime.redaction_stream_closed"
    assert closed.value.context == {"operation": "push"}


def test_parse_outcome_arguments_are_structured() -> None:
    for kwargs, parameter in (
        ({"skipped": -1}, "skipped"),
        ({"malformed": 1.5}, "malformed"),
        ({"run_error": "yes"}, "run_error"),
        ({"error": 1}, "error"),
    ):
        with pytest.raises(ArgumentError) as failure:
            ParseOutcome(**kwargs)  # type: ignore[arg-type]
        _assert_argument_error(
            failure.value, parameter=parameter, source="avui.data.ParseOutcome"
        )


def test_sanitizer_and_pipeline_input_arguments_are_structured() -> None:
    with pytest.raises(ArgumentError) as sanitizer_input:
        sanitize_for_parsing(12)  # type: ignore[arg-type]
    _assert_argument_error(
        sanitizer_input.value,
        parameter="value",
        source="avui.data.sanitize_for_parsing",
    )
    assert sanitize_for_parsing(b"\xff\x1b]0;hidden\x07ok") == "\ufffdok"

    pipeline = ParserPipeline(ParserSpec(kind="jsonl"), max_bytes=16)
    with pytest.raises(ArgumentError) as chunk:
        pipeline.feed_bytes("text")  # type: ignore[arg-type]
    _assert_argument_error(
        chunk.value, parameter="chunk", source="avui.data.ParserPipeline.feed_bytes"
    )
    with pytest.raises(ArgumentError) as feed:
        pipeline.parser.feed(b"bytes")  # type: ignore[arg-type]
    _assert_argument_error(
        feed.value, parameter="text", source="avui.data.RecordParser.feed"
    )
    pipeline.feed_bytes(b'{"a": 1}\n')
    assert pipeline.take_records() == ({"a": 1},)
    pipeline.feed_bytes(b"x" * 20)
    outcome = pipeline.finish()
    assert outcome.run_error is True
    assert "exceeded 16 bytes" in outcome.error


def test_non_finite_json_constants_stay_total_diagnostics() -> None:
    document = parse_bytes(b'{"v": NaN}\n', ParserSpec(kind="json"))
    assert document.run_error is True
    assert document.error == "json: undecodable document"
    assert document.malformed == 1

    line = parse_bytes(b"Infinity\n", ParserSpec(kind="jsonl"))
    assert line.run_error is False
    assert line.malformed == 1
    assert line.records[0]["_error"] == "jsonl: malformed line"


def test_transform_registry_arguments_are_structured() -> None:
    registry = TransformRegistry()
    with pytest.raises(ArgumentError) as description:
        registry.add("t", lambda value, args: TransformResult.success(value), 3)  # type: ignore[arg-type]
    _assert_argument_error(
        description.value,
        parameter="description",
        source="avui.data.TransformRegistry.add",
    )
    with pytest.raises(ArgumentError) as overwrite:
        registry.add(
            "t", lambda value, args: TransformResult.success(value), "d", overwrite=1
        )  # type: ignore[arg-type]
    _assert_argument_error(
        overwrite.value,
        parameter="overwrite",
        source="avui.data.TransformRegistry.add",
    )
    with pytest.raises(ArgumentError) as placement:
        registry.add(
            "t",
            lambda value, args: TransformResult.success(value),
            "d",
            placement="inline",  # type: ignore[arg-type]
        )
    _assert_argument_error(
        placement.value,
        parameter="placement",
        source="avui.data.TransformRegistry.add",
    )
    with pytest.raises(ArgumentError) as lookup:
        registry.lookup(1)  # type: ignore[arg-type]
    _assert_argument_error(
        lookup.value, parameter="name", source="avui.data.TransformRegistry.lookup"
    )
    with pytest.raises(ArgumentError) as placement_name:
        registry.placement(1)  # type: ignore[arg-type]
    _assert_argument_error(
        placement_name.value,
        parameter="name",
        source="avui.data.TransformRegistry.placement",
    )
    with pytest.raises(ArgumentError) as apply_name:
        registry.apply(1, None)  # type: ignore[arg-type]
    _assert_argument_error(
        apply_name.value, parameter="name", source="avui.data.TransformRegistry.apply"
    )
    with pytest.raises(TypeError):
        registry.contains(1)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError) as diagnostic:
        TransformResult.failure("")
    _assert_argument_error(
        diagnostic.value,
        parameter="error",
        source="avui.data.TransformResult.failure",
    )


def test_transform_callback_failure_classification_is_preserved() -> None:
    registry = TransformRegistry.with_builtins()
    result = registry.apply("to_number", "not-a-number")
    assert result.ok is False
    assert result.error == "transform.type: to_number cannot parse 'not-a-number'"

    def hostile(value: object, args: object) -> TransformResult:
        raise ValueError("hostile callback diagnostic")

    registry.add("hostile", hostile)
    contained = registry.apply("hostile", 1)
    assert contained.ok is False
    assert "hostile callback diagnostic" in contained.error

    def fatal(value: object, args: object) -> TransformResult:
        raise KeyboardInterrupt

    registry.add("fatal", fatal)
    with pytest.raises(KeyboardInterrupt):
        registry.apply("fatal", 1)


def test_transform_grammar_limit_arguments_are_structured() -> None:
    for name in (
        "max_source_chars",
        "max_nodes",
        "max_eval_steps",
        "match_regex_budget",
    ):
        kwargs: dict[str, int] = {name: 0}
        with pytest.raises(ArgumentError) as limits:
            TransformGrammarLimits(**kwargs)
        _assert_argument_error(
            limits.value, parameter=name, source="avui.data.TransformGrammarLimits"
        )
        with pytest.raises(ArgumentError) as fractional:
            TransformGrammarLimits(**{name: 1.5})  # type: ignore[arg-type]
        _assert_argument_error(
            fractional.value, parameter=name, source="avui.data.TransformGrammarLimits"
        )


def test_compile_error_and_expression_arguments_are_structured() -> None:
    with pytest.raises(ArgumentError) as message:
        TransformCompileError("")  # type: ignore[arg-type]
    _assert_argument_error(
        message.value, parameter="message", source="avui.data.TransformCompileError"
    )
    with pytest.raises(ArgumentError) as position:
        TransformCompileError("boom", -1)
    _assert_argument_error(
        position.value, parameter="position", source="avui.data.TransformCompileError"
    )
    with pytest.raises(ArgumentError) as source:
        compile_transform_expression(b"1")  # type: ignore[arg-type]
    _assert_argument_error(
        source.value,
        parameter="source",
        source="avui.data.compile_transform_expression",
    )
    with pytest.raises(ArgumentError) as typed_limits:
        compile_transform_expression("1", limits=object())  # type: ignore[arg-type]
    _assert_argument_error(
        typed_limits.value,
        parameter="limits",
        source="avui.data.compile_transform_expression",
    )


def test_eval_transform_expression_argument_behavior_is_unchanged() -> None:
    result = eval_transform_expression(b"1", 1)  # type: ignore[arg-type]
    assert result.ok is False
    assert result.error == "transform expression source must be a string"
    result = eval_transform_expression("1", 1, limits=object())  # type: ignore[arg-type]
    assert result.ok is False
    assert result.error == "transform expression limits must be typed"
    assert eval_transform_expression("1", 1).value == 1


def _executor_with_blocked_task() -> tuple[
    TransformExecutor, threading.Event, threading.Event
]:
    entered = threading.Event()
    release = threading.Event()
    executor = TransformExecutor(max_workers=1, max_pending=2)

    def block() -> None:
        entered.set()
        release.wait(5)

    executor.submit(block)
    assert entered.wait(5)
    return executor, release, entered


def test_executor_arguments_are_structured_and_saturation_reported() -> None:
    with pytest.raises(ValueError) as workers:
        TransformExecutor(max_workers=0)
    _assert_argument_error(
        workers.value, parameter="max_workers", source="avui.data.TransformExecutor"
    )
    with pytest.raises(ValueError) as pending:
        TransformExecutor(max_pending=0)
    _assert_argument_error(
        pending.value, parameter="max_pending", source="avui.data.TransformExecutor"
    )
    executor, release, _ = _executor_with_blocked_task()
    try:
        assert executor.submit(lambda: None)
        assert not executor.submit(lambda: None)
        assert executor.counters.rejected == 1
        with pytest.raises(ArgumentError) as task:
            executor.submit("not-callable")  # type: ignore[arg-type]
        _assert_argument_error(
            task.value, parameter="task", source="avui.data.TransformExecutor.submit"
        )
        with pytest.raises(TypeError):
            executor.shutdown(cancel="yes")  # type: ignore[arg-type]
    finally:
        release.set()
        executor.shutdown(cancel=True)
    assert executor.counters.completed >= 1
    with pytest.raises(ArgumentError) as cancel:
        executor.shutdown(cancel=1)  # type: ignore[arg-type]
    _assert_argument_error(
        cancel.value,
        parameter="cancel",
        source="avui.data.TransformExecutor.shutdown",
    )


def test_bounded_regex_arguments_are_structured() -> None:
    with pytest.raises(ArgumentError) as pattern:
        BudgetRegex(1)  # type: ignore[arg-type]
    _assert_argument_error(
        pattern.value, parameter="pattern", source="avui.data.BudgetRegex"
    )
    with pytest.raises(ArgumentError) as multiline:
        BudgetRegex("a", multiline=1)  # type: ignore[arg-type]
    _assert_argument_error(
        multiline.value, parameter="multiline", source="avui.data.BudgetRegex"
    )
    with pytest.raises(ArgumentError) as subject:
        BudgetRegex("a").search(1)  # type: ignore[arg-type]
    _assert_argument_error(
        subject.value, parameter="subject", source="avui.data.BudgetRegex.search"
    )
    with pytest.raises(ValueError) as budget:
        BudgetRegex("a").search("a", -1)
    _assert_argument_error(
        budget.value, parameter="budget", source="avui.data.BudgetRegex.search"
    )


def test_bounded_regex_budget_and_declaration_bounds_hold() -> None:
    match = BudgetRegex("(a+)+b").search("a" * 32 + "c", 1_000)
    assert match.budget_exceeded is True
    assert not match.matched
    with pytest.raises(RegexCompileError):
        BudgetRegex("a" * 4_097)
