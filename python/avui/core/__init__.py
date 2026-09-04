"""Backend-neutral core value types for AVUI/Python."""

from .address import (
    Address,
    AddressError,
    AddressErrorReason,
    address_to_string,
    canonicalize_address,
    decode_segment,
    encode_segment,
    parse_address,
    validate_address,
)
from avui.geometry import Point, Rect, Size
from .persistence import PersistenceField, Sensitivity, WidgetPersistedField
from .state import Availability, Enablement, Focus, Lifecycle, Visibility

__all__ = [
    "Address",
    "AddressError",
    "AddressErrorReason",
    "Availability",
    "Enablement",
    "Focus",
    "Lifecycle",
    "Point",
    "PersistenceField",
    "Rect",
    "Size",
    "Sensitivity",
    "Visibility",
    "WidgetPersistedField",
    "address_to_string",
    "canonicalize_address",
    "decode_segment",
    "encode_segment",
    "parse_address",
    "validate_address",
]
