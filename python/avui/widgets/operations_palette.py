"""Shared-query operations catalog for the ordinary CommandPalette."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
import weakref

from avui.commands import (
    ArgField,
    CommandContext,
    CommandRegistry,
)
from avui.core import Availability, Enablement, Visibility
from avui.data import KeyedListModel, ProviderManager, ProviderState
from avui.runtime import Event
from avui.tags import (
    Diagnostic,
    Matcher,
    Provenance,
    Tag,
    TagAssignment,
    TaggableNode,
    TypeRegistry,
    compile_widget_targeting,
)
from avui.widget import Widget, WidgetTree

from .choice_surfaces import CommandPalette

DEFAULT_OPERATIONS_RECENT_CAPACITY = 20
MAX_OPERATIONS_RECENT_CAPACITY = 256
DEFAULT_OPERATIONS_CATALOG_ITEMS = 16_384
MAX_OPERATIONS_CATALOG_ITEMS = 65_536


class OperationObjectKind(str, Enum):
    COMMAND = "command"
    PROVIDER = "provider"
    WIDGET = "widget"


@dataclass(frozen=True, slots=True)
class OperationsPaletteOptions:
    recent_capacity: int = DEFAULT_OPERATIONS_RECENT_CAPACITY
    max_items: int = DEFAULT_OPERATIONS_CATALOG_ITEMS

    def __post_init__(self) -> None:
        if (
            type(self.recent_capacity) is not int
            or not 0 <= self.recent_capacity <= MAX_OPERATIONS_RECENT_CAPACITY
        ):
            raise ValueError("operations palette recent capacity must be in [0,256]")
        if (
            type(self.max_items) is not int
            or not 1 <= self.max_items <= MAX_OPERATIONS_CATALOG_ITEMS
        ):
            raise ValueError("operations palette item bound must be in [1,65536]")


@dataclass(slots=True)
class OperationsPaletteProjection:
    records: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: tuple[Diagnostic, ...] = ()
    command_count: int = 0
    provider_count: int = 0
    widget_count: int = 0
    truncated: bool = False
    query_valid: bool = True

    @property
    def ok(self) -> bool:
        return self.query_valid


@dataclass(slots=True)
class _CatalogNode:
    identifier: str
    type_name: str
    tag_assignments: Sequence[TagAssignment]
    states: frozenset[str] = frozenset()
    widget: Widget | None = None

    def pseudo_state(self, name: str) -> bool:
        if self.widget is not None:
            return self.widget.pseudo_state(name)
        return name in self.states

    @property
    def parent(self) -> TaggableNode | None:
        return None

    @property
    def children(self) -> Sequence[TaggableNode]:
        return ()


@dataclass(slots=True)
class _Candidate:
    public_id: str
    node: _CatalogNode
    record: dict[str, Any]


def _add_tag(
    assignments: list[TagAssignment],
    value: str,
    provenance: Provenance,
) -> None:
    assignment = TagAssignment(Tag.parse(value, "operations-palette"), provenance)
    if assignment not in assignments:
        assignments.append(assignment)


def _add_words(
    assignments: list[TagAssignment],
    value: str,
    provenance: Provenance,
) -> None:
    word: list[str] = []

    def flush() -> None:
        if word:
            _add_tag(assignments, "".join(word), provenance)
            word.clear()

    for character in value:
        allowed = character.isascii() and (
            character.isalnum() or character in "-_."
        )
        if not allowed:
            flush()
        elif len(word) < 32:
            word.append(character)
    flush()


def _argument_schema(fields: Sequence[ArgField]) -> list[dict[str, Any]]:
    return [
        {
            "name": item.name,
            "kind": item.kind.value,
            "required": item.required,
            "sensitive": item.sensitive,
        }
        for item in fields
    ]


def _provider_reason(state: ProviderState) -> str:
    return {
        ProviderState.FAILED: "provider failed",
        ProviderState.STOPPED: "provider stopped",
        ProviderState.STOPPING: "provider is stopping",
    }.get(state, "")


def _widget_reason(widget: Widget) -> str:
    if widget.visibility is not Visibility.VISIBLE:
        return "widget is not visible"
    if widget.enablement is Enablement.DISABLED:
        return "widget is disabled"
    return {
        Availability.UNAVAILABLE: "widget is unavailable",
        Availability.ERROR: "widget is in error",
        Availability.LOADING: "widget is loading",
    }.get(widget.availability, "")


class OperationsPaletteCatalog:
    """Bounded command/provider/widget projection through one matcher core."""

    def __init__(
        self,
        commands: CommandRegistry,
        providers: ProviderManager | None = None,
        widgets: WidgetTree | None = None,
        options: OperationsPaletteOptions = OperationsPaletteOptions(),
    ) -> None:
        if not isinstance(commands, CommandRegistry):
            raise TypeError("operations palette requires a CommandRegistry")
        if providers is not None and not isinstance(providers, ProviderManager):
            raise TypeError("operations palette providers must be typed or None")
        if widgets is not None and not isinstance(widgets, WidgetTree):
            raise TypeError("operations palette widget tree must be typed or None")
        if not isinstance(options, OperationsPaletteOptions):
            raise TypeError("operations palette options must be typed")
        self._commands: CommandRegistry | None = commands
        self._providers: ProviderManager | None = providers
        self._widgets: WidgetTree | None = widgets
        self._options = options
        self._recent: list[str] = []
        self._closed = False
        owner = weakref.ref(self)

        def observe(event: Event) -> None:
            catalog = owner()
            if catalog is not None:
                catalog._observe(event)

        self._observer = commands.add_observer(observe)
        self._observer_finalizer = weakref.finalize(
            self, commands.remove_observer, self._observer
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._observer = 0
        self._commands = None
        self._providers = None
        self._widgets = None
        if self._observer_finalizer.alive:
            self._observer_finalizer()

    @property
    def options(self) -> OperationsPaletteOptions:
        return self._options

    @property
    def recent_commands(self) -> tuple[str, ...]:
        return tuple(self._recent)

    def _observe(self, event: Event) -> None:
        if (
            self._closed
            or event.type != "command.invoked"
            or self._options.recent_capacity == 0
            or not isinstance(event.payload, dict)
        ):
            return
        command = event.payload.get("command")
        if not isinstance(command, str):
            return
        if command in self._recent:
            self._recent.remove(command)
        self._recent.insert(0, command)
        del self._recent[self._options.recent_capacity :]

    @staticmethod
    def _append(
        projection: OperationsPaletteProjection,
        candidate: _Candidate,
        matcher: Matcher | None,
        maximum: int,
    ) -> bool:
        if matcher is not None and not matcher.matches(candidate.node):
            return False
        if len(projection.records) >= maximum:
            projection.truncated = True
            return False
        projection.records.append(deepcopy(candidate.record))
        return True

    def project(
        self,
        query: str = "",
        context: CommandContext | None = None,
    ) -> OperationsPaletteProjection:
        if not isinstance(query, str):
            raise TypeError("operations palette query must be a string")
        selected_context = context or CommandContext()
        if not isinstance(selected_context, CommandContext):
            raise TypeError("operations palette context must be typed")
        command_registry = self._commands
        if self._closed or command_registry is None:
            raise RuntimeError("operations palette catalog is closed")
        providers = self._providers
        widgets = self._widgets

        projection = OperationsPaletteProjection()
        types = TypeRegistry()
        for name in ("Command", "Provider", "Widget"):
            types.register_type(name)
        if widgets is not None:
            for widget in widgets.preorder():
                types.register_type(widget.type_name)

        matcher: Matcher | None = None
        if query:
            compiled = compile_widget_targeting(query, types)
            projection.diagnostics = compiled.diagnostics
            projection.query_valid = compiled.ok
            if not compiled.ok:
                return projection
            matcher = compiled.matcher

        commands: list[_Candidate] = []

        def add_command(
            command_id: str,
            title: str,
            description: str,
            fields: Sequence[ArgField],
            initial_args: dict[str, Any],
            provenance: Provenance,
        ) -> None:
            assignments: list[TagAssignment] = []
            _add_tag(assignments, "operation:command", provenance)
            _add_words(assignments, command_id, provenance)
            _add_words(assignments, title, provenance)
            _add_words(assignments, description, provenance)
            enablement = command_registry.query_enablement(
                command_id, selected_context
            )
            states: frozenset[str] = (
                frozenset() if enablement.enabled else frozenset({"disabled"})
            )
            name = title or command_id
            commands.append(
                _Candidate(
                    command_id,
                    _CatalogNode(command_id, "Command", tuple(assignments), states),
                    {
                        "id": f"command:{command_id}",
                        "kind": OperationObjectKind.COMMAND.value,
                        "object_id": command_id,
                        "name": name,
                        "label": f"Command · {name} [{command_id}]",
                        "command": command_id,
                        "command_args": deepcopy(initial_args),
                        "argument_schema": _argument_schema(fields),
                        "disabled": not enablement.enabled,
                        "disabled_reason": (
                            "" if enablement.enabled else enablement.reason
                        ),
                        "tags": [item.tag.text for item in assignments],
                        "provenance": provenance.value,
                        "recent": False,
                    },
                )
            )

        for metadata in command_registry.metadata:
            add_command(
                metadata.id,
                metadata.title,
                "",
                metadata.arg_schema,
                {},
                Provenance.CODE,
            )
        aliases = command_registry.aliases
        by_alias = {item.id: item for item in aliases}
        for alias in aliases:
            chain = []
            visited: set[str] = set()
            target_id = alias.id
            cycle = False
            while target_id in by_alias:
                if target_id in visited:
                    cycle = True
                    break
                visited.add(target_id)
                selected = by_alias[target_id]
                chain.append(selected)
                target_id = selected.target
            target = None if cycle else command_registry.lookup(target_id)
            initial_args: dict[str, Any] = {}
            for selected in reversed(chain):
                initial_args.update(deepcopy(selected.fixed_args))
            add_command(
                alias.id,
                alias.title,
                alias.description,
                () if target is None else target.arg_schema,
                initial_args,
                Provenance.CONFIG,
            )
        projection.command_count = len(commands)

        emitted: set[str] = set()
        if not query:
            by_id = {item.public_id: item for item in commands}
            for command_id in self._recent:
                candidate = by_id.get(command_id)
                if candidate is None:
                    continue
                recent = _Candidate(
                    candidate.public_id,
                    candidate.node,
                    deepcopy(candidate.record),
                )
                recent.record["recent"] = True
                if self._append(
                    projection, recent, matcher, self._options.max_items
                ):
                    emitted.add(command_id)
        for candidate in commands:
            if candidate.public_id not in emitted:
                self._append(
                    projection, candidate, matcher, self._options.max_items
                )

        if providers is not None:
            projection.provider_count = len(providers.provider_ids)
            for provider_id in providers.provider_ids:
                provider = providers.lookup(provider_id)
                if provider is None:
                    continue
                assignments: list[TagAssignment] = []
                _add_tag(assignments, "operation:provider", Provenance.CODE)
                _add_words(assignments, provider_id, Provenance.CODE)
                _add_tag(
                    assignments,
                    f"provider-state:{provider.state.json_spelling}",
                    Provenance.CODE,
                )
                states: set[str] = set()
                if provider.state is ProviderState.FAILED:
                    states.add("error")
                elif provider.state in {ProviderState.CREATED, ProviderState.STARTING}:
                    states.add("loading")
                elif provider.state in {ProviderState.STOPPED, ProviderState.STOPPING}:
                    states.add("unavailable")
                reason = _provider_reason(provider.state)
                candidate = _Candidate(
                    provider_id,
                    _CatalogNode(
                        provider_id, "Provider", tuple(assignments), frozenset(states)
                    ),
                    {
                        "id": f"provider:{provider_id}",
                        "kind": OperationObjectKind.PROVIDER.value,
                        "object_id": provider_id,
                        "name": provider_id,
                        "label": (
                            f"Provider · {provider_id} "
                            f"[{provider.state.json_spelling}]"
                        ),
                        "disabled": bool(reason),
                        "disabled_reason": reason,
                        "tags": [item.tag.text for item in assignments],
                        "provenance": Provenance.CODE.value,
                        "recent": False,
                    },
                )
                self._append(
                    projection, candidate, matcher, self._options.max_items
                )

        if widgets is not None:
            mounted_widgets = widgets.preorder()
            projection.widget_count = len(mounted_widgets)
            for widget in mounted_widgets:
                assignments = list(widget.tag_assignments)
                _add_tag(assignments, "operation:widget", Provenance.CODE)
                _add_words(assignments, widget.identifier, widget.id_provenance)
                _add_words(assignments, widget.type_name, Provenance.CODE)
                reason = _widget_reason(widget)
                candidate = _Candidate(
                    widget.identifier,
                    _CatalogNode(
                        widget.identifier,
                        widget.type_name,
                        tuple(assignments),
                        widget=widget,
                    ),
                    {
                        "id": f"widget:{widget.identifier}",
                        "kind": OperationObjectKind.WIDGET.value,
                        "object_id": widget.identifier,
                        "name": widget.type_name,
                        "label": (
                            f"Widget · {widget.identifier} [{widget.type_name}]"
                        ),
                        "disabled": bool(reason),
                        "disabled_reason": reason,
                        "tags": [item.tag.text for item in assignments],
                        "provenance": widget.id_provenance.value,
                        "recent": False,
                    },
                )
                self._append(
                    projection, candidate, matcher, self._options.max_items
                )
        return projection

    def populate(
        self,
        model: KeyedListModel,
        query: str = "",
        context: CommandContext | None = None,
    ) -> OperationsPaletteProjection:
        if not isinstance(model, KeyedListModel):
            raise TypeError("operations palette target must be a KeyedListModel")
        projection = self.project(query, context)
        model.replace_all(projection.records)
        return projection


class OperationsPaletteBinding:
    """Keep a CommandPalette projected through the shared operations query."""

    def __init__(
        self,
        catalog: OperationsPaletteCatalog,
        palette: CommandPalette,
        context: Callable[[], CommandContext] | None = None,
    ) -> None:
        if not isinstance(catalog, OperationsPaletteCatalog):
            raise TypeError("operations binding requires a typed catalog")
        if not isinstance(palette, CommandPalette):
            raise TypeError("operations binding requires a CommandPalette")
        if context is not None and not callable(context):
            raise TypeError("operations binding context must be callable or None")
        if palette.model_pre_filtered:
            raise ValueError("command palette already has a projector")
        self._catalog: OperationsPaletteCatalog | None = catalog
        self._palette: CommandPalette | None = palette
        self._context: Callable[[], CommandContext] | None = context
        self._closed = False
        self._last_projection = OperationsPaletteProjection()
        self._filter_observer = 0

        owner = weakref.ref(self)

        def refresh_before_open() -> None:
            selected = owner()
            if selected is not None and not selected._closed:
                selected.refresh()

        def filter_changed(_old: str, _new: str) -> None:
            selected = owner()
            if selected is not None and not selected._closed:
                selected.refresh()

        try:
            palette.set_model_pre_filtered(True)
            palette.set_model_refresh(refresh_before_open)
            self._filter_observer = palette.filter_property.add_observer(
                filter_changed
            )
            self.refresh()
        except BaseException as construction_error:
            cleanup_errors: list[BaseException] = []
            try:
                self.close()
            except BaseExceptionGroup as group:
                cleanup_errors.extend(group.exceptions)
            except BaseException as error:
                cleanup_errors.append(error)
            if cleanup_errors:
                raise BaseExceptionGroup(
                    "operations palette binding construction failed",
                    [construction_error, *cleanup_errors],
                ) from None
            raise

    @property
    def last_projection(self) -> OperationsPaletteProjection:
        return deepcopy(self._last_projection)

    def refresh(self) -> OperationsPaletteProjection:
        catalog = self._catalog
        palette = self._palette
        context_provider = self._context
        if self._closed or catalog is None or palette is None:
            raise RuntimeError("operations palette binding is closed")
        context = None if context_provider is None else context_provider()
        projection = catalog.populate(
            palette.model,
            palette.filter,
            context,
        )
        if not self._closed:
            self._last_projection = projection
        return deepcopy(projection)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        palette, self._palette = self._palette, None
        observer, self._filter_observer = self._filter_observer, 0
        self._catalog = None
        self._context = None
        errors: list[BaseException] = []
        if palette is not None and observer:
            try:
                palette.filter_property.remove_observer(observer)
            except BaseException as error:
                errors.append(error)
        if palette is not None:
            try:
                palette.set_model_pre_filtered(False)
            except BaseException as error:
                errors.append(error)
            try:
                palette.set_model_refresh(None)
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("operations palette binding close failed", errors)


__all__ = [
    "DEFAULT_OPERATIONS_CATALOG_ITEMS",
    "DEFAULT_OPERATIONS_RECENT_CAPACITY",
    "MAX_OPERATIONS_CATALOG_ITEMS",
    "MAX_OPERATIONS_RECENT_CAPACITY",
    "OperationObjectKind",
    "OperationsPaletteCatalog",
    "OperationsPaletteBinding",
    "OperationsPaletteOptions",
    "OperationsPaletteProjection",
]
