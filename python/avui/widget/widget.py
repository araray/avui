"""The common AVUI widget contract (AVUI-WID-001...006)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from uuid import uuid4

from avui.core import (
    Availability,
    Enablement,
    Lifecycle,
    PersistenceField as PersistenceField,
    Rect,
    Sensitivity as Sensitivity,
    Size,
    Visibility,
)
from avui.errors import ArgumentError
from avui.errors import DuplicateIdError as StructuredDuplicateIdError
from avui.errors import WidgetError as WidgetError
from avui.events.node import PointerPolicy
from avui.layout import (
    BoxModel,
    CollapsePresentation,
    LayoutContext,
    LayoutNode,
    MAX_CELLS_VALUE,
    resolve_box,
)
from avui.render import Cursor, Paintable, Painter, Style, style_to_json
from avui.tags import (
    Provenance,
    Tag,
    TagAssignment,
    TagError,
    TagErrorReason,
    validate_assignment,
)

from .property import (
    InvalidationClass,
    JsonValue,
    PropertyAssignStatus,
    PropertyBase,
    PropertyCoordinator,
)

if TYPE_CHECKING:
    from avui.runtime.scope import Scope
    from avui.style import CompiledTheme
    from .tree import WidgetTree


class DuplicateIdError(StructuredDuplicateIdError):
    """An application ID claimed by two widgets, retaining both authorities."""

    def __init__(
        self,
        duplicate_id: str,
        existing_provenance: Provenance,
        incoming_provenance: Provenance,
    ) -> None:
        self.duplicate_id = duplicate_id
        self.existing_provenance = existing_provenance
        self.incoming_provenance = incoming_provenance
        super().__init__(
            f"widget.duplicate-id: id {duplicate_id!r} is already claimed "
            f"(existing claimant provenance: {existing_provenance.value}, "
            f"incoming claimant provenance: {incoming_provenance.value}) "
            "(AVUI-DOM-006)",
            context={
                "duplicate_id": duplicate_id,
                "existing_provenance": existing_provenance.value,
                "incoming_provenance": incoming_provenance.value,
            },
        )


@dataclass(frozen=True, slots=True)
class WidgetConfig:
    id: str
    id_provenance: Provenance = Provenance.CODE
    type_name: str = "Widget"
    style_role: str = ""
    tags: tuple[TagAssignment, ...] = field(default_factory=tuple)
    focusable: bool = False
    tab_index: int = 0
    activation_command: str = ""
    min_size: Size = Size()
    max_size: Size = Size(MAX_CELLS_VALUE, MAX_CELLS_VALUE)
    source_location: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise WidgetError(
                "widget.identity: widget id must be non-empty (AVUI-DOM-006)"
            )
        if not isinstance(self.id_provenance, Provenance):
            raise ArgumentError(
                "widget ID provenance must be a Provenance",
                parameter="id_provenance",
                source="avui.WidgetConfig",
            )
        if not isinstance(self.type_name, str) or not self.type_name:
            raise WidgetError(
                "widget.identity: widget type name must be non-empty (AVUI-WID-002)"
            )
        if not isinstance(self.style_role, str):
            raise ArgumentError(
                "widget style role must be a string",
                parameter="style_role",
                source="avui.WidgetConfig",
            )
        if not isinstance(self.tags, tuple) or any(
            not isinstance(item, TagAssignment) for item in self.tags
        ):
            raise ArgumentError(
                "widget tags must be a tuple of TagAssignment values",
                parameter="tags",
                source="avui.WidgetConfig",
            )
        if type(self.focusable) is not bool:
            raise ArgumentError(
                "widget focusable flag must be a boolean",
                parameter="focusable",
                source="avui.WidgetConfig",
            )
        if type(self.tab_index) is not int or not -(2**31) <= self.tab_index < 2**31:
            raise ArgumentError(
                "widget tab index must be a signed 32-bit integer",
                parameter="tab_index",
                source="avui.WidgetConfig",
            )
        if not isinstance(self.activation_command, str):
            raise ArgumentError(
                "widget activation command must be a string",
                parameter="activation_command",
                source="avui.WidgetConfig",
            )
        if not isinstance(self.min_size, Size) or not isinstance(self.max_size, Size):
            raise ArgumentError(
                "widget layout constraints must be Size values",
                parameter="min_size/max_size",
                source="avui.WidgetConfig",
            )
        if (
            self.min_size.width > self.max_size.width
            or self.min_size.height > self.max_size.height
        ):
            raise ArgumentError(
                "widget minimum size must not exceed maximum size",
                parameter="min_size/max_size",
                source="avui.WidgetConfig",
            )
        if not isinstance(self.source_location, str):
            raise ArgumentError(
                "widget source location must be a string",
                parameter="source_location",
                source="avui.WidgetConfig",
            )


class _WidgetLayoutNode(LayoutNode):
    """Language-specific dual-interface adapter for Python's non-overloads."""

    def __init__(self, widget: Widget) -> None:
        self._widget = widget

    @property
    def identifier(self) -> str:
        return self._widget.identifier

    @property
    def visibility(self) -> Visibility:
        return self._widget.visibility

    def measure(self, context: LayoutContext, available: Size) -> Size:
        return self._widget._measure_layout(context, available)

    def arrange(self, context: LayoutContext, frame: Rect) -> None:
        self._widget._arrange_layout(context, frame)

    @property
    def measured_size(self) -> Size:
        return self._widget.measured_size

    @property
    def arranged_rect(self) -> Rect:
        return self._widget.arranged_rect

    @property
    def children(self) -> Sequence[LayoutNode]:
        return tuple(child._layout_adapter for child in self._widget._children)

    @property
    def box_model(self) -> BoxModel:
        return self._widget.box_model

    @property
    def collapsed(self) -> bool:
        return self._widget.collapsed

    @property
    def source_location(self) -> str:
        return self._widget.source_location


