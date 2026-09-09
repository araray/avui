"""Local acceptance framework error contracts (AVUI-TEST-032/034 foundations).

The framework is local tooling under ``tests/`` and deliberately defines its
own exception hierarchy instead of raising production errors, so the pure
modules stay importable without the ``avui`` package.
"""

from __future__ import annotations


class FrameworkError(Exception):
    """Base class for every local acceptance framework failure."""


class RegistrationError(FrameworkError):
    """A scenario definition or quarantine entry violates the contract."""


class QuarantineExpiredError(FrameworkError):
    """A quarantined scenario passed its expiry milestone.

    Per AVUI-TEST-034 the quarantine MUST be dispositioned at a phase gate;
    running it anyway would silently retry a nondeterministic scenario.
    """


class ScenarioTimeoutError(FrameworkError):
    """A step exceeded its virtual-time deadline."""


class ScenarioAssertionError(FrameworkError):
    """A step assertion failed; expected/observed ride on the exception."""


class ResultError(FrameworkError):
    """A result document violates the closed result shape or integrity."""


class ArtifactBudgetError(FrameworkError):
    """The bounded artifact directory budget was exhausted."""


__all__ = [
    "ArtifactBudgetError",
    "FrameworkError",
    "QuarantineExpiredError",
    "RegistrationError",
    "ResultError",
    "ScenarioAssertionError",
    "ScenarioTimeoutError",
]
