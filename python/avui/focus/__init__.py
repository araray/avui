"""Central focus eligibility, traversal, scopes, and modal trapping."""

from .manager import (
    Direction,
    FocusDelivery,
    FocusManager,
    FocusNode,
    OutsidePressPolicy,
    ScopeConfig,
    SuspendedStack,
    TrapState,
    TrapTransition,
)

__all__ = [
    "Direction",
    "FocusDelivery",
    "FocusManager",
    "FocusNode",
    "OutsidePressPolicy",
    "ScopeConfig",
    "SuspendedStack",
    "TrapState",
    "TrapTransition",
]
