"""Shared bounded-text and structured-field preparation for observability.

One sanitization pipeline serves every observability signal (Table 14.20):
secret-bearing keys are masked through the canonical redactor, string values
and messages are made display-safe with the canonical text sanitizer, and
every retained string is bounded by deterministic UTF-8 truncation with the
visible U+2026 ellipsis used by the ``avui.error/v1`` contract.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeAlias

from avui.data.redaction import REDACTION_MASK, Redactor
from avui.errors import ArgumentError
from avui.text.sanitize import sanitize as sanitize_display

JsonScalar: TypeAlias = None | bool | int | float | str

_WHITESPACE = "\t\n\v\f\r"


def truncate_utf8(text: str, maximum: int) -> str:
    """Clip ``text`` to at most ``maximum`` UTF-8 bytes with a visible ellipsis."""

    encoded = text.encode("utf-8")
    if len(encoded) <= maximum:
        return text
    clipped = encoded[: maximum - 3].decode("utf-8", errors="ignore")
    return clipped + "…"


def sanitize_single_line(value: str, maximum: int, *, field: str) -> str:
    """Validate, flatten, sanitize, and bound one display-safe log string."""

    if not isinstance(value, str) or "\x00" in value:
        raise ArgumentError(
            f"{field} must be text without NUL",
            parameter=field,
            source="avui.observability",
        )
    flattened = "".join(
        " " if char in _WHITESPACE else char for char in value
    )
    bounded = truncate_utf8(sanitize_display(flattened), maximum)
    return bounded


def prepare_log_fields(
    fields: Mapping[str, JsonScalar] | None,
    redactor: Redactor,
    *,
    field_key_max: int,
    field_value_max: int,
    field_count_max: int,
) -> tuple[tuple[tuple[str, JsonScalar], ...], int]:
    """Return sanitized, bounded, canonically ordered fields plus the overflow count.

    Keys are bounded sanitized single-line text; string values under
    secret-bearing keys are replaced with the canonical redaction mask before
    retention, and every string value is display-safe and bounded. More than
    ``field_count_max`` entries are not retained; the excess is returned as
    the visible overflow count.
    """

    if fields is None:
        return (), 0
    if not isinstance(fields, Mapping):
        raise ArgumentError(
            "log fields must be a mapping of string keys to scalar values",
            parameter="fields",
            source="avui.observability",
        )
    prepared: list[tuple[str, JsonScalar]] = []
    overflow = 0
    for key in sorted(fields):
        bounded_key = sanitize_single_line(key, field_key_max, field="field key")
        value = fields[key]
        if value is None or isinstance(value, bool) or isinstance(value, int):
            prepared.append((bounded_key, value))
        elif isinstance(value, float):
            if value != value or value in (float("inf"), float("-inf")):
                raise ArgumentError(
                    "log field values must be finite",
                    parameter="fields",
                    source="avui.observability",
                    context={"key": bounded_key},
                )
            prepared.append((bounded_key, value))
        elif isinstance(value, str):
            if redactor.key_is_sensitive(key):
                prepared.append((bounded_key, REDACTION_MASK))
            else:
                prepared.append(
                    (
                        bounded_key,
                        sanitize_single_line(value, field_value_max, field="field value"),
                    )
                )
        else:
            raise ArgumentError(
                "log field values must be None, bool, int, float, or str",
                parameter="fields",
                source="avui.observability",
                context={"key": bounded_key},
            )
        if len(prepared) > field_count_max:
            prepared.pop()
            overflow += 1
    return tuple(prepared), overflow


def canonical_fields(
    fields: tuple[tuple[str, JsonScalar], ...],
) -> dict[str, JsonScalar]:
    return {key: value for key, value in fields}