@dataclass(slots=True)
class _DerivedTagEntry:
    tag: Tag
    provenance: Provenance
    dependencies: tuple[str, ...]
    derivation: Callable[[dict[str, JsonValue]], bool]
    evaluations: int = 0
    failures: int = 0
    last_error: str = ""
    active: bool = False


class Widget(Paintable):
    """Stable widget identity, state, layout, paint, and lifecycle surface."""

    def __setattr__(self, name: str, value: object) -> None:
        tree = self.__dict__.get("_tree")
        if tree is not None:
            identifier = self.__dict__.get("_identifier", "<constructing>")
            tree._assert_writer(f"mutate mounted widget {identifier!r} field {name!r}")
        object.__setattr__(self, name, value)

    def __init__(
        self,
        config: WidgetConfig | None = None,
        *,
        id: str | None = None,
        type_name: str | None = None,
    ) -> None:
        if config is not None and not isinstance(config, WidgetConfig):
            raise ArgumentError(
                "Widget config must be a WidgetConfig or None",
                parameter="config",
                source="avui.Widget",
            )
        if id is not None and (not isinstance(id, str) or not id):
            raise WidgetError("widget.identity: id must be non-empty text")
        if type_name is not None and (not isinstance(type_name, str) or not type_name):
            raise WidgetError("widget.identity: type_name must be non-empty text")
        if config is not None and (id is not None or type_name is not None):
            raise WidgetError(
                "widget.construction: config cannot be combined with id or type_name"
            )
        generated = config is None and id is None
        if config is None:
            selected_type = type_name or type(self).__name__
            selected_id = id or f"{selected_type.casefold()}-{uuid4().hex}"
            config = WidgetConfig(selected_id, type_name=selected_type)
        self._identifier = config.id
        self._id_generated = generated
        self._id_provenance = config.id_provenance
        self._type_name = config.type_name
        self._style_role = config.style_role or config.type_name.lower()
        role = Tag.parse(self._style_role, "widget.style-role")
        self._tags: list[TagAssignment] = [TagAssignment(role, Provenance.CODE)]
        self._derived_tags: list[_DerivedTagEntry] = []

        self._lifecycle = Lifecycle.UNMOUNTED
        self._created = False
        self._creation_started = False
        self._ready_fired = False
        self._visibility = Visibility.VISIBLE
        self._enablement = Enablement.ENABLED
        self._availability = Availability.AVAILABLE
        self._pointer_hovered = False
        self._pointer_policy = PointerPolicy.AUTO
        self._clips_children = True
        self._interactions: dict[str, tuple[tuple[str, ...], str]] = {}

        self._parent: Widget | None = None
        self._children: list[Widget] = []
        self._tree: WidgetTree | None = None
        self._address_scope_prefix = ""
        self._scope: Scope | None = None

        self._box = BoxModel()
        self._min_size = config.min_size
        self._max_size = config.max_size
        self._measured = Size()
        self._frame = Rect()
        self._content = Rect()
        self._collapsed = False
        self._collapse_presentation = CollapsePresentation.NONE
        self._source_location = config.source_location
        self._layout_adapter = _WidgetLayoutNode(self)

        self._focusable = config.focusable
        self._tab_index = config.tab_index
        self._activation_command = config.activation_command
        self._instance_style: Style | None = None
        self._theme_scope: CompiledTheme | None = None
        self._stale = False

        self._properties = PropertyCoordinator()
        self._properties.set_mutation_guard(self._assert_mounted_writer)
        self._properties.set_invalidation_sink(self._handle_property_invalidation)
        self._persistence_fields: list[PersistenceField] = []
        self._dropped_hooks = 0
        self._dropped_events = 0

        for assignment in config.tags:
            self.assign_tag(assignment.tag, assignment.provenance)

    def _public_argument_failure(
        self,
        operation: str,
        parameter: str,
        message: str,
    ) -> ArgumentError:
        owner_type = type(self)
        return ArgumentError(
            message,
            parameter=parameter,
            address=self.address,
            source=f"{owner_type.__module__}.{owner_type.__qualname__}.{operation}",
        )

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def id(self) -> str:
        """Canonical public spelling for the widget identity."""

        return self._identifier

    @property
    def id_is_generated(self) -> bool:
        """Whether this run-local identity was generated by construction."""

        return self._id_generated

    @property
    def id_provenance(self) -> Provenance:
        return self._id_provenance

    @property
    def type_name(self) -> str:
        return self._type_name

    @property
    def style_role(self) -> str:
        return self._style_role

    @property
    def tag_assignments(self) -> Sequence[TagAssignment]:
        return tuple(self._tags)

    @property
    def lifecycle(self) -> Lifecycle:
        return self._lifecycle

    @property
    def visibility(self) -> Visibility:
        return self._visibility

    @property
    def enablement(self) -> Enablement:
        return self._enablement

    @property
    def availability(self) -> Availability:
        return self._availability

    @property
    def parent(self) -> Widget | None:
        return self._parent

    @property
    def children(self) -> Sequence[Widget]:
        return tuple(self._children)

    @property
    def tree(self) -> WidgetTree | None:
        return self._tree

    @property
    def widget_scope(self) -> Scope | None:
        return self._scope

    @property
    def mounted(self) -> bool:
        return self._lifecycle is Lifecycle.MOUNTED

    @property
    def focusable(self) -> bool:
        return self._focusable

    @property
    def tab_index(self) -> int:
        return self._tab_index

    @property
    def activation_command(self) -> str:
        return self._activation_command

    @property
    def source_location(self) -> str:
        return self._source_location

    @property
    def measured_size(self) -> Size:
        return self._measured

    @property
    def arranged_rect(self) -> Rect:
        return self._frame

    @property
    def content_rect(self) -> Rect:
        return self._content

    @property
    def frame_rect(self) -> Rect:
        return self._frame

    @property
    def box_model(self) -> BoxModel:
        return self._box

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    @property
    def instance_style(self) -> Style | None:
        return self._instance_style

    @property
    def stale(self) -> bool:
        return self._stale

    @property
    def properties(self) -> PropertyCoordinator:
        return self._properties

    def _assert_mounted_writer(self, operation: str) -> None:
        tree = self._tree
        if tree is not None:
            tree._assert_writer(f"widget {self.identifier!r}: {operation}")

    @property
    def persistence_fields(self) -> Sequence[PersistenceField]:
        return tuple(self._persistence_fields)

    @property
    def dropped_hooks(self) -> int:
        return self._dropped_hooks

    @property
    def dropped_events(self) -> int:
        return self._dropped_events

    def assign_tag(self, tag: Tag | str, provenance: Provenance) -> bool:
        self._assert_mounted_writer("assign tag")
        parsed = Tag.parse(tag) if isinstance(tag, str) else tag
        self._ensure_tag_mutable(parsed)
        validate_assignment(parsed, provenance)
        assignment = TagAssignment(parsed, provenance)
        if assignment in self._tags:
            return False
        self._tags.append(assignment)
        if self._tree is not None:
            if self.mounted and self._tree.tag_index is not None:
                self._tree.tag_index.notify_tag_added(self, parsed, provenance)
            self._invalidate_style()
        return True

    def unassign_tag(self, tag: Tag | str, provenance: Provenance) -> bool:
        self._assert_mounted_writer("unassign tag")
        parsed = Tag.parse(tag) if isinstance(tag, str) else tag
        self._ensure_tag_mutable(parsed)
        assignment = TagAssignment(parsed, provenance)
        try:
            self._tags.remove(assignment)
        except ValueError:
            return False
        if self._tree is not None:
            if self.mounted and self._tree.tag_index is not None:
                self._tree.tag_index.notify_tag_removed(self, parsed, provenance)
            self._invalidate_style()
        return True

    def is_derived_tag(self, tag: Tag | str) -> bool:
        parsed = Tag.parse(tag) if isinstance(tag, str) else tag
        if not isinstance(parsed, Tag):
            raise self._public_argument_failure(
                "is_derived_tag",
                "tag",
                "derived tag lookup requires a Tag or string",
            )
        return any(entry.tag == parsed for entry in self._derived_tags)

    def register_derived_tag(
        self,
        tag: Tag | str,
        provenance: Provenance,
        dependencies: Sequence[str],
        derivation: Callable[[dict[str, JsonValue]], bool],
    ) -> None:
        """Register a read-only tag derived from exact reactive dependencies."""

        self._assert_mounted_writer("register derived tag")
        parsed = Tag.parse(tag) if isinstance(tag, str) else tag
        if not isinstance(parsed, Tag):
            raise self._public_argument_failure(
                "register_derived_tag",
                "tag",
                "derived tag must be a Tag or string",
            )
        validate_assignment(parsed, provenance)
        if isinstance(dependencies, (str, bytes)) or not isinstance(
            dependencies, Sequence
        ):
            raise self._public_argument_failure(
                "register_derived_tag",
                "dependencies",
                "derived tag dependencies must be a sequence of strings",
            )
        declared = tuple(dependencies)
        if not declared:
            raise WidgetError(
                f"widget.derived-tag: tag {parsed.text!r} must declare at least "
                "one property dependency"
            )
        if any(not isinstance(dependency, str) for dependency in declared):
            raise self._public_argument_failure(
                "register_derived_tag",
                "dependencies",
                "derived tag dependencies must be strings",
            )
        if any(not dependency for dependency in declared):
            raise WidgetError(
                "widget.derived-tag: property dependency must be non-empty"
            )
        if len(set(declared)) != len(declared):
            raise WidgetError("widget.derived-tag: duplicate property dependency")
        if not callable(derivation):
            raise self._public_argument_failure(
                "register_derived_tag",
                "derivation",
                "derived tag derivation must be callable",
            )
        if self.is_derived_tag(parsed):
            raise WidgetError(
                f"widget.derived-tag: duplicate derivation for tag {parsed.text!r}"
            )
        if any(assignment.tag == parsed for assignment in self._tags):
            raise WidgetError(
                f"widget.derived-tag: tag {parsed.text!r} already has a direct "
                "assignment"
            )

        for dependency in declared:
            if self._properties.find(dependency) is None:
                raise WidgetError(
                    f"widget.derived-tag: unknown property dependency {dependency!r}"
                )

        entry = _DerivedTagEntry(parsed, provenance, declared, derivation, 1)
        active = self._evaluate_derived_tag(entry)
        self._derived_tags.append(entry)
        self._apply_derived_tag(entry, active)

    def _handle_property_invalidation(
        self,
        invalidation: InvalidationClass,
        property: PropertyBase,
    ) -> None:
        affected = tuple(
            entry.tag.text
            for entry in self._derived_tags
            if property.name in entry.dependencies
        )
        for tag_name in affected:
            self._recompute_derived_tag(tag_name)
        self.mark_invalidated(invalidation)

    def _ensure_tag_mutable(self, tag: Tag) -> None:
        if self.is_derived_tag(tag):
            raise TagError(
                TagErrorReason.DERIVED_TAG_READ_ONLY,
                tag.text,
                detail=(
                    "registered derived tags are read-only and change only "
                    "when a declared property dependency invalidates "
                    "(AVUI-TAG-006)"
                ),
            )

    def _evaluate_derived_tag(self, entry: _DerivedTagEntry) -> bool:
        values: dict[str, JsonValue] = {}
        for dependency in entry.dependencies:
            property = self._properties.find(dependency)
            if property is None:
                raise WidgetError(
                    "widget.derived-tag: property dependency "
                    f"{dependency!r} is no longer registered"
                )
            values[dependency] = property.value_json()
        active = entry.derivation(values)
        if type(active) is not bool:
            raise ArgumentError(
                "derived tag derivation must return a boolean",
                parameter="derivation result",
                context={
                    "widget_id": self._identifier,
                    "tag": entry.tag.text,
                    "actual_type": type(active).__name__,
                },
                address=self.address,
                source="avui.Widget.register_derived_tag",
                remediation="Return exactly True or False from the derivation callback.",
            )
        return active

    def _recompute_derived_tag(self, normalized_tag: str) -> None:
        entry = next(
            (
                candidate
                for candidate in self._derived_tags
                if candidate.tag.text == normalized_tag
            ),
            None,
        )
        if entry is None:
            return
        entry.evaluations += 1
        active = False
        try:
            active = self._evaluate_derived_tag(entry)
            entry.last_error = ""
        except Exception:
            entry.failures += 1
            entry.last_error = "derived-tag.derivation-failed"
        self._apply_derived_tag(entry, active)

    def _apply_derived_tag(self, entry: _DerivedTagEntry, active: bool) -> None:
        if entry.active == active:
            return
        assignment = TagAssignment(entry.tag, entry.provenance)
        if active:
            self._tags.append(assignment)
        else:
            try:
                self._tags.remove(assignment)
            except ValueError:
                pass
        entry.active = active
        if self._tree is None:
            return
        if self.mounted and self._tree.tag_index is not None:
            if active:
                self._tree.tag_index.notify_tag_added(self, entry.tag, entry.provenance)
            else:
                self._tree.tag_index.notify_tag_removed(
                    self, entry.tag, entry.provenance
                )
        self._invalidate_style()

    def set_visibility(self, visibility: Visibility) -> bool:
        if not isinstance(visibility, Visibility):
            raise self._public_argument_failure(
                "set_visibility",
                "visibility",
                "widget visibility must be a Visibility",
            )
        if visibility is self._visibility:
            return False
        previous = self._visibility
        before = self._tree._effective_visibility(self) if self._tree else ()
        self._visibility = visibility
        structural = Visibility.COLLAPSED in {previous, visibility}
        self.mark_invalidated(
            InvalidationClass.ARRANGE if structural else InvalidationClass.PAINT
        )
        if self._tree is not None:
            self._tree._post_visibility_edges(before)
            self._tree.reevaluate_focus("visibility-changed")
        return True

    def set_enablement(self, enablement: Enablement) -> bool:
        if not isinstance(enablement, Enablement):
            raise self._public_argument_failure(
                "set_enablement",
                "enablement",
                "widget enablement must be an Enablement",
            )
        if enablement is self._enablement:
            return False
        self._enablement = enablement
        self._invalidate_style()
        if self._tree is not None:
            self._tree.reevaluate_focus("enablement-changed")
        return True

    def set_availability(self, availability: Availability) -> bool:
        if not isinstance(availability, Availability):
            raise self._public_argument_failure(
                "set_availability",
                "availability",
                "widget availability must be an Availability",
            )
        if availability is self._availability:
            return False
        self._availability = availability
        self._invalidate_style()
        if self._tree is not None:
            self._tree.reevaluate_focus("availability-changed")
        return True

    def set_focusable(self, focusable: bool) -> bool:
        if type(focusable) is not bool:
            raise self._public_argument_failure(
                "set_focusable",
                "focusable",
                "widget focusable flag must be a boolean",
            )
        if focusable == self._focusable:
            return False
        self._focusable = focusable
        if self._tree is not None:
            self._tree.reevaluate_focus("focusability-changed")
        return True

    def set_tab_index(self, tab_index: int) -> bool:
        if type(tab_index) is not int or not -(2**31) <= tab_index < 2**31:
            raise self._public_argument_failure(
                "set_tab_index",
                "tab_index",
                "widget tab index must be a signed 32-bit integer",
            )
        if tab_index == self._tab_index:
            return False
        self._tab_index = tab_index
        if self._tree is not None:
            self._tree.reevaluate_focus("tab-index-changed")
        return True

    def set_pointer_hovered(self, hovered: bool) -> bool:
        if type(hovered) is not bool:
            raise self._public_argument_failure(
                "set_pointer_hovered",
                "hovered",
                "widget hover projection must be a boolean",
            )
        if hovered == self._pointer_hovered:
            return False
        self._pointer_hovered = hovered
        self._invalidate_style()
        return True

    @property
    def pointer_hovered(self) -> bool:
        return self._pointer_hovered

    @property
    def pointer_policy(self) -> PointerPolicy:
        return self._pointer_policy

    def set_pointer_policy(self, policy: PointerPolicy) -> bool:
        if not isinstance(policy, PointerPolicy):
            raise self._public_argument_failure(
                "set_pointer_policy",
                "policy",
                "widget pointer policy must be a PointerPolicy",
            )
        if policy is self._pointer_policy:
            return False
        self._pointer_policy = policy
        return True

    @property
    def clips_children(self) -> bool:
        return self._clips_children

    def set_clips_children(self, clips: bool) -> bool:
        if type(clips) is not bool:
            raise self._public_argument_failure(
                "set_clips_children",
                "clips",
                "widget child-clipping flag must be a boolean",
            )
        if clips == self._clips_children:
            return False
        self._clips_children = clips
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    @property
    def redacts_text_input(self) -> bool:
        return False

    def pseudo_state(self, name: str) -> bool:
        if not isinstance(name, str):
            raise self._public_argument_failure(
                "pseudo_state", "name", "pseudo-state name must be a string"
            )
        if name == "disabled":
            return self._enablement is Enablement.DISABLED
        if name == "loading":
            return self._availability is Availability.LOADING
        if name == "unavailable":
            return self._availability is Availability.UNAVAILABLE
        if name == "error":
            return self._availability is Availability.ERROR
        if name in {"focus", "focus-within"}:
            from avui.core import Focus

            expected = Focus.FOCUSED if name == "focus" else Focus.FOCUS_WITHIN
            return self._tree is not None and self._tree.focus_state(self) is expected
        if name == "hover" and self._pointer_hovered:
            return True
        lowered = name.casefold()
        return any(
            current.casefold() == lowered
            for _values, current in self._interactions.values()
        )

    def declare_interaction_dimension(
        self, name: str, values: Sequence[str], initial: str
    ) -> None:
        self._assert_mounted_writer("declare interaction dimension")
        if not isinstance(name, str) or not name:
            raise WidgetError("widget.interaction: dimension name must be non-empty")
        if isinstance(values, (str, bytes)) or any(
            not isinstance(value, str) or not value for value in values
        ):
            raise WidgetError(
                f"widget.interaction: dimension {name!r} has invalid values "
                "(AVUI-WID-004)"
            )
        declared = tuple(values)
        if not declared:
            raise WidgetError(
                f"widget.interaction: dimension {name!r} declares no values "
                "(AVUI-WID-004)"
            )
        if len(set(declared)) != len(declared):
            raise WidgetError(
                f"widget.interaction: dimension {name!r} has duplicate values "
                "(AVUI-WID-004)"
            )
        if initial not in declared:
            raise WidgetError(
                f"widget.interaction: initial value {initial!r} of dimension "
                f"{name!r} is outside the declared set (AVUI-WID-004)"
            )
        if name in self._interactions:
            raise WidgetError(
                f"widget.interaction: dimension {name!r} already declared "
                "(AVUI-WID-004)"
            )
        self._interactions[name] = (declared, initial)

    def set_interaction(self, dimension: str, value: str) -> bool:
        entry = self._interactions.get(dimension)
        if entry is None:
            raise WidgetError(
                f"widget.interaction: undeclared dimension {dimension!r} (AVUI-WID-004)"
            )
        values, current = entry
        if value not in values:
            raise WidgetError(
                f"widget.interaction: value {value!r} outside the declared set "
                f"of dimension {dimension!r} (AVUI-WID-004)"
            )
        if value == current:
            return False
        self._interactions[dimension] = (values, value)
        self._invalidate_style()
        return True

    def interaction(self, dimension: str) -> str | None:
        entry = self._interactions.get(dimension)
        return None if entry is None else entry[1]

    @property
    def interaction_dimensions(self) -> dict[str, tuple[tuple[str, ...], str]]:
        return dict(self._interactions)

    def add_child(self, child: Widget) -> Widget:
        if not isinstance(child, Widget):
            raise self._public_argument_failure(
                "add_child", "child", "widget child must be a Widget"
            )
        if (
            self._lifecycle is not Lifecycle.UNMOUNTED
            or child._lifecycle is not Lifecycle.UNMOUNTED
        ):
            raise WidgetError(
                "widget.tree: add_child applies only to unmounted subtrees; "
                "use WidgetTree.mount for mounted trees (AVUI-REN-009)"
            )
        if child._parent is not None:
            raise WidgetError(
                f"widget.tree: child {child.identifier!r} already has a parent "
                "(exactly one parent, AVUI-WID-001)"
            )
        ancestor: Widget | None = self
        while ancestor is not None:
            if ancestor is child:
                raise WidgetError(f"widget.tree: cycle through {child.identifier!r}")
            ancestor = ancestor._parent
        child._parent = self
        self._children.append(child)
        self.on_children_changed()
        return child

    def structural_path(self) -> str:
        chain: list[Widget] = []
        current: Widget | None = self
        while current is not None:
            chain.append(current)
            current = current._parent
        path = ""
        for widget in reversed(chain):
            if widget._parent is None:
                path += widget.identifier
            else:
                path += f"/child[{widget._parent._children.index(widget)}]"
        return path

    @property
    def address(self) -> str:
        if self._tree is not None:
            return self._tree.widget_address(self)
        return "avui://app/avui/view/main/widget/" + quote(
            self._identifier, safe="-._~"
        )

    def measure(self, available: Size) -> Size:
        return self._measure_layout(LayoutContext(), available)

    def arrange(self, final_rect: Rect) -> None:
        self._arrange_layout(LayoutContext(), final_rect)

    def layout_node(self) -> LayoutNode:
        return self._layout_adapter

    def _measure_layout(self, context: LayoutContext, available: Size) -> Size:
        if not isinstance(context, LayoutContext) or not isinstance(available, Size):
            raise self._public_argument_failure(
                "measure",
                "context/available",
                "widget measure requires LayoutContext and Size",
            )
        intrinsic = self.on_measure(context, available)
        if not isinstance(intrinsic, Size):
            raise WidgetError(
                "Widget.on_measure must return a Size",
                code="runtime.widget_measure_result_invalid",
                context={
                    "widget_id": self._identifier,
                    "actual_type": type(intrinsic).__name__,
                },
                address=self.address,
                source="avui.Widget.on_measure",
                remediation="Return an avui.core.Size from the widget measure hook.",
            )
        self._measured = Size(
            min(
                max(intrinsic.width, self._min_size.width),
                self._max_size.width,
                available.width,
            ),
            min(
                max(intrinsic.height, self._min_size.height),
                self._max_size.height,
                available.height,
            ),
        )
        return self._measured

    def _arrange_layout(self, context: LayoutContext, frame: Rect) -> None:
        if not isinstance(context, LayoutContext) or not isinstance(frame, Rect):
            raise self._public_argument_failure(
                "arrange",
                "context/frame",
                "widget arrange requires LayoutContext and Rect",
            )
        self._frame = frame
        resolved = resolve_box(frame, self._box)
        self._content = resolved.content
        self._collapsed = resolved.collapsed
        self._collapse_presentation = resolved.presentation
        self.on_arrange(context, self._content)

    def set_box_model(self, box: BoxModel) -> bool:
        if not isinstance(box, BoxModel):
            raise self._public_argument_failure(
                "set_box_model", "box", "widget box model must be a BoxModel"
            )
        if box == self._box:
            return False
        self._box = box
        self.mark_invalidated(InvalidationClass.ARRANGE)
        return True

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return Size()

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        return None

    def paint(self, painter: Painter) -> None:
        if not isinstance(painter, Painter):
            raise self._public_argument_failure(
                "paint", "painter", "widget paint requires a Painter"
            )
        if self._visibility is not Visibility.VISIBLE:
            return
        box = resolve_box(self._frame, self._box)
        bounded = painter.sub_painter(box.bordered)
        if self._collapsed:
            if self._collapse_presentation is CollapsePresentation.DOT:
                bounded.write_text(box.bordered.origin, "·", Style())
            painter.absorb_dropped(bounded.dropped_writes)
            return
        self_surface = bounded.sub_painter(self._content)
        self.on_paint(self_surface)
        bounded.absorb_dropped(self_surface.dropped_writes)
        if self._clips_children:
            children = bounded.sub_painter(self._content)
            self.paint_children(children)
            bounded.absorb_dropped(children.dropped_writes)
        else:
            self.paint_children(bounded)
        painter.absorb_dropped(bounded.dropped_writes)

    def on_paint(self, painter: Painter) -> None:
        return None

    def paint_children(self, painter: Painter) -> None:
        for child in self._children:
            child.paint(painter)

    def cursor_request(self) -> Cursor | None:
        if self._tree is None:
            return None
        focused = self._tree.focused_widget
        if focused is None or not focused._within_subtree(self):
            return None
        return focused.on_cursor_request()

    def on_cursor_request(self) -> Cursor | None:
        return None

    def _within_subtree(self, root: Widget) -> bool:
        current: Widget | None = self
        while current is not None:
            if current is root:
                return True
            current = current._parent
        return False

    @property
    def style_parts(self) -> Sequence[str]:
        return ()

    def set_instance_style(self, style: Style) -> bool:
        if not isinstance(style, Style):
            raise self._public_argument_failure(
                "set_instance_style",
                "style",
                "widget instance style must be a Style",
            )
        if style == self._instance_style:
            return False
        self._instance_style = style
        self._invalidate_style()
        return True

    def clear_instance_style(self) -> bool:
        if self._instance_style is None:
            return False
        self._instance_style = None
        self._invalidate_style()
        return True

    def theme_scope(self) -> CompiledTheme | None:
        """The widget's own scope choice, registered or pending (STY-012)."""
        return self._theme_scope

    def set_theme_scope(self, theme: CompiledTheme | None) -> bool:
        """Pin this widget's subtree to an alternate theme (AVUI-STY-012).

        Writer-only while mounted (asserted like every mounted mutation);
        unmounted widgets record the choice and register at mount. The
        subtree re-resolves from the scoped theme until the scope is
        released with None.
        """
        # Function-local: importing avui.style at module level would pull the
        # backend family into every bare `import avui` (backend-inert top
        # level, test_public_testing).
        from avui.style import CompiledTheme

        if theme is not None and not isinstance(theme, CompiledTheme):
            raise self._public_argument_failure(
                "set_theme_scope",
                "theme",
                "widget theme scope must be a CompiledTheme or None",
            )
        tree = self._tree
        engine = tree.style_engine if tree is not None else None
        if engine is None:
            if theme is self._theme_scope:
                return False
            self._theme_scope = theme
            return True
        self._assert_mounted_writer("set theme scope")
        if theme is self._theme_scope and engine.theme_scope(self) is theme:
            return False
        self._theme_scope = theme
        engine.set_theme_scope(self, theme)
        self.mark_invalidated(InvalidationClass.STYLE)
        return True

    def _set_stale_projection(self, stale: bool) -> bool:
        if type(stale) is not bool:
            raise self._public_argument_failure(
                "_set_stale_projection",
                "stale",
                "stale projection must be a boolean",
            )
        if stale == self._stale:
            return False
        self._stale = stale
        self._invalidate_style()
        return True

    def resolved_style(self) -> Style:
        if self._tree is None or self._tree.style_engine is None:
            return Style()
        return self._tree.style_engine.resolve(self)

    def resolved_part_style(self, part: str) -> Style:
        if not isinstance(part, str):
            raise self._public_argument_failure(
                "resolved_part_style", "part", "style part must be a string"
            )
        if self._tree is None or self._tree.style_engine is None:
            return self.resolved_style()
        return self._tree.style_engine.resolve_part(self, part)

    def _invalidate_style(self) -> None:
        if self._tree is not None and self._tree.style_engine is not None:
            self._tree.style_engine.invalidate_state(self)
        self.mark_invalidated(InvalidationClass.STYLE)

    def mark_invalidated(self, invalidation: InvalidationClass) -> None:
        if not isinstance(invalidation, InvalidationClass):
            raise self._public_argument_failure(
                "mark_invalidated",
                "invalidation",
                "widget invalidation must be an InvalidationClass",
            )
        self._assert_mounted_writer("invalidate mounted state")
        if self._tree is not None:
            self._tree.mark_invalidated(self, invalidation)

    def mark_content_paint_invalidated(self) -> None:
        if self._tree is not None:
            self._tree.mark_paint_invalidated(self, self._content)

    def declare_persistence_field(self, field: PersistenceField) -> None:
        self._assert_mounted_writer("declare persistence field")
        if not isinstance(field, PersistenceField):
            raise self._public_argument_failure(
                "declare_persistence_field",
                "field",
                "persistence declaration must be a PersistenceField",
            )
        if any(existing.key == field.key for existing in self._persistence_fields):
            raise WidgetError(
                f"widget.persistence: duplicate field key {field.key!r} (AVUI-WID-006)"
            )
        self._persistence_fields.append(field)

    def capture_persistence_field(self, key: str) -> JsonValue:
        if not isinstance(key, str):
            raise self._public_argument_failure(
                "capture_persistence_field",
                "key",
                "persistence field key must be a string",
            )
        if not any(field.key == key for field in self._persistence_fields):
            raise WidgetError(f"widget.persistence: undeclared field {key!r}")
        property = self._properties.find(key)
        if property is None:
            raise WidgetError(
                f"widget.persistence: field {key!r} has no capture adapter"
            )
        return property.value_json()

    def restore_persistence_field(self, key: str, value: JsonValue) -> None:
        if not isinstance(key, str):
            raise self._public_argument_failure(
                "restore_persistence_field",
                "key",
                "persistence field key must be a string",
            )
        if not any(field.key == key for field in self._persistence_fields):
            raise WidgetError(f"widget.persistence: undeclared field {key!r}")
        property = self._properties.find(key)
        if property is None:
            raise WidgetError(
                f"widget.persistence: field {key!r} has no restore adapter"
            )
        if property.assign_json(value) is PropertyAssignStatus.REJECTED:
            raise WidgetError(f"widget.persistence: restore rejected field {key!r}")

    def inspect(self) -> dict[str, Any]:
        return {
            "id": self._identifier,
            "type": self._type_name,
            "id_provenance": self._id_provenance.value,
            "tags": [
                {"tag": assignment.tag.text, "provenance": assignment.provenance.value}
                for assignment in self._tags
            ],
            "derived_tags": [
                {
                    "tag": entry.tag.text,
                    "provenance": entry.provenance.value,
                    "dependencies": list(entry.dependencies),
                    "active": entry.active,
                    "evaluations": entry.evaluations,
                    "failures": entry.failures,
                    "last_error": entry.last_error,
                }
                for entry in self._derived_tags
            ],
            "lifecycle": self._lifecycle.value,
            "visibility": self._visibility.value,
            "enablement": self._enablement.value,
            "availability": self._availability.value,
            "interaction": {
                name: current for name, (_values, current) in self._interactions.items()
            },
            "focusable": self._focusable,
            "tab_index": self._tab_index,
            "clips_children": self._clips_children,
            "mounted": self.mounted,
            "stale": self._stale,
            "too_small": self._collapsed,
            "frame": {
                "x": self._frame.origin.x,
                "y": self._frame.origin.y,
                "width": self._frame.size.width,
                "height": self._frame.size.height,
            },
            "content": {
                "x": self._content.origin.x,
                "y": self._content.origin.y,
                "width": self._content.size.width,
                "height": self._content.size.height,
            },
            "measured": {
                "width": self._measured.width,
                "height": self._measured.height,
            },
            "style_role": self._style_role,
            "style_parts": list(self.style_parts),
            "resolved_style": style_to_json(self.resolved_style()),
            "persistence_fields": [
                {
                    "key": item.key,
                    "type": item.type,
                    "default": deepcopy(item.default),
                    "sensitivity": item.sensitivity.value,
                    "migration": item.migration,
                }
                for item in self._persistence_fields
            ],
            "structural_path": self.structural_path(),
            "address": self.address,
        }

    def emit_event(self, type: str, payload: JsonValue = None) -> bool:
        if not isinstance(type, str) or not type:
            raise self._public_argument_failure(
                "emit_event", "type", "widget event type must be non-empty"
            )
        if self._tree is None or not self.mounted:
            self._dropped_events += 1
            return False
        emitted = self._tree.emit_widget_event(self, type, deepcopy(payload))
        if not emitted:
            self._dropped_events += 1
        return emitted

    def _ensure_created(self) -> None:
        if self._creation_started:
            return
        self._creation_started = True
        self.on_create()
        self._created = True

    def _dispose_inert(self) -> bool:
        """Dispose an unmounted factory result that never reached a tree."""

        if self._lifecycle is Lifecycle.DISPOSED:
            return False
        if self._tree is not None or self._lifecycle is not Lifecycle.UNMOUNTED:
            raise WidgetError(
                f"widget.dispose-inert: widget {self.identifier!r} is owned by a tree"
            )
        self._lifecycle = Lifecycle.DISPOSING
        try:
            self.on_dispose()
        finally:
            self._lifecycle = Lifecycle.DISPOSED
            self._parent = None
            for child in self._children:
                if child._parent is self:
                    child._parent = None
            self._children.clear()
        return True

    def _run_hook(self, kind: str) -> None:
        if kind == "unmount":
            if self._lifecycle is Lifecycle.DISPOSING:
                try:
                    self.on_unmount()
                finally:
                    if self._scope is not None:
                        self._scope.cancel()
            else:
                self._dropped_hooks += 1
            return
        if self._lifecycle is not Lifecycle.MOUNTED:
            return
        hooks = {
            "mount": self.on_mount,
            "ready": self.on_ready,
            "show": self.on_show,
            "hide": self.on_hide,
            "suspend": self.on_suspend,
            "resume": self.on_resume,
        }
        hooks[kind]()

    def on_create(self) -> None:
        return None

    def on_mount(self) -> None:
        return None

    def on_ready(self) -> None:
        return None

    def on_show(self) -> None:
        return None

    def on_hide(self) -> None:
        return None

    def on_suspend(self) -> None:
        return None

    def on_resume(self) -> None:
        return None

    def on_unmount(self) -> None:
        return None

    def on_dispose(self) -> None:
        return None

    def on_reduced_motion_changed(self, enabled: bool) -> None:
        del enabled

    def on_children_changed(self) -> None:
        return None
