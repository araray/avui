"""AVUI/Python AHP adapter core (AVUI-AHP-001…012/014): embedded-host and
client modes over the neutral adapter-host seam. Wire transports
(AVUI-AHP-013) are a separate layer; this package is transport-agnostic.
The package is absent from a minimal core install and is never imported by
core startup.
"""

from __future__ import annotations

from .channel import (
    AcceptedAction,
    ApplyOutcome,
    ChannelCatchUp,
    ChannelLog,
    ChannelSnapshot,
    PeerMessage,
    stale_action_error,
)
from .client import (
    AhpChannelExpectation,
    AhpChannelStatus,
    AhpClientCore,
    AhpClientOpenResult,
    AhpClientOptions,
    AhpHostHello,
    AhpRejectionRecord,
    FrameObserver,
    StreamResult,
)
from .host import (
    AhpActionAuditRecord,
    AhpChannelDeclaration,
    AhpHostCore,
    AhpHostOptions,
    AhpNegotiationResult,
    AhpPeerHello,
    AhpPeerView,
    PeerSink,
    SubmitOutcome,
)
from .reducer import (
    HOST_CLIENT_ID,
    MAX_ACTION_KIND_CHARS,
    MAX_ACTION_PAYLOAD_BYTES,
    MAX_AHP_ACTION_AUDIT_RECORDS,
    MAX_CHANNEL_URI_CHARS,
    MAX_CLIENT_ID_CHARS,
    MAX_DIAGNOSTIC_CHARS,
    ActionOrigin,
    ChannelAction,
    ChannelPrecondition,
    ChannelReducer,
    ReducerBounds,
    json_bytes,
    json_plain,
    sanitize_identifier_component,
    validate_channel_uri,
)
from .version import (
    AHP_PROTOCOL_VERSION,
    AhpError,
    SemanticVersion,
    VersionRange,
    negotiate_version,
)

__all__ = [
    "AHP_PROTOCOL_VERSION",
    "HOST_CLIENT_ID",
    "MAX_ACTION_KIND_CHARS",
    "MAX_ACTION_PAYLOAD_BYTES",
    "MAX_AHP_ACTION_AUDIT_RECORDS",
    "MAX_CHANNEL_URI_CHARS",
    "MAX_CLIENT_ID_CHARS",
    "MAX_DIAGNOSTIC_CHARS",
    "AcceptedAction",
    "ActionOrigin",
    "AhpActionAuditRecord",
    "AhpChannelDeclaration",
    "AhpChannelExpectation",
    "AhpChannelStatus",
    "AhpClientCore",
    "AhpClientOpenResult",
    "AhpClientOptions",
    "AhpError",
    "AhpHostCore",
    "AhpHostHello",
    "AhpHostOptions",
    "AhpNegotiationResult",
    "AhpPeerHello",
    "AhpPeerView",
    "AhpRejectionRecord",
    "ApplyOutcome",
    "ChannelAction",
    "ChannelCatchUp",
    "ChannelLog",
    "ChannelPrecondition",
    "ChannelReducer",
    "ChannelSnapshot",
    "FrameObserver",
    "PeerMessage",
    "PeerSink",
    "ReducerBounds",
    "SemanticVersion",
    "StreamResult",
    "SubmitOutcome",
    "VersionRange",
    "json_bytes",
    "json_plain",
    "negotiate_version",
    "sanitize_identifier_component",
    "stale_action_error",
    "validate_channel_uri",
]
