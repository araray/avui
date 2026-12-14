"""Application-owned View lifecycle registry (AVUI-RUN-027/028/043, DOM-010/011, RUN-047)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
from enum import Enum
import json
import math

from avui.core import Address, Availability, address_to_string
from avui.errors import ErrorScope, LifecycleError

from .clock import Clock
from .event import Event, EventEmitter, EventPhase
from .scheduler import Scheduler
from .scope import Scope, ScopeCleanupError, ScopeKind


class ViewLifecycleMode(str, Enum):
    IN_PROCESS = "in-process"
    ISOLATION_WARMTH = "isolation-warmth"


class ViewState(str, Enum):
    ACTIVE = "ACTIVE"
    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"
    INACTIVE = "INACTIVE"
    WIP = "WIP"
    TERMINATED = "TERMINATED"


class ViewRegistryError(LifecycleError):
    pass


class ViewModeError(ViewRegistryError):
    default_code = "runtime.view_mode_error"
    default_scope = ErrorScope.VIEW
    default_remediation = "Register the named mode or activate a registered one."


class ViewLifecycleError(LifecycleError):
    """Typed illegal View lifecycle edge."""

    def __init__(
        self,
        view_id: str,
        current_state: ViewState,
        target_state: ViewState,
        mode: ViewLifecycleMode,
    ) -> None:
        super().__init__(
            f"avui view lifecycle error: view {view_id!r} in state "
            f"{current_state.value} cannot transition to {target_state.value} "
            f"in {mode.value} mode"
        )
        self.view_id = view_id
        self.current_state = current_state
        self.target_state = target_state
        self.mode = mode


@dataclass(frozen=True, slots=True)
class ViewTransition:
    from_state: ViewState
    to_state: ViewState
    reason: str
    sequence: int
    ts_ms: int


@dataclass(slots=True)
class _ViewEntry:
    identifier: str
    state: ViewState = ViewState.INACTIVE
    availability: Availability = Availability.AVAILABLE
    stale: bool = False
    retained_state: dict[str, object] = field(default_factory=dict)
    history: list[ViewTransition] = field(default_factory=list)
    wip_reason: str = ""
    wip_deadline_ms: int | None = None
    wip_timer: int = 0
    in_process_wip: bool = False
    scope: Scope | None = None


ViewEventObserver = Callable[[Event], None]
FullDamageSink = Callable[[], None]
FocusSuspender = Callable[[], object]
FocusRestorer = Callable[[object], None]


class ViewRegistry:
    """Own one presentation scope's View identities and lifecycle state."""

    DEFAULT_WIP_TIMEOUT_MS = 60_000
    MAX_WIP_TIMEOUT_MS = 86_400_000
    MAX_RETAINED_STATE_BYTES = 1024 * 1024
    MAX_TRANSITION_HISTORY = 128
    MAX_EVENT_HISTORY = 256
    MAX_RETAINED_DEPTH = 64
    MAX_RETAINED_NODES = 100_000
    MAX_MODES = 16
    MAX_VIEWS_PER_MODE = 32
    MAX_MODE_NAME_BYTES = 128

    def __init__(
        self,
        app_id: str,
        scheduler: Scheduler,
        clock: Clock,
        sequence_source: Callable[[], int],
        parent_scope: Scope | None = None,
    ) -> None:
        if not isinstance(app_id, str) or not app_id:
            raise ViewRegistryError("view registry requires an application ID")
        if not isinstance(scheduler, Scheduler):
            raise TypeError("view registry requires a Scheduler")
        if not callable(sequence_source):
            raise TypeError("view registry sequence source must be callable")
        if parent_scope is not None and not isinstance(parent_scope, Scope):
            raise TypeError("view registry parent scope must be a Scope or None")
        self._owned_scope = Scope(ScopeKind.APPLICATION, "view-registry")
        self._parent_scope = parent_scope or self._owned_scope
        if self._parent_scope.torn_down or self._parent_scope.cancel_requested:
            raise ViewRegistryError(
                "view registry requires a live presentation parent scope"
            )
        self._app_id = app_id
        self._scheduler = scheduler
        self._emitter = EventEmitter(sequence_source, clock, "runtime:view")
        self._mode = ViewLifecycleMode.IN_PROCESS
        self._wip_timeout_ms = self.DEFAULT_WIP_TIMEOUT_MS
        self._views: dict[str, _ViewEntry] = {}
        self._active_view: str | None = None
        self._pending_removals: list[str] = []
        self._observers: list[tuple[int, ViewEventObserver]] = []
        self._next_event_observer_id = 1
        self._full_damage_sink: FullDamageSink | None = None
        self._event_history: deque[Event] = deque()
        self._observer_failures = 0
        self._event_history_dropped = 0
        self._modes: dict[str, tuple[str, ...]] = {}
        self._mode_defaults: dict[str, str] = {}
        self._active_mode: str | None = None
        self._mode_overflow = 0
        self._focus_suspend: FocusSuspender | None = None
        self._focus_restore: FocusRestorer | None = None

    @property
    def mode(self) -> ViewLifecycleMode:
        return self._mode

    def set_mode(self, mode: ViewLifecycleMode) -> None:
        if not isinstance(mode, ViewLifecycleMode):
            raise TypeError("view lifecycle mode must be a ViewLifecycleMode")
        if self._views:
            raise ViewRegistryError(
                "view registry mode is fixed after the first View is registered"
            )
        self._mode = mode

    @property
    def wip_timeout_ms(self) -> int:
        return self._wip_timeout_ms

    def set_wip_timeout_ms(self, timeout_ms: int) -> None:
        if (
            type(timeout_ms) is not int
            or not 1 <= timeout_ms <= self.MAX_WIP_TIMEOUT_MS
        ):
            raise ValueError("view WIP timeout must be in [1, 86400000] milliseconds")
        self._wip_timeout_ms = timeout_ms

    def set_full_damage_sink(self, sink: FullDamageSink | None) -> None:
        if sink is not None and not callable(sink):
            raise TypeError("full-damage sink must be callable or None")
        self._full_damage_sink = sink

    @property
    def full_damage_sink(self) -> FullDamageSink | None:
        return self._full_damage_sink

    def replace_full_damage_sink_if(
        self,
        expected: FullDamageSink | None,
        replacement: FullDamageSink | None,
    ) -> bool:
        if expected is not None and not callable(expected):
            raise TypeError("expected full-damage sink must be callable or None")
        if replacement is not None and not callable(replacement):
            raise TypeError("replacement full-damage sink must be callable or None")
        if self._full_damage_sink is not expected:
            return False
        self.set_full_damage_sink(replacement)
        return True

    def add_event_observer(self, observer: ViewEventObserver) -> int:
        if not callable(observer):
            raise TypeError("view event observer must be callable")
        identifier = self._next_event_observer_id
        self._next_event_observer_id += 1
        self._observers.append((identifier, observer))
        return identifier

    def remove_event_observer(self, identifier: int) -> bool:
        if type(identifier) is not int:
            raise TypeError("view event observer id must be an integer")
        for index, (candidate, _observer) in enumerate(self._observers):
            if candidate == identifier:
                del self._observers[index]
                return True
        return False

    @classmethod
    def _validate_retained_value(
        cls, value: object, depth: int, nodes: list[int]
    ) -> None:
        nodes[0] += 1
        if nodes[0] > cls.MAX_RETAINED_NODES or depth > cls.MAX_RETAINED_DEPTH:
            raise ViewRegistryError("retained View state exceeds structural bounds")
        if value is None or type(value) in {bool, str}:
            return
        if type(value) is int:
            if not -(2**63) <= value <= 2**64 - 1:
                raise ViewRegistryError("retained View integer is out of range")
            return
        if type(value) is float:
            if not math.isfinite(value):
                raise ViewRegistryError("retained View number must be finite")
            return
        if isinstance(value, list):
            for item in value:
                cls._validate_retained_value(item, depth + 1, nodes)
            return
        if isinstance(value, dict):
            if not all(isinstance(key, str) for key in value):
                raise ViewRegistryError("retained View object keys must be strings")
            for item in value.values():
                cls._validate_retained_value(item, depth + 1, nodes)
            return
        raise ViewRegistryError("retained View state must contain exact JSON values")

    @classmethod
    def _copy_retained_state(cls, state: Mapping[str, object]) -> dict[str, object]:
        if not isinstance(state, Mapping) or not all(
            isinstance(key, str) for key in state
        ):
            raise ViewRegistryError("retained View state must be a JSON object")
        selected = dict(state)
        cls._validate_retained_value(selected, 0, [0])
        encoded = json.dumps(
            selected,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(encoded) > cls.MAX_RETAINED_STATE_BYTES:
            raise ViewRegistryError("retained View state exceeds the 1 MiB bound")
        return deepcopy(selected)

    def _address_for(self, view_id: str) -> str:
        try:
            return address_to_string(Address(self._app_id, (("view", view_id),)))
        except (TypeError, ValueError) as error:
            raise ViewRegistryError(
                "View identity cannot form a canonical avui:// address"
            ) from error

    def add(
        self,
        view_id: str,
        retained_state: Mapping[str, object] | None = None,
    ) -> None:
        if (
            not isinstance(view_id, str)
            or not view_id
            or "\x00" in view_id
            or len(view_id.encode("utf-8")) > 256
        ):
            raise ViewRegistryError("View ID must contain 1..256 non-NUL UTF-8 bytes")
        self._address_for(view_id)
        if view_id in self._views:
            raise ViewRegistryError(f"duplicate View ID {view_id!r}")
        selected = self._copy_retained_state(retained_state or {})
        if self._parent_scope.torn_down or self._parent_scope.cancel_requested:
            raise ViewRegistryError(
                "cannot add a View under a closed presentation scope"
            )
        scope = self._parent_scope.create_child(ScopeKind.VIEW, f"view:{view_id}")
        self._views[view_id] = _ViewEntry(
            view_id, retained_state=selected, scope=scope
        )

    def contains(self, view_id: str) -> bool:
        if not isinstance(view_id, str):
            return False
        return view_id in self._views

    @property
    def identifiers(self) -> tuple[str, ...]:
        return tuple(self._views)

    @property
    def size(self) -> int:
        return len(self._views)

    @property
    def active_view(self) -> str | None:
        return self._active_view

    def set_focus_suspension(
        self,
        suspend: FocusSuspender | None,
        restore: FocusRestorer | None,
    ) -> None:
        if (suspend is None) != (restore is None):
            raise TypeError("focus suspension requires both a suspend and a restore")
        if suspend is not None and not callable(suspend):
            raise TypeError("focus suspension suspend must be callable")
        if restore is not None and not callable(restore):
            raise TypeError("focus suspension restore must be callable")
        self._focus_suspend = suspend
        self._focus_restore = restore

    def contains_mode(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        return name in self._modes

    @property
    def mode_names(self) -> tuple[str, ...]:
        return tuple(self._modes)

    def _require_mode(self, name: object) -> None:
        if not isinstance(name, str):
            raise TypeError("view mode name must be a string")
        if name not in self._modes:
            raise ViewModeError(
                f"unknown view mode {name!r}",
                context={"view_mode": name},
            )

    def mode_views(self, name: str) -> tuple[str, ...]:
        self._require_mode(name)
        return self._modes[name]

    def mode_default(self, name: str) -> str:
        self._require_mode(name)
        return self._mode_defaults[name]

    @property
    def active_mode(self) -> str | None:
        return self._active_mode

    @property
    def mode_overflow(self) -> int:
        return self._mode_overflow

    def _validated_mode(
        self,
        name: object,
        view_ids: object,
        default_view: object,
    ) -> tuple[str, tuple[str, ...], str]:
        if (
            not isinstance(name, str)
            or not name
            or "\x00" in name
            or len(name.encode("utf-8")) > self.MAX_MODE_NAME_BYTES
        ):
            raise ViewModeError(
                "view mode name must contain 1..128 non-NUL UTF-8 bytes"
            )
        if not isinstance(default_view, str):
            raise TypeError("view mode default must be a string")
        if not isinstance(view_ids, Iterable) or isinstance(
            view_ids, (str, bytes, Mapping)
        ):
            raise TypeError("view mode group must be an iterable of View IDs")
        group = tuple(view_ids)
        if not group:
            raise ViewModeError(f"view mode {name!r} requires at least one View")
        if len(set(group)) != len(group):
            raise ViewModeError(f"view mode {name!r} contains duplicate View IDs")
        for view_id in group:
            if not self.contains(view_id):
                raise ViewModeError(
                    f"view mode {name!r} references unknown View {view_id!r}",
                    context={"view_mode": name},
                )
        if default_view not in group:
            raise ViewModeError(
                f"view mode {name!r} default View {default_view!r} is not a member"
            )
        if name in self._modes:
            raise ViewModeError(f"duplicate view mode {name!r}")
        if len(group) > self.MAX_VIEWS_PER_MODE:
            self._mode_overflow += 1
            raise ViewModeError(
                f"view mode {name!r} exceeds the {self.MAX_VIEWS_PER_MODE}-View "
                "group bound",
                context={
                    "view_mode": name,
                    "group_size": len(group),
                    "bound": self.MAX_VIEWS_PER_MODE,
                },
            )
        if len(self._modes) >= self.MAX_MODES:
            self._mode_overflow += 1
            raise ViewModeError(
                f"view mode table is full ({self.MAX_MODES} modes)",
                context={
                    "view_mode": name,
                    "mode_count": len(self._modes),
                    "bound": self.MAX_MODES,
                },
            )
        return name, group, default_view

    def add_mode(
        self,
        name: str,
        view_ids: Iterable[str],
        default_view: str,
    ) -> None:
        selected_name, group, selected_default = self._validated_mode(
            name, view_ids, default_view
        )
        self._modes[selected_name] = group
        self._mode_defaults[selected_name] = selected_default

    def declare_modes(self, modes: Mapping[str, Mapping[str, object]]) -> None:
        if not isinstance(modes, Mapping):
            raise TypeError("view modes must be a mapping of mode declarations")
        validated: list[tuple[str, tuple[str, ...], str]] = []
        for name, declaration in modes.items():
            if not isinstance(declaration, Mapping):
                raise TypeError(
                    f"view mode {name!r} declaration must be a mapping"
                )
            if set(declaration) != {"views", "default"}:
                raise TypeError(
                    f"view mode {name!r} declaration requires exactly "
                    "'views' and 'default'"
                )
            validated.append(
                self._validated_mode(
                    name, declaration["views"], declaration["default"]
                )
            )
        for selected_name, group, selected_default in validated:
            self._modes[selected_name] = group
            self._mode_defaults[selected_name] = selected_default

    def _require(self, view_id: str) -> _ViewEntry:
        if not isinstance(view_id, str):
            raise TypeError("View ID must be a string")
        try:
            return self._views[view_id]
        except KeyError as error:
            raise ViewRegistryError(f"unknown View ID {view_id!r}") from error

    def state(self, view_id: str) -> ViewState:
        return self._require(view_id).state

    def availability(self, view_id: str) -> Availability:
        return self._require(view_id).availability

    def stale(self, view_id: str) -> bool:
        return self._require(view_id).stale

    def lifecycle_scope(self, view_id: str) -> Scope:
        entry = self._require(view_id)
        if entry.scope is None or entry.scope.torn_down:
            raise ViewRegistryError("View lifecycle scope is no longer live")
        return entry.scope

    def _legal(self, source: ViewState, target: ViewState) -> bool:
        if self._mode is ViewLifecycleMode.IN_PROCESS:
            return target in {
                ViewState.ACTIVE: {ViewState.INACTIVE, ViewState.TERMINATED},
                ViewState.INACTIVE: {ViewState.ACTIVE, ViewState.TERMINATED},
            }.get(source, set())
        return target in {
            ViewState.ACTIVE: {
                ViewState.AVAILABLE,
                ViewState.UNAVAILABLE,
                ViewState.INACTIVE,
                ViewState.WIP,
                ViewState.TERMINATED,
            },
            ViewState.AVAILABLE: {
                ViewState.ACTIVE,
                ViewState.UNAVAILABLE,
                ViewState.INACTIVE,
                ViewState.WIP,
                ViewState.TERMINATED,
            },
            ViewState.UNAVAILABLE: {
                ViewState.AVAILABLE,
                ViewState.INACTIVE,
                ViewState.WIP,
                ViewState.TERMINATED,
            },
            ViewState.INACTIVE: {
                ViewState.AVAILABLE,
                ViewState.UNAVAILABLE,
                ViewState.WIP,
                ViewState.TERMINATED,
            },
            ViewState.WIP: {
                ViewState.AVAILABLE,
                ViewState.UNAVAILABLE,
                ViewState.TERMINATED,
            },
            ViewState.TERMINATED: set(),
        }[source]

    def can_transition(self, view_id: str, target: ViewState) -> bool:
        if not isinstance(target, ViewState):
            raise TypeError("View lifecycle target must be a ViewState")
        return self._legal(self._require(view_id).state, target)

    def _make_event(
        self, event_type: str, entry: _ViewEntry, payload: dict[str, object]
    ) -> Event:
        selected = dict(payload)
        selected["view"] = entry.identifier
        selected["state"] = entry.state.value
        event = self._emitter.emit(
            event_type,
            selected,
            self._address_for(entry.identifier),
            EventPhase.DIRECT,
        )
        stamped = dict(event.payload)
        stamped["sequence"] = event.seq
        return replace(event, payload=stamped)

    def _cancel_wip(self, entry: _ViewEntry) -> None:
        if entry.wip_timer:
            self._scheduler.cancel(entry.wip_timer)
            entry.wip_timer = 0
        entry.wip_reason = ""
        entry.wip_deadline_ms = None
        entry.in_process_wip = False

    def _arm_wip(self, entry: _ViewEntry) -> None:
        entry.wip_deadline_ms = self._scheduler.now_ms + self._wip_timeout_ms
        identifier = entry.identifier
        entry.wip_timer = self._scheduler.call_at(
            entry.wip_deadline_ms,
            lambda: self._handle_wip_timeout(identifier),
            entry.scope,
        )

    @staticmethod
    def _project_full_state(entry: _ViewEntry) -> None:
        if entry.state is ViewState.UNAVAILABLE:
            entry.availability = Availability.UNAVAILABLE
            entry.stale = True
        elif entry.state is ViewState.WIP:
            entry.availability = Availability.LOADING
        elif entry.state in {ViewState.ACTIVE, ViewState.AVAILABLE}:
            entry.availability = Availability.AVAILABLE
            entry.stale = False
        elif entry.state is ViewState.INACTIVE:
            entry.availability = Availability.AVAILABLE
            entry.stale = False

    def _apply_transition(
        self,
        entry: _ViewEntry,
        target: ViewState,
        reason: str,
        *,
        schedule_timeout: bool = True,
    ) -> list[Event]:
        source = entry.state
        if not self._legal(source, target):
            raise ViewLifecycleError(entry.identifier, source, target, self._mode)
        if target is ViewState.WIP and not reason:
            raise ViewRegistryError("entering WIP requires a non-empty reason")
        if source is ViewState.WIP or entry.in_process_wip:
            self._cancel_wip(entry)
        if source is ViewState.ACTIVE:
            self._active_view = None
        if target is ViewState.ACTIVE and self._active_view is not None:
            raise ViewRegistryError(
                "a presentation scope cannot contain two ACTIVE Views"
            )
        entry.state = target
        if target is ViewState.ACTIVE:
            self._active_view = entry.identifier
        if target is ViewState.WIP:
            entry.wip_reason = reason
            if schedule_timeout:
                self._arm_wip(entry)
        if (
            target is ViewState.TERMINATED
            and entry.identifier not in self._pending_removals
        ):
            if entry.scope is not None and not entry.scope.torn_down:
                entry.scope.cancel()
            self._pending_removals.append(entry.identifier)
        if self._mode is ViewLifecycleMode.ISOLATION_WARMTH:
            self._project_full_state(entry)

        events = [
            self._make_event(
                "view.state.changed",
                entry,
                {"from": source.value, "to": target.value, "reason": reason},
            )
        ]
        canonical = events[0]
        entry.history.append(
            ViewTransition(source, target, reason, canonical.seq, canonical.ts_ms)
        )
        if len(entry.history) > self.MAX_TRANSITION_HISTORY:
            del entry.history[0]
        # Edges into INACTIVE and WIP intentionally have only the canonical
        # signal (§4.3.2). The named event is the warm deactivation edge.
        if source is ViewState.ACTIVE and target is ViewState.AVAILABLE:
            events.append(
                self._make_event(
                    "view.deactivated",
                    entry,
                    {"from": source.value, "to": target.value, "reason": reason},
                )
            )
        if target is ViewState.ACTIVE:
            events.append(
                self._make_event(
                    "view.activated",
                    entry,
                    {"from": source.value, "reason": reason},
                )
            )
        elif target is ViewState.AVAILABLE:
            if source is ViewState.INACTIVE:
                events.append(
                    self._make_event(
                        "view.revived",
                        entry,
                        {"from": source.value, "reason": reason},
                    )
                )
            elif source is not ViewState.ACTIVE:
                events.append(
                    self._make_event(
                        "view.available",
                        entry,
                        {"from": source.value, "reason": reason},
                    )
                )
        elif target is ViewState.UNAVAILABLE:
            events.append(
                self._make_event(
                    "view.unavailable",
                    entry,
                    {"from": source.value, "reason": reason},
                )
            )
        elif target is ViewState.TERMINATED:
            events.append(
                self._make_event(
                    "view.terminated",
                    entry,
                    {"from": source.value, "reason": reason},
                )
            )
        return events

    def _publish(self, events: list[Event]) -> None:
        observers = tuple(self._observers)
        for event in events:
            if len(self._event_history) == self.MAX_EVENT_HISTORY:
                self._event_history.popleft()
                self._event_history_dropped += 1
            self._event_history.append(event)
            for _identifier, observer in observers:
                try:
                    observer(event)
                except BaseException:
                    self._observer_failures += 1

    def _damage_once(self) -> None:
        full_damage_sink = self._full_damage_sink
        if full_damage_sink is not None:
            full_damage_sink()

    def transition(self, view_id: str, target: ViewState, reason: str) -> None:
        if not isinstance(target, ViewState):
            raise TypeError("View lifecycle target must be a ViewState")
        if not isinstance(reason, str):
            raise TypeError("View lifecycle reason must be a string")
        if target is ViewState.ACTIVE:
            self.activate(view_id, reason)
            return
        entry = self._require(view_id)
        needs_frame = entry.state is ViewState.ACTIVE or target is ViewState.TERMINATED
        events = self._apply_transition(entry, target, reason)
        if needs_frame:
            self._damage_once()
        self._publish(events)

    def activate(self, view_id: str, reason: str) -> bool:
        if not isinstance(reason, str):
            raise TypeError("View lifecycle reason must be a string")
        target = self._require(view_id)
        if target.state is ViewState.ACTIVE:
            return False
        required = (
            ViewState.INACTIVE
            if self._mode is ViewLifecycleMode.IN_PROCESS
            else ViewState.AVAILABLE
        )
        if target.state is not required:
            raise ViewLifecycleError(
                target.identifier, target.state, ViewState.ACTIVE, self._mode
            )
        events: list[Event] = []
        if self._active_view is not None:
            previous = self._require(self._active_view)
            destination = (
                ViewState.INACTIVE
                if self._mode is ViewLifecycleMode.IN_PROCESS
                else ViewState.AVAILABLE
            )
            events.extend(self._apply_transition(previous, destination, reason))
        events.extend(self._apply_transition(target, ViewState.ACTIVE, reason))
        self._damage_once()
        self._publish(events)
        return True

    def activate_mode(self, name: str, reason: str) -> bool:
        if not isinstance(reason, str):
            raise TypeError("view lifecycle reason must be a string")
        self._require_mode(name)
        target_id = self._mode_defaults[name]
        if not self.contains(target_id):
            raise ViewModeError(
                f"view mode {name!r} references unknown View {target_id!r}",
                context={"view_mode": name},
            )
        target = self._require(target_id)
        if target.state is ViewState.ACTIVE:
            self._active_mode = name
            return False
        required = (
            ViewState.INACTIVE
            if self._mode is ViewLifecycleMode.IN_PROCESS
            else ViewState.AVAILABLE
        )
        if target.state is not required:
            raise ViewLifecycleError(
                target_id, target.state, ViewState.ACTIVE, self._mode
            )
        suspend = self._focus_suspend
        restore = self._focus_restore
        token: object | None = None
        if suspend is not None:
            token = suspend()
        try:
            switched = self.activate(target_id, reason)
        finally:
            if suspend is not None and restore is not None:
                restore(token)
        self._active_mode = name
        return switched

    def begin_wip(self, view_id: str, reason: str) -> None:
        if not isinstance(reason, str) or not reason:
            raise ViewRegistryError("entering WIP requires a non-empty reason")
        entry = self._require(view_id)
        if self._mode is ViewLifecycleMode.ISOLATION_WARMTH:
            self.transition(view_id, ViewState.WIP, reason)
            return
        if entry.state is ViewState.TERMINATED or entry.in_process_wip:
            raise ViewLifecycleError(
                entry.identifier, entry.state, ViewState.WIP, self._mode
            )
        if entry.state is ViewState.ACTIVE:
            self.transition(view_id, ViewState.INACTIVE, reason)
        entry.availability = Availability.LOADING
        entry.stale = False
        entry.in_process_wip = True
        entry.wip_reason = reason
        self._arm_wip(entry)

    def complete_wip(self, view_id: str, reason: str) -> None:
        if not isinstance(reason, str):
            raise TypeError("View lifecycle reason must be a string")
        entry = self._require(view_id)
        if self._mode is ViewLifecycleMode.ISOLATION_WARMTH:
            if entry.state is not ViewState.WIP:
                raise ViewLifecycleError(
                    entry.identifier, entry.state, ViewState.AVAILABLE, self._mode
                )
            self.transition(view_id, ViewState.AVAILABLE, reason)
            return
        if not entry.in_process_wip:
            raise ViewLifecycleError(
                entry.identifier, entry.state, ViewState.AVAILABLE, self._mode
            )
        self._cancel_wip(entry)
        entry.availability = Availability.AVAILABLE
        entry.stale = False

    def fail_wip(self, view_id: str, reason: str, *, error: bool = True) -> None:
        if not isinstance(reason, str) or type(error) is not bool:
            raise TypeError("WIP failure requires a string reason and boolean error")
        entry = self._require(view_id)
        if self._mode is ViewLifecycleMode.ISOLATION_WARMTH:
            if entry.state is not ViewState.WIP:
                raise ViewLifecycleError(
                    entry.identifier,
                    entry.state,
                    ViewState.UNAVAILABLE,
                    self._mode,
                )
            self.transition(view_id, ViewState.UNAVAILABLE, reason)
            return
        if not entry.in_process_wip:
            raise ViewLifecycleError(
                entry.identifier, entry.state, ViewState.UNAVAILABLE, self._mode
            )
        self._cancel_wip(entry)
        entry.availability = Availability.ERROR if error else Availability.UNAVAILABLE
        entry.stale = True
        self._publish(
            [
                self._make_event(
                    "view.unavailable",
                    entry,
                    {"reason": reason, "availability": entry.availability.value},
                )
            ]
        )

    def mark_unavailable(
        self, view_id: str, reason: str, *, error: bool = False
    ) -> None:
        if not isinstance(reason, str) or type(error) is not bool:
            raise TypeError(
                "View unavailability requires a string reason and boolean error"
            )
        entry = self._require(view_id)
        if entry.state is ViewState.TERMINATED:
            raise ViewLifecycleError(
                entry.identifier, entry.state, ViewState.UNAVAILABLE, self._mode
            )
        if self._mode is ViewLifecycleMode.ISOLATION_WARMTH:
            if entry.state is not ViewState.UNAVAILABLE:
                self.transition(view_id, ViewState.UNAVAILABLE, reason)
            return
        if entry.state is ViewState.ACTIVE:
            self.transition(view_id, ViewState.INACTIVE, reason)
        self._cancel_wip(entry)
        entry.availability = Availability.ERROR if error else Availability.UNAVAILABLE
        entry.stale = True
        self._publish(
            [
                self._make_event(
                    "view.unavailable",
                    entry,
                    {"reason": reason, "availability": entry.availability.value},
                )
            ]
        )

    def mark_worker_died(self, view_id: str, reason: str) -> None:
        if self._mode is not ViewLifecycleMode.ISOLATION_WARMTH:
            entry = self._require(view_id)
            raise ViewLifecycleError(
                entry.identifier, entry.state, ViewState.UNAVAILABLE, self._mode
            )
        self.mark_unavailable(view_id, reason)
        entry = self._require(view_id)
        self._publish(
            [
                self._make_event(
                    "view.worker.died",
                    entry,
                    {"reason": reason, "retained_stale": True},
                )
            ]
        )

    def _handle_wip_timeout(self, view_id: str) -> None:
        entry = self._views.get(view_id)
        if entry is None:
            return
        if self._mode is ViewLifecycleMode.ISOLATION_WARMTH:
            if entry.state is not ViewState.WIP:
                return
            reason = entry.wip_reason
            deadline = entry.wip_deadline_ms
            entry.wip_timer = 0
            events = self._apply_transition(
                entry,
                ViewState.UNAVAILABLE,
                "WIP deadline exceeded",
                schedule_timeout=False,
            )
            events.append(
                self._make_event(
                    "view.wip.timeout",
                    entry,
                    {"reason": reason, "deadline_ms": deadline},
                )
            )
            self._damage_once()
            self._publish(events)
            return
        if not entry.in_process_wip:
            return
        reason = entry.wip_reason
        deadline = entry.wip_deadline_ms
        entry.wip_timer = 0
        self._cancel_wip(entry)
        entry.availability = Availability.UNAVAILABLE
        entry.stale = True
        self._publish(
            [
                self._make_event(
                    "view.wip.timeout",
                    entry,
                    {
                        "reason": reason,
                        "deadline_ms": deadline,
                        "availability": entry.availability.value,
                    },
                )
            ]
        )

    def terminate(self, view_id: str, reason: str) -> None:
        self.transition(view_id, ViewState.TERMINATED, reason)

    def terminate_all(self, reason: str) -> None:
        if not isinstance(reason, str):
            raise TypeError("View termination reason must be a string")
        for view_id in tuple(self._views):
            if self._views[view_id].state is not ViewState.TERMINATED:
                self.terminate(view_id, reason)

    def set_retained_state(
        self, view_id: str, retained_state: Mapping[str, object]
    ) -> None:
        selected = self._copy_retained_state(retained_state)
        entry = self._require(view_id)
        if entry.state is ViewState.TERMINATED:
            raise ViewRegistryError(
                "cannot replace retained state for a TERMINATED View"
            )
        entry.retained_state = selected

    def retained_state(self, view_id: str) -> dict[str, object]:
        return deepcopy(self._require(view_id).retained_state)

    def transition_history(self, view_id: str) -> tuple[ViewTransition, ...]:
        return tuple(self._require(view_id).history)

    def end_frame(self) -> None:
        cleanup_errors: list[BaseException] = []
        for view_id in self._pending_removals:
            entry = self._views.get(view_id)
            if entry is not None and entry.state is ViewState.TERMINATED:
                self._cancel_wip(entry)
                if entry.scope is not None and not entry.scope.torn_down:
                    try:
                        entry.scope.teardown()
                    except ScopeCleanupError as error:
                        cleanup_errors.extend(error.errors)
                    except BaseException as error:
                        cleanup_errors.append(error)
                del self._views[view_id]
        self._pending_removals.clear()
        if cleanup_errors:
            raise ScopeCleanupError(tuple(cleanup_errors))

    @property
    def event_history(self) -> tuple[Event, ...]:
        return tuple(self._event_history)

    @property
    def observer_failures(self) -> int:
        return self._observer_failures

    @property
    def event_history_dropped(self) -> int:
        return self._event_history_dropped

    def inspect(self) -> dict[str, object]:
        views: list[dict[str, object]] = []
        for entry in self._views.values():
            rendered = entry.state is ViewState.ACTIVE
            updates = entry.state in {
                ViewState.ACTIVE,
                ViewState.AVAILABLE,
                ViewState.WIP,
            }
            worker_alive = (
                self._mode is ViewLifecycleMode.ISOLATION_WARMTH and updates
            )
            can_activate = (
                entry.state is ViewState.INACTIVE
                if self._mode is ViewLifecycleMode.IN_PROCESS
                else entry.state is ViewState.AVAILABLE
            )
            views.append(
                {
                    "id": entry.identifier,
                    "state": entry.state.value,
                    "availability": entry.availability.value,
                    "stale": entry.stale,
                    "rendered": rendered,
                    "receives_data_updates": updates,
                    "worker_alive": worker_alive,
                    "can_activate": can_activate,
                    "retained_state": deepcopy(entry.retained_state),
                    "wip_reason": entry.wip_reason,
                    "wip_deadline_ms": entry.wip_deadline_ms,
                    "pending_removal": entry.state is ViewState.TERMINATED,
                    "history": [
                        {
                            "from": transition.from_state.value,
                            "to": transition.to_state.value,
                            "reason": transition.reason,
                            "sequence": transition.sequence,
                            "ts_ms": transition.ts_ms,
                        }
                        for transition in entry.history
                    ],
                }
            )
        return {
            "mode": self._mode.value,
            "active_view": self._active_view,
            "active_mode": self._active_mode,
            "wip_timeout_ms": self._wip_timeout_ms,
            "observer_failures": self._observer_failures,
            "event_history_dropped": self._event_history_dropped,
            "mode_overflow": self._mode_overflow,
            "views": views,
            "modes": [
                {
                    "name": mode_name,
                    "views": list(self._modes[mode_name]),
                    "default": self._mode_defaults[mode_name],
                }
                for mode_name in self._modes
            ],
            "recent_events": [event.to_json() for event in self._event_history],
        }


__all__ = [
    "FocusRestorer",
    "FocusSuspender",
    "FullDamageSink",
    "ViewEventObserver",
    "ViewLifecycleError",
    "ViewLifecycleMode",
    "ViewModeError",
    "ViewRegistry",
    "ViewRegistryError",
    "ViewState",
    "ViewTransition",
]
