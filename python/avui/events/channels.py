"""Lifecycle-scoped typed pub/sub channels (AVUI-EVT-013)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from threading import RLock

from avui.runtime import Event, Scope
from avui.tags import (
    CombinedSelector,
    Diagnostic,
    DiagnosticSeverity,
    EventPattern,
    EventPatternKind,
    TaggableNode,
    TypeRegistry,
    compile_combined,
)


ChannelCallback = Callable[[Event, TaggableNode | None], None]


@dataclass(frozen=True, slots=True)
class ChannelSubscribeResult:
    """Selector diagnostics plus the installed subscription identity."""

    identifier: int | None = None
    diagnostics: tuple[Diagnostic, ...] = ()

    @property
    def ok(self) -> bool:
        return self.identifier is not None


@dataclass(frozen=True, slots=True)
class _Subscription:
    identifier: int
    selector: CombinedSelector
    callback: ChannelCallback


def _matches_keyboard(pattern: EventPattern) -> bool:
    if pattern.kind is EventPatternKind.ANY:
        return True
    if pattern.kind is EventPatternKind.EXACT:
        return pattern.value in {"input.key.pressed", "input.key.unhandled"}
    return pattern.value in {"", "input", "input.key"}


def _keyboard_rejection(text: str) -> Diagnostic:
    return Diagnostic(
        DiagnosticSeverity.ERROR,
        "channel.keyboard",
        text,
        None,
        "keyboard events never travel pub/sub channels",
        "route keyboard input via avui.events.EventRouter (D01:EVT-022)",
    )


class ChannelHub:
    """Deterministic in-process channels sharing the bounded tag compiler."""

    def __init__(self) -> None:
        self._subscriptions: dict[int, _Subscription] = {}
        self._next_identifier = 0
        self._lock = RLock()

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscriptions)

    def subscribe(
        self,
        lifetime: Scope,
        selector_text: str,
        types: TypeRegistry | None,
        callback: ChannelCallback,
    ) -> ChannelSubscribeResult:
        if not isinstance(lifetime, Scope):
            raise TypeError("channel subscription lifetime must be a Scope")
        if types is not None and not isinstance(types, TypeRegistry):
            raise TypeError("channel type registry must be a TypeRegistry or None")
        if not callable(callback):
            raise TypeError("channel subscriber must be callable")

        compiled = compile_combined(selector_text, types)
        diagnostics = compiled.diagnostics
        selector = compiled.selector
        if selector is None:
            return ChannelSubscribeResult(diagnostics=diagnostics)
        if _matches_keyboard(selector.event):
            return ChannelSubscribeResult(
                diagnostics=diagnostics + (_keyboard_rejection(selector_text),)
            )

        with self._lock:
            self._next_identifier += 1
            identifier = self._next_identifier
            self._subscriptions[identifier] = _Subscription(
                identifier, selector, callback
            )

        def cleanup() -> None:
            self.unsubscribe(identifier)

        try:
            lifetime.on_cleanup(cleanup)
        except BaseException:
            self.unsubscribe(identifier)
            raise
        return ChannelSubscribeResult(identifier, diagnostics)

    def unsubscribe(self, identifier: int) -> bool:
        if type(identifier) is not int or identifier <= 0:
            return False
        with self._lock:
            return self._subscriptions.pop(identifier, None) is not None

    def publish(self, event: Event, origin: TaggableNode | None = None) -> int:
        if not isinstance(event, Event):
            raise TypeError("channel publish requires an Event")
        event.validate()
        if origin is not None and not isinstance(origin, TaggableNode):
            raise TypeError("channel origin must be a TaggableNode or None")
        if event.type in {"input.key.pressed", "input.key.unhandled"}:
            return 0

        with self._lock:
            snapshot = tuple(self._subscriptions.values())
        notified = 0
        for subscription in snapshot:
            with self._lock:
                current = self._subscriptions.get(subscription.identifier)
                if current is not subscription:
                    continue
                if subscription.selector.matches(event, origin):
                    subscription.callback(event, origin)
                    notified += 1
        return notified


__all__ = [
    "ChannelCallback",
    "ChannelHub",
    "ChannelSubscribeResult",
]
