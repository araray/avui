"""Executable pretty/traceback render transforms and their shared corpora
(OBS-031, AVUI-OBS-032).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from avui.data.transforms import (
    MAX_PRETTY_BREADTH,
    MAX_PRETTY_DEPTH,
    MAX_TRACEBACK_CHAIN,
    MAX_TRACEBACK_FRAMES,
    MAX_TRACEBACK_FRAMES_EDGE,
    MAX_TRACEBACK_LOCALS,
    TransformRegistry,
)

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "cpp/tests/data/transforms"


def _load(name: str) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in (DATA_DIR / name).read_text(encoding="utf-8").splitlines()
        if line
    ]


PRETTY_CASES = _load("pretty_corpus.jsonl")
TRACEBACK_CASES = _load("traceback_corpus.jsonl")


def _record(index: int) -> dict[str, Any]:
    return {
        "type": "ValueError",
        "code": "E%02d" % index,
        "category": "runtime",
        "summary": "summary %d" % index,
        "detail": "detail %d" % index,
        "context": {"attempt": index},
        "source": "test.py:%d" % index,
        "retrySafe": False,
        "remediation": "",
        "sanitized": True,
    }


def test_registry_names_carry_both_render_transforms() -> None:
    registry = TransformRegistry.with_builtins()
    names = registry.names
    assert "pretty" in names
    assert "traceback" in names


@pytest.mark.parametrize("case", PRETTY_CASES, ids=lambda case: case["name"])
def test_shared_pretty_corpus_renders_byte_identically(case: dict[str, Any]) -> None:
    registry = TransformRegistry.with_builtins()
    result = registry.apply("pretty", case["input"])
    assert result.ok
    assert result.value == case["expect"]


@pytest.mark.parametrize("case", TRACEBACK_CASES, ids=lambda case: case["name"])
def test_shared_traceback_corpus_renders_byte_identically(case: dict[str, Any]) -> None:
    registry = TransformRegistry.with_builtins()
    result = registry.apply("traceback", case["chain"])
    assert result.ok
    assert result.value == case["expect"]


def test_pretty_renders_deterministically_across_runs() -> None:
    registry = TransformRegistry.with_builtins()
    value = {"b": [1, {"c": 2}], "a": "x", "n": None, "t": True, "f": 0.5}
    first = registry.apply("pretty", value).value
    second = TransformRegistry.with_builtins().apply("pretty", value).value
    assert first == second


def test_pretty_root_scalar_and_nested_shape() -> None:
    registry = TransformRegistry.with_builtins()
    assert registry.apply("pretty", 42).value == "int 42"
    assert registry.apply("pretty", None).value == "null"
    assert registry.apply("pretty", True).value == "bool true"
    assert registry.apply("pretty", 3.5).value == "float 3.5"
    assert registry.apply("pretty", "x").value == 'string "x"'
    rendered = registry.apply(
        "pretty", {"a": 1, "b": [1, 2], "c": "x", "d": None, "e": True, "f": 3.5}
    ).value
    assert rendered == (
        "object (6)\n"
        "  a: int 1\n"
        "  b: array (2)\n"
        "    [0] int 1\n"
        "    [1] int 2\n"
        '  c: string "x"\n'
        "  d: null\n"
        "  e: bool true\n"
        "  f: float 3.5"
    )


def test_pretty_breadth_overflow_marks_hidden_children() -> None:
    registry = TransformRegistry.with_builtins()
    wide = {("key%02d" % i): i for i in range(MAX_PRETTY_BREADTH + 5)}
    rendered = registry.apply("pretty", wide).value
    assert "… +5 more" in rendered
    assert "key31: int 31" in rendered
    assert "key32: int 32" not in rendered


def test_pretty_depth_marks_the_ninth_container_level() -> None:
    registry = TransformRegistry.with_builtins()
    deep: dict[str, Any] = {}
    cursor = deep
    for _ in range(MAX_PRETTY_DEPTH + 1):
        cursor["child"] = {}
        cursor = cursor["child"]
    cursor["leaf"] = 1
    rendered = registry.apply("pretty", deep).value
    assert rendered.count("object (1)") == MAX_PRETTY_DEPTH
    assert "object …" in rendered
    assert rendered.endswith("object …")


def test_pretty_escapes_strings_and_drops_controls() -> None:
    registry = TransformRegistry.with_builtins()
    assert registry.apply("pretty", 'say "hi" \\ ok').value == (
        'string "say \\"hi\\" \\\\ ok"'
    )
    rendered = registry.apply("pretty", "y" * 200).value
    assert rendered == 'string "' + "y" * 200 + '"'
    dropped = registry.apply("pretty", "keep\x01\x02gone\x7f").value
    assert dropped == 'string "keepgone"'


def test_traceback_header_summary_and_group_markers() -> None:
    registry = TransformRegistry.with_builtins()
    rendered = registry.apply("traceback", [_record(1)]).value
    assert rendered.startswith("traceback (1 exceptions)\n")
    assert "exception 1/1 ValueError E01 (runtime)" in rendered
    nested = dict(_record(2), exceptions=[_record(3)])
    rendered = registry.apply("traceback", [_record(1), nested]).value
    assert "traceback (3 exceptions)" in rendered
    assert "  group (2 nested exceptions)" not in rendered  # one nested child
    assert "group (1 nested exceptions)" in rendered
    assert "exception 3/3" in rendered


def test_traceback_elides_frames_middle_out() -> None:
    registry = TransformRegistry.with_builtins()
    frames = [
        {"location": "f%02d.c" % i, "function": "fn%02d" % i}
        for i in range(MAX_TRACEBACK_FRAMES + 8)
    ]
    rendered = registry.apply(
        "traceback", [dict(_record(1), frames=frames)]
    ).value
    elided = MAX_TRACEBACK_FRAMES + 8 - 2 * MAX_TRACEBACK_FRAMES_EDGE
    assert "… %d frames elided" % elided in rendered
    assert "frame 16:" in rendered
    assert "frame 17:" not in rendered
    assert "frame 25:" in rendered
    assert "frame 40:" in rendered


def test_traceback_bounds_locals_and_clips_values() -> None:
    registry = TransformRegistry.with_builtins()
    locals_wide = {("v%02d" % i): "value-%d" % i for i in range(MAX_TRACEBACK_LOCALS + 4)}
    frames = [{"location": "a.c", "function": "af", "locals": locals_wide}]
    rendered = registry.apply(
        "traceback", [dict(_record(1), frames=frames)]
    ).value
    assert "v09 = \"value-9\"" in rendered
    assert "… +4 more" in rendered
    clipped = registry.apply(
        "traceback",
        [dict(_record(1), frames=[{"location": "a.c", "function": "af", "locals": {"blob": "z" * 200}}])],
    ).value
    assert 'blob = "' + "z" * 76 + "…" in clipped


@pytest.mark.parametrize(
    ("chain", "fragment"),
    [
        ([dict(_record(0), sanitized=False)], "is not marked sanitized"),
        ([dict(_record(0)), {"bogus": 1}], "unknown key 'bogus'"),
        ([dict(_record(0)), dict(_record(1), summary=5)], "key 'summary' must be a string"),
        ([dict(_record(0)), dict(_record(1), retrySafe="yes")], "key 'retrySafe' must be a boolean"),
        ([dict(_record(0)), dict(_record(1), context={"k": [1]})], "values must be scalars"),
        (list(range(17)), "record 1 must be an object"),
        ("nope", "expects an array of exception records"),
        ([dict(_record(0)), dict(_record(1), notes=[3])], "key 'notes' must be an array of strings"),
        ([dict(_record(0)), dict(_record(1), frames=[{"location": 5}])], "key 'location' must be a string"),
        ([dict(_record(0)), dict(_record(1), frames=[{"nope": 1}])], "unknown key 'nope'"),
        ([dict(_record(0)), dict(_record(1), exceptions="x")], "key 'exceptions' must be an array"),
        ([dict(_record(i)) for i in range(MAX_TRACEBACK_CHAIN + 1)], "chain exceeds %d records" % MAX_TRACEBACK_CHAIN),
    ],
)
def test_traceback_failures_are_stable_and_typed(chain: Any, fragment: str) -> None:
    registry = TransformRegistry.with_builtins()
    result = registry.apply("traceback", chain)
    assert not result.ok
    assert fragment in result.error


def test_traceback_chain_boundary_is_inclusive() -> None:
    registry = TransformRegistry.with_builtins()
    full = [dict(_record(i)) for i in range(MAX_TRACEBACK_CHAIN)]
    assert registry.apply("traceback", full).ok
    assert "exception %d/%d" % (MAX_TRACEBACK_CHAIN, MAX_TRACEBACK_CHAIN) in (
        registry.apply("traceback", full).value
    )
