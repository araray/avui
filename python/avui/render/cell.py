"""Serializable terminal Cell values (Schema 5.2, AVUI-REN-002)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TypeAlias

from .style import Style

JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]


@dataclass(frozen=True, slots=True)
class Cell:
    grapheme: str = " "
    width: int = 1
    continuation: bool = False
    style: Style = field(default_factory=Style)
    link: str | None = None
    meta: dict[str, JsonValue] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.grapheme, str):
            raise TypeError("cell grapheme must be a string")
        if type(self.width) is not int:
            raise TypeError("cell width must be an integer")
        if type(self.continuation) is not bool:
            raise TypeError("cell continuation must be a boolean")
        if not isinstance(self.style, Style):
            raise TypeError("cell style must be a Style")
        if self.link is not None and not isinstance(self.link, str):
            raise TypeError("cell link must be a string or None")
        if self.meta is not None and not isinstance(self.meta, dict):
            raise TypeError("cell meta must be an object or None")

    @classmethod
    def blank(cls, style: Style | None = None) -> Cell:
        return cls(style=style or Style())

    @classmethod
    def wide_lead(cls, grapheme: str, style: Style | None = None) -> Cell:
        return cls(grapheme=grapheme, width=2, style=style or Style())

    @classmethod
    def wide_continuation(cls, style: Style | None = None) -> Cell:
        return cls(
            grapheme="",
            width=0,
            continuation=True,
            style=style or Style(),
        )

    @property
    def well_formed(self) -> bool:
        return (
            0 <= self.width <= 2
            and self.continuation == (self.width == 0)
            and self.continuation == (self.grapheme == "")
        )
