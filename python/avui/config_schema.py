"""Published generated schema access for AVUI/Python (AVUI-CFG-003/006)."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from typing import Any, cast

_SCHEMA_RESOURCES = {
    "app": "avui.app.v1.schema.json",
    "profiles": "avui.profiles.v1.json",
    "lints": "avui.lints.v1.json",
}


@lru_cache(maxsize=3)
def published_schema_text(kind: str) -> str:
    """Return one generated artifact byte-for-byte as packaged."""

    try:
        name = _SCHEMA_RESOURCES[kind]
    except KeyError as error:
        raise ValueError(f"unknown generated schema kind: {kind}") from error
    return files("avui.schemas").joinpath(name).read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def app_schema() -> dict[str, Any]:
    """Return the generated ``avui.app/v1`` JSON Schema."""

    return cast(dict[str, Any], json.loads(published_schema_text("app")))


@lru_cache(maxsize=1)
def profile_matrix() -> dict[str, Any]:
    """Return the generated ``avui.profiles/v1`` capability matrix."""

    return cast(dict[str, Any], json.loads(published_schema_text("profiles")))


@lru_cache(maxsize=1)
def lint_catalog() -> dict[str, Any]:
    """Return the generated closed ``avui.lints/v1`` catalog."""

    return cast(dict[str, Any], json.loads(published_schema_text("lints")))
