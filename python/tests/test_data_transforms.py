"""Registered safe-transform service parity (AVUI-DAT-035)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
import math
from typing import Any

import pytest

from avui.data import (
    TransformError,
    TransformPlacement,
    TransformRegistry,
    TransformResult,
)


def test_registry_lookup_application_conflicts_and_total_failures() -> None:
    registry = TransformRegistry.with_builtins()
    assert registry.contains("clamp")
    assert registry.lookup("round") is not None
    assert registry.lookup("missing") is None
    assert registry.placement("clamp") is TransformPlacement.INLINE
    assert registry.placement("missing") is None
    unknown = registry.apply("missing", 1)
    assert not unknown.ok and "transform.unknown" in unknown.error
    with pytest.raises(TransformError, match="duplicate"):
        registry.add("clamp", lambda value, _args: TransformResult.success(value))
    with pytest.raises(TransformError, match="required"):
        registry.add("", lambda value, _args: TransformResult.success(value))

    registry.add(
        "double_it",
        lambda value, _args: TransformResult.success(value * 2),
        overwrite=True,
    )
    assert registry.apply("double_it", 21).value == 42
    registry.add(
        "raises",
        lambda _value, _args: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    failed = registry.apply("raises", None)
    assert not failed.ok and "transform.failure" in failed.error
    registry.add("non-json", lambda _value, _args: TransformResult.success(object()))
    assert not registry.apply("non-json", None).ok
    assert not registry.apply("double_it", math.nan).ok
    assert registry.names == tuple(sorted(registry.names))

    registry.add(
        "heavy",
        lambda value, _args: TransformResult.success(value),
        placement=TransformPlacement.MANAGED_WORKER,
    )
    assert registry.placement("heavy") is TransformPlacement.MANAGED_WORKER
    with pytest.raises(TypeError, match="placement"):
        registry.add(
            "bad-placement",
            lambda value, _args: TransformResult.success(value),
            placement="worker",  # type: ignore[arg-type]
        )


def test_transform_replacement_affects_only_the_next_application() -> None:
    registry = TransformRegistry()

    def first(value: Any, _args: Mapping[str, Any]) -> TransformResult:
        registry.add(
            "app.self-replacing",
            lambda _value, _next_args: TransformResult.success("replacement"),
            overwrite=True,
        )
        return TransformResult.success(value)

    registry.add("app.self-replacing", first)
    assert registry.apply("app.self-replacing", 7).value == 7
    assert registry.apply("app.self-replacing", 8).value == "replacement"


def test_builtin_numeric_format_path_projection_and_boolean_coverage() -> None:
    registry = TransformRegistry.with_builtins()
    assert registry.apply("to_number", "3.5").value == 3.5
    assert not registry.apply("to_number", "3.5x").ok
    assert registry.apply("round", 2.5).value == 3.0
    assert registry.apply("round", -2.5).value == -3.0
    assert registry.apply("scale", 2, {"factor": 3, "offset": 1}).value == 7.0
    assert registry.apply("clamp", 150, {"min": 0, "max": 100}).value == 100.0
    assert registry.apply("format_fixed", 3.14159, {"precision": 2}).value == "3.14"
    assert registry.apply("percent", 25, {"total": 200}).value == "13%"
    assert registry.apply("format_bytes", 2048).value == "2.0 KiB"
    assert registry.apply("format_time", 3_661_000).value == "01:01:01"
    assert (
        registry.apply("path", {"a": {"rows": [4, 7]}}, {"path": "a.rows[1]"}).value
        == 7
    )
    assert (
        registry.apply(
            "path", {"a/b": [{"~name": 9}]}, {"path": "/a~1b/0/~0name"}
        ).value
        == 9
    )
    assert registry.apply("path", {}, {"path": "missing"}).value is None
    assert registry.apply("coalesce", None, {"default": "n/a"}).value == "n/a"
    assert registry.apply("coalesce", "x").value == "x"
    projected = registry.apply(
        "project", {"a": 1, "b": 2, "c": 3}, {"columns": ["a", "c"]}
    )
    assert projected.value == {"a": 1, "c": 3}
    assert registry.apply("not", True).value is False
    assert registry.apply("not", None).value is True
    assert not registry.apply("clamp", "nope").ok


def test_map_and_filter_compose_only_registered_names() -> None:
    registry = TransformRegistry.with_builtins()
    mapped = registry.apply("map", ["1", "2", "3"], {"transform": "to_number"})
    assert mapped.ok and mapped.value == [1.0, 2.0, 3.0]

    def is_even(value: Any, _args: Mapping[str, Any]) -> TransformResult:
        return TransformResult.success(type(value) is int and value % 2 == 0)

    registry.add("is_even", is_even)
    filtered = registry.apply("filter", [1, 2, 3, 4], {"predicate": "is_even"})
    assert filtered.ok and filtered.value == [2, 4]
    assert not registry.apply("map", [1], {"transform": "eval"}).ok
    assert not registry.apply("map", 5, {"transform": "to_number"}).ok


def test_transform_inputs_outputs_and_arguments_are_defensively_bounded() -> None:
    registry = TransformRegistry()
    captured: list[Any] = []

    def mutate(value: Any, args: Mapping[str, Any]) -> TransformResult:
        value.append("inside")
        captured.append(args)
        return TransformResult.success(value)

    registry.add("mutate", mutate)
    original = ["outside"]
    arguments = {"nested": [1]}
    result = registry.apply("mutate", original, arguments)
    assert result.value == ["outside", "inside"]
    assert original == ["outside"] and arguments == {"nested": [1]}
    result.value.append("caller")
    assert original == ["outside"]
    assert not registry.apply("mutate", [], {1: "bad"}).ok  # type: ignore[dict-item]
    assert not registry.apply("mutate", 2**64).ok

    registry.add(
        "nonfinite",
        lambda _value, _args: TransformResult.success(math.inf),
    )
    nonfinite = registry.apply("nonfinite", None)
    assert not nonfinite.ok and "transform.value" in nonfinite.error

    cyclic: list[Any] = []
    cyclic.append(cyclic)
    assert not registry.apply("mutate", cyclic).ok
    deep: Any = None
    for _depth in range(65):
        deep = [deep]
    bounded_value = registry.apply("mutate", deep)
    assert not bounded_value.ok and "structural bounds" in bounded_value.error
    assert not registry.apply("mutate", "\ud800").ok

    class ExplodingMapping(Mapping[str, Any]):
        def __getitem__(self, key: str) -> Any:
            raise KeyError(key)

        def __iter__(self) -> Iterator[str]:
            raise RuntimeError("boom")

        def __len__(self) -> int:
            return 1

    exploded = registry.apply("mutate", [], ExplodingMapping())
    assert not exploded.ok and "transform.args" in exploded.error
    too_deep = ".".join("a" for _ in range(129))
    bounded = TransformRegistry.with_builtins().apply("path", {}, {"path": too_deep})
    assert not bounded.ok and "segment ceiling" in bounded.error
    too_long = TransformRegistry.with_builtins().apply(
        "path", {}, {"path": "a" * 513}
    )
    assert not too_long.ok and "512 characters" in too_long.error
    assert TransformRegistry.with_builtins().apply(
        "path", {}, {"path": "é" * 512}
    ).ok
    assert not TransformRegistry.with_builtins().apply(
        "path", {}, {"path": "é" * 513}
    ).ok
