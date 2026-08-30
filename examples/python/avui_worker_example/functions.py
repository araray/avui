"""Spawn-compatible pure JSON worker functions for the example dashboard."""

from __future__ import annotations


def summarize_series(payload: object) -> object:
    """Return bounded summary statistics and a normalized sparkline vector."""

    if not isinstance(payload, dict):
        raise ValueError("series payload must be an object")
    name = payload.get("name")
    values = payload.get("values")
    if not isinstance(name, str) or not name:
        raise ValueError("series name must be non-empty text")
    if (
        not isinstance(values, list)
        or not values
        or len(values) > 256
        or any(type(value) not in {int, float} for value in values)
    ):
        raise ValueError("series values must be 1..256 finite numbers")
    selected = [float(value) for value in values]
    low = min(selected)
    high = max(selected)
    span = high - low
    normalized = [
        0 if span == 0 else round((value - low) * 7 / span)
        for value in selected
    ]
    return {
        "name": name,
        "count": len(selected),
        "minimum": round(low, 2),
        "maximum": round(high, 2),
        "average": round(sum(selected) / len(selected), 2),
        "latest": round(selected[-1], 2),
        "spark": normalized,
    }
