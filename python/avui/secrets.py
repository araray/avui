"""Bounded point-of-use secret resolution (AVUI-CFG-019/020)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
import threading
import time
from typing import Callable, NoReturn

from avui.errors import CapabilityError, JsonValue
from avui.i18n import Argument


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

    def resolve_secret(self, provider: str, path: str) -> SecretValue:
        """Resolve one reference into a mask-by-construction carrier.

        Same bounds and failure kinds as :meth:`resolve_reference`; the
        per-operation cache is unchanged. The returned SecretValue displays
        as the fixed mask everywhere except an authorized reveal scope.
        """
        if not isinstance(provider, str) or not isinstance(path, str):
            raise TypeError("secret reference parts must be text")
        return SecretValue(self.resolve_reference(provider, path))

    @staticmethod
    def _fail(kind: SecretError, provider: str = "", path: str = "") -> NoReturn:
        raise SecretResolutionFailure(SecretResolutionError(kind, provider, path))


def resolution_error_message(error: SecretResolutionError) -> str:
    if not isinstance(error, SecretResolutionError):
        raise TypeError("secret error message requires typed detail")
    kind = SecretError.INTERNAL if error.kind is SecretError.NONE else error.kind
    # Lazy import: avui.data depends on avui.secrets, so the translation seam
    # is resolved at call time; the message carries the closed error kind and
    # reference identity only — never a secret value.
    from avui.data.messages import translate

    return translate("secrets.resolution.failed", {"kind": Argument.text(kind.value)})


# --- mask-by-construction secret values and scoped reveal (AVUI-SEC-018/019) ---

# Fixed secret display mask. Same canonical spelling as the data redaction
# mask (AVUI-DAT-040), so a masked secret is indistinguishable from any other
# redacted value in shared sinks.
SECRET_MASK = "***REDACTED***"


class SecretRevealErrorKind(str, Enum):
    """Closed reveal-failure kinds; spellings are the cross-runtime contract."""

    NONE = "none"
    NOT_AUTHORIZED = "not-authorized"
    SCOPE_CLOSED = "scope-closed"
    SCOPE_EXPIRED = "scope-expired"
    SCOPE_EXHAUSTED = "scope-exhausted"
    INVALID_PURPOSE = "invalid-purpose"
    TOO_LARGE = "too-large"
    INTERNAL = "internal"


def reveal_error_message(kind: SecretRevealErrorKind) -> str:
    if not isinstance(kind, SecretRevealErrorKind):
        raise TypeError("secret reveal message requires a typed kind")
    resolved = (
        SecretRevealErrorKind.INTERNAL if kind is SecretRevealErrorKind.NONE else kind
    )
    return f"secret reveal failed: {resolved.value}"


@dataclass(frozen=True, slots=True)
class SecretRevealErrorDetail:
    """Value-free reveal failure identity: kind plus reference identity."""

    kind: SecretRevealErrorKind
    purpose: str = ""
    reference: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.kind, SecretRevealErrorKind):
            raise TypeError("secret reveal error kind must be typed")
        if not isinstance(self.purpose, str) or not isinstance(self.reference, str):
            raise TypeError("secret reveal identity parts must be text")


class SecretRevealFailure(CapabilityError):
    """Value-free reveal failure carrying only a closed kind and identity."""

    def __init__(
        self,
        kind: SecretRevealErrorKind,
        purpose: str = "",
        reference: str = "",
    ) -> None:
        if not isinstance(kind, SecretRevealErrorKind):
            raise TypeError("secret reveal failure requires a typed kind")
        detail = SecretRevealErrorDetail(kind, purpose, reference)
        super().__init__(reveal_error_message(kind))
        self._typed_detail = detail

    @property  # type: ignore[override]
    def detail(self) -> SecretRevealErrorDetail:
        """The typed, value-free reveal failure detail."""
        return self._typed_detail

    @detail.setter
    def detail(self, value: SecretRevealErrorDetail) -> None:
        if isinstance(value, SecretRevealErrorDetail):
            self._typed_detail = value

    def to_error_record(self) -> dict[str, JsonValue]:
        record = super().to_error_record()
        record["detail"] = str(self)
        return record


@dataclass(frozen=True, slots=True)
class SecretRevealLimits:
    """Reveal scope bounds; single-purpose by default (AVUI-SEC-019)."""

    max_reveals_per_scope: int = 1
    scope_ttl_ms: int = 30_000
    max_active_scopes: int = 4
    max_purpose_bytes: int = 128
    max_reference_bytes: int = 1024

    def __post_init__(self) -> None:
        for name in (
            "max_reveals_per_scope",
            "scope_ttl_ms",
            "max_active_scopes",
            "max_purpose_bytes",
            "max_reference_bytes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"secret reveal {name} must be positive")


@dataclass(frozen=True, slots=True)
class SecretRevealAuditEvent:
    """One audited reveal operation. Cannot carry a secret value."""

    operation: str
    purpose: str
    reference: str
    outcome: str
    reason: str = ""
    at_ms: int = 0

    def __post_init__(self) -> None:
        for name in ("operation", "purpose", "reference", "outcome", "reason"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"secret reveal audit {name} must be text")
        if self.outcome not in ("granted", "denied"):
            raise ValueError("secret reveal audit outcome must be closed")
        if type(self.at_ms) is not int or self.at_ms < 0:
            raise ValueError("secret reveal audit at_ms must be a timestamp")


def _monotonic_ms() -> int:
    return time.monotonic_ns() // 1_000_000


class _RevealCore:
    """Shared live state of one scope; safe to hold from outstanding tokens."""

    __slots__ = (
        "_authority",
        "_closed",
        "_clock",
        "_deadline_ms",
        "_purpose",
        "_reveals_used",
    )

    def __init__(
        self,
        purpose: str,
        deadline_ms: int,
        clock: Callable[[], int],
        authority: SecretRevealAuthority,
    ) -> None:
        self._purpose = purpose
        self._deadline_ms = deadline_ms
        self._clock = clock
        self._authority = authority
        self._closed = False
        self._reveals_used = 0

    @property
    def purpose(self) -> str:
        return self._purpose

    @property
    def deadline_ms(self) -> int:
        return self._deadline_ms

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True


class SecretRevealToken:
    """Live point-of-use view; yields the mask once its scope is not live.

    The token holds no plaintext copy of its own: it reads through the
    SecretValue it was issued for, so clearing the value starves the token.
    """

    __slots__ = ("_core", "_secret")

    def __init__(self, core: _RevealCore, secret: SecretValue) -> None:
        self._core = core
        self._secret = secret

    @property
    def valid(self) -> bool:
        core = self._core
        if core is None or core.closed:
            return False
        return core._clock() < core.deadline_ms

    @property
    def value(self) -> str:
        """Trusted point-of-use access; fails once the scope is not live."""
        core = self._core
        if core is None or core.closed:
            raise SecretRevealFailure(
                SecretRevealErrorKind.SCOPE_CLOSED, core_purpose(core)
            )
        if core._clock() >= core.deadline_ms:
            raise SecretRevealFailure(
                SecretRevealErrorKind.SCOPE_EXPIRED, core_purpose(core)
            )
        return self._secret._value


class SecretRevealScope:
    """One short-lived, single-purpose reveal scope (AVUI-SEC-019)."""

    __slots__ = ("_core",)

    def __init__(self) -> None:
        self._core: _RevealCore | None = None

    @property
    def live(self) -> bool:
        return self._core is not None and not self._core.closed

    @property
    def purpose(self) -> str:
        return self._core.purpose if self._core is not None else ""

    def reveal(self, secret: SecretValue, reference: str = "") -> SecretRevealToken:
        if self._core is None or self._core.closed:
            raise SecretRevealFailure(SecretRevealErrorKind.SCOPE_CLOSED, "", reference)
        return self._core._authority._acquire_reveal(self._core, secret, reference)

    def close(self) -> None:
        core, self._core = self._core, None
        if core is None or core.closed:
            return
        core.close()
        core._authority._release(core)

    def __enter__(self) -> SecretRevealScope:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


def core_purpose(core: _RevealCore | None) -> str:
    return core.purpose if core is not None else ""


class SecretValue:
    """A secret whose display form is the fixed mask by construction.

    String conversion, formatting, repr, JSON serialization defaults, and
    exception text built from the type can only ever produce the mask. There
    is no conversion to ``str``, no comparison, no hashing, and no copying.
    The plaintext is released only through an authorized, short-lived reveal
    scope. Python attributes remain reachable by deliberate introspection —
    that is a documented non-protection, like every in-process language
    surface.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError("secret value must be text")
        self._value = value

    def __repr__(self) -> str:
        return f"SecretValue({SECRET_MASK})"

    def __str__(self) -> str:
        return SECRET_MASK

    def __format__(self, format_spec: str) -> str:
        if not isinstance(format_spec, str):
            raise TypeError("secret value format spec must be text")
        return SECRET_MASK

    def __eq__(self, other: object) -> bool:
        raise TypeError("secret values do not support equality comparison")

    def __ne__(self, other: object) -> bool:
        raise TypeError("secret values do not support equality comparison")

    __hash__ = None  # type: ignore[assignment]

    def __copy__(self) -> SecretValue:
        raise TypeError("secret values cannot be copied")

    def __deepcopy__(self, memo: dict[int, object]) -> SecretValue:
        raise TypeError("secret values cannot be copied")

    def __reduce__(self) -> NoReturn:
        raise TypeError("secret values cannot be serialized")

    @property
    def empty(self) -> bool:
        return self._value == ""

    def byte_size(self) -> int:
        """Length disclosure only; never the bytes."""
        return len(self._value.encode("utf-8", "replace"))

    def masked(self) -> str:
        """The fixed mask; the only string yielded without a reveal."""
        return SECRET_MASK

    def clear(self) -> None:
        """Best-effort zeroization; the value is empty afterwards.

        Python strings are immutable, so this drops the reference rather than
        scrubbing bytes — the best effort the runtime permits.
        """
        self._value = ""

    def reveal(self, scope: SecretRevealScope) -> SecretRevealToken:
        if not isinstance(scope, SecretRevealScope):
            raise TypeError("secret reveal requires a reveal scope")
        return scope.reveal(self)


