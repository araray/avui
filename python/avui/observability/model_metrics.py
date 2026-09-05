"""Model-buffer metric producers for the one OBS-002 registry (AVUI-DAT-025).

File 06 §7.5.1 (AVUI-DAT-025) requires every record-bearing model's loss and
capacity accounting to surface in metrics; Table 14.20 owns the signal and
file 13 §14.4.1 owns the pipeline. This adapter is the one producer: it
projects a record model's declared buffer statistics into the closed
``avui.model.*`` metric identities, dimensioned by the model's registered
identity. Counter identities are cumulative, so the adapter tracks one
bounded last-projected tuple per model id and emits deterministic deltas;
capacity is a gauge and re-projected in full every call. Tracking is bounded
with a visible structured failure past :data:`MAX_TRACKED_MODELS` — never a
silent fold into the ``*`` overflow value — and ``forget``/``reset`` own
teardown. Collection flows through the disabled registry's zero-retention
path untouched, so disabling metrics disables the projection entirely.
"""

from __future__ import annotations

from typing import cast

from avui.data.models import (
    KeyedListModel,
    ModelKind,
    RecordModel,
    StreamModel,
    TableModel,
)
from avui.errors import ArgumentError
from avui.observability.metrics import MetricRegistry

MAX_TRACKED_MODELS = 256

_MODEL_DIMENSION = "model"

_METRIC_CAPACITY = "avui.model.buffer.capacity"
_METRIC_INGESTED = "avui.model.buffer.ingested"
_METRIC_DROPPED = "avui.model.buffer.dropped"
_METRIC_SUMMARIZED = "avui.model.buffer.summarized"
_METRIC_MALFORMED = "avui.model.malformed"
_METRIC_COLLISIONS = "avui.model.key_collisions"


def _dimension_value(identifier: str) -> str:
    if not isinstance(identifier, str):
        raise ArgumentError(
            "model metric adapter requires a string model identifier",
            parameter="model",
            source="avui.observability.model_metrics",
        )
    if not identifier:
        raise ArgumentError(
            "model metric adapter requires a non-empty model id",
            parameter="model",
            source="avui.observability.model_metrics",
        )
    return identifier


class _LastProjected:
    __slots__ = ("collisions", "dropped", "ingested", "malformed", "summarized")

    def __init__(
        self, ingested: int, dropped: int, summarized: int,
        malformed: int, collisions: int,
    ) -> None:
        self.ingested = ingested
        self.dropped = dropped
        self.summarized = summarized
        self.malformed = malformed
        self.collisions = collisions


class ModelMetricsAdapter:
    """Delta-projection of record-model buffer accounting into metrics.

    The adapter retains no records and no model references — only one
    bounded last-projected counter tuple per tracked model id — so it can
    neither outlive a model's teardown nor duplicate the registry's
    retention. ``project`` is pure observation: it never mutates the model.
    Model buffer counters are monotonic by the model contract; a decrease
    is a structured invariant failure rather than a silent clamp.
    """

    __slots__ = ("_last", "_metrics")

    def __init__(self, metrics: MetricRegistry) -> None:
        if not isinstance(metrics, MetricRegistry):
            raise ArgumentError(
                "model metrics require the OBS-002 MetricRegistry",
                parameter="metrics",
                source="avui.observability.model_metrics",
                context={"actual_type": type(metrics).__name__},
            )
        self._metrics = metrics
        self._last: dict[str, _LastProjected] = {}

    @property
    def tracked_models(self) -> tuple[str, ...]:
        """The tracked model identities in first-projection order."""

        return tuple(self._last)

    def project(self, model: object) -> None:
        """Emit the buffer accounting delta of one record model.

        A non-record model (scalar, object, selection, tree, validation)
        owns no bounded buffer and is a structured rejection — never a
        silent zero — so the absent-surface distinction stays visible.
        """

        if not isinstance(model, RecordModel):
            raise ArgumentError(
                "model metrics require a record-bearing model",
                parameter="model",
                source="avui.observability.model_metrics",
                context={"actual_type": type(model).__name__},
            )
        dimensions = {_MODEL_DIMENSION: _dimension_value(model.id)}
        kind = model.kind
        typed: KeyedListModel | TableModel | StreamModel
        if kind is ModelKind.KEYED_LIST:
            typed = cast(KeyedListModel, model)
        elif kind is ModelKind.TABLE:
            typed = cast(TableModel, model)
        else:
            assert kind is ModelKind.STREAM
            typed = cast(StreamModel, model)
        view = typed.buffer
        current = _LastProjected(
            ingested=view.ingested,
            dropped=view.dropped,
            summarized=view.summarized,
            malformed=typed.malformed_count,
            collisions=typed.key_collisions,
        )
        last = self._last.get(model.id)
        if last is None:
            if len(self._last) >= MAX_TRACKED_MODELS:
                raise ArgumentError(
                    "model metric tracking ceiling reached",
                    parameter="model",
                    source="avui.observability.model_metrics",
                    context={"maximum": MAX_TRACKED_MODELS},
                )
            self._last[model.id] = current
            self._metrics.record_gauge(
                _METRIC_CAPACITY, view.capacity, dimensions
            )
            return
        self._emit_delta(_METRIC_INGESTED, current.ingested - last.ingested, dimensions)
        self._emit_delta(_METRIC_DROPPED, current.dropped - last.dropped, dimensions)
        self._emit_delta(
            _METRIC_SUMMARIZED, current.summarized - last.summarized, dimensions
        )
        self._emit_delta(
            _METRIC_MALFORMED, current.malformed - last.malformed, dimensions
        )
        self._emit_delta(
            _METRIC_COLLISIONS, current.collisions - last.collisions, dimensions
        )
        self._metrics.record_gauge(_METRIC_CAPACITY, view.capacity, dimensions)
        self._last[model.id] = current

    def forget(self, model_id: str) -> bool:
        """Stop tracking one model id; its series identity stays in the
        registry until the fixed windows roll over. Returns False when the
        id was not tracked."""

        if not isinstance(model_id, str):
            raise ArgumentError(
                "model id must be a string",
                parameter="model_id",
                source="avui.observability.model_metrics",
            )
        return self._last.pop(model_id, None) is not None

    def reset(self) -> None:
        """Stop tracking every model id; idempotent teardown."""

        self._last = {}

    # --- internal -----------------------------------------------------

    def _emit_delta(
        self, metric: str, delta: int, dimensions: dict[str, str]
    ) -> None:
        if delta < 0:
            raise ArgumentError(
                "model buffer counters must be monotonic",
                parameter="model",
                source="avui.observability.model_metrics",
                context={**dimensions, "invariant": "monotonic-buffer-counters"},
                remediation="Rebuild the model from validated records.",
            )
        if delta:
            self._metrics.record_counter(metric, delta, dimensions)


__all__ = [
    "MAX_TRACKED_MODELS",
    "ModelMetricsAdapter",
]
