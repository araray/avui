"""Compile one selector and reuse it over application-owned objects."""

from __future__ import annotations

from dataclasses import dataclass, field

from avui.tags import Provenance, Tag, TagAssignment, TypeRegistry, compile_query


@dataclass(slots=True)
class Item:
    identifier: str
    type_name: str
    tags: tuple[str, ...] = ()
    states: set[str] = field(default_factory=set)

    @property
    def parent(self) -> None:
        return None

    @property
    def children(self) -> tuple[Item, ...]:
        return ()

    @property
    def tag_assignments(self) -> tuple[TagAssignment, ...]:
        return tuple(
            TagAssignment(Tag.parse(value), Provenance.CODE) for value in self.tags
        )

    def pseudo_state(self, name: str) -> bool:
        return name in self.states


def main() -> None:
    types = TypeRegistry()
    for name in ("Table", "Label", "Button"):
        types.register_type(name)

    items = (
        Item("cpu", "Table", ("metrics", "prod")),
        Item("logs", "Table", ("logs", "prod")),
        Item("refresh", "Button", ("metrics",), {"disabled"}),
        Item("title", "Label", ("prod",)),
    )
    compiled = compile_query("Table.metrics,prod", types)
    if compiled.matcher is None:
        raise RuntimeError(str(compiled.diagnostics))

    matches = [item.identifier for item in items if compiled.matcher.matches(item)]
    print(f"selector={compiled.normalized_text!r}")
    print(f"matches={matches}")


if __name__ == "__main__":
    main()
