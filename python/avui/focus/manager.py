"""Application-central focus manager (AVUI-FOC-001...009)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from avui.core import Availability, Enablement, Focus, Rect, Visibility
from avui.runtime import Event, EventEmitter, EventPhase


class FocusNode(Protocol):
    @property
    def identifier(self) -> str: ...

    @property
    def parent(self) -> FocusNode | None: ...

    @property
    def children(self) -> Sequence[FocusNode]: ...

    @property
    def mounted(self) -> bool: ...

    @property
    def visibility(self) -> Visibility: ...

    @property
    def enablement(self) -> Enablement: ...

    @property
    def availability(self) -> Availability: ...

    @property
    def focusable(self) -> bool: ...

    @property
    def tab_index(self) -> int: ...

    @property
    def frame_rect(self) -> Rect: ...

    @property
    def address(self) -> str: ...


class TrapState(str, Enum):
    UNTRAPPED = "UNTRAPPED"
    TRAPPING = "TRAPPING"
    TRAPPED = "TRAPPED"
    RESTORING = "RESTORING"


class OutsidePressPolicy(str, Enum):
    REJECT = "reject"
    DISMISS = "dismiss"


class Direction(str, Enum):
    UP = "up"
    DOWN = "down"
    LEFT = "left"
    RIGHT = "right"


@dataclass(frozen=True, slots=True)
class ScopeConfig:
    id: str
    root: FocusNode | None
    default_target: FocusNode | None = None
    modal: bool = False
    outside_press: OutsidePressPolicy = OutsidePressPolicy.REJECT
    spatial_nav: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("focus scope ID must be non-empty")
        if type(self.modal) is not bool or type(self.spatial_nav) is not bool:
            raise TypeError("focus scope flags must be booleans")
        if not isinstance(self.outside_press, OutsidePressPolicy):
            raise TypeError("outside-press policy must be an OutsidePressPolicy")


@dataclass(frozen=True, slots=True)
class TrapTransition:
    from_state: TrapState
    to_state: TrapState
    scope_id: str
    reason: str


@dataclass(slots=True)
class _ScopeState:
    config: ScopeConfig
    focused: FocusNode | None = None


@dataclass(frozen=True, slots=True)
class SuspendedStack:
    _scopes: tuple[_ScopeState, ...]
    _trap: TrapState


FocusDelivery = Callable[[Event, FocusNode | None], bool]


def _preorder(root: FocusNode) -> list[FocusNode]:
    output = [root]
    for child in root.children:
        output.extend(_preorder(child))
    return output


def _within_subtree(node: FocusNode, root: FocusNode) -> bool:
    current: FocusNode | None = node
    while current is not None:
        if current is root:
            return True
        current = current.parent
    return False


def _effectively_visible(node: FocusNode) -> bool:
    current: FocusNode | None = node
    while current is not None:
        if current.visibility is not Visibility.VISIBLE:
            return False
        current = current.parent
    return True


def _address(node: FocusNode | None) -> str | None:
    return None if node is None else node.address


class FocusManager:
    """The sole owner of derived focus state and active focus scopes."""

    def __init__(self, emitter: EventEmitter, *, max_depth: int = 16) -> None:
        if not isinstance(emitter, EventEmitter):
            raise TypeError("focus manager requires an EventEmitter")
        if type(max_depth) is not int or max_depth <= 0:
            raise ValueError("focus maximum depth must be positive")
        self._emitter = emitter
        self._max_depth = max_depth
        self._delivery: FocusDelivery | None = None
        self._diagnostic: Callable[[str], None] | None = None
        self._scopes: list[_ScopeState] = []
        self._trap = TrapState.UNTRAPPED
        self._trap_violations = 0
        self._transitions: list[TrapTransition] = []
        self._outside_dismiss_handlers: dict[str, Callable[[], None]] = {}
        self._change_depth = 0
        self._request_chain: list[str] = []
        self._depth_diagnosed = False

    def set_delivery(self, delivery: FocusDelivery | None) -> None:
        if delivery is not None and not callable(delivery):
            raise TypeError("focus delivery must be callable or None")
        self._delivery = delivery

    def clear_delivery_if(self, delivery: FocusDelivery) -> bool:
        if not callable(delivery):
            raise TypeError("focus delivery must be callable")
        if self._delivery is not delivery:
            return False
        self._delivery = None
        return True

    def set_diagnostic_sink(self, sink: Callable[[str], None] | None) -> None:
        if sink is not None and not callable(sink):
            raise TypeError("focus diagnostic sink must be callable or None")
        self._diagnostic = sink

    def clear_diagnostic_sink_if(self, sink: Callable[[str], None]) -> bool:
        if not callable(sink):
            raise TypeError("focus diagnostic sink must be callable")
        if self._diagnostic is not sink:
            return False
        self._diagnostic = None
        return True

    def _deliver(self, event: Event, node: FocusNode | None) -> bool:
        delivery = self._delivery
        return True if delivery is None else delivery(event, node)

    def _diagnose(self, message: str) -> None:
        diagnostic = self._diagnostic
        if diagnostic is not None:
            diagnostic(message)

    @staticmethod
    def eligible_in(node: FocusNode, scope_root: FocusNode) -> bool:
        return (
            node.mounted
            and _effectively_visible(node)
            and node.enablement is Enablement.ENABLED
            and node.availability is Availability.AVAILABLE
            and _within_subtree(node, scope_root)
            and node.focusable
        )

    def eligible(self, node: FocusNode) -> bool:
        scope = self.active_scope
        return (
            scope is not None
            and scope.root is not None
            and self.eligible_in(node, scope.root)
        )

    def _traversal_order(self, scope: _ScopeState) -> list[FocusNode]:
        root = scope.config.root
        if root is None:
            return []
        output = [node for node in _preorder(root) if self.eligible_in(node, root)]
        output.sort(
            key=lambda node: (
                0 if node.tab_index > 0 else 1,
                node.tab_index if node.tab_index > 0 else 0,
            )
        )
        return output

    @property
    def traversal_order(self) -> tuple[FocusNode, ...]:
        return () if not self._scopes else tuple(self._traversal_order(self._scopes[-1]))

    def _transition_to(self, state: TrapState, scope_id: str, reason: str) -> None:
        if state is self._trap:
            return
        self._transitions.append(
            TrapTransition(self._trap, state, scope_id, reason)
        )
        self._trap = state

    @staticmethod
    def _chain_in_scope(node: FocusNode, root: FocusNode) -> list[FocusNode]:
        chain: list[FocusNode] = []
        current: FocusNode | None = node
        while current is not None:
            chain.append(current)
            if current is root:
                break
            current = current.parent
        return chain

    def _change_focus(
        self,
        scope: _ScopeState,
        old_node: FocusNode | None,
        new_node: FocusNode | None,
        reason: str,
    ) -> bool:
        if old_node is new_node:
            return True
        self._change_depth += 1
        try:
            if self._change_depth > self._max_depth:
                if not self._depth_diagnosed:
                    self._depth_diagnosed = True
                    self._diagnose(
                        "focus oscillation: change depth exceeds "
                        f"{self._max_depth} (events.max_depth, AVUI-EVT-008); "
                        "request chain: " + " -> ".join(self._request_chain)
                    )
                return False
            if self._change_depth == 1:
                self._request_chain.clear()
            self._request_chain.append(reason)

            request = self._emitter.emit(
                "focus.request",
                {"old": _address(old_node), "new": _address(new_node), "reason": reason},
                _address(new_node),
                EventPhase.DIRECT,
            )
            if not self._deliver(request, new_node):
                return False

            if old_node is not None:
                self._deliver(
                    self._emitter.emit(
                        "focus.out",
                        {
                            "old": old_node.address,
                            "new": _address(new_node),
                            "reason": reason,
                        },
                        old_node.address,
                    ),
                    old_node,
                )

            root = scope.config.root
            if root is not None:
                old_chain = (
                    self._chain_in_scope(old_node, root)
                    if old_node is not None
                    else []
                )
                new_chain = (
                    self._chain_in_scope(new_node, root)
                    if new_node is not None
                    else []
                )
                for node in old_chain:
                    if node is old_node or node in new_chain:
                        continue
                    self._deliver(
                        self._emitter.emit(
                            "focus.within",
                            {
                                "entering": False,
                                "old": _address(old_node),
                                "new": _address(new_node),
                                "reason": reason,
                            },
                            node.address,
                        ),
                        node,
                    )
                for node in reversed(new_chain):
                    if node is new_node or node in old_chain:
                        continue
                    self._deliver(
                        self._emitter.emit(
                            "focus.within",
                            {
                                "entering": True,
                                "old": _address(old_node),
                                "new": _address(new_node),
                                "reason": reason,
                            },
                            node.address,
                        ),
                        node,
                    )

            if new_node is not None:
                self._deliver(
                    self._emitter.emit(
                        "focus.in",
                        {
                            "old": _address(old_node),
                            "new": new_node.address,
                            "reason": reason,
                        },
                        new_node.address,
                    ),
                    new_node,
                )
            scope.focused = new_node
            return True
        finally:
            self._change_depth -= 1
            if self._change_depth == 0:
                self._depth_diagnosed = False

    def request_focus(self, node: FocusNode, reason: str) -> bool:
        if not self._scopes:
            return False
        scope = self._scopes[-1]
        root = scope.config.root
        if (
            self._trap is TrapState.TRAPPED
            and root is not None
            and not _within_subtree(node, root)
        ):
            self._record_trap_violation(
                scope.config.id, node, "focus-request-outside-trap", reason
            )
            return False
        if not self.eligible(node):
            return False
        return self._change_focus(scope, scope.focused, node, reason)

    def _record_trap_violation(
        self,
        scope_id: str,
        target: FocusNode | None,
        cause: str,
        reason: str,
    ) -> None:
        """Count and report one trap violation (AVUI-FOC-009): the counter,
        a focus.trap.violation event, and a diagnostic-sink line."""
        self._trap_violations += 1
        address = _address(target)
        self._deliver(
            self._emitter.emit(
                "focus.trap.violation",
                {
                    "scope": scope_id,
                    "target": address,
                    "cause": cause,
                    "reason": reason,
                },
                address,
                EventPhase.DIRECT,
            ),
            None,
        )
        self._diagnose(
            "focus trap violation (AVUI-FOC-009): "
            f"{cause} in modal scope {scope_id!r} "
            f"targeting {address!r} ({reason})"
        )

    def record_key_trap_violation(
        self, target: FocusNode | None, reason: str
    ) -> None:
        """Count a key event routed outside the trapping scope (AVUI-FOC-009).

        Key events never fall through a modal trap: the router consumes them
        and reports the anomaly here so it stays diagnosable."""
        if self._trap is not TrapState.TRAPPED:
            return
        scope = self.trapping_scope
        self._record_trap_violation(
            "" if scope is None else scope.id,
            target,
            "key-dispatch-outside-trap",
            reason,
        )

    def focus_next(self, reason: str = "traverse-next") -> bool:
        order = self.traversal_order
        if not order:
            return False
        current = self.focused
        if current not in order:
            target = order[0]
        else:
            target = order[(order.index(current) + 1) % len(order)]
        return self.request_focus(target, reason)

    def focus_previous(self, reason: str = "traverse-prev") -> bool:
        order = self.traversal_order
        if not order:
            return False
        current = self.focused
        if current not in order:
            target = order[-1]
        else:
            target = order[(order.index(current) - 1) % len(order)]
        return self.request_focus(target, reason)

    def focus_spatial(
        self, direction: Direction, reason: str = "spatial"
    ) -> bool:
        if not isinstance(direction, Direction):
            raise TypeError("spatial focus direction must be a Direction")
        if not self._scopes or not self._scopes[-1].config.spatial_nav:
            return False
        current = self.focused
        if current is None:
            return self.focus_next(reason)
        frame = current.frame_rect
        center_x = frame.origin.x + frame.size.width // 2
        center_y = frame.origin.y + frame.size.height // 2
        candidates: list[tuple[int, int, int, FocusNode]] = []
        for rank, node in enumerate(self.traversal_order):
            if node is current:
                continue
            candidate = node.frame_rect
            x = candidate.origin.x + candidate.size.width // 2
            y = candidate.origin.y + candidate.size.height // 2
            dx, dy = x - center_x, y - center_y
            primary, secondary = {
                Direction.RIGHT: (dx, abs(dy)),
                Direction.LEFT: (-dx, abs(dy)),
                Direction.DOWN: (dy, abs(dx)),
                Direction.UP: (-dy, abs(dx)),
            }[direction]
            if primary > 0:
                candidates.append((primary, secondary, rank, node))
        if not candidates:
            return False
        target = min(candidates, key=lambda value: value[:3])[3]
        return self.request_focus(target, reason)

    @property
    def focused(self) -> FocusNode | None:
        return None if not self._scopes else self._scopes[-1].focused

    def focus_state(self, node: FocusNode) -> Focus:
        focused = self.focused
        if focused is None:
            return Focus.UNFOCUSED
        if focused is node:
            return Focus.FOCUSED
        current = focused.parent
        while current is not None:
            if current is node:
                return Focus.FOCUS_WITHIN
            current = current.parent
        return Focus.UNFOCUSED

    @property
    def active_scope(self) -> ScopeConfig | None:
        return None if not self._scopes else self._scopes[-1].config

    @property
    def trapping_scope(self) -> ScopeConfig | None:
        """The topmost modal scope while TRAPPED (AVUI-FOC-009); else None.

        The active scope may be a non-modal scope pushed above the modal one;
        key routing clips at the trapping modal's root, not the topmost
        scope's."""
        if self._trap is not TrapState.TRAPPED:
            return None
        for scope in reversed(self._scopes):
            if scope.config.modal:
                return scope.config
        return None

    @property
    def scope_depth(self) -> int:
        return len(self._scopes)

    def set_outside_dismiss_handler(
        self, scope_id: str, handler: Callable[[], None] | None
    ) -> None:
        if not isinstance(scope_id, str):
            raise TypeError("focus scope ID must be a string")
        if handler is None:
            self._outside_dismiss_handlers.pop(scope_id, None)
        elif callable(handler):
            self._outside_dismiss_handlers[scope_id] = handler
        else:
            raise TypeError("outside-dismiss handler must be callable or None")

    def push_scope(
        self, config: ScopeConfig, reason: str = "scope-pushed"
    ) -> None:
        if not isinstance(config, ScopeConfig):
            raise TypeError("focus scope must be a ScopeConfig")
        was_trapped = self._trap is TrapState.TRAPPED
        scope = _ScopeState(config)
        self._scopes.append(scope)

        if config.modal:
            self._transition_to(TrapState.TRAPPING, config.id, reason)
        self._deliver(
            self._emitter.emit(
                "focus.scope.pushed",
                {"scope": config.id, "modal": config.modal, "reason": reason},
                phase=EventPhase.DIRECT,
            ),
            None,
        )

        target: FocusNode | None = None
        if (
            config.default_target is not None
            and config.root is not None
            and self.eligible_in(config.default_target, config.root)
        ):
            target = config.default_target
        else:
            order = self._traversal_order(scope)
            if order:
                target = order[0]
            elif (
                config.modal
                and config.root is not None
                and config.root.focusable
                and self.eligible_in(config.root, config.root)
            ):
                target = config.root

        if config.modal and target is None:
            self._deliver(
                self._emitter.emit(
                    "focus.trap.empty",
                    {"scope": config.id, "reason": reason},
                    phase=EventPhase.DIRECT,
                ),
                None,
            )
            self._transition_to(TrapState.RESTORING, config.id, "trap-empty")
            self._scopes.pop()
            self._transition_to(
                TrapState.TRAPPED if was_trapped else TrapState.UNTRAPPED,
                config.id,
                "trap-unwound",
            )
            return
        if target is not None:
            self._change_focus(scope, None, target, reason)
        if config.modal:
            self._transition_to(TrapState.TRAPPED, config.id, "trap-engaged")

    def _relocate(
        self, scope: _ScopeState, from_node: FocusNode | None
    ) -> FocusNode | None:
        root = scope.config.root
        if root is None:
            return None
        # Owner decision 2026-09-28 ("traversal"): relocation follows the
        # traversal order (tab-index aware, with wrap), not declaration
        # preorder. The departing node itself is skipped because it is no
        # longer eligible; every other node keeps its traversal position.
        positioned = _preorder(root)
        positioned.sort(
            key=lambda node: (
                0 if node.tab_index > 0 else 1,
                node.tab_index if node.tab_index > 0 else 0,
            )
        )
        if from_node is not None and from_node in positioned:
            position = positioned.index(from_node)
            for node in positioned[position + 1 :]:
                if node is not from_node and self.eligible_in(node, root):
                    return node
            for node in positioned[:position]:
                if node is not from_node and self.eligible_in(node, root):
                    return node
        default = scope.config.default_target
        if default is not None and self.eligible_in(default, root):
            return default
        if root.focusable and self.eligible_in(root, root):
            return root
        order = self._traversal_order(scope)
        return None if not order else order[0]

    def pop_scope(self, reason: str = "scope-popped") -> bool:
        if not self._scopes:
            return False
        popped = self._scopes.pop()
        self._outside_dismiss_handlers.pop(popped.config.id, None)
        if popped.config.modal:
            self._transition_to(TrapState.RESTORING, popped.config.id, reason)
        if self._scopes:
            restored = self._scopes[-1]
            target = restored.focused
            root = restored.config.root
            if root is not None and (
                target is None or not self.eligible_in(target, root)
            ):
                target = self._relocate(restored, target)
            self._change_focus(restored, None, target, reason)
        self._deliver(
            self._emitter.emit(
                "focus.scope.restored",
                {"scope": popped.config.id, "reason": reason},
                phase=EventPhase.DIRECT,
            ),
            None,
        )
        if popped.config.modal:
            nested = bool(self._scopes and self._scopes[-1].config.modal)
            self._transition_to(
                TrapState.TRAPPED if nested else TrapState.UNTRAPPED,
                popped.config.id,
                reason,
            )
        return True

    def suspend_scopes(self) -> SuspendedStack:
        snapshot = SuspendedStack(tuple(self._scopes), self._trap)
        self._scopes = []
        self._trap = TrapState.UNTRAPPED
        return snapshot

    def restore_scopes(self, stack: SuspendedStack) -> None:
        if not isinstance(stack, SuspendedStack):
            raise TypeError("focus restore requires a SuspendedStack")
        self._scopes = list(stack._scopes)
        self._trap = stack._trap
        for scope in self._scopes:
            config = scope.config
            root = config.root
            if root is not None and not root.mounted:
                root = None
            default = config.default_target
            if default is not None and (
                not default.mounted
                or root is None
                or not _within_subtree(default, root)
            ):
                default = None
            focused = scope.focused
            if focused is not None and (
                not focused.mounted
                or root is None
                or not _within_subtree(focused, root)
            ):
                focused = None
            if root is not config.root or default is not config.default_target:
                scope.config = ScopeConfig(
                    config.id,
                    root,
                    default,
                    config.modal,
                    config.outside_press,
                    config.spatial_nav,
                )
            scope.focused = focused
        if self._scopes:
            scope = self._scopes[-1]
            root = scope.config.root
            if root is not None and (
                scope.focused is None or not self.eligible_in(scope.focused, root)
            ):
                target = self._relocate(scope, scope.focused)
                self._change_focus(scope, None, target, "scope-restored")

    def notify_unmounted(self, root: FocusNode) -> None:
        """Clear strong scope references before a Python widget subtree detaches."""

        removed = set(map(id, _preorder(root)))
        for scope in self._scopes:
            config = scope.config
            scope_root = None if config.root is not None and id(config.root) in removed else config.root
            default = (
                None
                if config.default_target is not None and id(config.default_target) in removed
                else config.default_target
            )
            if scope_root is not config.root or default is not config.default_target:
                scope.config = ScopeConfig(
                    config.id,
                    scope_root,
                    default,
                    config.modal,
                    config.outside_press,
                    config.spatial_nav,
                )
            if scope.focused is not None and id(scope.focused) in removed:
                scope.focused = None

    def reevaluate(self, reason: str = "eligibility-lost") -> None:
        if not self._scopes:
            return
        scope = self._scopes[-1]
        current = scope.focused
        root = scope.config.root
        if current is not None and root is not None and self.eligible_in(current, root):
            return
        target = None if root is None else self._relocate(scope, current)
        if target is None:
            self._change_focus(scope, current, None, reason)
            self._diagnose(
                f"focus relocation exhausted in scope {scope.config.id!r}: "
                f"no eligible widget ({reason})"
            )
            if self._trap is TrapState.TRAPPED:
                self._deliver(
                    self._emitter.emit(
                        "focus.trap.empty",
                        {"scope": scope.config.id, "reason": reason},
                        phase=EventPhase.DIRECT,
                    ),
                    None,
                )
                self.pop_scope("trap-emptied")
            return
        self._change_focus(scope, current, target, reason)

    def outside_pointer_press(self) -> bool:
        if self._trap is not TrapState.TRAPPED or not self._scopes:
            return False
        scope = self._scopes[-1]
        if scope.config.outside_press is OutsidePressPolicy.DISMISS:
            dismissed = self._outside_dismiss_handlers.get(scope.config.id)
            self.pop_scope("outside-press-dismiss")
            if dismissed is not None:
                dismissed()
            return True
        self._trap_violations += 1
        self._deliver(
            self._emitter.emit(
                "focus.trap.violation",
                {
                    "scope": scope.config.id,
                    "cause": "pointer-press-outside-trap",
                    "policy": "reject",
                },
                phase=EventPhase.DIRECT,
            ),
            None,
        )
        self._diagnose(
            "focus trap violation (AVUI-FOC-009): "
            f"pointer-press-outside-trap in modal scope "
            f"{scope.config.id!r} (policy reject)"
        )
        return True

    @property
    def trap_state(self) -> TrapState:
        return self._trap

    @property
    def trap_violations(self) -> int:
        return self._trap_violations

    @property
    def transitions(self) -> tuple[TrapTransition, ...]:
        return tuple(self._transitions)
