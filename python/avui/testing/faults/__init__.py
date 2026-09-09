"""Local fault-injection harness for AVUI-TEST-008 evidence.

Importing this package has no side effects. Run the suite explicitly via
``python -m avui.testing.faults`` or by driving :class:`FaultSuite` from a
test. Production gaps exposed by a scenario are evidence to be routed, not
fixed here.
"""

from .config import MODES, FaultConfig
from .evidence import Check, ScenarioEvidence
from .result import (
    SCHEMA_ID,
    canonical_result_json,
    schema_document,
    schema_json,
    validate_result,
    write_result,
)
from .runner import FaultSuite
from .scenarios import SCENARIO_IDS, SCENARIO_REGISTRY

__all__ = [
    "MODES",
    "SCHEMA_ID",
    "SCENARIO_IDS",
    "SCENARIO_REGISTRY",
    "Check",
    "FaultConfig",
    "FaultSuite",
    "ScenarioEvidence",
    "canonical_result_json",
    "schema_document",
    "schema_json",
    "validate_result",
    "write_result",
]
