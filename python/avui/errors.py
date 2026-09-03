"""Structured public exception hierarchy and the ``avui.error/v1`` contract.

This module freezes the common structured error contract shared by the
Python and C++ realizations and consumed by the future stable C ABI:

* the exception hierarchy rooted at :class:`AvuiError` carries the fields of
  spec file 13 §14.3.6 (stable code, category, structured context, source
  provenance, retry-safety flag, remediation hint) plus the Table 15.1 scope
  classification required by AVUI-REL-001 (``scope``);
* :meth:`AvuiError.to_error_record` projects every error onto Schema 15.1
  (``avui.error/v1``, spec file 14 §15.1.2) and :meth:`AvuiError.serialize`
  renders that record as deterministic canonical JSON (sorted keys, compact
  separators, raw UTF-8);
* :func:`validate_error_record` and :meth:`AvuiError.from_record` close the
  record grammar so documents crossing runtimes or corpora are validated
  atomically before use;
* every Schema 15.1 text field is sanitized before retention (AVUI-REL-008):
  resolved secret values supplied through ``secret_values`` are replaced with
  the canonical redaction mask (``${secret:...}`` references are data, not
  secrets, and are preserved), ANSI/OSC sequences are stripped and remaining
  C0/C1 controls are visibly replaced with U+FFFD by the canonical text
  sanitizer of :mod:`avui.text.sanitize`, ``summary`` is additionally
  collapsed to a single bounded line, and free-text fields are bounded by
  deterministic UTF-8 truncation with a visible ellipsis;
* ``summary`` is the user-safe single-line form and ``detail`` the technical
  form (AVUI-REL-009); the raw exception message and the structured
  ``context`` mapping stay bounded-but-unsanitized as the technical channel
  because user-facing surfaces render only ``summary`` plus ``code``.

The ``category`` attribute remains the closed C-ABI/protocol category set
(``runtime | config | protocol | io | capability``, Schema 12.1 of spec file
11 and Table 17.16 of spec file 16) so the hierarchy keeps mirroring the ABI
error object; ``scope`` carries the Table 15.1 classification and is the
value serialized as ``category`` in the ``avui.error/v1`` record.

Constructor rejections are structured :class:`ArgumentError` failures, which
subclass both ``TypeError`` and ``ValueError`` so existing catch
compatibility is preserved. The module never catches ``BaseException`` and
never converts process-fatal conditions into ordinary errors: cause chains
are read lazily from the normal Python chaining attributes and only
described, never swallowed (see :func:`is_process_fatal`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from enum import Enum
from types import MappingProxyType
from typing import ClassVar, NoReturn, TypeAlias, cast

from avui.text.sanitize import ControlPolicy, SanitizeOptions
from avui.text.sanitize import sanitize as sanitize_display

JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]

ERROR_SCHEMA = "avui.error/v1"
_MAX_CODE_BYTES = 128
_MAX_SUMMARY_BYTES = 512
_MAX_MESSAGE_BYTES = 16 * 1024
_MAX_DETAIL_BYTES = 16 * 1024
_MAX_REMEDIATION_BYTES = 4 * 1024
_MAX_CONTEXT_BYTES = 16 * 1024
_MAX_ADDRESS_BYTES = 1024
_MAX_SOURCE_BYTES = 1024
_MAX_STABLE_ID_BYTES = 256
_MAX_LIFECYCLE_BYTES = 256
_MAX_TRACE_ID_BYTES = 256
_MAX_CONFIG_FILE_BYTES = 512
_MAX_SEQUENCE = (1 << 64) - 1
_MAX_SOURCE_POSITION = (1 << 32) - 1
_MAX_CAUSE_DEPTH = 8
_MAX_CAUSE_TYPE_BYTES = 128
_MAX_CAUSE_MESSAGE_BYTES = 1024
_MAX_SECRET_VALUES = 64
_MAX_SECRET_VALUE_BYTES = 4096
_REDACTION_MASK = "***REDACTED***"
_DOTTED_CODE = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)+$")
_CATALOG_CODE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$")
_SEQUENCE_KEYS = ("event", "command", "sample")
# Single-line collapse uses ASCII whitespace only so the C++ realization
# performs byte-identical collapsing; Unicode line separators survive into
# `detail` (multi-line) and are not treated as line breaks in `summary`.
_WHITESPACE = " \t\n\r\v\f"
_CAUSE_KEYS = frozenset({"type", "message"})
_OBJECT_KEYS = frozenset({"address", "stableId", "configSource"})
_CONFIG_SOURCE_KEYS = frozenset({"file", "line", "column"})
_RECORD_KEYS = frozenset(
    {
        "schema",
        "code",
        "category",
        "summary",
        "detail",
        "object",
        "lifecycleState",
        "sequence",
        "traceId",
        "causeChain",
        "retrySafe",
        "remediation",
        "sanitized",
    }
)
_REQUIRED_RECORD_KEYS = (
    "schema",
    "code",
    "category",
    "summary",
    "detail",
    "traceId",
    "retrySafe",
    "remediation",
    "sanitized",
)
_REMOVED_TOKENS = ("control-characters", "escape-sequences", "osc-sequences")

_SOURCE = "avui.errors"


class ErrorCategory(str, Enum):
    """Closed categories shared with the future stable C ABI."""

    RUNTIME = "runtime"
    CONFIG = "config"
    PROTOCOL = "protocol"
    IO = "io"
    CAPABILITY = "capability"


class ErrorScope(str, Enum):
    """Closed Table 15.1 scope classification (AVUI-REL-001)."""

    PROPERTY = "property"
    WIDGET = "widget"
    PROVIDER = "provider"
    VIEW = "view"
    BACKEND = "backend"
    APPLICATION = "application"

    def abi_category(self) -> ErrorCategory:
        """Return the closed C-ABI category this scope projects onto."""

        return _SCOPE_ABI_CATEGORIES[self]


_SCOPE_ABI_CATEGORIES: Mapping[ErrorScope, ErrorCategory] = MappingProxyType(
    {
        ErrorScope.PROPERTY: ErrorCategory.CONFIG,
        ErrorScope.WIDGET: ErrorCategory.RUNTIME,
        ErrorScope.PROVIDER: ErrorCategory.IO,
        ErrorScope.VIEW: ErrorCategory.RUNTIME,
        ErrorScope.BACKEND: ErrorCategory.IO,
        ErrorScope.APPLICATION: ErrorCategory.RUNTIME,
    }
)


def _argument_failure(
    message: str,
    *,
    parameter: str,
    source: str,
    context: Mapping[str, object] | None = None,
) -> NoReturn:
    raise ArgumentError(message, parameter=parameter, source=source, context=context)


def _bounded_text(value: str, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        _argument_failure(
            f"{field} must be non-empty text without NUL",
            parameter=field,
            source=_SOURCE,
        )
    try:
        length = len(value.encode("utf-8"))
    except UnicodeError as error:
        _argument_failure(
            f"{field} must be valid Unicode",
            parameter=field,
            source=_SOURCE,
            context={"reason": type(error).__name__},
        )
    if length > maximum:
        _argument_failure(
            f"{field} exceeds {maximum} UTF-8 bytes",
            parameter=field,
            source=_SOURCE,
            context={"maximum": maximum},
        )
    return value


def _free_text(value: str, field: str) -> str:
    """Validate type and encodability without a length rejection.

    Free-text Schema 15.1 fields (``summary``, ``detail``, cause messages)
    are bounded by deterministic truncation instead of rejection so hostile
    interpolated text cannot prevent the error itself from being raised.
    """

    if not isinstance(value, str) or "\x00" in value:
        _argument_failure(
            f"{field} must be text without NUL",
            parameter=field,
            source=_SOURCE,
        )
    try:
        value.encode("utf-8")
    except UnicodeError as error:
        _argument_failure(
            f"{field} must be valid Unicode",
            parameter=field,
            source=_SOURCE,
            context={"reason": type(error).__name__},
        )
    return value


def _exact_json_context(value: Mapping[str, object] | None) -> Mapping[str, JsonValue]:
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        _argument_failure(
            "error context must be a mapping",
            parameter="context",
            source=_SOURCE,
        )
    try:
        encoded = json.dumps(
            dict(value),
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError, OverflowError) as error:
        _argument_failure(
            "error context must contain exact JSON values",
            parameter="context",
            source=_SOURCE,
            context={"reason": type(error).__name__},
        )
    if len(encoded.encode("utf-8")) > _MAX_CONTEXT_BYTES:
        _argument_failure(
            f"error context exceeds {_MAX_CONTEXT_BYTES} UTF-8 bytes",
            parameter="context",
            source=_SOURCE,
            context={"maximum": _MAX_CONTEXT_BYTES},
        )
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        _argument_failure(
            "error context must encode as an object",
            parameter="context",
            source=_SOURCE,
        )
    return MappingProxyType(cast(dict[str, JsonValue], decoded))


def _redact_secret_values(text: str, values: tuple[str, ...]) -> tuple[str, bool]:
    if not values:
        return text, False
    ordered = sorted(
        set(values), key=lambda value: (-len(value.encode("utf-8")), value)
    )
    output: list[str] = []
    position = 0
    replaced = False
    while position < len(text):
        matched: str | None = None
        for value in ordered:
            if text.startswith(value, position):
                matched = value
                break
        if matched is None:
            output.append(text[position])
            position += 1
        else:
            output.append(_REDACTION_MASK)
            position += len(matched)
            replaced = True
    return "".join(output), replaced


def _detect_removals(text: str) -> frozenset[str]:
    removed: set[str] = set()
    if "\x1b" in text:
        removed.add("escape-sequences")
        if "\x1b]" in text:
            removed.add("osc-sequences")
    for char in text:
        codepoint = ord(char)
        # ESC (0x1B) bytes are attributed to escape-sequence removal, never
        # double-counted as generic control-character removal.
        if (
            codepoint < 0x20 and codepoint not in (0x09, 0x0A, 0x1B)
        ) or codepoint == 0x7F or 0x80 <= codepoint <= 0x9F:
            removed.add("control-characters")
            break
    return frozenset(removed)


def _collapse_single_line(text: str) -> str:
    output: list[str] = []
    pending = False
    for char in text:
        if char in _WHITESPACE:
            pending = True
            continue
        if pending and output:
            output.append(" ")
        pending = False
        output.append(char)
    return "".join(output)


def _truncate_utf8(text: str, maximum: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= maximum:
        return text
    clipped = encoded[: maximum - 3].decode("utf-8", errors="ignore")
    return clipped + "…"


def _sanitize_free_text(
    value: str,
    secret_values: tuple[str, ...],
    *,
    single_line: bool,
    maximum: int,
) -> tuple[str, frozenset[str], bool]:
    """Redact secrets, strip escapes, replace controls, bound the text."""

    removed = _detect_removals(value)
    redacted, replaced = _redact_secret_values(value, secret_values)
    sanitized = sanitize_display(
        redacted,
        SanitizeOptions(control=ControlPolicy.REPLACEMENT_CHAR, tab_width=8),
    )
    if single_line:
        sanitized = _collapse_single_line(sanitized)
    return _truncate_utf8(sanitized, maximum), removed, replaced


def _normalized_sequence(value: object) -> Mapping[str, int | None] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        _argument_failure(
            "error sequence must be a mapping of event/command/sample",
            parameter="sequence",
            source=_SOURCE,
        )
    unknown = sorted(set(value) - set(_SEQUENCE_KEYS))
    if unknown:
        _argument_failure(
            "error sequence keys are closed to event, command, and sample",
            parameter="sequence",
            source=_SOURCE,
            context={"unknown": [str(key) for key in unknown]},
        )
    selected: dict[str, int | None] = {}
    for key in _SEQUENCE_KEYS:
        entry = value.get(key)
        if entry is None:
            selected[key] = None
            continue
        if type(entry) is not int or not 0 <= entry <= _MAX_SEQUENCE:
            _argument_failure(
                f"error sequence {key} must be an integer in 0..{_MAX_SEQUENCE}",
                parameter="sequence",
                source=_SOURCE,
                context={"key": key},
            )
        selected[key] = entry
    if all(entry is None for entry in selected.values()):
        return None
    return MappingProxyType(selected)


def _normalized_config_source(value: object) -> Mapping[str, JsonValue] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        _argument_failure(
            "error config source must be a mapping of file/line/column",
            parameter="config_source",
            source=_SOURCE,
        )
    unknown = sorted(set(value) - _CONFIG_SOURCE_KEYS)
    if unknown:
        _argument_failure(
            "error config source keys are closed to file, line, and column",
            parameter="config_source",
            source=_SOURCE,
            context={"unknown": [str(key) for key in unknown]},
        )
    missing = sorted(_CONFIG_SOURCE_KEYS - set(value))
    if missing:
        _argument_failure(
            "error config source requires file, line, and column",
            parameter="config_source",
            source=_SOURCE,
            context={"missing": missing},
        )
    selected_file = _bounded_text(
        value["file"], "error config source file", _MAX_CONFIG_FILE_BYTES
    )
    positions: dict[str, int] = {}
    for key in ("line", "column"):
        entry = value[key]
        if type(entry) is not int or not 0 <= entry <= _MAX_SOURCE_POSITION:
            _argument_failure(
                f"error config source {key} must be an integer in "
                f"0..{_MAX_SOURCE_POSITION}",
                parameter="config_source",
                source=_SOURCE,
                context={"key": key},
            )
        positions[key] = entry
    return MappingProxyType(
        {
            "file": selected_file,
            "line": positions["line"],
            "column": positions["column"],
        }
    )


def _normalized_secret_values(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        _argument_failure(
            "error secret values must be a sequence of strings",
            parameter="secret_values",
            source=_SOURCE,
        )
    selected: list[str] = []
    for entry in value:
        if not isinstance(entry, str) or not entry:
            _argument_failure(
                "error secret values must be non-empty strings",
                parameter="secret_values",
                source=_SOURCE,
            )
        if len(entry.encode("utf-8")) > _MAX_SECRET_VALUE_BYTES:
            _argument_failure(
                f"error secret values must not exceed {_MAX_SECRET_VALUE_BYTES} "
                "UTF-8 bytes",
                parameter="secret_values",
                source=_SOURCE,
            )
        selected.append(entry)
    if len(selected) > _MAX_SECRET_VALUES:
        _argument_failure(
            f"error secret values must not exceed {_MAX_SECRET_VALUES} entries",
            parameter="secret_values",
            source=_SOURCE,
        )
    return tuple(selected)


def _normalized_causes(
    value: object,
    secret_values: tuple[str, ...],
) -> tuple[tuple[Mapping[str, str], ...], frozenset[str], bool]:
    if value is None:
        return (), frozenset(), False
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        _argument_failure(
            "error causes must be a sequence of type/message mappings",
            parameter="causes",
            source=_SOURCE,
        )
    if len(value) > _MAX_CAUSE_DEPTH:
        _argument_failure(
            f"error cause chain must not exceed {_MAX_CAUSE_DEPTH} entries",
            parameter="causes",
            source=_SOURCE,
        )
    selected: list[Mapping[str, str]] = []
    removed: set[str] = set()
    replaced_any = False
    for entry in value:
        if not isinstance(entry, Mapping):
            _argument_failure(
                "error cause entries must be type/message mappings",
                parameter="causes",
                source=_SOURCE,
            )
        unknown = sorted(set(entry) - _CAUSE_KEYS)
        if unknown or not _CAUSE_KEYS <= set(entry):
            _argument_failure(
                "error cause entries require exactly type and message",
                parameter="causes",
                source=_SOURCE,
                context={"unknown": [str(key) for key in unknown]},
            )
        selected_type, type_removed, type_replaced = _sanitize_free_text(
            _bounded_text(
                cast(str, entry["type"]),
                "error cause type",
                _MAX_CAUSE_TYPE_BYTES,
            ),
            secret_values,
            single_line=True,
            maximum=_MAX_CAUSE_TYPE_BYTES,
        )
        selected_message, message_removed, message_replaced = _sanitize_free_text(
            _free_text(cast(str, entry["message"]), "error cause message"),
            secret_values,
            single_line=False,
            maximum=_MAX_CAUSE_MESSAGE_BYTES,
        )
        selected.append(
            MappingProxyType({"type": selected_type, "message": selected_message})
        )
        removed |= type_removed | message_removed
        replaced_any = replaced_any or type_replaced or message_replaced
    return tuple(selected), frozenset(removed), replaced_any


def is_process_fatal(error: BaseException) -> bool:
    """Return True for language-reserved immediately-propagating conditions.

    Fatal conditions (``KeyboardInterrupt``, ``SystemExit``, ``GeneratorExit``
    and any other non-``Exception`` ``BaseException``) bypass error-boundary
    containment per AVUI-REL-006 and must never be wrapped, replaced, or
    contained by the structured error hierarchy.
    """

    return not isinstance(error, Exception)


class AvuiError(RuntimeError):
    """Base for failures that cross the supported AVUI public API."""

    default_code: ClassVar[str] = "runtime.error"
    default_category: ClassVar[ErrorCategory] = ErrorCategory.RUNTIME
    default_scope: ClassVar[ErrorScope] = ErrorScope.PROPERTY
    default_retry_safe: ClassVar[bool] = False
    default_remediation: ClassVar[str] = (
        "Inspect the structured context and correct the failed operation."
    )

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        category: ErrorCategory | None = None,
        scope: ErrorScope | None = None,
        retry_safe: bool | None = None,
        context: Mapping[str, object] | None = None,
        address: str | None = None,
        source: str | None = None,
        remediation: str | None = None,
        summary: str | None = None,
        detail: str | None = None,
        stable_id: str | None = None,
        config_source: Mapping[str, object] | None = None,
        lifecycle_state: str | None = None,
        sequence: Mapping[str, object] | None = None,
        trace_id: str | None = None,
        causes: Sequence[Mapping[str, str]] | None = None,
        secret_values: Sequence[str] | None = None,
    ) -> None:
        selected_message = _bounded_text(message, "error message", _MAX_MESSAGE_BYTES)
        selected_code = code or self.default_code
        _bounded_text(selected_code, "error code", _MAX_CODE_BYTES)
        if (
            _DOTTED_CODE.fullmatch(selected_code) is None
            and _CATALOG_CODE.fullmatch(selected_code) is None
        ):
            _argument_failure(
                "error code must be a stable dotted or catalog identifier",
                parameter="code",
                source=_SOURCE,
            )
        selected_category = category or self.default_category
        if not isinstance(selected_category, ErrorCategory):
            _argument_failure(
                "error category must be an ErrorCategory",
                parameter="category",
                source=_SOURCE,
            )
        selected_scope = scope or self.default_scope
        if not isinstance(selected_scope, ErrorScope):
            _argument_failure(
                "error scope must be an ErrorScope",
                parameter="scope",
                source=_SOURCE,
            )
        selected_retry = self.default_retry_safe if retry_safe is None else retry_safe
        if type(selected_retry) is not bool:
            _argument_failure(
                "error retry_safe must be a boolean",
                parameter="retry_safe",
                source=_SOURCE,
            )
        selected_secret_values = _normalized_secret_values(secret_values)
        removed: set[str] = set()
        secrets_redacted = False

        raw_summary = selected_message
        if summary is not None:
            raw_summary = _free_text(summary, "error summary")
        selected_summary, summary_removed, summary_replaced = _sanitize_free_text(
            raw_summary,
            selected_secret_values,
            single_line=True,
            maximum=_MAX_SUMMARY_BYTES,
        )
        removed |= summary_removed
        secrets_redacted = secrets_redacted or summary_replaced
        if not selected_summary:
            selected_summary = "�"

        raw_detail = selected_message
        if detail is not None:
            raw_detail = _free_text(detail, "error detail")
        selected_detail, detail_removed, detail_replaced = _sanitize_free_text(
            raw_detail,
            selected_secret_values,
            single_line=False,
            maximum=_MAX_DETAIL_BYTES,
        )
        removed |= detail_removed
        secrets_redacted = secrets_redacted or detail_replaced
        if not selected_detail:
            selected_detail = "�"

        selected_remediation = remediation or self.default_remediation
        _bounded_text(
            selected_remediation, "error remediation", _MAX_REMEDIATION_BYTES
        )
        (
            selected_remediation,
            remediation_removed,
            remediation_replaced,
        ) = _sanitize_free_text(
            selected_remediation,
            selected_secret_values,
            single_line=True,
            maximum=_MAX_REMEDIATION_BYTES,
        )
        removed |= remediation_removed
        secrets_redacted = secrets_redacted or remediation_replaced

        selected_context = dict(context or {})
        if address is not None:
            selected_context["address"] = _bounded_text(
                address, "error address", _MAX_ADDRESS_BYTES
            )
        if source is not None:
            selected_context["source"] = _bounded_text(
                source, "error source", _MAX_SOURCE_BYTES
            )
        if stable_id is not None:
            selected_context["stable_id"] = _bounded_text(
                stable_id, "error stable id", _MAX_STABLE_ID_BYTES
            )

        object_address = selected_context.get("address")
        if isinstance(object_address, str):
            selected_address, address_removed, address_replaced = _sanitize_free_text(
                _free_text(object_address, "error object address"),
                selected_secret_values,
                single_line=True,
                maximum=_MAX_ADDRESS_BYTES,
            )
            removed |= address_removed
            secrets_redacted = secrets_redacted or address_replaced
        else:
            selected_address = None
        object_stable_id = selected_context.get("stable_id")
        if isinstance(object_stable_id, str):
            (
                selected_stable_id,
                stable_removed,
                stable_replaced,
            ) = _sanitize_free_text(
                _free_text(object_stable_id, "error object stable id"),
                selected_secret_values,
                single_line=True,
                maximum=_MAX_STABLE_ID_BYTES,
            )
            removed |= stable_removed
            secrets_redacted = secrets_redacted or stable_replaced
        else:
            selected_stable_id = None

        selected_trace_id = ""
        if trace_id is not None:
            selected_trace_id = _bounded_text(
                trace_id, "error trace id", _MAX_TRACE_ID_BYTES
            )
            selected_trace_id, trace_removed, trace_replaced = _sanitize_free_text(
                selected_trace_id,
                selected_secret_values,
                single_line=True,
                maximum=_MAX_TRACE_ID_BYTES,
            )
            removed |= trace_removed
            secrets_redacted = secrets_redacted or trace_replaced

        selected_lifecycle_state: str | None = None
        if lifecycle_state is not None:
            selected_lifecycle_state = _bounded_text(
                lifecycle_state, "error lifecycle state", _MAX_LIFECYCLE_BYTES
            )
            (
                selected_lifecycle_state,
                state_removed,
                state_replaced,
            ) = _sanitize_free_text(
                selected_lifecycle_state,
                selected_secret_values,
                single_line=True,
                maximum=_MAX_LIFECYCLE_BYTES,
            )
            removed |= state_removed
            secrets_redacted = secrets_redacted or state_replaced

        selected_sequence = _normalized_sequence(sequence)
        selected_config_source = _normalized_config_source(config_source)
        if selected_config_source is not None:
            sanitized_file, file_removed, file_replaced = _sanitize_free_text(
                cast(str, selected_config_source["file"]),
                selected_secret_values,
                single_line=True,
                maximum=_MAX_CONFIG_FILE_BYTES,
            )
            removed |= file_removed
            secrets_redacted = secrets_redacted or file_replaced
            selected_config_source = MappingProxyType(
                {
                    "file": sanitized_file,
                    "line": selected_config_source["line"],
                    "column": selected_config_source["column"],
                }
            )
        selected_causes, causes_removed, causes_replaced = _normalized_causes(
            causes, selected_secret_values
        )
        removed |= causes_removed
        secrets_redacted = secrets_redacted or causes_replaced

        super().__init__(selected_message)
        self.code = selected_code
        self.category = selected_category
        self.scope = selected_scope
        self.retry_safe = selected_retry
        self.context = _exact_json_context(selected_context)
        self.remediation = selected_remediation
        self.summary = selected_summary
        self.detail = selected_detail
        self.trace_id = selected_trace_id
        self.lifecycle_state = selected_lifecycle_state
        self.sequence = selected_sequence
        self.config_source = selected_config_source
        self.causes = selected_causes
        self._secret_values = selected_secret_values
        self._object_address = selected_address
        self._object_stable_id = selected_stable_id
        self._removed = frozenset(removed)
        self._secrets_redacted = secrets_redacted
        self.sanitized = MappingProxyType(
            {
                "applied": True,
                "removed": tuple(sorted(removed)),
                "secretsRedacted": secrets_redacted,
            }
        )
        # Set only by from_record: the sanitized attestation carried by a
        # replayed record (documents its lineage's removals) so that
        # from_record -> to_error_record serializes byte-stably.
        self._attestation: Mapping[str, JsonValue] | None = None

    @property
    def retryable(self) -> bool:
        """C-ABI-compatible spelling of :attr:`retry_safe`."""

        return self.retry_safe

    @property
    def is_fatal(self) -> bool:
        """True when the Table 15.1 scope defaults to controlled shutdown."""

        return self.scope is ErrorScope.APPLICATION

    def to_record(self) -> dict[str, JsonValue]:
        """Return the bounded language-neutral error projection."""

        return {
            "code": self.code,
            "category": self.category.value,
            "retryable": self.retry_safe,
            "message": str(self),
            "context": dict(self.context),
            "remediation": self.remediation,
        }

    def _derived_cause_entries(
        self,
    ) -> tuple[tuple[Mapping[str, str], ...], frozenset[str], bool]:
        """Describe the Python exception chain without re-raising anything.

        Explicit ``raise ... from`` causes are preferred; implicit context is
        the fallback. The walk is depth-bounded and cycle-safe and only
        reads bounded, sanitized descriptions — it never wraps, replaces,
        or swallows the original exceptions, and fatal classes are merely
        described, never contained.
        """

        entries: list[Mapping[str, str]] = []
        removed: set[str] = set()
        replaced_any = False
        node: BaseException | None = (
            self.__cause__ if self.__cause__ is not None else self.__context__
        )
        seen: set[int] = set()
        while node is not None and len(entries) < _MAX_CAUSE_DEPTH:
            if id(node) in seen:
                break
            seen.add(id(node))
            selected_type, type_removed, type_replaced = _sanitize_free_text(
                type(node).__name__ or "BaseException",
                self._secret_values,
                single_line=True,
                maximum=_MAX_CAUSE_TYPE_BYTES,
            )
            (
                selected_message,
                message_removed,
                message_replaced,
            ) = _sanitize_free_text(
                str(node),
                self._secret_values,
                single_line=False,
                maximum=_MAX_CAUSE_MESSAGE_BYTES,
            )
            entries.append(
                MappingProxyType({"type": selected_type, "message": selected_message})
            )
            removed |= type_removed | message_removed
            replaced_any = replaced_any or type_replaced or message_replaced
            node = node.__cause__ if node.__cause__ is not None else node.__context__
        return tuple(entries), frozenset(removed), replaced_any

    def to_error_record(self) -> dict[str, JsonValue]:
        """Project the error onto Schema 15.1 (``avui.error/v1``)."""

        record: dict[str, JsonValue] = {
            "schema": ERROR_SCHEMA,
            "code": self.code,
            "category": self.scope.value,
            "summary": self.summary,
            "detail": self.detail,
        }
        if (
            self._object_address is not None
            or self._object_stable_id is not None
            or self.config_source is not None
        ):
            error_object: dict[str, JsonValue] = {}
            if self._object_address is not None:
                error_object["address"] = self._object_address
            if self._object_stable_id is not None:
                error_object["stableId"] = self._object_stable_id
            if self.config_source is not None:
                error_object["configSource"] = dict(self.config_source)
            record["object"] = error_object
        if self.lifecycle_state is not None:
            record["lifecycleState"] = self.lifecycle_state
        if self.sequence is not None:
            record["sequence"] = {
                key: self.sequence.get(key) for key in _SEQUENCE_KEYS
            }
        record["traceId"] = self.trace_id
        removed = set(self._removed)
        secrets_redacted = self._secrets_redacted
        if self.causes:
            chain = self.causes
        else:
            chain, chain_removed, chain_replaced = self._derived_cause_entries()
            removed |= chain_removed
            secrets_redacted = secrets_redacted or chain_replaced
        if chain:
            record["causeChain"] = [dict(entry) for entry in chain]
        record["retrySafe"] = self.retry_safe
        record["remediation"] = self.remediation
        if self._attestation is not None:
            record["sanitized"] = dict(self._attestation)
        else:
            record["sanitized"] = cast(
                dict[str, JsonValue],
                {
                    "applied": True,
                    "removed": sorted(removed),
                    "secretsRedacted": secrets_redacted,
                },
            )
        return record

    def serialize(self) -> str:
        """Return the deterministic canonical JSON of the error record."""

        return json.dumps(
            self.to_error_record(),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )

    @classmethod
    def from_record(cls, record: Mapping[str, object]) -> AvuiError:
        """Rebuild an error from a validated ``avui.error/v1`` record.

        The reconstructed instance is always an :class:`AvuiError`; the
        runtime subclass is recovered from ``code``/``category`` by callers
        that need it. The ``sanitized`` attestation travels with the record
        (it documents the removals already applied to this record's lineage)
        so replayed records serialize byte-stably; records constructed
        in-process always recompute the attestation from their own fields.
        """

        validate_error_record(record)
        error_object = record.get("object")
        address: str | None = None
        stable_id: str | None = None
        config_source: Mapping[str, object] | None = None
        if isinstance(error_object, Mapping):
            address_value = error_object.get("address")
            if isinstance(address_value, str):
                address = address_value
            stable_value = error_object.get("stableId")
            if isinstance(stable_value, str):
                stable_id = stable_value
            source_value = error_object.get("configSource")
            if isinstance(source_value, Mapping):
                config_source = cast(Mapping[str, object], dict(source_value))
        sequence_value = record.get("sequence")
        sequence: dict[str, object] | None = None
        if isinstance(sequence_value, Mapping):
            typed_sequence = cast(Mapping[str, object], sequence_value)
            sequence = {key: typed_sequence.get(key) for key in _SEQUENCE_KEYS}
        causes_value = record.get("causeChain")
        causes: list[dict[str, str]] | None = None
        if isinstance(causes_value, Sequence):
            causes = [
                {
                    "type": cast(str, entry.get("type")),
                    "message": cast(str, entry.get("message")),
                }
                for entry in cast(Sequence[Mapping[str, str]], causes_value)
            ]
        error = cls(
            cast(str, record["summary"]),
            code=cast(str, record["code"]),
            scope=ErrorScope(cast(str, record["category"])),
            retry_safe=cast(bool, record["retrySafe"]),
            remediation=cast(str, record["remediation"]),
            detail=cast(str, record["detail"]),
            summary=cast(str, record["summary"]),
            trace_id=cast(str, record["traceId"]),
            lifecycle_state=cast("str | None", record.get("lifecycleState")),
            causes=causes,
            address=address,
            stable_id=stable_id,
            config_source=config_source,
            sequence=sequence,
        )
        error._attestation = cast(
            "Mapping[str, JsonValue] | None", record.get("sanitized")
        )
        return error


def _validate_record_text(
    record: Mapping[str, object],
    key: str,
    maximum: int,
    *,
    single_line: bool = False,
) -> str:
    value = record.get(key)
    if not isinstance(value, str):
        _argument_failure(
            f"error record {key} must be a string",
            parameter=key,
            source=_SOURCE,
        )
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as error:
        _argument_failure(
            f"error record {key} must be valid Unicode",
            parameter=key,
            source=_SOURCE,
            context={"reason": type(error).__name__},
        )
    if len(encoded) > maximum:
        _argument_failure(
            f"error record {key} exceeds {maximum} UTF-8 bytes",
            parameter=key,
            source=_SOURCE,
            context={"maximum": maximum},
        )
    if single_line:
        for char in value:
            if char == "\n" or char == "\r":
                _argument_failure(
                    f"error record {key} must be single-line",
                    parameter=key,
                    source=_SOURCE,
                )
    return value


def _validate_record_int(
    record: Mapping[str, object],
    container: str,
    key: str,
    minimum: int,
    maximum: int,
) -> int:
    value = record.get(key)
    if type(value) is not int or not minimum <= value <= maximum:
        _argument_failure(
            f"error record {container} {key} must be an integer in "
            f"{minimum}..{maximum}",
            parameter=container,
            source=_SOURCE,
        )
    return value


def validate_error_record(record: Mapping[str, object]) -> None:
    """Validate the closed ``avui.error/v1`` grammar of Schema 15.1.

    Raises :class:`ArgumentError` with a stable parameter context for the
    first violated field. The field set, text/numeric domains, and bounds
    mirror :class:`AvuiError` so the same document validates identically in
    both runtime realizations.
    """

    if not isinstance(record, Mapping):
        _argument_failure(
            "error record must be a mapping",
            parameter="record",
            source=_SOURCE,
        )
    unknown = sorted(set(record) - _RECORD_KEYS)
    if unknown:
        _argument_failure(
            "error record fields are closed to Schema 15.1",
            parameter="record",
            source=_SOURCE,
            context={"unknown": [str(key) for key in unknown]},
        )
    missing = sorted(set(_REQUIRED_RECORD_KEYS) - set(record))
    if missing:
        _argument_failure(
            "error record requires the Schema 15.1 mandatory fields",
            parameter="record",
            source=_SOURCE,
            context={"missing": missing},
        )
    if record.get("schema") != ERROR_SCHEMA:
        _argument_failure(
            f"error record schema must be {ERROR_SCHEMA}",
            parameter="schema",
            source=_SOURCE,
        )
    code = _validate_record_text(record, "code", _MAX_CODE_BYTES)
    if (
        _DOTTED_CODE.fullmatch(code) is None
        and _CATALOG_CODE.fullmatch(code) is None
    ):
        _argument_failure(
            "error record code must be a stable dotted or catalog identifier",
            parameter="code",
            source=_SOURCE,
        )
    category = record.get("category")
    if category not in {scope.value for scope in ErrorScope}:
        _argument_failure(
            "error record category must be a Table 15.1 scope",
            parameter="category",
            source=_SOURCE,
        )
    _validate_record_text(record, "summary", _MAX_SUMMARY_BYTES, single_line=True)
    _validate_record_text(record, "detail", _MAX_DETAIL_BYTES)
    _validate_record_text(record, "traceId", _MAX_TRACE_ID_BYTES)
    remediation = record.get("remediation")
    if not isinstance(remediation, str):
        _argument_failure(
            "error record remediation must be a string",
            parameter="remediation",
            source=_SOURCE,
        )
    if len(remediation.encode("utf-8")) > _MAX_REMEDIATION_BYTES:
        _argument_failure(
            f"error record remediation exceeds {_MAX_REMEDIATION_BYTES} UTF-8 bytes",
            parameter="remediation",
            source=_SOURCE,
        )
    retry_safe = record.get("retrySafe")
    if type(retry_safe) is not bool:
        _argument_failure(
            "error record retrySafe must be a boolean",
            parameter="retrySafe",
            source=_SOURCE,
        )
    sanitized = record.get("sanitized")
    if not isinstance(sanitized, Mapping):
        _argument_failure(
            "error record sanitized must be a mapping",
            parameter="sanitized",
            source=_SOURCE,
        )
    if type(sanitized.get("applied")) is not bool:
        _argument_failure(
            "error record sanitized applied must be a boolean",
            parameter="sanitized",
            source=_SOURCE,
        )
    if type(sanitized.get("secretsRedacted")) is not bool:
        _argument_failure(
            "error record sanitized secretsRedacted must be a boolean",
            parameter="sanitized",
            source=_SOURCE,
        )
    removed = sanitized.get("removed")
    if (
        not isinstance(removed, list)
        or any(not isinstance(token, str) for token in removed)
        or any(token not in _REMOVED_TOKENS for token in removed)
    ):
        _argument_failure(
            "error record sanitized removed must contain only known tokens",
            parameter="sanitized",
            source=_SOURCE,
            context={"known": list(_REMOVED_TOKENS)},
        )
    lifecycle_state = record.get("lifecycleState")
    if lifecycle_state is not None and not isinstance(lifecycle_state, str):
        _argument_failure(
            "error record lifecycleState must be a string",
            parameter="lifecycleState",
            source=_SOURCE,
        )
    if isinstance(lifecycle_state, str):
        _validate_record_text(record, "lifecycleState", _MAX_LIFECYCLE_BYTES)
    sequence = record.get("sequence")
    if sequence is not None:
        if not isinstance(sequence, Mapping):
            _argument_failure(
                "error record sequence must be a mapping",
                parameter="sequence",
                source=_SOURCE,
            )
        unknown = sorted(set(sequence) - set(_SEQUENCE_KEYS))
        if unknown:
            _argument_failure(
                "error record sequence keys are closed to event, command, sample",
                parameter="sequence",
                source=_SOURCE,
                context={"unknown": [str(key) for key in unknown]},
            )
        present = False
        for key in _SEQUENCE_KEYS:
            entry = sequence.get(key)
            if entry is None:
                continue
            present = True
            if type(entry) is not int or not 0 <= entry <= _MAX_SEQUENCE:
                _argument_failure(
                    f"error record sequence {key} must be an integer in "
                    f"0..{_MAX_SEQUENCE}",
                    parameter="sequence",
                    source=_SOURCE,
                )
        if not present:
            _argument_failure(
                "error record sequence must contain at least one counter",
                parameter="sequence",
                source=_SOURCE,
            )
    error_object = record.get("object")
    if error_object is not None:
        if not isinstance(error_object, Mapping):
            _argument_failure(
                "error record object must be a mapping",
                parameter="object",
                source=_SOURCE,
            )
        unknown = sorted(set(error_object) - _OBJECT_KEYS)
        if unknown:
            _argument_failure(
                "error record object keys are closed to address, stableId, "
                "configSource",
                parameter="object",
                source=_SOURCE,
                context={"unknown": [str(key) for key in unknown]},
            )
        address = error_object.get("address")
        if address is not None:
            if not isinstance(address, str):
                _argument_failure(
                    "error record object address must be a string",
                    parameter="object",
                    source=_SOURCE,
                )
            if len(address.encode("utf-8")) > _MAX_ADDRESS_BYTES:
                _argument_failure(
                    f"error record object address exceeds {_MAX_ADDRESS_BYTES} "
                    "UTF-8 bytes",
                    parameter="object",
                    source=_SOURCE,
                )
        stable_id = error_object.get("stableId")
        if stable_id is not None:
            if not isinstance(stable_id, str):
                _argument_failure(
                    "error record object stableId must be a string",
                    parameter="object",
                    source=_SOURCE,
                )
            if len(stable_id.encode("utf-8")) > _MAX_STABLE_ID_BYTES:
                _argument_failure(
                    f"error record object stableId exceeds "
                    f"{_MAX_STABLE_ID_BYTES} UTF-8 bytes",
                    parameter="object",
                    source=_SOURCE,
                )
        config_source = error_object.get("configSource")
        if config_source is not None:
            if not isinstance(config_source, Mapping):
                _argument_failure(
                    "error record object configSource must be a mapping",
                    parameter="object",
                    source=_SOURCE,
                )
            unknown = sorted(set(config_source) - _CONFIG_SOURCE_KEYS)
            if unknown or sorted(set(config_source)) != sorted(_CONFIG_SOURCE_KEYS):
                _argument_failure(
                    "error record configSource requires exactly file, line, column",
                    parameter="object",
                    source=_SOURCE,
                    context={"unknown": [str(key) for key in unknown]},
                )
            config_file = config_source.get("file")
            if not isinstance(config_file, str):
                _argument_failure(
                    "error record configSource file must be a string",
                    parameter="object",
                    source=_SOURCE,
                )
            if len(config_file.encode("utf-8")) > _MAX_CONFIG_FILE_BYTES:
                _argument_failure(
                    f"error record configSource file exceeds "
                    f"{_MAX_CONFIG_FILE_BYTES} UTF-8 bytes",
                    parameter="object",
                    source=_SOURCE,
                )
            for key in ("line", "column"):
                entry = config_source.get(key)
                if type(entry) is not int or not 0 <= entry <= _MAX_SOURCE_POSITION:
                    _argument_failure(
                        f"error record configSource {key} must be an integer in "
                        f"0..{_MAX_SOURCE_POSITION}",
                        parameter="object",
                        source=_SOURCE,
                    )
    cause_chain = record.get("causeChain")
    if cause_chain is not None:
        if not isinstance(cause_chain, list):
            _argument_failure(
                "error record causeChain must be a list",
                parameter="causeChain",
                source=_SOURCE,
            )
        if len(cause_chain) > _MAX_CAUSE_DEPTH:
            _argument_failure(
                f"error record causeChain exceeds {_MAX_CAUSE_DEPTH} entries",
                parameter="causeChain",
                source=_SOURCE,
            )
        for entry in cause_chain:
            if not isinstance(entry, Mapping) or set(entry) != _CAUSE_KEYS:
                _argument_failure(
                    "error record cause entries require exactly type and message",
                    parameter="causeChain",
                    source=_SOURCE,
                )
            cause_type = entry.get("type")
            if not isinstance(cause_type, str):
                _argument_failure(
                    "error record cause type must be a string",
                    parameter="causeChain",
                    source=_SOURCE,
                )
            if len(cause_type.encode("utf-8")) > _MAX_CAUSE_TYPE_BYTES:
                _argument_failure(
                    f"error record cause type exceeds {_MAX_CAUSE_TYPE_BYTES} "
                    "UTF-8 bytes",
                    parameter="causeChain",
                    source=_SOURCE,
                )
            cause_message = entry.get("message")
            if not isinstance(cause_message, str):
                _argument_failure(
                    "error record cause message must be a string",
                    parameter="causeChain",
                    source=_SOURCE,
                )
            if len(cause_message.encode("utf-8")) > _MAX_CAUSE_MESSAGE_BYTES:
                _argument_failure(
                    f"error record cause message exceeds "
                    f"{_MAX_CAUSE_MESSAGE_BYTES} UTF-8 bytes",
                    parameter="causeChain",
                    source=_SOURCE,
                )


class ConfigurationError(AvuiError, ValueError):
    default_code = "config.error"
    default_category = ErrorCategory.CONFIG
    default_scope = ErrorScope.PROPERTY
    default_remediation = "Correct the configuration and retry construction."


class ValidationError(ConfigurationError):
    default_code = "config.validation_failed"
    default_scope = ErrorScope.PROPERTY


class ArgumentError(ValidationError, TypeError):
    """A public Python argument failed validation before side effects began."""

    default_code = "validation.failed"
    default_scope = ErrorScope.PROPERTY
    default_retry_safe = True
    default_remediation = "Correct the named argument and retry the operation."

    def __init__(
        self,
        message: str,
        *,
        parameter: str,
        context: Mapping[str, object] | None = None,
        address: str | None = None,
        source: str | None = None,
        remediation: str | None = None,
        scope: ErrorScope | None = None,
    ) -> None:
        if not isinstance(parameter, str) or not parameter:
            raise AvuiError(
                "argument error requires a non-empty parameter name",
                code="runtime.error",
                source="avui.errors.ArgumentError",
            )
        selected_context = dict(context or {})
        selected_context["parameter"] = _bounded_text(
            parameter,
            "argument parameter",
            1024,
        )
        super().__init__(
            message,
            context=selected_context,
            address=address,
            source=source,
            remediation=remediation,
            scope=scope,
        )


class ProtocolError(AvuiError, ValueError):
    default_code = "protocol.error"
    default_category = ErrorCategory.PROTOCOL
    default_scope = ErrorScope.PROPERTY
    default_remediation = "Correct the protocol value or state before retrying."


class LifecycleError(AvuiError):
    default_code = "runtime.lifecycle_error"
    default_scope = ErrorScope.PROPERTY
    default_remediation = "Perform the operation from a legal lifecycle state."


class WidgetError(AvuiError):
    default_code = "runtime.widget_error"
    default_scope = ErrorScope.WIDGET
    default_remediation = "Correct the widget identity, state, or tree operation."


class WidgetNotFoundError(WidgetError, LookupError):
    default_code = "runtime.widget_not_found"
    default_scope = ErrorScope.WIDGET

    def __init__(
        self,
        identifier: str,
        *,
        expected_type: str | None = None,
        actual_type: str | None = None,
        address: str | None = None,
    ) -> None:
        identifier = _bounded_text(identifier, "widget identifier", 1024)
        context: dict[str, object] = {"identifier": identifier}
        if expected_type is not None:
            context["expected_type"] = _bounded_text(
                expected_type, "expected widget type", 1024
            )
        if actual_type is not None:
            context["actual_type"] = _bounded_text(
                actual_type, "actual widget type", 1024
            )
        mismatch = (
            f"; expected {expected_type}, found {actual_type}"
            if expected_type is not None and actual_type is not None
            else ""
        )
        super().__init__(
            f"widget {identifier!r} was not found{mismatch}",
            context=context,
            address=address,
            remediation="Use app.get() for optional lookup or correct the stable ID.",
        )


class DuplicateIdError(WidgetError):
    default_code = "runtime.duplicate_widget_id"
    default_scope = ErrorScope.WIDGET
    default_remediation = "Assign a unique stable ID to each widget in the application."


class LayoutError(AvuiError, ValueError):
    default_code = "runtime.layout_error"
    default_scope = ErrorScope.VIEW
    default_remediation = "Correct the layout value or constraints."


class RenderError(AvuiError):
    default_code = "runtime.render_error"
    default_scope = ErrorScope.WIDGET
    default_remediation = "Correct the paint operation or render input."


class BackendError(AvuiError):
    default_code = "io.backend_error"
    default_category = ErrorCategory.IO
    default_scope = ErrorScope.BACKEND
    default_remediation = (
        "Inspect backend capabilities and retry with a supported mode."
    )


class ProviderError(AvuiError):
    default_code = "io.provider_error"
    default_category = ErrorCategory.IO
    default_scope = ErrorScope.PROVIDER
    default_retry_safe = True
    default_remediation = "Correct the provider input or retry after recovery."


class BindingError(AvuiError, ValueError):
    default_code = "runtime.binding_error"
    default_scope = ErrorScope.PROVIDER
    default_remediation = "Correct the binding declaration or endpoint."


class CommandError(AvuiError, ValueError):
    default_code = "runtime.command_error"
    default_scope = ErrorScope.PROPERTY
    default_remediation = "Correct the command ID, arguments, or invocation context."


class PersistenceError(AvuiError, ValueError):
    default_code = "io.persistence_error"
    default_category = ErrorCategory.IO
    default_scope = ErrorScope.PROVIDER
    default_remediation = "Correct the snapshot or storage operation and retry safely."


class PluginError(AvuiError):
    default_code = "capability.plugin_error"
    default_category = ErrorCategory.CAPABILITY
    default_scope = ErrorScope.WIDGET
    default_remediation = "Disable or correct the plugin package before retrying."


class CapabilityError(AvuiError, ValueError):
    default_code = "capability.unavailable"
    default_category = ErrorCategory.CAPABILITY
    default_scope = ErrorScope.APPLICATION
    default_remediation = "Install, declare, and authorize the required capability."


__all__ = [
    "ERROR_SCHEMA",
    "ArgumentError",
    "AvuiError",
    "BackendError",
    "BindingError",
    "CapabilityError",
    "CommandError",
    "ConfigurationError",
    "DuplicateIdError",
    "ErrorCategory",
    "ErrorScope",
    "LayoutError",
    "LifecycleError",
    "PersistenceError",
    "PluginError",
    "ProtocolError",
    "ProviderError",
    "RenderError",
    "ValidationError",
    "WidgetError",
    "WidgetNotFoundError",
    "is_process_fatal",
    "validate_error_record",
]