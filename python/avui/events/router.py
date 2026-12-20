"""Capture/target/bubble routing and input convergence (AVUI-EVT-006...012, AVUI-FOC-009)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

from avui.core import Enablement, Point
from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    KeyContext,
    Keymap,
)
from avui.focus import FocusManager, TrapState
from avui.input import KeyError, make_chord, parse_key_chord
from avui.runtime import Event, EventEmitter, EventPhase
from avui.tags import EventPattern, EventPatternKind

from .node import (
    EventNode,
    chain_to,
    effectively_visible,
    hit_test,
    preorder,
    within_subtree,
)


class EventContext:
    """Mutable dispatch controls around an otherwise immutable Event."""

    def __init__(
        self,
        router: EventRouter,
        event: Event,
        phase: EventPhase,
        current: EventNode | None,
    ) -> None:
        self._router = router
        self._event = event
        self._phase = phase
        self._current = current
        self._handled = event.handled
        self._default_prevented = event.default_prevented
        self._stopped = False

    @property
    def event(self) -> Event:
        return replace(
            self._event,
            handled=self._handled,
            default_prevented=self._default_prevented,
        )

    @property
    def phase(self) -> EventPhase:
        return self._phase

    @property
    def current(self) -> EventNode | None:
        return self._current

    def mark_handled(self) -> None:
        self._handled = True

    def prevent_default(self) -> None:
        self._default_prevented = True

    def stop_propagation(self) -> None:
        self._stopped = True

    @property
    def handled(self) -> bool:
        return self._handled

    @property
    def propagation_stopped(self) -> bool:
        return self._stopped

    def dispatch_command(self, command_id: str, args: Any = None) -> CommandResult:
        return self._router._invoke_from_context(self, command_id, args)

    def _final_event(self) -> Event:
        return self.event


EventHandler = Callable[[EventContext], None]
DefaultKeyHandler = Callable[[EventContext], bool]


@dataclass(frozen=True, slots=True)
class _HandlerEntry:
    id: int
    node: EventNode
    pattern: EventPattern
    handler: EventHandler
    capture: bool


def _payload(event: Event) -> Mapping[str, Any]:
    return event.payload if isinstance(event.payload, Mapping) else {}


def _payload_string(event: Event, key: str) -> str:
    value = _payload(event).get(key)
    return value if isinstance(value, str) else ""


def _payload_bool(event: Event, key: str) -> bool:
    value = _payload(event).get(key)
    return value if type(value) is bool else False


def _payload_int(event: Event, key: str) -> int:
    value = _payload(event).get(key)
    return value if type(value) is int else 0


class EventRouter:
    def __init__(
        self,
        emitter: EventEmitter,
        commands: CommandRegistry,
        *,
        max_depth: int = 16,
        slow_handler_threshold_ms: int = 0,
    ) -> None:
        if not isinstance(emitter, EventEmitter):
            raise TypeError("event router requires an EventEmitter")
        if not isinstance(commands, CommandRegistry):
            raise TypeError("event router requires a CommandRegistry")
        if type(max_depth) is not int or max_depth <= 0:
            raise ValueError("event router maximum depth must be positive")
        if type(slow_handler_threshold_ms) is not int or slow_handler_threshold_ms < 0:
            raise ValueError(
                "event router slow-handler threshold must be a non-negative "
                "integer of milliseconds (0 disables reporting)"
            )
        self._emitter = emitter
        self._commands = commands
        self._max_depth = max_depth
        self._slow_handler_threshold_ms = slow_handler_threshold_ms
        self._keymap = Keymap()
        self._focus: FocusManager | None = None
        self._view_id: Callable[[], str] | None = None
        self._roots: tuple[EventNode, ...] = ()
        self._handlers: list[_HandlerEntry] = []
        self._next_handler_id = 1
        self._default_keys: dict[str, DefaultKeyHandler] = {}
        self._journal: Callable[[Event], None] | None = None
        self._diagnostic: Callable[[str], None] | None = None
        self._depth = 0
        self._depth_diagnosed = False
        self._capture: EventNode | None = None
        self._press_target: EventNode | None = None
        self._hover: EventNode | None = None

    @property
    def keymap(self) -> Keymap:
        return self._keymap

    @property
    def emitter(self) -> EventEmitter:
        return self._emitter

    @property
    def commands(self) -> CommandRegistry:
        return self._commands

    @property
    def focus_manager(self) -> FocusManager | None:
        return self._focus

    def set_focus_manager(self, manager: FocusManager | None) -> None:
        if manager is not None and not isinstance(manager, FocusManager):
            raise TypeError("event router focus manager must be a FocusManager or None")
        self._focus = manager

    def clear_focus_manager_if(self, manager: FocusManager) -> bool:
        if not isinstance(manager, FocusManager):
            raise TypeError("event router focus manager must be a FocusManager")
        if self._focus is not manager:
            return False
        self._focus = None
        return True

    def set_view_id_provider(self, provider: Callable[[], str] | None) -> None:
        if provider is not None and not callable(provider):
            raise TypeError("event router view ID provider must be callable or None")
        self._view_id = provider

    def clear_view_id_provider_if(self, provider: Callable[[], str]) -> bool:
        if not callable(provider):
            raise TypeError("event router view ID provider must be callable")
        if self._view_id is not provider:
            return False
        self._view_id = None
        return True

    def set_roots(self, roots: Sequence[EventNode]) -> None:
        self._roots = tuple(roots)

    @property
    def roots(self) -> tuple[EventNode, ...]:
        return self._roots

    def replace_roots_if(
        self,
        expected: tuple[EventNode, ...],
        replacement: Sequence[EventNode],
    ) -> bool:
        if not isinstance(expected, tuple):
            raise TypeError("expected event roots must be a tuple")
        if self._roots is not expected:
            return False
        self.set_roots(replacement)
        return True

    def set_journal(self, journal: Callable[[Event], None] | None) -> None:
        if journal is not None and not callable(journal):
            raise TypeError("event journal must be callable or None")
        self._journal = journal

    def set_diagnostic_sink(self, sink: Callable[[str], None] | None) -> None:
        if sink is not None and not callable(sink):
            raise TypeError("event diagnostic sink must be callable or None")
        self._diagnostic = sink

    def clear_diagnostic_sink_if(self, sink: Callable[[str], None]) -> bool:
        if not callable(sink):
            raise TypeError("event diagnostic sink must be callable")
        if self._diagnostic is not sink:
            return False
        self._diagnostic = None
        return True

    @staticmethod
    def _compile_pattern(type_pattern: str) -> EventPattern:
        if not isinstance(type_pattern, str) or not type_pattern:
            raise ValueError("event handler pattern must be non-empty")
        if type_pattern == "*":
            return EventPattern()
        if len(type_pattern) > 2 and type_pattern.endswith(".*"):
            return EventPattern(
                EventPatternKind.PREFIX_GLOB, type_pattern[:-2]
            )
        return EventPattern(EventPatternKind.EXACT, type_pattern)

    def add_handler(
        self,
        node: EventNode,
        type_pattern: str,
        handler: EventHandler,
        *,
        capture: bool = False,
    ) -> int:
        if not callable(handler):
            raise TypeError("event handler must be callable")
        if type(capture) is not bool:
            raise TypeError("event capture flag must be a boolean")
        registration_id = self._next_handler_id
        self._next_handler_id += 1
        self._handlers.append(
            _HandlerEntry(
                registration_id,
                node,
                self._compile_pattern(type_pattern),
                handler,
                capture,
            )
        )
        return registration_id

    def remove_handler(self, registration_id: int) -> bool:
        for index, entry in enumerate(self._handlers):
            if entry.id == registration_id:
                del self._handlers[index]
                return True
        return False

    def set_default_key_handler(
        self, type_name: str, handler: DefaultKeyHandler | None
    ) -> None:
        if not isinstance(type_name, str) or not type_name:
            raise ValueError("default key handler type name must be non-empty")
        if handler is None:
            self._default_keys.pop(type_name, None)
        elif callable(handler):
            self._default_keys[type_name] = handler
        else:
            raise TypeError("default key handler must be callable or None")

    def _diagnose(self, message: str) -> None:
        if self._diagnostic is not None:
            self._diagnostic(message)

    def _note_slow_handler(self, event: Event, node: EventNode, elapsed_ms: int) -> None:
        if self._slow_handler_threshold_ms <= 0:
            return
        if elapsed_ms <= self._slow_handler_threshold_ms:
            return
        self._diagnose(
            "slow handler: dispatching "
            f"{event.type} seq={event.seq} at widget {node.identifier!r} took "
            f"{elapsed_ms} ms (threshold {self._slow_handler_threshold_ms} ms; "
            "AVUI-PERF-004)"
        )

    def _enter_dispatch(self, event: Event) -> bool:
        if self._depth >= self._max_depth:
            if not self._depth_diagnosed:
                self._depth_diagnosed = True
                self._diagnose(
                    "event dispatch dropped: depth exceeds events.max_depth "
                    f"{self._max_depth} (AVUI-EVT-008): {event.type} "
                    f"seq={event.seq}"
                )
            return False
        self._depth += 1
        return True

    def _leave_dispatch(self) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._depth_diagnosed = False

    def _emit_widget_error(
        self, event: Event, node: EventNode, error: str
    ) -> None:
        self._diagnose(
            f"handler exception dispatching {event.type} seq={event.seq} at "
            f"widget {node.identifier!r}: {error}"
        )
        emitted = self._emitter.emit(
            "widget.error",
            {
                "event_type": event.type,
                "event_seq": event.seq,
                "node": node.identifier,
                "error": error,
            },
            node.address,
            EventPhase.DIRECT,
            trace_id=event.trace_id,
        )
        self.dispatch_direct(emitted)

    def _invoke_handler(
        self,
        entry: _HandlerEntry,
        event: Event,
        phase: EventPhase,
        current: EventNode,
    ) -> tuple[Event, bool]:
        context = EventContext(self, event, phase, current)
        threshold = self._slow_handler_threshold_ms
        start_ms = (
            self._emitter.clock.now_ms if threshold > 0 else None
        )
        try:
            entry.handler(context)
        except Exception as exception:
            self._emit_widget_error(event, current, str(exception))
        finally:
            if start_ms is not None:
                self._note_slow_handler(
                    event, current, self._emitter.clock.now_ms - start_ms
                )
        return context._final_event(), context.propagation_stopped

    def _key_context(self) -> KeyContext:
        provider = self._view_id
        view_id = "" if provider is None else provider()
        if not isinstance(view_id, str):
            raise TypeError("event router view ID provider must return a string")
        focused = None if self._focus is None else self._focus.focused
        scope = None if self._focus is None else self._focus.active_scope
        return KeyContext(
            view_id,
            "" if scope is None else scope.id,
            cast(Any, focused),
            trapped=self._key_trap_engaged(),
        )

    def _key_trap_engaged(self) -> bool:
        """AVUI-FOC-009: a modal scope is topmost and focus is trapped."""
        return (
            self._focus is not None
            and self._focus.trap_state is TrapState.TRAPPED
        )

    def _trap_key_chain(
        self, event: Event, target: EventNode, chain: tuple[EventNode, ...]
    ) -> tuple[bool, tuple[EventNode, ...]]:
        """AVUI-FOC-009 modal-trap key routing.

        While TRAPPED, key events (input.key.pressed and its
        input.key.unhandled echo) stay inside the trapping scope's subtree:
        the capture/target/bubble chain is clipped at the trapping scope's
        root, and a key event aimed outside the trap is consumed as a
        counted trap violation. Returns (consumed_by_trap, chain_to_walk)."""
        focus = self._focus
        if focus is None or focus.trap_state is not TrapState.TRAPPED:
            return False, chain
        if event.type not in {"input.key.pressed", "input.key.unhandled"}:
            return False, chain
        scope = focus.trapping_scope
        root = None if scope is None else scope.root
        if root is None:
            return False, chain
        scope_root = cast(EventNode, root)
        if not within_subtree(target, scope_root):
            focus.record_key_trap_violation(cast(Any, target), event.type)
            return True, chain
        for index, node in enumerate(chain):
            if node is scope_root:
                return False, chain[index:]
        return False, chain

    def _invoke_from_context(
        self, context: EventContext, command_id: str, args: Any
    ) -> CommandResult:
        key_context = self._key_context()
        return self._commands.invoke(
            command_id,
            args,
            CommandContext(
                target=context.current,
                view_id=key_context.view_id,
                scope_id=key_context.scope_id,
                trace_id=context.event.trace_id,
            ),
        )

    def _resolve_key(self, event: Event, target: EventNode) -> Event:
        key_text = _payload_string(event, "key")
        if not key_text:
            return event
        try:
            chord = parse_key_chord(key_text)
        except KeyError:
            return event
        key_context = self._key_context()
        binding = self._keymap.effective(chord, key_context)
        if binding is not None:
            fired = False
            if binding.command:
                result = self._commands.invoke(
                    binding.command,
                    None,
                    CommandContext(
                        target=target,
                        view_id=key_context.view_id,
                        scope_id=key_context.scope_id,
                        trace_id=event.trace_id,
                    ),
                )
                fired = result.status not in {
                    CommandStatus.DISABLED,
                    CommandStatus.UNKNOWN,
                }
            elif binding.action is not None:
                fired = binding.action(key_context)
            if fired:
                return replace(event, handled=True)

        default = self._default_keys.get(target.type_name)
        if default is not None:
            context = EventContext(self, event, EventPhase.TARGET, target)
            start_ms = (
                self._emitter.clock.now_ms
                if self._slow_handler_threshold_ms > 0
                else None
            )
            try:
                if default(context):
                    return replace(context._final_event(), handled=True)
            except Exception as exception:
                self._emit_widget_error(event, target, str(exception))
            finally:
                if start_ms is not None:
                    self._note_slow_handler(
                        event, target, self._emitter.clock.now_ms - start_ms
                    )
            event = context._final_event()

        activation_key = chord in {make_chord("Enter"), make_chord("Space")}
        if activation_key and _payload_bool(event, "repeat"):
            return replace(event, handled=True)
        if activation_key and target.activation_command:
            result = self._commands.invoke(
                target.activation_command,
                None,
                CommandContext(
                    target=target,
                    view_id=key_context.view_id,
                    scope_id=key_context.scope_id,
                    trace_id=event.trace_id,
                ),
            )
            if result.status not in {
                CommandStatus.DISABLED,
                CommandStatus.UNKNOWN,
            }:
                return replace(event, handled=True)
        return event

    def _dispatch_key_unhandled(
        self, key_event: Event, target: EventNode
    ) -> None:
        unhandled = self._emitter.emit(
            "input.key.unhandled",
            {"key": _payload_string(key_event, "key")},
            target.address,
            trace_id=key_event.trace_id,
        )
        self.dispatch(unhandled, target)

    def _dispatch_emergency(
        self, event: Event, target: EventNode | None
    ) -> Event | None:
        if event.type != "input.key.pressed":
            return None
        key_text = _payload_string(event, "key")
        if not key_text:
            return None
        try:
            chord = parse_key_chord(key_text)
        except KeyError:
            return None
        for binding in Keymap.emergency_bindings():
            if binding.chord != chord:
                continue
            key_context = self._key_context()
            self._commands.invoke(
                binding.command,
                None,
                CommandContext(
                    target=target,
                    view_id=key_context.view_id,
                    scope_id=key_context.scope_id,
                    trace_id=event.trace_id,
                ),
            )
            handled = replace(event, handled=True)
            if self._journal is not None:
                self._journal(handled)
            return handled
        return None

    @staticmethod
    def _matches(
        entry: _HandlerEntry,
        node: EventNode,
        event_type: str,
        capture: bool | None,
    ) -> bool:
        return (
            entry.node is node
            and (capture is None or entry.capture is capture)
            and entry.pattern.matches(event_type)
        )

    def dispatch(self, event: Event, target: EventNode) -> Event:
        if not isinstance(event, Event):
            raise TypeError("event router dispatch requires an Event")
        event.validate()
        emergency = self._dispatch_emergency(event, target)
        if emergency is not None:
            return emergency
        if not self._enter_dispatch(event):
            return event
        try:
            chain = chain_to(target)
            is_key = event.type == "input.key.pressed"
            # AVUI-FOC-009: while a modal trap is engaged, key events stay
            # inside the trapping scope's subtree — the walk chain is
            # clipped at the trapping scope's root, and a key aimed outside
            # the trap is consumed as a counted violation.
            trap_consumed, chain = self._trap_key_chain(event, target, chain)
            if trap_consumed:
                event = replace(event, handled=True)
                if self._journal is not None:
                    self._journal(event)
                return event
            stopped = False

            for node in chain[:-1]:
                if stopped:
                    break
                for entry in tuple(self._handlers):
                    if not self._matches(entry, node, event.type, True):
                        continue
                    event, stopped = self._invoke_handler(
                        entry, event, EventPhase.CAPTURE, node
                    )
                    if stopped:
                        break

            if not stopped:
                for entry in tuple(self._handlers):
                    if not self._matches(entry, target, event.type, None):
                        continue
                    event, stopped = self._invoke_handler(
                        entry, event, EventPhase.TARGET, target
                    )
                    if stopped:
                        break

            if is_key and not stopped and not event.handled:
                event = self._resolve_key(event, target)

            if not stopped:
                for node in reversed(chain[:-1]):
                    for entry in tuple(self._handlers):
                        if not self._matches(entry, node, event.type, False):
                            continue
                        event, stopped = self._invoke_handler(
                            entry, event, EventPhase.BUBBLE, node
                        )
                        if stopped:
                            break
                    if stopped:
                        break

            if is_key and not event.handled:
                self._dispatch_key_unhandled(event, target)

            if is_key and not event.handled and self._key_trap_engaged():
                # AVUI-FOC-009: the subtree declined the key, so the trap
                # consumes it — no key ever falls through below MODAL_SCOPE.
                event = replace(event, handled=True)

            recorded = event
            if (
                target.redacts_text_input
                and event.type in {"input.text", "input.paste"}
                and isinstance(event.payload, Mapping)
                and "text" in event.payload
            ):
                payload = dict(event.payload)
                payload["text"] = "[REDACTED]"
                recorded = replace(event, payload=payload)
            if self._journal is not None:
                self._journal(recorded)
            return event
        finally:
            self._leave_dispatch()

    def dispatch_direct(self, event: Event) -> Event:
        if not isinstance(event, Event):
            raise TypeError("direct dispatch requires an Event")
        event.validate()
        event = replace(event, phase=EventPhase.DIRECT)
        if self._journal is not None:
            self._journal(event)
        return event

    def dispatch_input(self, event: Event) -> Event:
        if not isinstance(event, Event):
            raise TypeError("input dispatch requires an Event")
        event.validate()
        if event.type in {"input.key.pressed", "input.text", "input.paste"}:
            focused = None if self._focus is None else self._focus.focused
            if focused is None:
                emergency = self._dispatch_emergency(event, None)
                if emergency is not None:
                    return emergency
                if event.type == "input.key.pressed" and self._key_trap_engaged():
                    # AVUI-FOC-009: a trapped modal with no focused
                    # widget still consumes the key — nothing falls through.
                    consumed = replace(event, handled=True)
                    if self._journal is not None:
                        self._journal(consumed)
                    return consumed
                return self.dispatch_direct(event)
            # VT encodes an unmodified Space as printable text. Translate
            # only a single space on activation targets, never editor input
            # or a paste payload.
            target = cast(EventNode, focused)
            if (
                event.type == "input.text"
                and target.activation_command
                and _payload_string(event, "text") == " "
            ):
                event = replace(
                    event, type="input.key.pressed",
                    payload={"key": "Space", "text": None, "repeat": False},
                )
            return self.dispatch(event, target)
        if event.type.startswith("input.mouse."):
            return self._dispatch_mouse(event)
        return self.dispatch_direct(event)

    def _cancel_capture_ineligible(self) -> None:
        capture = self._capture
        if capture is None:
            return
        if (
            capture.mounted
            and effectively_visible(capture)
            and capture.enablement is Enablement.ENABLED
        ):
            return
        self._capture = None
        self._press_target = None
        cancelled = self._emitter.emit(
            "input.mouse.released",
            {"x": 0, "y": 0, "button": "none", "capture_cancelled": True},
            capture.address,
        )
        self.dispatch(cancelled, capture)

    def release_pointer_capture(self) -> None:
        self._capture = None
        self._press_target = None

    def _update_pointer_hover(self, target: EventNode | None) -> None:
        if target is self._hover:
            return
        if self._hover is not None:
            self._hover.set_pointer_hovered(False)
        self._hover = target
        if target is not None:
            target.set_pointer_hovered(True)

    def _dispatch_mouse(self, event: Event) -> Event:
        self._cancel_capture_ineligible()
        point = hit_test(
            self._roots,
            Point(_payload_int(event, "x"), _payload_int(event, "y")),
        )
        self._update_pointer_hover(point.target)
        target = self._capture or point.target
        pressed = event.type == "input.mouse.pressed"
        released = event.type == "input.mouse.released"

        if (
            pressed
            and self._focus is not None
            and self._focus.trap_state is TrapState.TRAPPED
        ):
            scope = self._focus.active_scope
            outside = (
                scope is None
                or scope.root is None
                or target is None
                or not within_subtree(target, cast(EventNode, scope.root))
            )
            if outside and self._focus.outside_pointer_press():
                event = replace(event, handled=True)
                if self._journal is not None:
                    self._journal(event)
                return event

        if target is None:
            if self._journal is not None:
                self._journal(event)
            return event

        if pressed:
            if self._focus is not None and target.focusable:
                self._focus.request_focus(cast(Any, target), "pointer-press")
            self._capture = target
            self._press_target = target

        event = self.dispatch(event, target)
        if released:
            if (
                self._press_target is not None
                and self._press_target is point.target
                and target.activation_command
            ):
                key_context = self._key_context()
                self._commands.invoke(
                    target.activation_command,
                    None,
                    CommandContext(
                        target=target,
                        view_id=key_context.view_id,
                        scope_id=key_context.scope_id,
                        trace_id=event.trace_id,
                    ),
                )
            self.release_pointer_capture()
        return event

    def notify_unmounted(self, root: EventNode) -> None:
        """Purge Python strong references before a widget subtree detaches."""

        removed = set(map(id, preorder(root)))
        self._handlers = [entry for entry in self._handlers if id(entry.node) not in removed]
        if self._hover is not None and id(self._hover) in removed:
            self._hover.set_pointer_hovered(False)
            self._hover = None
        if self._capture is not None and id(self._capture) in removed:
            self._capture = None
        if self._press_target is not None and id(self._press_target) in removed:
            self._press_target = None

    @property
    def pointer_capture(self) -> EventNode | None:
        return self._capture

    @property
    def pointer_hover(self) -> EventNode | None:
        return self._hover

    @property
    def dispatch_depth(self) -> int:
        return self._depth
