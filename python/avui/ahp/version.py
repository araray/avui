"""AHP protocol version model: strict SemVer parsing and the initialize-time
negotiation of AHP 0.8.0 (AVUI-AHP-008). AHP is pre-1.0 and tracked with
SemVer negotiation: each side declares a supported range and the session
proceeds at the highest mutually supported version; an empty intersection
fails negotiation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from avui.errors import ProtocolError

AHP_PROTOCOL_VERSION: Final = "0.8.0"

_MAX_VERSION_CHARS: Final = 32
_MAX_COMPONENT: Final = 9999


class AhpError(ProtocolError):
    """An AHP declaration, message, or transition is invalid."""


@dataclass(frozen=True, slots=True)
class SemanticVersion:
    major: int
    minor: int
    patch: int

    def __post_init__(self) -> None:
        for component in (self.major, self.minor, self.patch):
            if type(component) is not int or not 0 <= component <= _MAX_COMPONENT:
                raise AhpError("version components must be within 0..9999")

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"

    def to_json(self) -> str:
        return str(self)

    @classmethod
    def parse(cls, text: str) -> SemanticVersion:
        """Strict "MAJOR.MINOR.PATCH" numeric form; rejects malformed or
        oversized input instead of partially parsing it."""
        if not isinstance(text, str) or not text or len(text) > _MAX_VERSION_CHARS:
            raise AhpError("version must be bounded text")
        parts = text.split(".")
        if len(parts) != 3:
            raise AhpError("version must have exactly three components")
        components: list[int] = []
        for part in parts:
            if (
                not part
                or not part.isdigit()
                or (len(part) > 1 and part.startswith("0"))
                or len(part) > 4
            ):
                raise AhpError("version components must be plain decimals")
            components.append(int(part))
        return cls(components[0], components[1], components[2])


@dataclass(frozen=True, slots=True)
class VersionRange:
    """Inclusive supported-version range declared at initialize."""

    minimum: SemanticVersion
    maximum: SemanticVersion

    def __post_init__(self) -> None:
        if not isinstance(self.minimum, SemanticVersion) or not isinstance(
            self.maximum, SemanticVersion
        ):
            raise TypeError("version range endpoints must be SemanticVersion")
        if (self.maximum.major, self.maximum.minor, self.maximum.patch) < (
            self.minimum.major,
            self.minimum.minor,
            self.minimum.patch,
        ):
            raise AhpError("version range maximum is below the minimum")

    @classmethod
    def pinned(cls, version: SemanticVersion) -> VersionRange:
        return cls(version, version)

    def contains(self, version: SemanticVersion) -> bool:
        key = (version.major, version.minor, version.patch)
        return (
            (self.minimum.major, self.minimum.minor, self.minimum.patch)
            <= key
            <= (self.maximum.major, self.maximum.minor, self.maximum.patch)
        )

    def to_json(self) -> dict[str, object]:
        return {"minimum": str(self.minimum), "maximum": str(self.maximum)}


def negotiate_version(
    client: VersionRange, host: VersionRange
) -> SemanticVersion | None:
    """Highest mutually supported version, or None when the intersection is
    empty (negotiation failure)."""
    highest = min(
        (client.maximum.major, client.maximum.minor, client.maximum.patch),
        (host.maximum.major, host.maximum.minor, host.maximum.patch),
    )
    candidate = SemanticVersion(*highest)
    if client.contains(candidate) and host.contains(candidate):
        return candidate
    return None
