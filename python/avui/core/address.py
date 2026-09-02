"""Canonical ``avui://`` control-object addresses.

This module implements Schema 3.1 and Table 3.10 from the conceptual model:
segments use a one-pass UTF-8 percent codec, comparison uses canonical
decode/re-encode form, and only the published object-class chains are valid
(AVUI-CTL-003/004/007).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from avui.errors import ValidationError

_SCHEME = "avui://"
_UNRESERVED = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)
_HEX = frozenset("0123456789abcdefABCDEF")
_KNOWN_CLASSES = frozenset(
    {
        "approval",
        "binding",
        "command",
        "diagnostic",
        "model",
        "overlay",
        "provider",
        "selection",
        "semantree",
        "session",
        "snapshot",
        "tag",
        "view",
        "widget",
    }
)


class AddressErrorReason(str, Enum):
    INVALID_SCHEME = "InvalidScheme"
    MISSING_APP_SCOPE = "MissingAppScope"
    EMPTY_SEGMENT = "EmptySegment"
    MALFORMED_PERCENT_ESCAPE = "MalformedPercentEscape"
    INVALID_UTF8 = "InvalidUtf8"
    RESERVED_SEGMENT = "ReservedSegment"
    UNKNOWN_CLASS = "UnknownClass"
    INVALID_CHAIN = "InvalidChain"


class AddressError(ValidationError):
    """Typed address failure carrying the violated codec/chain rule."""

    def __init__(self, reason: AddressErrorReason, detail: str) -> None:
        if not isinstance(reason, AddressErrorReason):
            raise TypeError("address error reason must be an AddressErrorReason")
        if not isinstance(detail, str):
            raise TypeError("address error detail must be a string")
        self.reason = reason
        super().__init__(detail)


@dataclass(frozen=True, slots=True)
class Address:
    """A parsed address with decoded application and object identifiers."""

    app: str
    chain: tuple[tuple[str, str], ...] = ()

    @property
    def object_class(self) -> str:
        return "app" if not self.chain else self.chain[-1][0]


def encode_segment(raw: str) -> str:
    """Encode one identifier exactly once using uppercase percent escapes."""

    if not isinstance(raw, str):
        raise TypeError("address segment must be a string")
    try:
        octets = raw.encode("utf-8", errors="strict")
    except UnicodeEncodeError as error:
        raise AddressError(
            AddressErrorReason.INVALID_UTF8,
            "avui address: segment is not well-formed Unicode",
        ) from error
    return "".join(
        chr(octet) if octet in _UNRESERVED else f"%{octet:02X}"
        for octet in octets
    )


def decode_segment(encoded: str) -> str:
    """Decode one segment exactly once, accepting either percent-hex case."""

    if not isinstance(encoded, str):
        raise TypeError("encoded address segment must be a string")
    if not encoded:
        raise AddressError(
            AddressErrorReason.EMPTY_SEGMENT,
            "avui address: empty segment",
        )

    octets = bytearray()
    offset = 0
    while offset < len(encoded):
        character = encoded[offset]
        if character == "%":
            if (
                offset + 2 >= len(encoded)
                or encoded[offset + 1] not in _HEX
                or encoded[offset + 2] not in _HEX
            ):
                raise AddressError(
                    AddressErrorReason.MALFORMED_PERCENT_ESCAPE,
                    "avui address: malformed percent escape",
                )
            octets.append(int(encoded[offset + 1 : offset + 3], 16))
            offset += 3
            continue
        codepoint = ord(character)
        if codepoint not in _UNRESERVED:
            raise AddressError(
                AddressErrorReason.MALFORMED_PERCENT_ESCAPE,
                "avui address: raw non-unreserved octet in segment",
            )
        octets.append(codepoint)
        offset += 1

    try:
        decoded = bytes(octets).decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise AddressError(
            AddressErrorReason.INVALID_UTF8,
            "avui address: segment octets are not valid UTF-8",
        ) from error
    if decoded in {".", ".."}:
        raise AddressError(
            AddressErrorReason.RESERVED_SEGMENT,
            f"avui address: reserved segment {decoded!r}",
        )
    return decoded


def parse_address(address: str) -> Address:
    """Parse and validate Schema 3.1 plus the Table 3.10 chain matrix."""

    if not isinstance(address, str):
        raise TypeError("avui address must be a string")
    if not address.startswith(_SCHEME):
        raise AddressError(
            AddressErrorReason.INVALID_SCHEME,
            "avui address: missing avui:// scheme",
        )
    path = address.removeprefix(_SCHEME)
    if not path:
        raise AddressError(
            AddressErrorReason.MISSING_APP_SCOPE,
            "avui address: missing app/{app} scope",
        )
    segments = path.split("/")
    if len(segments) < 2 or segments[0] != "app":
        raise AddressError(
            AddressErrorReason.MISSING_APP_SCOPE,
            "avui address: must start with app/{app}",
        )
    if len(segments) % 2 != 0:
        raise AddressError(
            AddressErrorReason.INVALID_CHAIN,
            "avui address: dangling class without segment",
        )

    app = decode_segment(segments[1])
    chain: list[tuple[str, str]] = []
    for offset in range(2, len(segments), 2):
        object_class = segments[offset]
        if object_class not in _KNOWN_CLASSES:
            raise AddressError(
                AddressErrorReason.UNKNOWN_CLASS,
                f"avui address: unknown class {object_class!r}",
            )
        chain.append((object_class, decode_segment(segments[offset + 1])))

    if not chain:
        return Address(app)
    if len(chain) == 1:
        if chain[0][0] == "widget":
            raise AddressError(
                AddressErrorReason.INVALID_CHAIN,
                "avui address: widget requires a view or overlay parent scope",
            )
        return Address(app, tuple(chain))
    if not (
        len(chain) == 2
        and chain[0][0] in {"view", "overlay"}
        and chain[1][0] == "widget"
    ):
        raise AddressError(
            AddressErrorReason.INVALID_CHAIN,
            "avui address: chain matches no row of Table 3.10",
        )
    return Address(app, tuple(chain))


def validate_address(address: object) -> bool:
    """Return whether *address* is a valid control-object address."""

    if not isinstance(address, str):
        return False
    try:
        parse_address(address)
    except (AddressError, TypeError):
        return False
    return True


def address_to_string(address: Address) -> str:
    """Serialize a parsed address to canonical comparison form."""

    if not isinstance(address, Address):
        raise TypeError("address serialization requires an Address")
    output = f"{_SCHEME}app/{encode_segment(address.app)}"
    for object_class, identifier in address.chain:
        if not isinstance(object_class, str) or not isinstance(identifier, str):
            raise TypeError("address chain entries must contain strings")
        output += f"/{object_class}/{encode_segment(identifier)}"
    # Address is intentionally an ordinary value type, so validate manually
    # constructed instances before treating their serialization as canonical.
    parse_address(output)
    return output


def canonicalize_address(address: str) -> str:
    """Return the minimal, uppercase-hex comparison form of *address*."""

    return address_to_string(parse_address(address))


__all__ = [
    "Address",
    "AddressError",
    "AddressErrorReason",
    "address_to_string",
    "canonicalize_address",
    "decode_segment",
    "encode_segment",
    "parse_address",
    "validate_address",
]
