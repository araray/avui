"""Closed, non-executable projections for list items and table rows or cells."""

from __future__ import annotations

import json
from math import floor
from typing import Any

from avui.widget.services import ItemRenderer, ItemRendererRegistry


def _label(item: dict[str, Any]) -> str:
    value: Any = item
    if "column" in item and "record" in item and "value" in item:
        value = item["value"]
    else:
        for field in ("label", "title", "name", "text", "value", "id"):
            if field in item:
                value = item[field]
                break
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _percent(item: dict[str, Any]) -> int:
    value = item.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
        raise ValueError("expected a numeric percentage between 0 and 100")
    return floor(value + 0.5)


def _bar(item: dict[str, Any]) -> str:
    n = _percent(item)
    fill = (n + 5) // 10
    return "#" * fill + "." * (10 - fill) + f" {n}%"


_STOCK = ItemRendererRegistry()
_STOCK.add("avui.label", _label)
_STOCK.add("avui.badge", lambda item: f"[ {_label(item)} ]")
_STOCK.add("avui.percent", lambda item: f"{_percent(item)}%")
_STOCK.add("avui.bar", _bar)


def item_renderer(host: ItemRendererRegistry | None, name: str) -> ItemRenderer | None:
    if host is not None:
        renderer = host.lookup(name)
        if renderer is not None:
            return renderer
    return _STOCK.lookup(name)