class SecretRevealAuthority:
    """The single point where ``secrets.reveal`` scopes are opened.

    Host integration installs an authorization gate enforcing the
    trusted-stance rule; without a gate every open is denied as
    ``not-authorized``. Every outcome — granted or denied — is audited with
    identity only, never a value. Audit-sink failures are contained.
    """

    __slots__ = ("_active_scopes", "_audit", "_clock", "_gate", "_limits", "_lock")

    def __init__(
        self,
        limits: SecretRevealLimits | None = None,
        audit: Callable[[SecretRevealAuditEvent], None] | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        if limits is not None and not isinstance(limits, SecretRevealLimits):
            raise TypeError("reveal authority limits have the wrong type")
        if audit is not None and not callable(audit):
            raise TypeError("reveal authority audit sink must be callable")
        if clock is not None and not callable(clock):
            raise TypeError("reveal authority clock must be callable")
        self._limits = limits or SecretRevealLimits()
        self._audit = audit
        self._clock = clock or _monotonic_ms
        self._gate: Callable[[str], bool] | None = None
        self._active_scopes = 0
        self._lock = threading.Lock()

    def set_authorization_gate(self, gate: Callable[[str], bool] | None) -> None:
        if gate is not None and not callable(gate):
            raise TypeError("reveal authorization gate must be callable")
        self._gate = gate

    def open_scope(self, purpose: str) -> SecretRevealScope:
        if not isinstance(purpose, str):
            raise TypeError("reveal purpose must be text")
        if purpose == "" or "\x00" in purpose:
            self._audit_event(
                "secrets.reveal.open-scope",
                purpose,
                "",
                "denied",
                SecretRevealErrorKind.INVALID_PURPOSE,
            )
            raise SecretRevealFailure(SecretRevealErrorKind.INVALID_PURPOSE, purpose)
        purpose_size = _utf8_size(purpose)
        if purpose_size is None or purpose_size > self._limits.max_purpose_bytes:
            self._audit_event(
                "secrets.reveal.open-scope",
                purpose,
                "",
                "denied",
                SecretRevealErrorKind.TOO_LARGE,
            )
            raise SecretRevealFailure(SecretRevealErrorKind.TOO_LARGE, purpose)
        if self._gate is None or not self._gate(purpose):
            self._audit_event(
                "secrets.reveal.open-scope",
                purpose,
                "",
                "denied",
                SecretRevealErrorKind.NOT_AUTHORIZED,
            )
            raise SecretRevealFailure(SecretRevealErrorKind.NOT_AUTHORIZED, purpose)
        with self._lock:
            if self._active_scopes >= self._limits.max_active_scopes:
                self._audit_event(
                    "secrets.reveal.open-scope",
                    purpose,
                    "",
                    "denied",
                    SecretRevealErrorKind.SCOPE_EXHAUSTED,
                )
                raise SecretRevealFailure(
                    SecretRevealErrorKind.SCOPE_EXHAUSTED, purpose
                )
            self._active_scopes += 1
            core = _RevealCore(
                purpose,
                self._clock() + self._limits.scope_ttl_ms,
                self._clock,
                self,
            )
        scope = SecretRevealScope()
        scope._core = core
        self._audit_event(
            "secrets.reveal.open-scope",
            purpose,
            "",
            "granted",
            SecretRevealErrorKind.NONE,
        )
        return scope

    def _acquire_reveal(
        self, core: _RevealCore, secret: SecretValue, reference: str
    ) -> SecretRevealToken:
        if not isinstance(secret, SecretValue):
            raise TypeError("reveal requires a secret value")
        if not isinstance(reference, str):
            raise TypeError("reveal reference must be text")
        with self._lock:
            if core.closed:
                self._audit_event(
                    "secrets.reveal",
                    core.purpose,
                    reference,
                    "denied",
                    SecretRevealErrorKind.SCOPE_CLOSED,
                )
                raise SecretRevealFailure(
                    SecretRevealErrorKind.SCOPE_CLOSED, core.purpose, reference
                )
            if self._clock() >= core.deadline_ms:
                self._audit_event(
                    "secrets.reveal",
                    core.purpose,
                    reference,
                    "denied",
                    SecretRevealErrorKind.SCOPE_EXPIRED,
                )
                raise SecretRevealFailure(
                    SecretRevealErrorKind.SCOPE_EXPIRED, core.purpose, reference
                )
            if core._reveals_used >= self._limits.max_reveals_per_scope:
                self._audit_event(
                    "secrets.reveal",
                    core.purpose,
                    reference,
                    "denied",
                    SecretRevealErrorKind.SCOPE_EXHAUSTED,
                )
                raise SecretRevealFailure(
                    SecretRevealErrorKind.SCOPE_EXHAUSTED, core.purpose, reference
                )
            core._reveals_used += 1
        self._audit_event(
            "secrets.reveal",
            core.purpose,
            reference,
            "granted",
            SecretRevealErrorKind.NONE,
        )
        return SecretRevealToken(core, secret)

    def _release(self, core: _RevealCore) -> None:
        with self._lock:
            if self._active_scopes > 0:
                self._active_scopes -= 1
        self._audit_event(
            "secrets.reveal.close-scope",
            core.purpose,
            "",
            "granted",
            SecretRevealErrorKind.NONE,
        )

    def _audit_event(
        self,
        operation: str,
        purpose: str,
        reference: str,
        outcome: str,
        reason: SecretRevealErrorKind,
    ) -> None:
        if self._audit is None:
            return
        bounded = reference[: self._limits.max_reference_bytes]
        event = SecretRevealAuditEvent(
            operation,
            purpose,
            bounded,
            outcome,
            "" if reason is SecretRevealErrorKind.NONE else reason.value,
            self._clock(),
        )
        try:
            self._audit(event)
        except Exception:
            # Audit-sink failures are contained: they never surface secret
            # material and never break the reveal caller.
            pass


__all__ = [
    "SECRET_MASK",
    "SecretError",
    "SecretProbeResult",
    "SecretProvider",
    "SecretRevealAuditEvent",
    "SecretRevealAuthority",
    "SecretRevealErrorDetail",
    "SecretRevealErrorKind",
    "SecretRevealFailure",
    "SecretRevealLimits",
    "SecretRevealScope",
    "SecretRevealToken",
    "SecretResolutionError",
    "SecretResolutionFailure",
    "SecretResolutionLimits",
    "SecretResolver",
    "SecretResult",
    "SecretValue",
    "resolution_error_message",
    "reveal_error_message",
]
