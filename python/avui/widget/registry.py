"""Typed stable-name widget registry (AVUI-WID-002/032/035)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
import json
from types import MappingProxyType
from typing import Any, TypeVar

from avui.core import PersistenceField, Sensitivity, WidgetPersistedField
from avui.core.persistence import normalize_persistence_type

from .widget import Widget, WidgetConfig

MAX_REGISTRATION_TEXT = 256
MAX_CAPABILITY_DECLARATIONS = 64
MAX_SLOT_NAME = 128
MAX_PERSISTED_FIELDS = 64

WidgetFactory = Callable[[], Widget]
ConfiguredWidgetFactory = Callable[[WidgetConfig], Widget]
WidgetStateMigration = Callable[[Mapping[str, object]], Mapping[str, object]]
W = TypeVar("W", bound=Widget)


def valid_widget_name(name: str) -> bool:
    if not isinstance(name, str):
        return False
    if (
        not name
        or len(name) > MAX_REGISTRATION_TEXT
        or name.startswith("-")
        or name.endswith("-")
        or "--" in name
    ):
        return False
    return all("a" <= character <= "z" or character.isascii() and character.isdigit() or character == "-" for character in name)


def registered_type_spelling(name: str) -> str:
    if not isinstance(name, str):
        raise TypeError("registered widget name must be a string")
    return name[:1].upper() + name[1:]


def _valid_type_name(name: str) -> bool:
    return (
        bool(name)
        and len(name) <= MAX_REGISTRATION_TEXT
        and "A" <= name[0] <= "Z"
        and all(character.isascii() and (character.isalnum() or character == "-") for character in name)
    )


def _valid_capability_name(name: str) -> bool:
    return (
        bool(name)
        and len(name) <= MAX_REGISTRATION_TEXT
        and "a" <= name[0] <= "z"
        and all(
            character.isascii()
            and (character.islower() or character.isdigit() or character in "._-" )
            for character in name
        )
    )


def _valid_slot_name(name: str) -> bool:
    return (
        bool(name)
        and len(name) <= MAX_SLOT_NAME
        and name[0].isascii()
        and name[0].isalpha()
        and all(
            character.isascii()
            and (character.isalnum() or character in "._-/")
            for character in name
        )
    )


@dataclass(frozen=True, slots=True)
class WidgetRegistration:
    name: str
    config_schema: str
    origin: str
    type_name: str = ""
    config_schema_document: Mapping[str, Any] | None = None
    state_version: int = 0
    capabilities: Mapping[str, str] = field(default_factory=dict)
    child_container: bool = False
    focusable: bool = False
    slots: Sequence[str] = field(default_factory=tuple)
    factory: WidgetFactory | None = None
    configured_factory: ConfiguredWidgetFactory | None = None
    override_existing: bool = False
    # Persisted-state metadata (ADR-0004, §6.5.1 item 7): registration-declared
    # field entries and the version-to-version migration chain. State version 0
    # declares "no persisted state" and forbids both.
    persisted_fields: Sequence[WidgetPersistedField] = ()
    minimum_state_version: int = 1
    state_migrations: Mapping[int, WidgetStateMigration] = field(
        default_factory=dict
    )

    def __post_init__(self) -> None:
        for name in ("name", "config_schema", "origin", "type_name"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"widget registration {name} must be a string")
        if type(self.state_version) is not int or not 0 <= self.state_version < 2**32:
            raise ValueError("widget registration state version must be uint32")
        if type(self.minimum_state_version) is not int or not 0 <= (
            self.minimum_state_version
        ) < 2**32:
            raise ValueError(
                "widget registration minimum state version must be uint32"
            )
        if isinstance(self.persisted_fields, (str, bytes)) or not isinstance(
            self.persisted_fields, Sequence
        ):
            raise TypeError(
                "widget persisted fields must be a sequence of field entries"
            )
        fields = tuple(
            _coerce_persisted_field(raw, self.name) for raw in self.persisted_fields
        )
        if not isinstance(self.state_migrations, Mapping):
            raise TypeError("widget state migrations must be a mapping")
        migrations: dict[int, WidgetStateMigration] = {}
        for version, migrator in self.state_migrations.items():
            if type(version) is not int or not 0 <= version < 2**32:
                raise ValueError("widget state migration version must be uint32")
            if not callable(migrator):
                raise TypeError("widget state migration must be callable")
            migrations[version] = migrator
        if not isinstance(self.capabilities, Mapping) or any(
            not isinstance(name, str) or not isinstance(value, str)
            for name, value in self.capabilities.items()
        ):
            raise TypeError("widget capabilities must map strings to strings")
        if isinstance(self.slots, (str, bytes)) or any(
            not isinstance(slot, str) for slot in self.slots
        ):
            raise TypeError("widget slots must be a sequence of strings")
        if type(self.child_container) is not bool or type(self.focusable) is not bool:
            raise TypeError("widget registration structural flags must be booleans")
        if type(self.override_existing) is not bool:
            raise TypeError("widget registration override flag must be a boolean")
        for name, factory_value in (
            ("factory", self.factory),
            ("configured_factory", self.configured_factory),
        ):
            if factory_value is not None and not callable(factory_value):
                raise TypeError(f"widget registration {name} must be callable or None")
        document: Mapping[str, Any] | None = None
        if self.config_schema_document is not None:
            if not isinstance(self.config_schema_document, Mapping):
                raise TypeError("widget config schema document must be a mapping or None")
            copied = deepcopy(dict(self.config_schema_document))
            try:
                json.dumps(copied, allow_nan=False, sort_keys=True)
            except (TypeError, ValueError) as error:
                raise ValueError(
                    "widget config schema document must be finite JSON"
                ) from error
            document = MappingProxyType(copied)
        object.__setattr__(
            self, "capabilities", MappingProxyType(dict(self.capabilities))
        )
        object.__setattr__(self, "slots", tuple(sorted(set(self.slots))))
        object.__setattr__(self, "config_schema_document", document)
        object.__setattr__(self, "persisted_fields", fields)
        object.__setattr__(
            self, "state_migrations", MappingProxyType(migrations)
        )


def _coerce_persisted_field(
    raw: WidgetPersistedField | Mapping[str, Any], name: str
) -> WidgetPersistedField:
    if isinstance(raw, WidgetPersistedField):
        return raw
    if not isinstance(raw, Mapping):
        raise TypeError(
            f"widget {name!r} persisted field entry must be a mapping or "
            "WidgetPersistedField"
        )
    for member in ("key", "type", "default"):
        if member not in raw:
            raise ValueError(
                f"widget {name!r} persisted field entry requires {member!r}"
            )
    try:
        type_spelling = normalize_persistence_type(raw["type"])
    except (TypeError, ValueError) as error:
        raise ValueError(
            f"widget {name!r} persisted field type is invalid: {error}"
        ) from error
    sensitivity = raw.get("sensitivity", "public")
    if isinstance(sensitivity, Sensitivity):
        selected = sensitivity
    elif isinstance(sensitivity, str):
        try:
            selected = Sensitivity(sensitivity)
        except ValueError as error:
            raise ValueError(
                f"widget {name!r} persisted field sensitivity must be public, "
                "internal, sensitive, or secret"
            ) from error
    else:
        raise TypeError(
            f"widget {name!r} persisted field sensitivity must be a string"
        )
    phase = raw.get("phase", "mounted")
    try:
        return WidgetPersistedField(
            raw["key"], type_spelling, raw["default"], selected, phase
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"widget {name!r} persisted field is invalid: {error}") from error


@dataclass(frozen=True, slots=True)
class RegistrationResult:
    ok: bool = False
    diagnostic: str = ""


def _invalid_capability_declaration(
    capabilities: Mapping[str, str],
) -> str | None:
    if len(capabilities) > MAX_CAPABILITY_DECLARATIONS:
        return (
            f"declares more than {MAX_CAPABILITY_DECLARATIONS} capability entries"
        )
    for name, requirement in capabilities.items():
        if not _valid_capability_name(name):
            return f"has invalid capability name {name!r}"
        if not name.endswith("_fallback"):
            if requirement not in {"required", "preferred"}:
                return (
                    f"capability {name!r} must be marked 'required' or 'preferred'"
                )
            continue
        primary = name.removesuffix("_fallback")
        if capabilities.get(primary) != "preferred":
            return (
                f"fallback {name!r} requires a matching preferred capability "
                f"{primary!r}"
            )
        if not _valid_capability_name(requirement):
            return f"fallback {name!r} must name a stable degraded renderer"
    return None


def _validate(registration: WidgetRegistration) -> RegistrationResult:
    if not valid_widget_name(registration.name):
        return RegistrationResult(
            False,
            f"widget.registry.name: {registration.name!r} is not a valid widget "
            "type name (lowercase hyphenated, e.g. 'text-input') (AVUI-WID-002)",
        )
    if registration.factory is None and registration.configured_factory is None:
        return RegistrationResult(
            False,
            f"widget.registry.factory: {registration.name!r} registers no factory "
            "(AVUI-WID-002)",
        )
    if not _valid_type_name(registration.type_name):
        return RegistrationResult(
            False,
            f"widget.registry.type-name: {registration.name!r} has invalid "
            f"registered type spelling {registration.type_name!r}",
        )
    if not registration.config_schema or len(registration.config_schema) > MAX_REGISTRATION_TEXT:
        return RegistrationResult(
            False,
            f"widget.registry.config-schema: {registration.name!r} must declare "
            "a bounded config-schema id",
        )
    if not registration.origin or len(registration.origin) > MAX_REGISTRATION_TEXT:
        return RegistrationResult(
            False,
            f"widget.registry.origin: {registration.name!r} must declare a "
            "bounded registration origin",
        )
    invalid_capability = _invalid_capability_declaration(registration.capabilities)
    if invalid_capability is not None:
        return RegistrationResult(
            False,
            f"widget.registry.capabilities: {registration.name!r} "
            f"{invalid_capability}",
        )
    for slot in registration.slots:
        if not _valid_slot_name(slot):
            return RegistrationResult(
                False,
                f"widget.registry.slot: {registration.name!r} declares invalid "
                f"slot name {slot!r}",
            )
    document = registration.config_schema_document
    if document is not None and document.get("$id") != registration.config_schema:
        return RegistrationResult(
            False,
            f"widget.registry.config-schema: {registration.name!r} document $id "
            f"must equal registered id {registration.config_schema!r}",
        )
    if registration.state_version == 0:
        if registration.persisted_fields or registration.state_migrations:
            return RegistrationResult(
                False,
                f"widget.registry.state: {registration.name!r} declares state "
                "version 0 (no persisted state) and cannot declare persisted "
                "fields or migrations (AVUI-WID-033)",
            )
        return RegistrationResult(True)
    if not registration.persisted_fields and not registration.state_migrations:
        # Persisted-state metadata is opt-in (ADR-0004 §3): a registration
        # with neither declared fields nor migrations keeps its historical
        # meaning and is not held to the widget-state chain contract.
        return RegistrationResult(True)
    if registration.minimum_state_version > registration.state_version:
        return RegistrationResult(
            False,
            f"widget.registry.state: {registration.name!r} minimum state "
            f"version {registration.minimum_state_version} exceeds current "
            f"state version {registration.state_version} (AVUI-WID-033)",
        )
    if len(registration.persisted_fields) > MAX_PERSISTED_FIELDS:
        return RegistrationResult(
            False,
            f"widget.registry.state: {registration.name!r} declares more than "
            f"{MAX_PERSISTED_FIELDS} persisted fields",
        )
    keys = [item.key for item in registration.persisted_fields]
    if len(set(keys)) != len(keys):
        return RegistrationResult(
            False,
            f"widget.registry.state: {registration.name!r} declares a "
            "duplicate persisted field key",
        )
    from avui.persistence.capture import validate_declared_value

    for item in registration.persisted_fields:
        declaration = PersistenceField(
            item.key, item.type, item.default, item.sensitivity
        )
        try:
            validate_declared_value(declaration, declaration.default)
        except Exception:
            return RegistrationResult(
                False,
                f"widget.registry.state: {registration.name!r} persisted field "
                f"{item.key!r} has an invalid default for type {item.type!r}",
            )
    required = set(range(registration.minimum_state_version, registration.state_version))
    declared = set(registration.state_migrations)
    missing = sorted(required - declared)
    if missing:
        return RegistrationResult(
            False,
            f"widget.registry.state: {registration.name!r} migration chain has "
            f"no step from version {missing[0]} to {missing[0] + 1} "
            "(AVUI-WID-033)",
        )
    extra = sorted(declared - required)
    if extra:
        return RegistrationResult(
            False,
            f"widget.registry.state: {registration.name!r} migration chain "
            f"declares a step outside the supported range "
            f"{registration.minimum_state_version}..{registration.state_version}",
        )
    return RegistrationResult(True)


class WidgetRegistry:
    """Deterministic registry; unknown names never trigger imports."""

    def __init__(self) -> None:
        self._by_name: dict[str, WidgetRegistration] = {}
        self._by_type_name: dict[str, WidgetRegistration] = {}

    def add(self, registration: WidgetRegistration) -> RegistrationResult:
        if not isinstance(registration, WidgetRegistration):
            raise TypeError("widget registry add requires a WidgetRegistration")
        normalized = (
            registration
            if registration.type_name
            else replace(
                registration,
                type_name=registered_type_spelling(registration.name),
            )
        )
        validation = _validate(normalized)
        if not validation.ok:
            return validation
        existing = self._by_name.get(normalized.name)
        if existing is not None:
            both = (
                f"existing origin {existing.origin!r}, incoming origin "
                f"{normalized.origin!r}"
            )
            if not normalized.override_existing:
                return RegistrationResult(
                    False,
                    f"widget.registry.duplicate: {normalized.name!r} is already "
                    f"registered ({both})",
                )
            self._by_name[normalized.name] = normalized
            self._by_type_name[normalized.type_name] = normalized
            return RegistrationResult(
                True,
                f"widget.registry.override: {normalized.name!r} registration "
                f"replaced ({both})",
            )
        self._by_name[normalized.name] = normalized
        self._by_type_name[normalized.type_name] = normalized
        return RegistrationResult(True)

    def lookup(self, name: str) -> WidgetRegistration | None:
        if not isinstance(name, str):
            raise TypeError("widget registry lookup name must be a string")
        return self._by_name.get(name)

    def lookup_by_type_name(self, spelling: str) -> WidgetRegistration | None:
        """Return the registration owning a tag/type-registry spelling."""

        if not isinstance(spelling, str):
            raise TypeError("widget registry type-name lookup must be a string")
        return self._by_type_name.get(spelling)

    def is_registered(self, name: str) -> bool:
        return self.lookup(name) is not None

    def create(
        self, name: str, config: WidgetConfig | None = None
    ) -> Widget | None:
        registration = self.lookup(name)
        if registration is None:
            return None
        factory = registration.factory
        configured_factory = registration.configured_factory
        widget: Widget
        if config is None and factory is not None:
            widget = factory()
        elif configured_factory is not None:
            selected = config or WidgetConfig(
                f"{name}-prototype", type_name=registration.type_name
            )
            if selected.type_name == "Widget":
                selected = replace(selected, type_name=registration.type_name)
            widget = configured_factory(selected)
        elif factory is not None:
            widget = factory()
        else:  # Validation prevents this; retained as a total runtime guard.
            raise RuntimeError("registered widget has no factory")
        if not isinstance(widget, Widget):
            raise TypeError(
                f"widget factory for {name!r} returned {type(widget).__name__}, "
                "not Widget"
            )
        return widget

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._by_name))

    def __len__(self) -> int:
        return len(self._by_name)


_DEFAULT_WIDGET_REGISTRY = WidgetRegistry()


def default_widget_registry() -> WidgetRegistry:
    return _DEFAULT_WIDGET_REGISTRY


def register_widget(
    widget_type: type[W],
    registration: WidgetRegistration,
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    """Register a WidgetConfig-constructible class without importing by name."""

    if not isinstance(widget_type, type) or not issubclass(widget_type, Widget):
        raise TypeError("registered widget type must derive from Widget")
    if not isinstance(registration, WidgetRegistration):
        raise TypeError("register_widget requires a WidgetRegistration")
    selected = registration
    if registration.factory is None and registration.configured_factory is None:
        selected = replace(
            registration,
            configured_factory=lambda config: widget_type(config),
        )
    target = registry if registry is not None else _DEFAULT_WIDGET_REGISTRY
    return target.add(selected)


def register(
    name: str,
    *,
    config_schema: str,
    state_version: int,
    capabilities: Mapping[str, str] | None = None,
    origin: str = "app",
    type_name: str = "",
    config_schema_document: Mapping[str, Any] | None = None,
    child_container: bool = False,
    focusable: bool = False,
    slots: Sequence[str] = (),
    persisted_fields: Sequence[WidgetPersistedField | Mapping[str, Any]] = (),
    minimum_state_version: int = 1,
    state_migrations: Mapping[int, WidgetStateMigration] | None = None,
    override_existing: bool = False,
    registry: WidgetRegistry | None = None,
) -> Callable[[type[W]], type[W]]:
    """The §6.5.2 Python decorator shape for custom widgets."""

    def decorate(widget_type: type[W]) -> type[W]:
        coerced_fields = tuple(
            _coerce_persisted_field(item, name) for item in persisted_fields
        )
        result = register_widget(
            widget_type,
            WidgetRegistration(
                name=name,
                config_schema=config_schema,
                origin=origin,
                type_name=type_name,
                config_schema_document=config_schema_document,
                state_version=state_version,
                capabilities=capabilities or {},
                child_container=child_container,
                focusable=focusable,
                slots=slots,
                persisted_fields=coerced_fields,
                minimum_state_version=minimum_state_version,
                state_migrations=state_migrations or {},
                override_existing=override_existing,
            ),
            registry,
        )
        if not result.ok:
            raise ValueError(result.diagnostic)
        return widget_type

    return decorate
