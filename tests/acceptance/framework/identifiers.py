"""Closed identifier contracts for scenarios and requirements (AVUI-TEST-033).

Scenario IDs and requirement IDs are the join keys between result records and
the traceability matrix, so both are validated exactly at registration time.
"""

from __future__ import annotations

import re

from .errors import RegistrationError

# Acceptance scenario IDs follow the Table 16.7 ``AC-`` family convention.
SCENARIO_ID_PATTERN = re.compile(r"^AC-[A-Z0-9]{1,32}(?:-[A-Z0-9]{1,32})*$")
# Requirement IDs are exact catalog rows, e.g. ``AVUI-TEST-029``.
REQUIREMENT_ID_PATTERN = re.compile(r"^AVUI-[A-Z0-9]{1,16}-[0-9]{3}$")
# Milestones order the quarantine expiry checks (``M0``..``M99``).
MILESTONE_PATTERN = re.compile(r"^M[0-9]{1,2}$")

_MAX_ID_LENGTH = 64


def validate_scenario_id(value: object) -> str:
    """Return ``value`` when it is a well-formed unique scenario ID."""

    if not isinstance(value, str) or not SCENARIO_ID_PATTERN.fullmatch(value):
        raise RegistrationError(
            f"scenario ID must match {SCENARIO_ID_PATTERN.pattern!r}, got {value!r}",
        )
    if len(value) > _MAX_ID_LENGTH:
        raise RegistrationError("scenario ID exceeds the 64-character bound")
    return value


def validate_requirement_ids(values: object) -> tuple[str, ...]:
    """Return exact, non-empty, duplicate-free requirement IDs."""

    if not isinstance(values, (tuple, list)) or not values:
        raise RegistrationError(
            "a scenario must evidence at least one exact requirement ID",
        )
    validated: list[str] = []
    for value in values:
        if not isinstance(value, str) or not REQUIREMENT_ID_PATTERN.fullmatch(value):
            raise RegistrationError(
                f"requirement ID must match {REQUIREMENT_ID_PATTERN.pattern!r}, "
                f"got {value!r}",
            )
        if value in validated:
            raise RegistrationError(f"duplicate requirement ID {value!r}")
        validated.append(value)
    return tuple(validated)


def validate_milestone(value: object) -> str:
    """Return ``value`` when it is a comparable milestone label."""

    if not isinstance(value, str) or not MILESTONE_PATTERN.fullmatch(value):
        raise RegistrationError(
            f"milestone must match {MILESTONE_PATTERN.pattern!r}, got {value!r}",
        )
    return value


def milestone_order(value: str) -> int:
    """Return the numeric ordering key of a validated milestone label."""

    validate_milestone(value)
    return int(value[1:])


__all__ = [
    "MILESTONE_PATTERN",
    "REQUIREMENT_ID_PATTERN",
    "SCENARIO_ID_PATTERN",
    "milestone_order",
    "validate_milestone",
    "validate_requirement_ids",
    "validate_scenario_id",
]
