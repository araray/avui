from __future__ import annotations

import json
from pathlib import Path

import pytest

from avui.control import (
    CancellationMode,
    CapabilityMode,
    OperationCatalogError,
    SideEffectLevel,
    operation_catalog,
)

ROOT = Path(__file__).resolve().parents[2]


def test_published_catalog_is_packaged_identically_and_loads_exactly() -> None:
    published_text = (
        ROOT / "schemas/avui.control.operations.v1.json"
    ).read_text(encoding="utf-8")
    packaged_text = (
        ROOT / "python/avui/schemas/avui.control.operations.v1.json"
    ).read_text(encoding="utf-8")
    assert packaged_text == published_text
    assert operation_catalog().to_json() == json.loads(published_text)


def test_catalog_exposes_closed_metadata_and_timeout_policy() -> None:
    catalog = operation_catalog()
    assert len(catalog.descriptors) == 18
    assert catalog.names[0:4] == ("inspect", "list", "get", "watch")
    assert catalog.names[-1] == "config.reload"

    inspect = catalog.descriptor("inspect")
    assert inspect.side_effect is SideEffectLevel.READ
    assert inspect.required_capabilities == ()
    assert inspect.capability_mode is CapabilityMode.NONE
    assert inspect.capabilities_for_target("semantree") == ()
    assert inspect.idempotent is True
    assert inspect.admits_target("semantree")

    command = catalog.descriptor("command.invoke")
    assert command.side_effect is SideEffectLevel.CRITICAL
    assert command.cancellation is CancellationMode.COOPERATIVE
    assert command.target_classes == ("command",)
    assert command.capability_mode is CapabilityMode.ANY_OF
    assert command.capabilities_for_target("command") == (
        "command.invoke",
        "provider.exec",
    )
    assert command.timeout.clamp(500) == 1000
    assert command.timeout.clamp(300_000) == 300_000

    lifecycle = catalog.descriptor("lifecycle.control")
    assert lifecycle.timeout.clamp(300_000) == 60_000

    get = catalog.descriptor("get")
    assert get.capability_mode is CapabilityMode.BY_TARGET_CLASS
    assert get.capabilities_for_target("widget") == ("state.read",)
    assert get.capabilities_for_target("semantree") == ("tree.read",)


def test_catalog_rejects_unknown_operations() -> None:
    with pytest.raises(OperationCatalogError):
        operation_catalog().descriptor("widget.erase")
