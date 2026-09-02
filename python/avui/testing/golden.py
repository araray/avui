"""Dependency-free golden assertions for headless AVUI tests."""

from __future__ import annotations

from collections.abc import Sequence
from difflib import unified_diff
import json

from avui.backend.headless import HeadlessBackend, TrailingSpacePolicy
from avui.render.display_list import DisplayList


def _display(value: DisplayList | str) -> DisplayList:
    if isinstance(value, DisplayList):
        return value
    if isinstance(value, str):
        return DisplayList.deserialize(value)
    raise TypeError("display-list golden must be a DisplayList or serialized text")


def _pretty(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _assert_equal(expected: str, actual: str, label: str) -> None:
    if actual == expected:
        return
    difference = "".join(
        unified_diff(
            expected.splitlines(keepends=True),
            actual.splitlines(keepends=True),
            fromfile=f"expected-{label}",
            tofile=f"actual-{label}",
        )
    )
    raise AssertionError(f"{label} differs:\n{difference}")


def assert_plain_text(
    actual: HeadlessBackend | str,
    expected: str,
    *,
    trailing: TrailingSpacePolicy = TrailingSpacePolicy.TRIM,
) -> None:
    """Assert a headless canvas projection with a readable unified diff."""

    if not isinstance(expected, str):
        raise TypeError("plain-text golden must be text")
    if isinstance(actual, HeadlessBackend):
        rendered = actual.plain_text(trailing)
    elif isinstance(actual, str):
        rendered = actual
    else:
        raise TypeError("plain-text actual value must be a HeadlessBackend or text")
    _assert_equal(expected, rendered, "plain-text")


def assert_display_list(
    actual: DisplayList,
    expected: DisplayList | str,
    *,
    ignore_sequence: bool = False,
) -> None:
    """Assert one canonical display list, optionally ignoring frame identity."""

    if not isinstance(actual, DisplayList):
        raise TypeError("display-list actual value must be a DisplayList")
    if type(ignore_sequence) is not bool:
        raise TypeError("ignore_sequence must be a boolean")
    actual_json = actual.to_json()
    expected_json = _display(expected).to_json()
    if ignore_sequence:
        actual_json["seq"] = 0
        expected_json["seq"] = 0
    _assert_equal(_pretty(expected_json), _pretty(actual_json), "display-list")


def assert_frame_sequence(
    actual: Sequence[DisplayList],
    expected: Sequence[DisplayList | str],
    *,
    ignore_sequence: bool = False,
) -> None:
    """Assert a complete ordered headless frame history."""

    if isinstance(actual, (str, bytes)) or any(
        not isinstance(frame, DisplayList) for frame in actual
    ):
        raise TypeError("actual frames must contain DisplayList values")
    if isinstance(expected, (str, bytes)):
        raise TypeError("expected frames must be a display-list sequence")
    if len(actual) != len(expected):
        raise AssertionError(
            f"frame count differs: expected {len(expected)}, got {len(actual)}"
        )
    for index, (actual_frame, expected_frame) in enumerate(zip(actual, expected)):
        try:
            assert_display_list(
                actual_frame,
                expected_frame,
                ignore_sequence=ignore_sequence,
            )
        except AssertionError as error:
            raise AssertionError(f"frame {index}: {error}") from error


__all__ = ["assert_display_list", "assert_frame_sequence", "assert_plain_text"]
