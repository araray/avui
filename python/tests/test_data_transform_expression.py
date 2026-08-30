"""Executable restricted value-transform grammar parity and bounds."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from avui.data.transform_expression import (
    TRANSFORM_FUNCTIONS,
    TransformCompileError,
    TransformGrammarLimits,
    compile_transform_expression,
    eval_transform_expression,
)


ROOT = Path(__file__).resolve().parents[2]
CASES: list[dict[str, Any]] = [
    json.loads(line)
    for line in (ROOT / "cpp/tests/data/transforms/transform_corpus.jsonl")
    .read_text(encoding="utf-8")
    .splitlines()
    if line
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_shared_transform_corpus_compiles_and_evaluates(case: dict[str, Any]) -> None:
    if not case["accept"]:
        with pytest.raises(TransformCompileError):
            compile_transform_expression(case["expr"])
        return
    expression = compile_transform_expression(case["expr"])
    assert expression.source == case["expr"]
    assert 1 <= expression.node_count <= 64
    result = expression.eval(case["input"])
    if "expect_error" in case:
        assert not result.ok
        assert case["expect_error"] in result.error
    else:
        assert result.ok
        assert result.value == case["expect"]


def test_expression_bounds_and_one_shot_failure_are_total() -> None:
    with pytest.raises(TransformCompileError, match="source length"):
        compile_transform_expression(
            "value" * 20, TransformGrammarLimits(max_source_chars=8)
        )
    with pytest.raises(TransformCompileError, match="node ceiling"):
        compile_transform_expression(
            "not not not value", TransformGrammarLimits(max_nodes=2)
        )
    expression = compile_transform_expression("value.a and value.b")
    result = expression.eval(
        {"a": True, "b": True}, TransformGrammarLimits(max_eval_steps=1)
    )
    assert not result.ok and "transform.budget" in result.error
    invalid = eval_transform_expression("open('/tmp/x')", None)
    assert not invalid.ok and "unknown name" in invalid.error
    non_json = compile_transform_expression("value").eval(object())
    assert not non_json.ok and "transform.value" in non_json.error
    nonfinite = compile_transform_expression("value").eval(math.nan)
    assert not nonfinite.ok and "transform.value" in nonfinite.error
    overflow = compile_transform_expression("round(1e308, 308)").eval(None)
    assert not overflow.ok and "transform.value" in overflow.error

    unicode_limits = TransformGrammarLimits(max_source_chars=3)
    assert compile_transform_expression("'é'", unicode_limits).eval(None).value == "é"
    with pytest.raises(TransformCompileError, match="source length"):
        compile_transform_expression(
            "'é'", TransformGrammarLimits(max_source_chars=2)
        )


def test_whitelist_is_closed_and_has_no_host_language_entrypoints() -> None:
    assert TRANSFORM_FUNCTIONS == {
        "len",
        "abs",
        "min",
        "max",
        "round",
        "startswith",
        "match",
    }
    for source in (
        "__import__('os')",
        "value.__class__",
        "open('/tmp/x')",
        "[item for item in value]",
        "value + 1",
    ):
        with pytest.raises(TransformCompileError):
            compile_transform_expression(source)
