"""Published generated schema access for AVUI/Python (AVUI-CFG-003/006)."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from typing import Any, cast


@lru_cache(maxsize=1)
def app_schema() -> dict[str, Any]:
    """Return the generated ``avui.app/v1`` JSON Schema."""

    resource = files("avui.schemas").joinpath("avui.app.v1.schema.json")
    return cast(dict[str, Any], json.loads(resource.read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def profile_matrix() -> dict[str, Any]:
    """Return the generated ``avui.profiles/v1`` capability matrix."""

    resource = files("avui.schemas").joinpath("avui.profiles.v1.json")
    return cast(dict[str, Any], json.loads(resource.read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def lint_catalog() -> dict[str, Any]:
    """Return the generated closed ``avui.lints/v1`` catalog."""

    resource = files("avui.schemas").joinpath("avui.lints.v1.json")
    return cast(dict[str, Any], json.loads(resource.read_text(encoding="utf-8")))
