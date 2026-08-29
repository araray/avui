"""Side-effect-free binding endpoint and transform-chain resolution."""

from __future__ import annotations

import pytest

from avui.data import (
    BindingDeclaration,
    BindingContext,
    BindingDirection,
    BindingError,
    ColumnMeta,
    KeyedListModel,
    MergePolicy,
    ModelRegistry,
    ObjectModel,
    PropertyAdapter,
    ProviderConfig,
    ProviderManager,
    ScalarModel,
    SelectionModel,
    StaticProvider,
    TableModel,
    TransformRegistry,
    WidgetBindingRegistry,
    make_property_adapter,
    resolve_binding,
)
from avui.runtime import Application, VirtualClock
from avui.widget import PropertyAssignStatus, WidgetConfig
from avui.widgets import Label, ProgressBar


class Fixture:
    def __init__(self) -> None:
        self.application = Application("bindings", VirtualClock())
        self.providers = ProviderManager(self.application)
        self.models = ModelRegistry(self.application)
        self.widgets = WidgetBindingRegistry()
        self.transforms = TransformRegistry.with_builtins()

    @property
    def context(self) -> BindingContext:
        return BindingContext(self.providers, self.models, self.widgets)

    def provider(self, identifier: str = "cpu") -> StaticProvider:
        provider = StaticProvider(ProviderConfig(identifier), {"value": 250})
        self.providers.add(provider)
        return provider

    def label(self, identifier: str = "panel") -> Label:
        label = Label(WidgetConfig(id=identifier))
        self.widgets.register_widget(identifier, label)
        text = label.properties.find("text")
        assert text is not None
        self.widgets.expose(identifier, "text", make_property_adapter(text))
        return label

    def progress(self, identifier: str = "gauge") -> ProgressBar:
        progress = ProgressBar(WidgetConfig(id=identifier))
        self.widgets.register_widget(identifier, progress)
        value = progress.properties.find("value")
        assert value is not None
        self.widgets.expose(identifier, "value", make_property_adapter(value))
        return progress


def declaration(
    source: str = "provider:cpu.value", target: str = "widget:panel.text"
) -> BindingDeclaration:
    return BindingDeclaration("binding", source, target)


def test_provider_widget_and_mixed_transform_chain_resolve_without_side_effects() -> (
    None
):
    fixture = Fixture()
    provider = fixture.provider()
    label = fixture.label()
    declared = BindingDeclaration(
        "binding",
        "provider:cpu.value",
        "widget:panel.text",
        transform=("clamp", "min(value, 100)"),
    )
    resolved = resolve_binding(declared, fixture.context, fixture.transforms)
    assert resolved.provider is provider
    assert resolved.target_adapter is not None
    assert resolved.target_data_widget is None
    assert resolved.source_path == ("value",)
    assert resolved.effective_type == "string"
    assert [item.is_expression for item in resolved.chain] == [False, True]
    first = resolved.chain[0].apply(250)
    assert first.ok
    second = resolved.chain[1].apply(first.value)
    assert second.ok and second.value == 100
    assert label.properties.invalidation_count == 0
    text = label.properties.find("text")
    assert text is not None and text.value_json() == ""


def test_longest_declared_ids_preserve_dotted_object_identity() -> None:
    fixture = Fixture()
    provider = fixture.provider("cpu.load")
    model = fixture.models.add(ObjectModel("state.panel", {"text": "ready"}))
    label = fixture.label("panel.main")
    provider_binding = resolve_binding(
        declaration("provider:cpu.load.value", "widget:panel.main.text"),
        fixture.context,
        fixture.transforms,
    )
    assert provider_binding.provider is provider
    assert provider_binding.source.id == "cpu.load"
    assert provider_binding.source.path == "value"
    assert provider_binding.target.id == "panel.main"
    model_binding = resolve_binding(
        declaration("model:state.panel.text", "widget:panel.main.text"),
        fixture.context,
        fixture.transforms,
    )
    assert model_binding.source_model is model
    assert model_binding.source.path == "text"
    assert model_binding.target_adapter is not None
    assert model_binding.target_data_widget is None
    assert label.identifier == "panel.main"


def test_model_and_widget_sources_resolve_with_data_widget_target() -> None:
    fixture = Fixture()
    model = fixture.models.add(ObjectModel("state", {"value": 2.0}))
    label = fixture.label("editor")
    progress = fixture.progress()
    from_model = resolve_binding(
        declaration("model:state.value", "widget:gauge.value"),
        fixture.context,
        fixture.transforms,
    )
    assert from_model.source_model is model
    assert from_model.target_data_widget is progress
    assert from_model.effective_type == "float"
    from_widget = resolve_binding(
        declaration("widget:editor.text", "model:state.value"),
        fixture.context,
        fixture.transforms,
    )
    assert from_widget.source_adapter is not None
    assert from_widget.target_model is model
    assert from_widget.source_adapter.current() == ""
    assert label.identifier == "editor"


