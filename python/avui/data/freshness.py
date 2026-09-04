"""Pure monotonic provider-freshness projection (Table 7.20)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from avui.errors import ArgumentError

from .provider import Provider, ProviderState
from .sample import SampleQuality

if TYPE_CHECKING:
    from avui.widget import PresentationState


@dataclass(frozen=True, slots=True)
class FreshnessEvaluation:
    no_sample: bool = True
    freshness: SampleQuality = SampleQuality.GOOD
    age_ms: int = 0
    effective_stale_after_ms: int | None = None


def evaluate_freshness(
    state: ProviderState,
    has_good_sample: bool,
    last_good_ms: int,
    now_ms: int,
    binding_stale_after_ms: int | None = None,
    provider_stale_after_ms: int | None = None,
) -> FreshnessEvaluation:
    if not isinstance(state, ProviderState):
        raise ArgumentError(
            "freshness state must be a ProviderState",
            parameter="state",
            source="avui.data.evaluate_freshness",
        )
    if type(has_good_sample) is not bool:
        raise ArgumentError(
            "freshness has_good_sample must be a boolean",
            parameter="has_good_sample",
            source="avui.data.evaluate_freshness",
        )
    for name, time_value in (("last_good", last_good_ms), ("now", now_ms)):
        if type(time_value) is not int or time_value < 0:
            raise ArgumentError(
                f"freshness {name} time must be non-negative",
                parameter=name,
                source="avui.data.evaluate_freshness",
            )
    for name, window_value in (
        ("binding stale_after", binding_stale_after_ms),
        ("provider stale_after", provider_stale_after_ms),
    ):
        if window_value is not None and (
            type(window_value) is not int or window_value <= 0
        ):
            raise ArgumentError(
                f"freshness {name} must be positive or None",
                parameter=name,
                source="avui.data.evaluate_freshness",
            )
    effective = (
        binding_stale_after_ms
        if binding_stale_after_ms is not None
        else provider_stale_after_ms
    )
    age = max(0, now_ms - last_good_ms)
    if state in {ProviderState.CREATED, ProviderState.STARTING}:
        return FreshnessEvaluation(effective_stale_after_ms=effective)
    if (
        state
        in {
            ProviderState.READY,
            ProviderState.STOPPING,
            ProviderState.STOPPED,
        }
        and not has_good_sample
    ):
        return FreshnessEvaluation(effective_stale_after_ms=effective)
    if state is ProviderState.DEGRADED:
        return FreshnessEvaluation(False, SampleQuality.DEGRADED, age, effective)
    if state is ProviderState.FAILED:
        return FreshnessEvaluation(False, SampleQuality.ERROR, 0, effective)
    stale = state is ProviderState.STALE or (effective is not None and age > effective)
    return FreshnessEvaluation(
        False,
        SampleQuality.STALE if stale else SampleQuality.GOOD,
        age,
        effective,
    )


def evaluate_provider_freshness(
    provider: Provider,
    now_ms: int,
    binding_stale_after_ms: int | None = None,
) -> FreshnessEvaluation:
    if not isinstance(provider, Provider):
        raise ArgumentError(
            "provider freshness requires a Provider",
            parameter="provider",
            source="avui.data.evaluate_provider_freshness",
        )
    return evaluate_freshness(
        provider.state,
        provider.has_good_sample,
        provider.last_good_timestamp_ms,
        now_ms,
        binding_stale_after_ms,
        provider.config.stale_after_ms,
    )


def presentation_for_evaluation(
    evaluation: FreshnessEvaluation,
) -> PresentationState:
    if not isinstance(evaluation, FreshnessEvaluation):
        raise ArgumentError(
            "presentation mapping requires FreshnessEvaluation",
            parameter="evaluation",
            source="avui.data.presentation_for_evaluation",
        )
    from avui.widget import Freshness, PresentationState, presentation_for_freshness

    if evaluation.no_sample:
        return PresentationState.LOADING
    return presentation_for_freshness(Freshness(evaluation.freshness.value))


__all__ = [
    "FreshnessEvaluation",
    "evaluate_freshness",
    "evaluate_provider_freshness",
    "presentation_for_evaluation",
]
