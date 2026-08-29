"""Point-of-use secret-provider and resolver conformance."""

from __future__ import annotations

from collections import Counter
from typing import cast

import pytest

from avui.secrets import (
    SecretError,
    SecretProbeResult,
    SecretProvider,
    SecretResolutionError,
    SecretResolutionFailure,
    SecretResolutionLimits,
    SecretResolver,
    SecretResult,
    resolution_error_message,
)


class MapSecrets(SecretProvider):
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], SecretResult] = {}
        self.calls: Counter[tuple[str, str]] = Counter()

    def resolve(self, provider: str, path: str) -> SecretResult:
        key = (provider, path)
        self.calls[key] += 1
        return self.values.get(key, SecretResult.failure(SecretError.NOT_FOUND))

    def configured_providers(self) -> tuple[str, ...]:
        return tuple(sorted({provider for provider, _path in self.values}))

    def probe(self, provider: str) -> SecretProbeResult:
        return (
            SecretProbeResult.reachable_result()
            if provider in self.configured_providers()
            else SecretProbeResult.failure(SecretError.NOT_FOUND)
        )


def test_secret_result_and_probe_contract_is_closed() -> None:
    assert SecretResult.success("").ok
    assert not SecretResult.failure(SecretError.NONE).ok
    assert SecretResult.failure(SecretError.NONE).error is SecretError.INTERNAL
    with pytest.raises(ValueError):
        SecretResult(SecretError.NOT_FOUND, "must-not-cross")
    assert SecretProbeResult.reachable_result().reachable
    assert not SecretProbeResult.failure(SecretError.ACCESS_DENIED).reachable


def test_resolver_caches_per_operation_and_does_not_rescan_values() -> None:
    provider = MapSecrets()
    provider.values[("vault", "token")] = SecretResult.success("${secret:other/path}")
    resolver = SecretResolver(provider)
    assert (
        resolver.resolve_text("a=${secret:vault/token};b=${secret:vault/token}")
        == "a=${secret:other/path};b=${secret:other/path}"
    )
    assert provider.calls[("vault", "token")] == 1
    assert provider.calls[("other", "path")] == 0
    assert resolver.resolved_values == ("${secret:other/path}",)


def test_resolver_failures_are_value_free_and_typed() -> None:
    with pytest.raises(SecretResolutionFailure) as unavailable:
        SecretResolver(None).resolve_text("${secret:vault/token}")
    assert unavailable.value.detail.kind is SecretError.PROVIDER_UNAVAILABLE
    assert str(unavailable.value) == (
        "secret reference resolution failed: provider-unavailable"
    )
    assert "vault" not in str(unavailable.value)

    for reference in (
        "${secret:missing-separator}",
        "${secret:/path}",
        "${secret:vault/}",
        "${secret:vault/path",
    ):
        with pytest.raises(SecretResolutionFailure) as invalid:
            SecretResolver(None).resolve_text(reference)
        assert invalid.value.detail.kind is SecretError.INVALID_REFERENCE


def test_resolver_contains_provider_faults_and_invalid_results() -> None:
    class Broken(MapSecrets):
        def resolve(self, provider: str, path: str) -> SecretResult:
            raise RuntimeError("backend token must not escape")

    with pytest.raises(SecretResolutionFailure) as thrown:
        SecretResolver(Broken()).resolve_reference("vault", "token")
    assert thrown.value.detail.kind is SecretError.INTERNAL
    assert "backend" not in str(thrown.value)

    provider = MapSecrets()
    provider.values[("vault", "token")] = cast(SecretResult, 3)
    with pytest.raises(SecretResolutionFailure) as invalid:
        SecretResolver(provider).resolve_reference("vault", "token")
    assert invalid.value.detail.kind is SecretError.INTERNAL


def test_resolver_enforces_reference_value_and_output_byte_bounds() -> None:
    provider = MapSecrets()
    provider.values[("v", "p")] = SecretResult.success("éé")
    limits = SecretResolutionLimits(
        max_references=1,
        max_provider_bytes=1,
        max_path_bytes=1,
        max_value_bytes=4,
        max_output_bytes=5,
    )
    assert SecretResolver(provider, limits).resolve_text("x${secret:v/p}") == "xéé"

    with pytest.raises(SecretResolutionFailure) as output:
        SecretResolver(provider, limits).resolve_text("xx${secret:v/p}")
    assert output.value.detail.kind is SecretError.TOO_LARGE

    too_many = SecretResolver(provider, limits)
    assert too_many.resolve_reference("v", "p") == "éé"
    with pytest.raises(SecretResolutionFailure) as references:
        too_many.resolve_reference("v", "p")
    assert references.value.detail.kind is SecretError.TOO_LARGE

    provider.values[("v", "p")] = SecretResult.success("too-long")
    with pytest.raises(SecretResolutionFailure) as value:
        SecretResolver(provider, limits).resolve_reference("v", "p")
    assert value.value.detail.kind is SecretError.TOO_LARGE

    provider.values[("v", "p")] = SecretResult.success("bad\ud800value")
    with pytest.raises(SecretResolutionFailure) as invalid_value:
        SecretResolver(provider, limits).resolve_reference("v", "p")
    assert invalid_value.value.detail.kind is SecretError.INVALID_VALUE


def test_resolution_error_message_never_includes_reference_identity() -> None:
    with pytest.raises(TypeError):
        resolution_error_message(cast(SecretResolutionError, "not-an-error"))
