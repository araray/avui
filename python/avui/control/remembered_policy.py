"""Persisted, revocable capability decisions for trusted approval flows."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
import itertools
import json
from threading import Lock
import time
from typing import Final, cast

from avui.core.persistence import JsonValue, exact_json_value
from avui.errors import CapabilityError
from avui.persistence import SnapshotSection

from .session import GrantId

MAX_REMEMBERED_POLICY_DECISIONS: Final = 256
DEFAULT_REMEMBERED_POLICY_TTL_MS: Final = 86_400_000
MIN_REMEMBERED_POLICY_TTL_MS: Final = 60_000
MAX_REMEMBERED_POLICY_TTL_MS: Final = 31_536_000_000
_MAX_PATTERN_BYTES: Final = 65_536
_MAX_TIMESTAMP_MS: Final = (1 << 63) - 1
_SEQUENCE = itertools.count(1)


class RememberedPolicyError(CapabilityError):
    """A remembered decision or persisted policy section is invalid."""


def _bounded_text(value: object, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise RememberedPolicyError(f"remembered policy {field} must be bounded text")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError as error:
        raise RememberedPolicyError(
            f"remembered policy {field} must be valid Unicode"
        ) from error
    if size > maximum:
        raise RememberedPolicyError(f"remembered policy {field} must be bounded text")
    return value


@dataclass(frozen=True, slots=True)
class RememberedPolicyDecision:
    identifier: str
    capability: GrantId
    scope: str
    operation: str
    target_pattern: str
    argument_pattern: dict[str, JsonValue]
    created_ms: int
    expires_ms: int
    required_trust: str = "trusted"

    def __post_init__(self) -> None:
        _bounded_text(self.identifier, "identifier", 256)
        if not isinstance(self.capability, GrantId):
            raise TypeError("remembered policy capability must be a GrantId")
        if self.capability in {GrantId.SECRET_REVEAL, GrantId.APPROVAL_MANAGE}:
            raise RememberedPolicyError("remembered policy capability is prohibited")
        if self.scope != "scoped":
            raise RememberedPolicyError("remembered policy scope must be scoped")
        _bounded_text(self.operation, "operation", 128)
        _bounded_text(self.target_pattern, "target pattern", 4_096)
        selected = exact_json_value(
            self.argument_pattern, context="remembered policy argument pattern"
        )
        if not isinstance(selected, dict):
            raise RememberedPolicyError(
                "remembered policy argument pattern must be an object"
            )
        if (
            len(
                json.dumps(selected, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
            > _MAX_PATTERN_BYTES
        ):
            raise RememberedPolicyError(
                "remembered policy argument pattern is too large"
            )
        if (
            type(self.created_ms) is not int
            or type(self.expires_ms) is not int
            or self.created_ms < 0
            or self.expires_ms > _MAX_TIMESTAMP_MS
            or self.expires_ms <= self.created_ms
        ):
            raise RememberedPolicyError("remembered policy expiry is invalid")
        if self.required_trust != "trusted":
            raise RememberedPolicyError("remembered policy trust ceiling is invalid")
        object.__setattr__(self, "argument_pattern", deepcopy(selected))

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "id": self.identifier,
            "capability": self.capability.value,
            "scope": self.scope,
            "operation": self.operation,
            "target_pattern": self.target_pattern,
            "argument_pattern": deepcopy(self.argument_pattern),
            "created_ms": self.created_ms,
            "expires_ms": self.expires_ms,
            "required_trust": self.required_trust,
        }


RememberedPolicyClock = Callable[[], int]
RememberedPolicyChangeSink = Callable[[], None]
RememberedPolicyDiagnosticSink = Callable[[str], None]


class RememberedPolicyRegistry:
    """Thread-safe bounded registry used by admission and writer rechecks."""

    __slots__ = (
        "_change_sink",
        "_clock",
        "_default_ttl_ms",
        "_diagnostic_sink",
        "_enabled",
        "_lock",
        "_max_entries",
        "_records",
        "_trusted",
    )

    def __init__(
        self,
        *,
        trusted: bool = False,
        enabled: bool = True,
        default_ttl_ms: int = DEFAULT_REMEMBERED_POLICY_TTL_MS,
        max_entries: int = MAX_REMEMBERED_POLICY_DECISIONS,
        wall_time_ms: RememberedPolicyClock | None = None,
        change_sink: RememberedPolicyChangeSink | None = None,
        diagnostic_sink: RememberedPolicyDiagnosticSink | None = None,
    ) -> None:
        if type(trusted) is not bool or type(enabled) is not bool:
            raise TypeError("remembered policy trust and enablement must be booleans")
        if (
            type(default_ttl_ms) is not int
            or not MIN_REMEMBERED_POLICY_TTL_MS
            <= default_ttl_ms
            <= MAX_REMEMBERED_POLICY_TTL_MS
        ):
            raise RememberedPolicyError("remembered policy TTL is outside bounds")
        if (
            type(max_entries) is not int
            or not 1 <= max_entries <= MAX_REMEMBERED_POLICY_DECISIONS
        ):
            raise RememberedPolicyError("remembered policy entry bound is invalid")
        for callback, field in (
            (wall_time_ms, "clock"),
            (change_sink, "change sink"),
            (diagnostic_sink, "diagnostic sink"),
        ):
            if callback is not None and not callable(callback):
                raise TypeError(f"remembered policy {field} must be callable or None")
        self._trusted = trusted
        self._enabled = enabled
        self._default_ttl_ms = default_ttl_ms
        self._max_entries = max_entries
        self._clock = wall_time_ms or (lambda: time.time_ns() // 1_000_000)
        self._change_sink = change_sink
        self._diagnostic_sink = diagnostic_sink
        self._records: list[RememberedPolicyDecision] = []
        self._lock = Lock()

    @property
    def trusted(self) -> bool:
        return self._trusted

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _now_ms(self) -> int:
        selected = self._clock()
        if type(selected) is not int:
            raise TypeError("remembered policy clock must return an int")
        return max(selected, 0)

    def _diagnose(self, message: str) -> None:
        if self._diagnostic_sink is not None:
            self._diagnostic_sink(message)

    @staticmethod
    def _target_matches(pattern: str, target: str) -> bool:
        if pattern == "*":
            return True
        if pattern.endswith("*"):
            return target.startswith(pattern[:-1])
        return target == pattern

    @staticmethod
    def _arguments_match(
        pattern: Mapping[str, JsonValue], arguments: Mapping[str, JsonValue]
    ) -> bool:
        predicates = False
        consumed: set[str] = set()
        for key, expected in pattern.items():
            if key.endswith("_prefix") and len(key) > len("_prefix"):
                predicates = True
                source = key.removesuffix("_prefix")
                actual = arguments.get(source)
                if (
                    not isinstance(expected, str)
                    or not isinstance(actual, str)
                    or not actual.startswith(expected)
                ):
                    return False
                consumed.add(source)
                continue
            if key not in arguments or arguments[key] != expected:
                return False
            consumed.add(key)
        return (
            len(consumed) == len(arguments)
            if predicates
            else dict(pattern) == dict(arguments)
        )

    def remember(
        self,
        capability: GrantId,
        operation: str,
        target_pattern: str,
        argument_pattern: Mapping[str, JsonValue],
    ) -> RememberedPolicyDecision:
        if not self._enabled or not self._trusted:
            raise RememberedPolicyError(
                "remembered policy decisions require enabled trusted posture"
            )
        if not isinstance(capability, GrantId):
            raise TypeError("remembered policy capability must be a GrantId")
        now = self._now_ms()
        if now > _MAX_TIMESTAMP_MS - self._default_ttl_ms:
            raise RememberedPolicyError(
                "remembered policy clock is outside the supported expiry range"
            )
        record = RememberedPolicyDecision(
            f"policy-{now}-{next(_SEQUENCE)}",
            capability,
            "scoped",
            operation,
            target_pattern,
            cast(dict[str, JsonValue], dict(argument_pattern)),
            now,
            now + self._default_ttl_ms,
        )
        with self._lock:
            active = [item for item in self._records if item.expires_ms > now]
            if len(active) >= self._max_entries:
                raise RememberedPolicyError("remembered policy active bound is full")
            active.append(record)
            self._records = active
        try:
            if self._change_sink is not None:
                self._change_sink()
        except BaseException:
            with self._lock:
                self._records = [
                    item
                    for item in self._records
                    if item.identifier != record.identifier
                ]
            raise
        return replace(record, argument_pattern=deepcopy(record.argument_pattern))

    def match(
        self,
        capability: GrantId,
        operation: str,
        target: str,
        arguments: Mapping[str, JsonValue],
    ) -> RememberedPolicyDecision | None:
        if (
            not self._enabled
            or not self._trusted
            or capability in {GrantId.SECRET_REVEAL, GrantId.APPROVAL_MANAGE}
        ):
            return None
        now = self._now_ms()
        with self._lock:
            for record in reversed(self._records):
                if (
                    record.expires_ms > now
                    and record.required_trust == "trusted"
                    and record.capability is capability
                    and record.operation == operation
                    and self._target_matches(record.target_pattern, target)
                    and self._arguments_match(record.argument_pattern, arguments)
                ):
                    return replace(
                        record, argument_pattern=deepcopy(record.argument_pattern)
                    )
        return None

    def matches(
        self,
        identifier: str,
        capability: GrantId,
        operation: str,
        target: str,
        arguments: Mapping[str, JsonValue],
    ) -> bool:
        if (
            not self._enabled
            or not self._trusted
            or capability in {GrantId.SECRET_REVEAL, GrantId.APPROVAL_MANAGE}
        ):
            return False
        now = self._now_ms()
        with self._lock:
            return any(
                record.identifier == identifier
                and record.expires_ms > now
                and record.required_trust == "trusted"
                and record.capability is capability
                and record.operation == operation
                and self._target_matches(record.target_pattern, target)
                and self._arguments_match(record.argument_pattern, arguments)
                for record in self._records
            )

    def revoke(self, identifier: str) -> bool:
        _bounded_text(identifier, "identifier", 256)
        with self._lock:
            found = next(
                (item for item in self._records if item.identifier == identifier), None
            )
            if found is None:
                return False
            self._records.remove(found)
        try:
            if self._change_sink is not None:
                self._change_sink()
        except BaseException:
            with self._lock:
                self._records.append(found)
            raise
        return True

    def clear(self) -> int:
        with self._lock:
            removed, self._records = self._records, []
        if not removed:
            return 0
        try:
            if self._change_sink is not None:
                self._change_sink()
        except BaseException:
            with self._lock:
                self._records = removed
            raise
        return len(removed)

    @property
    def active(self) -> tuple[RememberedPolicyDecision, ...]:
        now = self._now_ms()
        with self._lock:
            return tuple(
                replace(item, argument_pattern=deepcopy(item.argument_pattern))
                for item in self._records
                if self._enabled and self._trusted and item.expires_ms > now
            )

    def inspection(self) -> dict[str, JsonValue]:
        entries = cast(list[JsonValue], [record.to_json() for record in self.active])
        return {
            "schema": "avui.approvals.policy/v1",
            "enabled": self._enabled,
            "trusted": self._trusted,
            "count": len(entries),
            "entries": entries,
        }

    @staticmethod
    def _record_from_json(value: object) -> RememberedPolicyDecision:
        required = {
            "id",
            "capability",
            "scope",
            "operation",
            "target_pattern",
            "argument_pattern",
            "created_ms",
            "expires_ms",
            "required_trust",
        }
        if not isinstance(value, dict) or set(value) != required:
            raise RememberedPolicyError(
                "remembered policy persisted decision has an invalid shape"
            )
        try:
            capability = GrantId(value["capability"])
        except (TypeError, ValueError) as error:
            raise RememberedPolicyError(
                "remembered policy persisted capability is unknown"
            ) from error
        argument_pattern = value["argument_pattern"]
        if not isinstance(argument_pattern, dict):
            raise RememberedPolicyError(
                "remembered policy persisted argument pattern is invalid"
            )
        return RememberedPolicyDecision(
            cast(str, value["id"]),
            capability,
            cast(str, value["scope"]),
            cast(str, value["operation"]),
            cast(str, value["target_pattern"]),
            cast(dict[str, JsonValue], argument_pattern),
            cast(int, value["created_ms"]),
            cast(int, value["expires_ms"]),
            cast(str, value["required_trust"]),
        )

    def restore(self, section: SnapshotSection) -> None:
        if not isinstance(section, SnapshotSection):
            raise TypeError("remembered policy restore requires a SnapshotSection")
        if section.schema != "avui.session/v1" or section.version != 3:
            self._diagnose(
                "remembered approval policy ignored an unsupported agent-session section"
            )
            return
        approvals = section.fields.get("approvals")
        if approvals is None:
            return
        if (
            not isinstance(approvals, dict)
            or set(approvals) != {"remembered"}
            or not isinstance(approvals.get("remembered"), list)
        ):
            self._diagnose(
                "remembered approval policy ignored an invalid approvals field"
            )
            return
        remembered = cast(list[object], approvals["remembered"])
        if not self._enabled:
            if remembered:
                self._diagnose(
                    "remembered approval policy ignored entries because the feature is disabled"
                )
            return
        if not self._trusted:
            if remembered:
                self._diagnose(
                    "remembered approval policy ignored entries whose trusted posture is no longer satisfied"
                )
            return
        now = self._now_ms()
        restored: list[RememberedPolicyDecision] = []
        identifiers: set[str] = set()
        for value in remembered:
            try:
                record = self._record_from_json(value)
            except (RememberedPolicyError, TypeError, ValueError) as error:
                self._diagnose(
                    f"remembered approval policy ignored invalid entry: {error}"
                )
                continue
            if record.expires_ms <= now:
                self._diagnose(
                    f"remembered approval policy ignored expired entry {record.identifier!r}"
                )
                continue
            if record.identifier in identifiers:
                self._diagnose(
                    f"remembered approval policy ignored duplicate entry {record.identifier!r}"
                )
                continue
            if len(restored) >= self._max_entries:
                self._diagnose(
                    "remembered approval policy ignored entries beyond its bound"
                )
                break
            identifiers.add(record.identifier)
            restored.append(record)
        with self._lock:
            self._records = restored

    def snapshot_section(
        self, retained_fields: Mapping[str, object] | None = None
    ) -> SnapshotSection:
        fields = deepcopy(dict(retained_fields or {}))
        fields["approvals"] = {
            "remembered": [record.to_json() for record in self.active]
        }
        return SnapshotSection("avui.session/v1", 3, fields)


__all__ = [
    "DEFAULT_REMEMBERED_POLICY_TTL_MS",
    "MAX_REMEMBERED_POLICY_DECISIONS",
    "MAX_REMEMBERED_POLICY_TTL_MS",
    "MIN_REMEMBERED_POLICY_TTL_MS",
    "RememberedPolicyDecision",
    "RememberedPolicyError",
    "RememberedPolicyRegistry",
]
