"""Stable widget registry metadata and factory tests (AVUI-WID-002/032/035)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from avui.widget import (
    RegistrationResult,
    Widget,
    WidgetConfig,
    WidgetRegistration,
    WidgetRegistry,
    register,
    register_widget,
    registered_type_spelling,
    valid_widget_name,
)


class ConfiguredProbe(Widget):
    pass


def registration(
    name: str,
    *,
    origin: str = "core",
    factory: bool = True,
) -> WidgetRegistration:
    return WidgetRegistration(
        name,
        f"avui.widget/{name}.config/v1",
        origin,
        state_version=1,
        configured_factory=(lambda config: ConfiguredProbe(config)) if factory else None,
    )


def test_name_grammar_and_registered_type_spelling() -> None:
    assert registered_type_spelling("label") == "Label"
    assert registered_type_spelling("text-input") == "Text-input"
    assert valid_widget_name("text-input")
    assert valid_widget_name("sparkline")
    assert not valid_widget_name("Sparkline")
    assert not valid_widget_name("text_input")
    assert not valid_widget_name("-lead")
    assert not valid_widget_name("trail-")
    assert not valid_widget_name("double--hyphen")
    assert not valid_widget_name("")


def test_register_lookup_create_and_config_preservation() -> None:
    registry = WidgetRegistry()
    result = registry.add(
        replace(
            registration("configured-probe"),
            type_name="ConfiguredProbe",
            capabilities={
                "unicode": "preferred",
                "unicode_fallback": "ascii",
            },
            child_container=True,
            focusable=True,
            slots=("header", "rows/item"),
            config_schema_document={
                "$id": "avui.widget/configured-probe.config/v1",
                "type": "object",
            },
        )
    )
    assert result == RegistrationResult(True)
    found = registry.lookup("configured-probe")
    assert found is not None
    assert found.type_name == "ConfiguredProbe"
    assert found.state_version == 1
    assert found.capabilities == {
        "unicode": "preferred",
        "unicode_fallback": "ascii",
    }
    assert found.child_container and found.focusable
    assert found.slots == ("header", "rows/item")

    widget = registry.create(
        "configured-probe",
        WidgetConfig(
            "from-loader", style_role="probe", focusable=True
        ),
    )
    assert widget is not None
    assert widget.identifier == "from-loader"
    assert widget.type_name == "ConfiguredProbe"
    assert widget.style_role == "probe"
    assert widget.focusable
    prototype = registry.create("configured-probe")
    assert prototype is not None
    assert prototype.identifier == "configured-probe-prototype"


def test_duplicate_registration_requires_explicit_override_and_names_origins() -> None:
    registry = WidgetRegistry()
    assert registry.add(registration("sparkline", origin="core")).ok
    duplicate = registry.add(registration("sparkline", origin="plugin:charts"))
    assert not duplicate.ok
    assert "core" in duplicate.diagnostic
    assert "plugin:charts" in duplicate.diagnostic
    assert registry.lookup("sparkline").origin == "core"  # type: ignore[union-attr]

    overridden = registry.add(
        replace(
            registration("sparkline", origin="plugin:charts"),
            state_version=2,
            override_existing=True,
        )
    )
    assert overridden.ok
    assert "core" in overridden.diagnostic
    assert "plugin:charts" in overridden.diagnostic
    found = registry.lookup("sparkline")
    assert found is not None
    assert found.origin == "plugin:charts" and found.state_version == 2


def test_factory_replacement_affects_only_the_next_create() -> None:
    registry = WidgetRegistry()

    def replacement(config: WidgetConfig) -> Widget:
        return ConfiguredProbe(replace(config, style_role="replacement"))

    def first(config: WidgetConfig) -> Widget:
        assert registry.add(
            replace(
                registration("configured-probe", origin="app:replacement"),
                configured_factory=replacement,
                override_existing=True,
            )
        ).ok
        return ConfiguredProbe(replace(config, style_role="first"))

    assert registry.add(
        replace(
            registration("configured-probe", origin="app:first"),
            configured_factory=first,
        )
    ).ok
    created = registry.create("configured-probe", WidgetConfig("first"))
    assert created is not None and created.style_role == "first"
    next_created = registry.create("configured-probe", WidgetConfig("next"))
    assert next_created is not None and next_created.style_role == "replacement"


@pytest.mark.parametrize(
    ("value", "diagnostic"),
    [
        (registration("missing-factory", factory=False), "factory"),
        (replace(registration("bad-name"), name="Bad Name"), "name"),
        (replace(registration("missing-schema"), config_schema=""), "config-schema"),
        (replace(registration("missing-origin"), origin=""), "origin"),
        (
            replace(registration("bad-type"), type_name="not-a-registered-type"),
            "type-name",
        ),
        (
            replace(
                registration("bad-requirement"),
                capabilities={"unicode": "sometimes"},
            ),
            "capabilities",
        ),
        (
            replace(
                registration("orphan-fallback"),
                capabilities={"unicode_fallback": "ascii"},
            ),
            "capabilities",
        ),
        (
            replace(
                registration("required-fallback"),
                capabilities={
                    "unicode": "required",
                    "unicode_fallback": "ascii",
                },
            ),
            "capabilities",
        ),
        (replace(registration("bad-slot"), slots=("bad slot",)), "slot"),
        (
            replace(
                registration("schema-mismatch"),
                config_schema_document={
                    "$id": "avui.widget/not-schema-mismatch.config/v1"
                },
            ),
            "$id",
        ),
    ],
)
def test_registration_rejects_incomplete_or_invalid_metadata(
    value: WidgetRegistration, diagnostic: str
) -> None:
    result = WidgetRegistry().add(value)
    assert not result.ok
    assert diagnostic in result.diagnostic


def test_unknown_names_are_inert_and_enumeration_is_deterministic() -> None:
    registry = WidgetRegistry()
    assert registry.lookup("nope") is None
    assert registry.create("nope") is None
    assert not registry.is_registered("nope")
    for name in ("zeta", "alpha", "mid"):
        assert registry.add(registration(name)).ok
    assert registry.names == ("alpha", "mid", "zeta")
    assert len(registry) == 3


def test_class_registration_and_decorator_use_config_aware_factories() -> None:
    registry = WidgetRegistry()
    result = register_widget(
        ConfiguredProbe,
        WidgetRegistration(
            "probe",
            "avui.widget/probe.config/v1",
            "app",
            type_name="ConfiguredProbe",
        ),
        registry,
    )
    assert result.ok
    created = registry.create("probe", WidgetConfig("p"))
    assert isinstance(created, ConfiguredProbe)
    assert created.type_name == "ConfiguredProbe"

    @register(
        "decorated-probe",
        config_schema="avui.widget/decorated-probe.config/v1",
        state_version=3,
        type_name="DecoratedProbe",
        registry=registry,
    )
    class DecoratedProbe(Widget):
        pass

    decorated = registry.create("decorated-probe", WidgetConfig("decorated"))
    assert isinstance(decorated, DecoratedProbe)
    assert decorated.type_name == "DecoratedProbe"


def test_factory_result_is_runtime_type_checked() -> None:
    registry = WidgetRegistry()
    bad = WidgetRegistration(
        "bad-factory",
        "avui.widget/bad-factory.config/v1",
        "test",
        factory=lambda: "not a widget",  # type: ignore[arg-type,return-value]
    )
    assert registry.add(bad).ok
    with pytest.raises(TypeError, match="not Widget"):
        registry.create("bad-factory")
