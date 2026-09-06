"""Canonical SemVer and framework-range admission (Table 14.9, AVUI-PLG-012).

The patterns below are the frozen ``avui.registry-entry/v1`` grammars for the
``version`` and ``framework`` members. Validation accepts exactly what the
frozen pattern accepts; range evaluation gives the comparators deterministic,
documented semantics:

- Missing minor/patch parts are read as zeros (``^1`` is ``^1.0.0``).
- Caret ``^`` raises the left-most non-zero element; tilde ``~`` fixes the
  major and raises the minor.
- Wildcard parts (``*``, ``x``, ``X``) form a half-open band: ``=1.x`` is
  ``>=1.0.0 <2.0.0``; parts after the first wildcard are inert (``1.x.3`` is
  the band ``1.x``); a wildcard major is unconstrained; ``>1.x`` is the
  exclusive successor band ``>=2.0.0`` and ``<=1.x`` is ``<2.0.0``.
- Prerelease on a comparator operand is carried through for exact bounds and
  ignored for wildcard bands.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from avui.errors import ArgumentError

SEMVER_PATTERN = (
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
FRAMEWORK_RANGE_PATTERN = (
    r"^(?:\^|~|>=|<=|>|<|=)?(?:0|[1-9][0-9]*|\*|x|X)"
    r"(?:\.(?:0|[1-9][0-9]*|\*|x|X))?(?:\.(?:0|[1-9][0-9]*|\*|x|X))?"
    r"(?:-[0-9A-Za-z.-]+)?"
    r"(?: +(?:\^|~|>=|<=|>|<|=)?(?:0|[1-9][0-9]*|\*|x|X)"
    r"(?:\.(?:0|[1-9][0-9]*|\*|x|X))?(?:\.(?:0|[1-9][0-9]*|\*|x|X))?"
    r"(?:-[0-9A-Za-z.-]+)?)*"
    r"(?: *\|\| *(?:\^|~|>=|<=|>|<|=)?(?:0|[1-9][0-9]*|\*|x|X)"
    r"(?:\.(?:0|[1-9][0-9]*|\*|x|X))?(?:\.(?:0|[1-9][0-9]*|\*|x|X))?"
    r"(?:-[0-9A-Za-z.-]+)?"
    r"(?: +(?:\^|~|>=|<=|>|<|=)?(?:0|[1-9][0-9]*|\*|x|X)"
    r"(?:\.(?:0|[1-9][0-9]*|\*|x|X))?(?:\.(?:0|[1-9][0-9]*|\*|x|X))?"
    r"(?:-[0-9A-Za-z.-]+)?)*)*$"
)
MAX_RANGE_CHARACTERS = 256

_SEMVER = re.compile(SEMVER_PATTERN)
_RANGE_GRAMMAR = re.compile(FRAMEWORK_RANGE_PATTERN)
_COMPARATOR = re.compile(r"(\^|~|>=|<=|>|<|=)?(.+)")
_WILDCARDS = {"*", "x", "X"}

_SOURCE = "avui.plugins.semver"


@dataclass(frozen=True, slots=True)
class SemanticVersion:
    """One parsed semantic version; ordered per SemVer 2.0.0 precedence."""

    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()

    def key(self) -> tuple[int, int, int, tuple[str, ...]]:
        return (self.major, self.minor, self.patch, self.prerelease)


def _range_error(message: str, parameter: str) -> ArgumentError:
    return ArgumentError(message, parameter=parameter, source=_SOURCE)


def parse_semver(
    value: str, *, parameter: str = "version", source: str = _SOURCE
) -> SemanticVersion:
    """Parse a frozen-grammar semantic version string."""

    if not isinstance(value, str):
        raise _range_error("semantic version must be text", parameter)
    match = _SEMVER.fullmatch(value)
    if match is None:
        raise _range_error(f"invalid semantic version {value!r}", parameter)
    raw_prerelease = value.split("-", 1)[1].split("+", 1)[0] if "-" in value else ""
    prerelease = tuple(raw_prerelease.split(".")) if raw_prerelease else ()
    return SemanticVersion(
        int(match.group(1)), int(match.group(2)), int(match.group(3)), prerelease
    )


def compare_semver(left: str, right: str) -> int:
    """Return -1, 0, or 1 comparing two versions per SemVer precedence."""

    parsed_left = parse_semver(left, parameter="left")
    parsed_right = parse_semver(right, parameter="right")
    if parsed_left.key()[:3] != parsed_right.key()[:3]:
        return -1 if parsed_left.key()[:3] < parsed_right.key()[:3] else 1
    left_pre, right_pre = parsed_left.prerelease, parsed_right.prerelease
    if left_pre == right_pre:
        return 0
    if not left_pre:
        return 1
    if not right_pre:
        return -1
    for left_item, right_item in zip(left_pre, right_pre):
        if left_item == right_item:
            continue
        left_numeric = left_item.isdigit()
        right_numeric = right_item.isdigit()
        if left_numeric and right_numeric:
            return -1 if int(left_item) < int(right_item) else 1
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return -1 if left_item < right_item else 1
    if len(left_pre) == len(right_pre):
        return 0
    return -1 if len(left_pre) < len(right_pre) else 1


def validate_framework_range(
    value: str, *, parameter: str = "framework"
) -> None:
    """Validate a framework range against the frozen grammar."""

    if not isinstance(value, str):
        raise _range_error("framework version range must be text", parameter)
    if not 0 < len(value) <= MAX_RANGE_CHARACTERS:
        raise _range_error(
            f"framework version range must be 1..{MAX_RANGE_CHARACTERS} characters",
            parameter,
        )
    if _RANGE_GRAMMAR.fullmatch(value) is None:
        raise _range_error(
            f"invalid framework version range {value!r}", parameter
        )


@dataclass(frozen=True, slots=True)
class _Bound:
    operator: str
    version: str


def _zero_filled(parts: list[str]) -> str:
    return "{}.{}.{}".format(
        int(parts[0]),
        int(parts[1]) if len(parts) > 1 and parts[1] not in _WILDCARDS else 0,
        int(parts[2]) if len(parts) > 2 and parts[2] not in _WILDCARDS else 0,
    )


def _incremented(parts: list[str]) -> str:
    major = int(parts[0])
    if len(parts) == 1 or parts[1] in _WILDCARDS:
        # The wildcard sits in the minor slot: the band ends at the next major.
        return f"{major + 1}.0.0"
    minor = int(parts[1])
    if len(parts) == 2 or parts[2] in _WILDCARDS:
        # The wildcard sits in the patch slot: the band ends at minor+1.
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{int(parts[2]) + 1}"


def _comparator_bounds(operator: str, partial: str) -> tuple[_Bound, ...]:
    # Documented wildcard semantics: parts after the first wildcard are inert
    # ("1.x.3" is the band "1.x"); a wildcard major is unconstrained.
    bare = partial.split("-", 1)[0] if "-" in partial else partial
    parts = bare.split(".")
    if parts[0] in _WILDCARDS:
        return ()
    wildcard_index = next(
        (index for index, part in enumerate(parts) if part in _WILDCARDS), None
    )
    wildcard = wildcard_index is not None
    concrete = parts if wildcard_index is None else parts[: wildcard_index + 1]
    if operator == "^":
        major, minor = int(concrete[0]), int(concrete[1]) if len(concrete) > 1 else 0
        if major > 0:
            return (_Bound(">=", _zero_filled(concrete)), _Bound("<", f"{major + 1}.0.0"))
        if minor > 0:
            return (_Bound(">=", _zero_filled(concrete)), _Bound("<", f"0.{minor + 1}.0"))
        return (_Bound(">=", _zero_filled(concrete)), _Bound("<", _incremented(concrete)))
    if operator == "~":
        return (_Bound(">=", _zero_filled(concrete)), _Bound("<", _incremented(concrete)))
    if operator in {"=", ""}:
        if wildcard:
            return (
                _Bound(">=", _zero_filled(concrete)),
                _Bound("<", _incremented(concrete)),
            )
        return (_Bound("=", partial),)
    if operator == ">":
        if wildcard:
            return (_Bound(">=", _incremented(concrete)),)
        return (_Bound(">", partial),)
    if operator == ">=":
        return (_Bound(">=", _zero_filled(concrete)),)
    if operator == "<":
        if wildcard:
            return (_Bound("<", _zero_filled(concrete)),)
        return (_Bound("<", partial),)
    # "<=" over a wildcard band admits the whole band, i.e. "<2.0.0".
    if wildcard:
        return (_Bound("<", _incremented(concrete)),)
    return (_Bound("<=", partial),)


def framework_version_satisfies(version: str, framework_range: str) -> bool:
    """Return whether *version* is admitted by *framework_range* (PLG-012)."""

    parse_semver(version, parameter="version")
    validate_framework_range(framework_range, parameter="framework_range")
    for alternative in framework_range.split("||"):
        accepted = True
        for token in alternative.split():
            match = _COMPARATOR.fullmatch(token)
            if match is None:  # Grammar check above guarantees a match.
                return False
            for bound in _comparator_bounds(match.group(1) or "=", match.group(2)):
                compared = compare_semver(version, bound.version)
                if bound.operator == "=":
                    accepted = accepted and compared == 0
                elif bound.operator == "<":
                    accepted = accepted and compared < 0
                elif bound.operator == "<=":
                    accepted = accepted and compared <= 0
                elif bound.operator == ">":
                    accepted = accepted and compared > 0
                else:
                    accepted = accepted and compared >= 0
        if accepted:
            return True
    return False


__all__ = [
    "FRAMEWORK_RANGE_PATTERN",
    "MAX_RANGE_CHARACTERS",
    "SEMVER_PATTERN",
    "SemanticVersion",
    "compare_semver",
    "framework_version_satisfies",
    "parse_semver",
    "validate_framework_range",
]
