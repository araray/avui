"""Deterministic bounded-window sample statistics (AVUI-TEST-039).

Every published metric carries p50/p95 plus mean/min/max/stdev over the
retained samples. Percentiles use the nearest-rank method over the sorted
sample set; reductions are exact and reproducible, never wall-clock rates.
Values are seconds rounded to nanosecond precision for stable canonical JSON.
"""

from __future__ import annotations

import math
from collections.abc import Sequence


def _nearest_rank(sorted_samples: Sequence[float], quantile: float) -> float:
    rank = max(1, math.ceil(quantile * len(sorted_samples)))
    return sorted_samples[rank - 1]


def _round(value: float) -> float:
    return round(value, 9)


def summarize(
    samples: Sequence[float],
    *,
    warmup_discarded: int,
) -> dict[str, float | int]:
    """Reduce retained samples into the closed statistics field set."""

    if not samples:
        raise ValueError("statistics require at least one retained sample")
    ordered = sorted(samples)
    count = len(ordered)
    mean = sum(ordered) / count
    variance = (
        sum((value - mean) ** 2 for value in ordered) / (count - 1)
        if count > 1
        else 0.0
    )
    return {
        "count": count,
        "warmup_discarded": warmup_discarded,
        "p50_s": _round(_nearest_rank(ordered, 0.50)),
        "p95_s": _round(_nearest_rank(ordered, 0.95)),
        "mean_s": _round(mean),
        "min_s": _round(ordered[0]),
        "max_s": _round(ordered[-1]),
        "stdev_s": _round(math.sqrt(variance)),
    }


__all__ = ["summarize"]
