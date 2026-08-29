"""Widget-node hit testing and two-phase event routing."""

from .channels import ChannelCallback, ChannelHub, ChannelSubscribeResult
from .node import (
    EventNode,
    HitResult,
    PointerPolicy,
    chain_to,
    effectively_visible,
    hit_test,
    preorder,
    within_subtree,
)
from .router import EventContext, EventHandler, EventRouter

__all__ = [
    "ChannelCallback",
    "ChannelHub",
    "ChannelSubscribeResult",
    "EventContext",
    "EventHandler",
    "EventNode",
    "EventRouter",
    "HitResult",
    "PointerPolicy",
    "chain_to",
    "effectively_visible",
    "hit_test",
    "preorder",
    "within_subtree",
]
