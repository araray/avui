"""Tag-telemetry query and overlay projections (AVUI-OBS-017/003).

Projects the bounded tag-telemetry snapshot of the B01 engine
(``avui.telemetry`` document) onto the surfaces the batch card names:

- the **query projection**: per active tag query, the per-metric totals
  aggregated over the engine's series (dimensions carry the query
  identity), so "frame cost aggregated over ``@agent:planner``" is
  answerable from the same pipeline as every other metric;
- the **overlay projection**: bounded, deterministic single-line labels for
  the O1 debug-overlay model to render (frame-local; no retention), and
  for ``doctor``'s telemetry summary;
- the **doctor projection**: the bounded per-query/overflow counters.

Pure function over the snapshot document: no engine state is touched and
nothing is emitted.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Final

from avui.errors import AvuiError

TELEMETRY_PROJECTION_SCHEMA: Final = "avui.telemetry-projection/v1"
MAX_PROJECTED_QUERIES: Final = 32
MAX_OVERLAY_LABELS: Final = 16
MAX_OVERLAY_LABEL_BYTES: Final = 96


class TelemetryProjectionError(AvuiError):
    """A telemetry projection was requested over an invalid document."""

    default_code = "observability.telemetry_snapshot_invalid"
    default_remediation = (
        "Pass the canonical avui.telemetry snapshot document."
    )


def _snapshot_queries(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    queries = snapshot.get("activeQueries")
    if not isinstance(queries, Sequence) or isinstance(queries, (str, bytes)):
        raise TelemetryProjectionError(
            "telemetry snapshot has no activeQueries array"
        )
    return [query for query in queries if isinstance(query, Mapping)]


def query_projection(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Per active query, per metric aggregated totals.

    Series carrying the query dimension are summed into one total per
    (query, metric); series without the dimension are ignored (they belong
    to the unscoped metric set). Bounded by the engine's own 32-query
    ceiling with a visible truncation counter.
    """

    queries = _snapshot_queries(snapshot)
    metrics = snapshot.get("metrics")
    if not isinstance(metrics, Mapping):
        raise TelemetryProjectionError(
            "telemetry snapshot has no metrics mapping"
        )
    projected: dict[str, Any] = {}
    truncated = 0
    for query in queries[:MAX_PROJECTED_QUERIES]:
        query_id = query.get("queryId")
        if not isinstance(query_id, str) or not query_id:
            continue
        values: dict[str, Any] = {}
        for metric_name, entry in metrics.items():
            if not isinstance(entry, Mapping):
                continue
            total: float = 0
            samples = 0
            for series in entry.get("series", ()):
                if not isinstance(series, Mapping):
                    continue
                dimensions = series.get("dimensions")
                if not isinstance(dimensions, Mapping):
                    continue
                if dimensions.get("query") != query_id:
                    continue
                for field in ("total", "value"):
                    value = series.get(field)
                    if isinstance(value, (int, float)) and not isinstance(
                        value, bool
                    ):
                        total += value
                        samples += 1
                        break
            if samples:
                values[str(metric_name)] = total
        projected[query_id] = {
            "text": query.get("text"),
            "metrics": values,
        }
    truncated = max(0, len(queries) - len(projected))
    return {
        "schema": TELEMETRY_PROJECTION_SCHEMA,
        "kind": "query",
        "queries": projected,
        "truncated": truncated,
    }


def overlay_projection(snapshot: Mapping[str, Any]) -> list[str]:
    """Bounded deterministic overlay labels, newest-stable ordering.

    One label per (query, metric) with a sampled total — the O1 overlay
    renders these in its telemetry lane; every label is bounded and the
    label set is capped with a visible omission counter available through
    :func:`projection_summary`.
    """

    projection = query_projection(snapshot)
    labels: list[str] = []
    for query_id in sorted(projection["queries"]):
        entry = projection["queries"][query_id]
        for metric_name in sorted(entry["metrics"]):
            labels.append(f"{query_id} {metric_name}={entry['metrics'][metric_name]}")
    bounded = [
        label[:MAX_OVERLAY_LABEL_BYTES] for label in labels[:MAX_OVERLAY_LABELS]
    ]
    return bounded


def projection_summary(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """The doctor/inspector-facing bounded summary of the telemetry state."""

    queries = _snapshot_queries(snapshot)
    labels = overlay_projection(snapshot)
    errors = snapshot.get("errors")
    return {
        "schema": TELEMETRY_PROJECTION_SCHEMA,
        "kind": "summary",
        "active_queries": len(queries),
        "queries_truncated": max(0, len(queries) - MAX_PROJECTED_QUERIES),
        "overlay_labels": labels,
        "overlay_labels_omitted": max(
            0,
            sum(
                len(entry.get("metrics", {}))
                for entry in query_projection(snapshot)["queries"].values()
            )
            - MAX_OVERLAY_LABELS,
        ),
        "query_errors": (
            len(errors) if isinstance(errors, Sequence) else 0
        ),
        "error_overflow": snapshot.get("errorsOverflow", 0),
    }


def canonical_bytes(snapshot: Mapping[str, Any]) -> bytes:
    """Deterministic canonical byte form of the query projection."""

    return json.dumps(
        query_projection(snapshot),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


__all__ = [
    "MAX_OVERLAY_LABELS",
    "MAX_PROJECTED_QUERIES",
    "TELEMETRY_PROJECTION_SCHEMA",
    "TelemetryProjectionError",
    "canonical_bytes",
    "overlay_projection",
    "projection_summary",
    "query_projection",
]
