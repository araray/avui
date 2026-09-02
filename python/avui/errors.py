"""Structured public exception hierarchy for AVUI/Python."""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
import json
import re
from types import MappingProxyType
from typing import ClassVar, TypeAlias, cast


JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]

_MAX_CODE_BYTES = 128
_MAX_MESSAGE_BYTES = 16 * 1024
_MAX_REMEDIATION_BYTES = 4 * 1024
_MAX_CONTEXT_BYTES = 16 * 1024
_DOTTED_CODE = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)+$")
_CATALOG_CODE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$")


class ErrorCategory(str, Enum):
    """Closed categories shared with the future stable C ABI."""

    RUNTIME = "runtime"
    CONFIG = "config"
    PROTOCOL = "protocol"
    IO = "io"
    CAPABILITY = "capability"


def _bounded_text(value: str, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError(f"{field} must be non-empty text without NUL")
    try:
        length = len(value.encode("utf-8"))
    except UnicodeError as error:
        raise ValueError(f"{field} must be valid Unicode") from error
    if length > maximum:
        raise ValueError(f"{field} exceeds {maximum} UTF-8 bytes")
    return value


def _exact_json_context(value: Mapping[str, object] | None) -> Mapping[str, JsonValue]:
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        raise TypeError("error context must be a mapping")
    try:
        encoded = json.dumps(
            dict(value),
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("error context must contain exact JSON values") from error
    if len(encoded.encode("utf-8")) > _MAX_CONTEXT_BYTES:
        raise ValueError(f"error context exceeds {_MAX_CONTEXT_BYTES} UTF-8 bytes")
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise TypeError("error context must encode as an object")
    return MappingProxyType(cast(dict[str, JsonValue], decoded))


class AvuiError(RuntimeError):
    """Base for failures that cross the supported AVUI public API."""

    default_code: ClassVar[str] = "runtime.error"
    default_category: ClassVar[ErrorCategory] = ErrorCategory.RUNTIME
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
        retry_safe: bool | None = None,
        context: Mapping[str, object] | None = None,
        address: str | None = None,
        source: str | None = None,
        remediation: str | None = None,
    ) -> None:
        selected_message = _bounded_text(message, "error message", _MAX_MESSAGE_BYTES)
        selected_code = code or self.default_code
        _bounded_text(selected_code, "error code", _MAX_CODE_BYTES)
        if (
            _DOTTED_CODE.fullmatch(selected_code) is None
            and _CATALOG_CODE.fullmatch(selected_code) is None
        ):
            raise ValueError("error code must be a stable dotted or catalog identifier")
        selected_category = category or self.default_category
        if not isinstance(selected_category, ErrorCategory):
            raise TypeError("error category must be an ErrorCategory")
        selected_retry = self.default_retry_safe if retry_safe is None else retry_safe
        if type(selected_retry) is not bool:
            raise TypeError("error retry_safe must be a boolean")
        selected_context = dict(context or {})
        if address is not None:
            selected_context["address"] = _bounded_text(
                address, "error address", _MAX_CONTEXT_BYTES
            )
        if source is not None:
            selected_context["source"] = _bounded_text(
                source, "error source", _MAX_CONTEXT_BYTES
            )
        selected_remediation = remediation or self.default_remediation
        _bounded_text(
            selected_remediation,
            "error remediation",
            _MAX_REMEDIATION_BYTES,
        )

        super().__init__(selected_message)
        self.code = selected_code
        self.category = selected_category
        self.retry_safe = selected_retry
        self.context = _exact_json_context(selected_context)
        self.remediation = selected_remediation

    @property
    def retryable(self) -> bool:
        """C-ABI-compatible spelling of :attr:`retry_safe`."""

        return self.retry_safe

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


class ConfigurationError(AvuiError, ValueError):
    default_code = "config.error"
    default_category = ErrorCategory.CONFIG
    default_remediation = "Correct the configuration and retry construction."


class ValidationError(ConfigurationError):
    default_code = "config.validation_failed"


class ArgumentError(ValidationError, TypeError):
    """A public Python argument failed validation before side effects began."""

    default_code = "validation.failed"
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
    ) -> None:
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
        )


class ProtocolError(AvuiError, ValueError):
    default_code = "protocol.error"
    default_category = ErrorCategory.PROTOCOL
    default_remediation = "Correct the protocol value or state before retrying."


class LifecycleError(AvuiError):
    default_code = "runtime.lifecycle_error"
    default_remediation = "Perform the operation from a legal lifecycle state."


class WidgetError(AvuiError):
    default_code = "runtime.widget_error"
    default_remediation = "Correct the widget identity, state, or tree operation."


class WidgetNotFoundError(WidgetError, LookupError):
    default_code = "runtime.widget_not_found"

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
    default_remediation = "Assign a unique stable ID to each widget in the application."


class LayoutError(AvuiError, ValueError):
    default_code = "runtime.layout_error"
    default_remediation = "Correct the layout value or constraints."


class RenderError(AvuiError):
    default_code = "runtime.render_error"
    default_remediation = "Correct the paint operation or render input."


class BackendError(AvuiError):
    default_code = "io.backend_error"
    default_category = ErrorCategory.IO
    default_remediation = (
        "Inspect backend capabilities and retry with a supported mode."
    )


class ProviderError(AvuiError):
    default_code = "io.provider_error"
    default_category = ErrorCategory.IO
    default_retry_safe = True
    default_remediation = "Correct the provider input or retry after recovery."


class BindingError(AvuiError, ValueError):
    default_code = "runtime.binding_error"
    default_remediation = "Correct the binding declaration or endpoint."


class CommandError(AvuiError, ValueError):
    default_code = "runtime.command_error"
    default_remediation = "Correct the command ID, arguments, or invocation context."


class PersistenceError(AvuiError, ValueError):
    default_code = "io.persistence_error"
    default_category = ErrorCategory.IO
    default_remediation = "Correct the snapshot or storage operation and retry safely."


class PluginError(AvuiError):
    default_code = "capability.plugin_error"
    default_category = ErrorCategory.CAPABILITY
    default_remediation = "Disable or correct the plugin package before retrying."


class CapabilityError(AvuiError, ValueError):
    default_code = "capability.unavailable"
    default_category = ErrorCategory.CAPABILITY
    default_remediation = "Install, declare, and authorize the required capability."


__all__ = [
    "ArgumentError",
    "AvuiError",
    "BackendError",
    "BindingError",
    "CapabilityError",
    "CommandError",
    "ConfigurationError",
    "DuplicateIdError",
    "ErrorCategory",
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
]