@pytest.mark.parametrize(
    ("source", "target", "context", "message"),
    [
        ("provider:ghost", "widget:panel.text", "full", "unknown provider"),
        ("model:ghost", "widget:panel.text", "full", "unknown model"),
        ("model:state", "widget:panel.missing", "full", "unknown widget target"),
        ("widget:panel", "model:state", "full", "require.*property path"),
        ("model:state.value.", "widget:panel.text", "full", "bad source path"),
        ("model:state", "provider:cpu", "full", "not writable"),
        ("model:state", "model:state.value.", "full", "bad target path"),
        ("provider:cpu", "model:state", "models", "no provider manager"),
        ("model:state", "widget:panel.text", "models", "no widget registry"),
    ],
)
def test_resolution_failures_name_the_closed_endpoint(
    source: str, target: str, context: str, message: str
) -> None:
    fixture = Fixture()
    fixture.provider()
    fixture.models.add(ObjectModel("state", {}))
    fixture.label()
    selected = (
        fixture.context if context == "full" else BindingContext(models=fixture.models)
    )
    with pytest.raises(BindingError, match=message):
        resolve_binding(declaration(source, target), selected, fixture.transforms)


def test_merge_validation_accepts_tables_and_rejects_inapplicable_targets() -> None:
    fixture = Fixture()
    source = fixture.models.add(ObjectModel("source", {"rows": []}))
    table = fixture.models.add(TableModel("table", "id", (ColumnMeta("id", "int"),)))
    keyed = fixture.models.add(KeyedListModel("keyed", "id"))
    scalar = fixture.models.add(ScalarModel("scalar", "int", 0))
    valid = BindingDeclaration(
        "upsert", "model:source.rows", "model:table", merge=MergePolicy.UPSERT
    )
    resolved = resolve_binding(valid, fixture.context, fixture.transforms)
    assert resolved.source_model is source
    assert resolved.target_model is table
    assert resolved.target_records is table
    for target, policy, message in (
        ("model:scalar", MergePolicy.REPLACE, "record-batch"),
        ("model:keyed", MergePolicy.APPEND, "keyed lists"),
    ):
        with pytest.raises(BindingError, match=message):
            resolve_binding(
                BindingDeclaration(
                    "invalid", "model:source.rows", target, merge=policy
                ),
                fixture.context,
                fixture.transforms,
            )
    assert keyed.size == 0 and scalar.value == 0


def test_to_source_directions_require_writable_source_and_observable_target() -> None:
    fixture = Fixture()
    fixture.provider()
    fixture.models.add(ScalarModel("state", "float", 0.0))
    fixture.progress()
    reverse = BindingDeclaration(
        "reverse",
        "model:state",
        "widget:gauge.value",
        direction=BindingDirection.TWO_WAY,
    )
    assert resolve_binding(reverse, fixture.context, fixture.transforms).target_adapter
    with pytest.raises(BindingError, match="source that accepts writes"):
        resolve_binding(
            BindingDeclaration(
                "bad",
                "provider:cpu",
                "widget:gauge.value",
                direction=BindingDirection.ONE_WAY_TO_SOURCE,
            ),
            fixture.context,
            fixture.transforms,
        )
    label = Label(WidgetConfig(id="manual"))
    fixture.widgets.register_widget("manual", label)
    fixture.widgets.expose(
        "manual",
        "value",
        PropertyAdapter(
            "float",
            lambda _value: PropertyAssignStatus.UNCHANGED,
            lambda: 0.0,
        ),
    )
    with pytest.raises(BindingError, match="observable target"):
        resolve_binding(
            BindingDeclaration(
                "bad-target",
                "model:state",
                "widget:manual.value",
                direction=BindingDirection.TWO_WAY,
            ),
            fixture.context,
            fixture.transforms,
        )


def test_read_only_models_are_rejected_as_write_endpoints() -> None:
    fixture = Fixture()
    source = fixture.models.add(ObjectModel("source", {"value": 1}))
    host = fixture.models.add(KeyedListModel("host", "id"))
    assert isinstance(host, KeyedListModel)
    selection = fixture.models.add(SelectionModel("selection", host))
    fixture.label()
    with pytest.raises(BindingError, match="does not accept binding writes"):
        resolve_binding(
            declaration("model:source.value", "model:selection"),
            fixture.context,
            fixture.transforms,
        )
    with pytest.raises(BindingError, match="source that accepts writes"):
        resolve_binding(
            BindingDeclaration(
                "reverse-read-only",
                "model:selection",
                "widget:panel.text",
                direction=BindingDirection.TWO_WAY,
            ),
            fixture.context,
            fixture.transforms,
        )
    assert source.value_at("value") == 1
    assert isinstance(selection, SelectionModel)


def test_transform_resolution_rejects_invalid_and_requires_registry() -> None:
    fixture = Fixture()
    fixture.models.add(ScalarModel("state", "int", 0))
    fixture.label()
    invalid = BindingDeclaration(
        "bad",
        "model:state",
        "widget:panel.text",
        transform=("import os",),
    )
    with pytest.raises(BindingError, match="neither a registered transform"):
        resolve_binding(invalid, fixture.context, fixture.transforms)
    with pytest.raises(BindingError, match="no transform registry"):
        resolve_binding(
            declaration("model:state", "widget:panel.text"), fixture.context, None
        )


def test_resolution_context_is_typed() -> None:
    with pytest.raises(TypeError, match="ProviderManager"):
        BindingContext(providers=object())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="BindingDeclaration"):
        resolve_binding(object(), BindingContext(), None)  # type: ignore[arg-type]
