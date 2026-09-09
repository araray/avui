"""Type-only consumer fixture: generic, callback, and reactive typing.

Checked under strict mypy and strict pyright; never executed by the test
suite. Proves that generic widgets/models, the reactive descriptor, and
callback protocols type-check for a downstream consumer using only curated
``avui`` names.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

from avui import Container, JsonScalar, Widget, command, reactive
from avui.data import (
    ColumnMeta,
    Model,
    ModelObserver,
    ObjectModel,
    ScalarModel,
    TableModel,
)
from avui.widgets import Label, Stack, Table

T = TypeVar("T")


def first_or(items: Sequence[T], fallback: T) -> T:
    return items[0] if items else fallback


def scalar_label(value: JsonScalar) -> str:
    if isinstance(value, str):
        return value
    return repr(value)


class Counter(Widget):
    """Consumer widget declaring a typed reactive attribute."""

    count = reactive(0, normalize=lambda value: max(0, value))


def drive_counter(counter: Counter) -> int:
    # Reactive.__get__ types instance reads as ``int | Reactive[int]`` (a
    # recorded PY-004 surface gap); consumers narrow via isinstance.
    current = counter.count
    if isinstance(current, int):
        counter.count = current + 1
    return 1


def observe_model(model: ObjectModel) -> int:
    snapshots: list[object] = []

    def record(change: Model) -> None:
        snapshots.append(change.version)

    observer: ModelObserver = record
    return model.subscribe(observer)


def mutate_scalar(text_model: ScalarModel, payload: object) -> bool:
    return text_model.set(payload)


def build_table() -> Table:
    table_model = TableModel(
        "rows",
        "name",
        [ColumnMeta("name", type="str"), ColumnMeta("qty", type="int")],
    )
    return Table(model=table_model)


def build_panel(children: Sequence[Widget]) -> Container:
    label: Label = Label("Panel", id="panel-label")
    return Stack(label, *children, id="panel")


@command("consumer.increment", title="Increment")
def increment_command(counter: Counter) -> None:
    current = counter.count
    if isinstance(current, int):
        counter.count = current + 1


first_number = first_or([1, 2, 3], 0)
first_label = first_or((Label("a"), Label("b")), Label("z"))
