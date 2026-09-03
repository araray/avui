"""Bounded point-of-use secret resolution (AVUI-CFG-019/020)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import NoReturn

from avui.errors import CapabilityError, JsonValue


class SecretError(str, Enum):
    NONE = "none"
    PROVIDER_UNAVAILABLE = "provider-unavailable"
    NOT_FOUND = "not-found"
    ACCESS_DENIED = "access-denied"
    TOO_LARGE = "too-large"
    INVALID_REFERENCE = "invalid-reference"
    INVALID_VALUE = "invalid-value"
    INTERNAL = "internal"


@dataclass(frozen=True, slots=True)
class SecretResult:
    error: SecretError
    value: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.error, SecretError):
            raise TypeError("secret result error must be typed")
        if not isinstance(self.value, str):
            raise TypeError("secret result value must be text")
        if self.error is not SecretError.NONE and self.value:
            raise ValueError("failed secret result must not carry a value")

    @property
    def ok(self) -> bool:
        return self.error is SecretError.NONE

    @classmethod
    def success(cls, value: str) -> SecretResult:
        return cls(SecretError.NONE, value)

    @classmethod
    def failure(cls, error: SecretError) -> SecretResult:
        if not isinstance(error, SecretError):
            raise TypeError("secret failure requires a SecretError")
        return cls(
            SecretError.INTERNAL if error is SecretError.NONE else error,
        )


@dataclass(frozen=True, slots=True)
class SecretProbeResult:
    error: SecretError = SecretError.INTERNAL

    def __post_init__(self) -> None:
        if not isinstance(self.error, SecretError):
            raise TypeError("secret probe error must be typed")

    @property
    def reachable(self) -> bool:
        return self.error is SecretError.NONE

    @classmethod
    def reachable_result(cls) -> SecretProbeResult:
        return cls(SecretError.NONE)

    @classmethod
    def failure(cls, error: SecretError) -> SecretProbeResult:
        if not isinstance(error, SecretError):
            raise TypeError("secret probe failure requires a SecretError")
        return cls(SecretError.INTERNAL if error is SecretError.NONE else error)


class SecretProvider(ABC):
    """Injected thread-safe provider; failures never carry backend text."""

    @abstractmethod
    def resolve(self, provider: str, path: str) -> SecretResult:
        raise AssertionError("abstract secret resolution invoked")

    @abstractmethod
    def configured_providers(self) -> tuple[str, ...]:
        raise AssertionError("abstract secret enumeration invoked")

    @abstractmethod
    def probe(self, provider: str) -> SecretProbeResult:
        raise AssertionError("abstract secret probe invoked")


@dataclass(frozen=True, slots=True)
class SecretResolutionLimits:
    max_references: int = 32
    max_provider_bytes: int = 128
    max_path_bytes: int = 1024
    max_value_bytes: int = 64 * 1024
    max_output_bytes: int = 1024 * 1024

    def __post_init__(self) -> None:
        for name in (
            "max_references",
            "max_provider_bytes",
            "max_path_bytes",
            "max_value_bytes",
            "max_output_bytes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"secret resolution {name} must be positive")


@dataclass(frozen=True, slots=True)
class SecretResolutionError:
    kind: SecretError
    provider: str = ""
    path: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.kind, SecretError):
            raise TypeError("secret resolution error kind must be typed")
        if not isinstance(self.provider, str) or not isinstance(self.path, str):
            raise TypeError("secret resolution reference parts must be text")


class SecretResolutionFailure(CapabilityError):
    """Value-free failure carrying only a closed kind and reference identity."""

    def __init__(self, error: SecretResolutionError) -> None:
        if not isinstance(error, SecretResolutionError):
            raise TypeError("secret resolution failure requires typed detail")
        super().__init__(resolution_error_message(error))
        self._typed_detail = error

    @property  # type: ignore[override]
    def detail(self) -> SecretResolutionError:
        """The typed, value-free resolution failure detail."""
        return self._typed_detail

    @detail.setter
    def detail(self, value: SecretResolutionError) -> None:
        if isinstance(value, SecretResolutionError):
            self._typed_detail = value

    def to_error_record(self) -> dict[str, JsonValue]:
        record = super().to_error_record()
        record["detail"] = str(self)
        return record


def _utf8_size(value: str) -> int | None:
    try:
        return len(value.encode("utf-8", "strict"))
    except UnicodeEncodeError:
        return None


def _valid_component(value: str, limit: int) -> bool:
    size = _utf8_size(value)
    return bool(value) and "\x00" not in value and size is not None and size <= limit


def _append_bounded(output: str, value: str, limit: int) -> str:
    output_size = _utf8_size(output)
    value_size = _utf8_size(value)
    if (
        output_size is None
        or value_size is None
        or value_size > limit
        or output_size > limit - value_size
    ):
        raise SecretResolutionFailure(SecretResolutionError(SecretError.TOO_LARGE))
    return output + value


class SecretResolver:
    """Per-operation cache; substituted values are never recursively scanned."""

    __slots__ = (
        "_cache",
        "_limits",
        "_provider",
        "_reference_count",
        "_resolved_values",
    )

    def __init__(
        self,
        provider: SecretProvider | None,
        limits: SecretResolutionLimits = SecretResolutionLimits(),
    ) -> None:
        if provider is not None and not isinstance(provider, SecretProvider):
            raise TypeError("secret resolver provider has the wrong type")
        if not isinstance(limits, SecretResolutionLimits):
            raise TypeError("secret resolver limits have the wrong type")
        self._provider = provider
        self._limits = limits
        self._cache: dict[tuple[str, str], str] = {}
        self._resolved_values: list[str] = []
        self._reference_count = 0

    @property
    def limits(self) -> SecretResolutionLimits:
        return self._limits

    @property
    def resolved_values(self) -> tuple[str, ...]:
        return tuple(self._resolved_values)

    def resolve_reference(self, provider: str, path: str) -> str:
        if not isinstance(provider, str) or not isinstance(path, str):
            raise TypeError("secret reference parts must be text")
        self._reference_count += 1
        if self._reference_count > self._limits.max_references:
            self._fail(SecretError.TOO_LARGE)
        if not _valid_component(provider, self._limits.max_provider_bytes) or not (
            _valid_component(path, self._limits.max_path_bytes)
        ):
            self._fail(SecretError.INVALID_REFERENCE, provider, path)
        key = (provider, path)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if self._provider is None:
            self._fail(SecretError.PROVIDER_UNAVAILABLE, provider, path)
        try:
            result = self._provider.resolve(provider, path)
        except BaseException:
            self._fail(SecretError.INTERNAL, provider, path)
        if not isinstance(result, SecretResult):
            self._fail(SecretError.INTERNAL, provider, path)
        if not result.ok:
            self._fail(
                SecretError.INTERNAL
                if result.error is SecretError.NONE
                else result.error,
                provider,
                path,
            )
        value_size = _utf8_size(result.value)
        if value_size is None or "\x00" in result.value:
            self._fail(SecretError.INVALID_VALUE, provider, path)
        if value_size > self._limits.max_value_bytes:
            self._fail(SecretError.TOO_LARGE, provider, path)
        self._cache[key] = result.value
        if result.value and result.value not in self._resolved_values:
            self._resolved_values.append(result.value)
        return result.value

    def resolve_text(self, value: str) -> str:
        if not isinstance(value, str):
            raise TypeError("secret resolver input must be text")
        output = ""
        position = 0
        while True:
            begin = value.find("${secret:", position)
            if begin < 0:
                return _append_bounded(
                    output, value[position:], self._limits.max_output_bytes
                )
            output = _append_bounded(
                output, value[position:begin], self._limits.max_output_bytes
            )
            close = value.find("}", begin + 9)
            if close < 0:
                self._fail(SecretError.INVALID_REFERENCE)
            payload = value[begin + 9 : close]
            separator = payload.find("/")
            if separator <= 0 or separator + 1 >= len(payload):
                self._fail(SecretError.INVALID_REFERENCE)
            resolved = self.resolve_reference(
                payload[:separator], payload[separator + 1 :]
            )
            output = _append_bounded(output, resolved, self._limits.max_output_bytes)
            position = close + 1

    @staticmethod
    def _fail(kind: SecretError, provider: str = "", path: str = "") -> NoReturn:
        raise SecretResolutionFailure(SecretResolutionError(kind, provider, path))


def resolution_error_message(error: SecretResolutionError) -> str:
    if not isinstance(error, SecretResolutionError):
        raise TypeError("secret error message requires typed detail")
    kind = SecretError.INTERNAL if error.kind is SecretError.NONE else error.kind
    return f"secret reference resolution failed: {kind.value}"


__all__ = [
    "SecretError",
    "SecretProbeResult",
    "SecretProvider",
    "SecretResolutionError",
    "SecretResolutionFailure",
    "SecretResolutionLimits",
    "SecretResolver",
    "SecretResult",
    "resolution_error_message",
]
