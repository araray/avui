"""Deterministic diagnostic and streaming secret redaction (AVUI-DAT-040)."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import cast

from avui.errors import ArgumentError, LifecycleError
from avui.secrets import SECRET_MASK, SecretValue

from .models import JsonObject, JsonValue
from .sample import SampleError, _copy_exact_json


REDACTION_MASK = "***REDACTED***"
_BUILTIN_KEYS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "auth",
    "credential",
    "private_key",
    "access_key",
    "session",
    "cookie",
    "passphrase",
)


@dataclass(frozen=True, slots=True)
class RedactionPolicy:
    extra_keys: tuple[str, ...] = ()
    secret_values: tuple[str, ...] = ()
    mask: str = REDACTION_MASK

    def __post_init__(self) -> None:
        if not isinstance(self.extra_keys, tuple) or not all(
            isinstance(key, str) for key in self.extra_keys
        ):
            raise ArgumentError(
                "redaction extra_keys must be a tuple of strings",
                parameter="extra_keys",
                source="avui.data.RedactionPolicy",
            )
        if not isinstance(self.secret_values, tuple) or not all(
            isinstance(value, str) for value in self.secret_values
        ):
            raise ArgumentError(
                "redaction secret_values must be a tuple of strings",
                parameter="secret_values",
                source="avui.data.RedactionPolicy",
            )
        if not isinstance(self.mask, str) or not self.mask:
            raise ArgumentError(
                "redaction mask must be a non-empty string",
                parameter="mask",
                source="avui.data.RedactionPolicy",
            )

    def with_secret_values(self, values: tuple[str, ...]) -> RedactionPolicy:
        if not isinstance(values, tuple):
            raise ArgumentError(
                "resolved secret values must be a tuple",
                parameter="values",
                source="avui.data.RedactionPolicy.with_secret_values",
            )
        return RedactionPolicy(
            self.extra_keys,
            self.secret_values + values,
            self.mask,
        )


def _replace_values(text: str, values: tuple[str, ...], mask: str) -> str:
    if not values:
        return text
    output: list[str] = []
    position = 0
    while position < len(text):
        matched = next(
            (value for value in values if text.startswith(value, position)), None
        )
        if matched is None:
            output.append(text[position])
            position += 1
        else:
            output.append(mask)
            position += len(matched)
    return "".join(output)


def _replace_secret_values(value: object) -> object:
    """Replace mask-by-construction secret carriers with the fixed mask.

    SecretValue instances never enter the JSON walk (AVUI-SEC-018): any
    nested occurrence becomes the canonical mask before exact-JSON
    validation. The C++ runtime cannot hold a SecretValue in a JSON payload
    at all, so the same invariant holds there by construction.
    """
    if isinstance(value, SecretValue):
        return SECRET_MASK
    if isinstance(value, dict):
        return {key: _replace_secret_values(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_replace_secret_values(item) for item in value]
    return value


class Redactor:
    __slots__ = ("_keys", "_mask", "_secret_values", "policy")

    def __init__(self, policy: RedactionPolicy | None = None) -> None:
        self.policy = policy or RedactionPolicy()
        self._keys = tuple(
            key.casefold() for key in (*_BUILTIN_KEYS, *self.policy.extra_keys) if key
        )
        self._secret_values = tuple(
            sorted(
                {value for value in self.policy.secret_values if value},
                key=lambda value: (-len(value), value),
            )
        )
        self._mask = self.policy.mask

    def key_is_sensitive(self, key: str) -> bool:
        if not isinstance(key, str):
            raise ArgumentError(
                "redaction key must be a string",
                parameter="key",
                source="avui.data.Redactor.key_is_sensitive",
            )
        lowered = key.casefold()
        return any(needle in lowered for needle in self._keys)

    def redact_explicit_text(self, text: str) -> str:
        if not isinstance(text, str):
            raise ArgumentError(
                "redaction text must be a string",
                parameter="text",
                source="avui.data.Redactor.redact_explicit_text",
            )
        return _replace_values(text, self._secret_values, self._mask)

    def redact_text(self, text: str) -> str:
        output = self.redact_explicit_text(text)
        position = 0
        while position < len(output):
            if position and output[position - 1] not in " \t\n,;":
                position += 1
                continue
            end = position
            while end < len(output) and (
                output[end].isascii()
                and (output[end].isalnum() or output[end] in "_-.")
            ):
                end += 1
            if (
                end > position
                and end < len(output)
                and output[end] in "=:"
                and self.key_is_sensitive(output[position:end])
            ):
                value_start = end + 1
                if value_start < len(output) and output[value_start] == " ":
                    value_start += 1
                value_end = value_start
                while value_end < len(output) and output[value_end] not in " \t\n,;":
                    value_end += 1
                output = output[:value_start] + self._mask + output[value_end:]
                position = value_start + len(self._mask)
            else:
                position = end if end > position else position + 1
        return output

    def redact_explicit(self, value: object) -> JsonValue:
        selected = self._exact_json(value)
        return self._redact_value(selected, sensitive_keys=False)

    def redact(self, value: object) -> JsonValue:
        selected = self._exact_json(value)
        return self._redact_value(selected, sensitive_keys=True)

    @staticmethod
    def _exact_json(value: object) -> JsonValue:
        try:
            return cast(JsonValue, _copy_exact_json(_replace_secret_values(value), "$"))
        except SampleError as error:
            raise ArgumentError(
                "redaction payload must be exact finite JSON",
                parameter="value",
                source="avui.data.Redactor",
                context={"reason": type(error).__name__},
            ) from error

    def _redact_value(self, value: JsonValue, *, sensitive_keys: bool) -> JsonValue:
        if isinstance(value, dict):
            result: JsonObject = {}
            for key in sorted(value):
                output_key = self.redact_explicit_text(key)
                selected = value[key]
                if sensitive_keys and self.key_is_sensitive(key):
                    result[output_key] = self._mask
                else:
                    result[output_key] = self._redact_value(
                        selected, sensitive_keys=sensitive_keys
                    )
            return result
        if isinstance(value, list):
            return [
                self._redact_value(item, sensitive_keys=sensitive_keys)
                for item in value
            ]
        if isinstance(value, str):
            return (
                self.redact_text(value)
                if sensitive_keys
                else self.redact_explicit_text(value)
            )
        spelling = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return self._mask if spelling in self._secret_values else value


class ExplicitValueStreamRedactor:
    """Redact exact secret bytes even when matches cross arbitrary chunks."""

    __slots__ = ("_finished", "_mask", "_max_secret_bytes", "_pending", "_values")

    def __init__(
        self,
        policy: RedactionPolicy | None = None,
        *,
        encoding: str = "utf-8",
    ) -> None:
        selected = policy or RedactionPolicy()
        try:
            values = {
                value.encode(encoding) for value in selected.secret_values if value
            }
            mask = selected.mask.encode(encoding)
        except (LookupError, UnicodeEncodeError) as error:
            raise ArgumentError(
                "redaction values are not encodable",
                parameter="policy",
                source="avui.data.ExplicitValueStreamRedactor",
                context={"reason": type(error).__name__},
            ) from error
        self._values = tuple(sorted(values, key=lambda value: (-len(value), value)))
        self._mask = mask
        self._max_secret_bytes = max((len(value) for value in self._values), default=0)
        self._pending = b""
        self._finished = False

    @property
    def pending_bytes(self) -> int:
        return len(self._pending)

    def push(self, chunk: bytes) -> bytes:
        if self._finished:
            raise LifecycleError(
                "cannot push to a finished stream redactor",
                code="runtime.redaction_stream_closed",
                context={"operation": "push"},
                remediation="Create a new stream redactor for additional input.",
            )
        if not isinstance(chunk, bytes):
            raise ArgumentError(
                "stream redactor chunks must be bytes",
                parameter="chunk",
                source="avui.data.ExplicitValueStreamRedactor.push",
            )
        self._pending += chunk
        if not self._values:
            return self._redact_prefix(len(self._pending))
        if len(self._pending) < self._max_secret_bytes:
            return b""
        return self._redact_prefix(len(self._pending) - self._max_secret_bytes + 1)

    def finish(self) -> bytes:
        if self._finished:
            return b""
        self._finished = True
        return self._redact_prefix(len(self._pending))

    def _redact_prefix(self, raw_bytes: int) -> bytes:
        output = bytearray()
        position = 0
        while position < raw_bytes:
            matched = next(
                (
                    value
                    for value in self._values
                    if self._pending.startswith(value, position)
                ),
                None,
            )
            if matched is None:
                output.append(self._pending[position])
                position += 1
            else:
                output.extend(self._mask)
                position += len(matched)
        self._pending = self._pending[position:]
        return bytes(output)


__all__ = [
    "REDACTION_MASK",
    "ExplicitValueStreamRedactor",
    "RedactionPolicy",
    "Redactor",
]
