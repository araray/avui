"""Side-effect-free live endpoint resolution for binding declarations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TYPE_CHECKING

from avui.errors import ArgumentError

from .binding import (
    BindingDeclaration,
    BindingDirection,
    BindingError,
    BindingRef,
    BindingRefKind,
    PropertyAdapter,
    WidgetBindingRegistry,
    parse_binding_ref,
)
from .manager import ProviderManager
from .models import (
    KeyedListModel,
    MergePolicy,
    Model,
    ModelError,
    ModelPathSegment,
    ModelRegistry,
    RecordModel,
    split_model_path,
)
from .provider import Provider
from .transform_expression import (
    TransformCompileError,
    TransformExpression,
    compile_transform_expression,
)
from .transforms import TransformPlacement, TransformRegistry, TransformResult

if TYPE_CHECKING:
    from avui.widget.presentation import DataWidget


@dataclass(frozen=True, slots=True)
class BindingContext:
    providers: ProviderManager | None = None
    models: ModelRegistry | None = None
    widgets: WidgetBindingRegistry | None = None

    def __post_init__(self) -> None:
        if self.providers is not None and not isinstance(
            self.providers, ProviderManager
        ):
            raise ArgumentError(
                "binding context providers must be a ProviderManager",
                parameter="providers",
                source="avui.data.BindingContext",
            )
        if self.models is not None and not isinstance(self.models, ModelRegistry):
            raise ArgumentError(
                "binding context models must be a ModelRegistry",
                parameter="models",
                source="avui.data.BindingContext",
            )
        if self.widgets is not None and not isinstance(
            self.widgets, WidgetBindingRegistry
        ):
            raise ArgumentError(
                "binding context widgets must be a WidgetBindingRegistry",
                parameter="widgets",
                source="avui.data.BindingContext",
            )


@dataclass(frozen=True, slots=True)
class CompiledTransform:
    spelling: str
    registry: TransformRegistry | None = None
    expression: TransformExpression | None = None
    placement: TransformPlacement = TransformPlacement.INLINE

    def __post_init__(self) -> None:
        if not isinstance(self.spelling, str) or not self.spelling:
            raise BindingError("compiled transform spelling must be non-empty")
        if (self.registry is None) == (self.expression is None):
            raise BindingError(
                "compiled transform must select one registered or expression path"
            )
        if self.registry is not None and not isinstance(
            self.registry, TransformRegistry
        ):
            raise ArgumentError(
                "compiled transform registry must be typed",
                parameter="registry",
                source="avui.data.CompiledTransform",
            )
        if self.expression is not None and not isinstance(
            self.expression, TransformExpression
        ):
            raise ArgumentError(
                "compiled transform expression must be typed",
                parameter="expression",
                source="avui.data.CompiledTransform",
            )
        if not isinstance(self.placement, TransformPlacement):
            raise ArgumentError(
                "compiled transform placement must be typed",
                parameter="placement",
                source="avui.data.CompiledTransform",
            )

    @property
    def is_expression(self) -> bool:
        return self.expression is not None

    def apply(self, value: Any) -> TransformResult:
        if self.expression is not None:
            return self.expression.eval(value)
        if self.registry is None:
            return TransformResult.failure("transform.internal: no compiled path")
        return self.registry.apply(self.spelling, value)


@dataclass(frozen=True, slots=True)
class ResolvedBinding:
    source: BindingRef
    target: BindingRef
    source_path: tuple[ModelPathSegment, ...]
    chain: tuple[CompiledTransform, ...]
    effective_type: str
    provider: Provider | None = None
    source_model: Model | None = None
    target_model: Model | None = None
    target_records: RecordModel | None = None
    source_adapter: PropertyAdapter | None = None
    target_adapter: PropertyAdapter | None = None
    target_data_widget: DataWidget | None = None


def _declared_ids(
    reference: BindingRef, spelling: str, identifiers: tuple[str, ...]
) -> BindingRef:
    body = spelling.partition(":")[2]
    candidates = [
        identifier
        for identifier in identifiers
        if body == identifier or body.startswith(f"{identifier}.")
    ]
    if not candidates:
        return reference
    identifier = max(candidates, key=len)
    path = "" if len(body) == len(identifier) else body[len(identifier) + 1 :]
    return BindingRef(reference.kind, identifier, path)


def _resolve_ids(
    source: BindingRef,
    target: BindingRef,
    declaration: BindingDeclaration,
    context: BindingContext,
) -> tuple[BindingRef, BindingRef]:
    if source.kind is BindingRefKind.PROVIDER and context.providers is not None:
        source = _declared_ids(
            source, declaration.source, context.providers.provider_ids
        )
    elif source.kind is BindingRefKind.MODEL and context.models is not None:
        source = _declared_ids(source, declaration.source, context.models.model_ids)
    elif source.kind is BindingRefKind.WIDGET and context.widgets is not None:
        source = _declared_ids(source, declaration.source, context.widgets.widget_ids())
    if target.kind is BindingRefKind.MODEL and context.models is not None:
        target = _declared_ids(target, declaration.target, context.models.model_ids)
    elif target.kind is BindingRefKind.WIDGET and context.widgets is not None:
        target = _declared_ids(target, declaration.target, context.widgets.widget_ids())
    return source, target


def _model_accepts_write(model: Model, *, merge: bool = False) -> bool:
    return (merge and isinstance(model, RecordModel)) or (
        type(model).set_value_at is not Model.set_value_at
    )


def resolve_binding(
    declaration: BindingDeclaration,
    context: BindingContext,
    transforms: TransformRegistry | None,
) -> ResolvedBinding:
    """Resolve and validate one declaration without installing subscriptions."""

    if not isinstance(declaration, BindingDeclaration):
        raise ArgumentError(
            "binding resolution requires a BindingDeclaration",
            parameter="declaration",
            source="avui.data.resolve_binding",
        )
    if not isinstance(context, BindingContext):
        raise ArgumentError(
            "binding resolution requires a BindingContext",
            parameter="context",
            source="avui.data.resolve_binding",
        )
    if transforms is not None and not isinstance(transforms, TransformRegistry):
        raise ArgumentError(
            "binding transforms must be a TransformRegistry or None",
            parameter="transforms",
            source="avui.data.resolve_binding",
        )
    try:
        parsed_source = parse_binding_ref(declaration.source)
        parsed_target = parse_binding_ref(declaration.target)
    except BindingError as error:
        raise BindingError(f"binding {declaration.id!r}: {error}") from error
    source, target = _resolve_ids(parsed_source, parsed_target, declaration, context)
    provider: Provider | None = None
    source_model: Model | None = None
    source_adapter: PropertyAdapter | None = None
    target_model: Model | None = None
    target_records: RecordModel | None = None
    target_adapter: PropertyAdapter | None = None
    target_data_widget: DataWidget | None = None
    effective_type = declaration.type or "any"

    if source.kind is BindingRefKind.PROVIDER:
        if context.providers is None:
            raise BindingError(
                f"binding {declaration.id!r}: no provider manager in the context"
            )
        provider = context.providers.lookup(source.id)
        if provider is None:
            raise BindingError(
                f"binding {declaration.id!r}: unknown provider {source.id!r} "
                f"(source: {declaration.source})"
            )
    elif source.kind is BindingRefKind.MODEL:
        if context.models is None:
            raise BindingError(
                f"binding {declaration.id!r}: no model registry in the context"
            )
        source_model = context.models.lookup(source.id)
        if source_model is None:
            raise BindingError(
                f"binding {declaration.id!r}: unknown model {source.id!r} "
                f"(source: {declaration.source})"
            )
    else:
        if context.widgets is None:
            raise BindingError(
                f"binding {declaration.id!r}: no widget registry in the context"
            )
        if not source.path:
            raise BindingError(
                f"binding {declaration.id!r}: widget sources require a property path"
            )
        source_adapter = context.widgets.property(source.id, source.path)
        if source_adapter is None:
            raise BindingError(
                f"binding {declaration.id!r}: unknown widget source property "
                f"{source.id + '.' + source.path!r}"
            )
    try:
        source_path = split_model_path(source.path)
    except ModelError as error:
        raise BindingError(
            f"binding {declaration.id!r}: bad source path: {error}"
        ) from error

    if target.kind is BindingRefKind.WIDGET:
        if context.widgets is None:
            raise BindingError(
                f"binding {declaration.id!r}: no widget registry in the context"
            )
        if not target.path:
            raise BindingError(
                f"binding {declaration.id!r}: widget targets require a property path"
            )
        target_adapter = context.widgets.property(target.id, target.path)
        if target_adapter is None:
            raise BindingError(
                f"binding {declaration.id!r}: unknown widget target property "
                f"{target.id + '.' + target.path!r}"
            )
        target_data_widget = context.widgets.data_widget(target.id)
        if not declaration.type:
            effective_type = target_adapter.type
    elif target.kind is BindingRefKind.MODEL:
        if context.models is None:
            raise BindingError(
                f"binding {declaration.id!r}: no model registry in the context"
            )
        target_model = context.models.lookup(target.id)
        if target_model is None:
            raise BindingError(
                f"binding {declaration.id!r}: unknown model {target.id!r} "
                f"(target: {declaration.target})"
            )
        target_records = target_model if isinstance(target_model, RecordModel) else None
        try:
            split_model_path(target.path)
        except ModelError as error:
            raise BindingError(
                f"binding {declaration.id!r}: bad target path: {error}"
            ) from error
        if not _model_accepts_write(target_model, merge=target_records is not None):
            raise BindingError(
                f"binding {declaration.id!r}: target model {target.id!r} "
                "does not accept binding writes"
            )
    else:
        raise BindingError(
            f"binding {declaration.id!r}: providers are not writable binding targets"
        )

    if declaration.merge is not None:
        if target_records is None:
            raise BindingError(
                f"binding {declaration.id!r}: merge applies to record-batch "
                "model targets only"
            )
        if declaration.merge is MergePolicy.UPSERT and not target_records.declared_key:
            raise BindingError(
                f"binding {declaration.id!r}: upsert requires the target "
                "model's declared key"
            )
        if declaration.merge is MergePolicy.APPEND and isinstance(
            target_model, KeyedListModel
        ):
            raise BindingError(
                f"binding {declaration.id!r}: append merge is inapplicable "
                "to keyed lists"
            )

    if declaration.direction is not BindingDirection.ONE_WAY:
        source_writable = source.kind is BindingRefKind.WIDGET or (
            source_model is not None and _model_accepts_write(source_model)
        )
        if not source_writable:
            raise BindingError(
                f"binding {declaration.id!r}: to-source directions require "
                "a source that accepts writes"
            )
        if target.kind is BindingRefKind.WIDGET and (
            target_adapter is None or target_adapter.observe is None
        ):
            raise BindingError(
                f"binding {declaration.id!r}: to-source directions require "
                "an observable target property"
            )

    if transforms is None:
        raise BindingError(
            f"binding {declaration.id!r}: no transform registry in the context"
        )
    chain: list[CompiledTransform] = []
    for spelling in declaration.transform:
        if transforms.contains(spelling):
            chain.append(
                CompiledTransform(
                    spelling,
                    registry=transforms,
                    placement=transforms.placement(spelling)
                    or TransformPlacement.INLINE,
                )
            )
            continue
        try:
            expression = compile_transform_expression(spelling)
        except TransformCompileError as error:
            raise BindingError(
                f"binding {declaration.id!r}: transform {spelling!r} is neither "
                "a registered transform nor a valid expression: "
                f"{error.message}"
            ) from error
        chain.append(CompiledTransform(spelling, expression=expression))

    return ResolvedBinding(
        source=source,
        target=target,
        source_path=source_path,
        chain=tuple(chain),
        effective_type=effective_type,
        provider=provider,
        source_model=source_model,
        target_model=target_model,
        target_records=target_records,
        source_adapter=source_adapter,
        target_adapter=target_adapter,
        target_data_widget=target_data_widget,
    )


__all__ = [
    "BindingContext",
    "CompiledTransform",
    "ResolvedBinding",
    "resolve_binding",
]
