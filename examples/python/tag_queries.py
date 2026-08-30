"""Query a live widget index, including a dependency-driven derived tag."""

from __future__ import annotations

from typing import cast

from avui.runtime import RuntimeQueue
from avui.tags import Provenance, TagIndex, compile_query
from avui.widget import (
    Property,
    PropertyDeclaration,
    Widget,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widget.property import JsonValue


def is_hot(values: dict[str, JsonValue]) -> bool:
    """Named derivation over the declared ``load`` property only."""

    return cast(int, values["load"]) >= 80


class MetricTable(Widget):
    def __init__(self, identifier: str, load: int) -> None:
        super().__init__(WidgetConfig(identifier, type_name="Table"))
        self.load = Property(
            self.properties,
            "load",
            PropertyDeclaration(int, load),
        )
        self.assign_tag("metrics", Provenance.CODE)
        self.assign_tag("prod", Provenance.CONFIG)
        self.register_derived_tag(
            "health:hot",
            Provenance.CODE,
            ("load",),
            is_hot,
        )


def query_ids(index: TagIndex, selector: str) -> tuple[str, ...]:
    compiled = compile_query(selector, index.types)
    if compiled.matcher is None:
        raise RuntimeError(str(compiled.diagnostics))
    result = index.query(compiled.matcher)
    print(
        f"selector={selector!r} matches={list(result.ids)} "
        f"driver={result.plan.driving_term!r} generation={result.plan.generation}"
    )
    return result.ids


def main() -> None:
    queue = RuntimeQueue()
    index = TagIndex()
    for name in ("View", "Table", "Button"):
        index.types.register_type(name)

    tree = WidgetTree(WidgetTreeConfig(queue, tag_index=index))
    root = Widget(WidgetConfig("root", type_name="View"))
    cpu = MetricTable("cpu", 45)
    logs = Widget(WidgetConfig("logs", type_name="Table"))
    logs.assign_tag("logs", Provenance.CODE)
    logs.assign_tag("prod", Provenance.CONFIG)
    refresh = Widget(WidgetConfig("refresh", type_name="Button"))
    refresh.assign_tag("metrics", Provenance.CODE)
    root.add_child(cpu)
    root.add_child(logs)
    root.add_child(refresh)
    tree.mount_root(root)

    query_ids(index, "Table.metrics,prod")
    query_ids(index, "Table,health:hot")

    # The live index updates synchronously with the reactive property change.
    cpu.load.set(91)
    query_ids(index, "Table,health:hot")
    print(f"derived={cpu.inspect()['derived_tags'][0]}")

    cpu.load.set(42)
    query_ids(index, "Table,health:hot")


if __name__ == "__main__":
    main()
