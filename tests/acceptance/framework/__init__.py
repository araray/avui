"""Local acceptance/result framework contract (B06 F0, AVUI-TEST-029/032-034).

Owns the scenario/result contract shared by every B06 local evidence layer:
unique scenario IDs with exact requirement IDs, deterministic
setup/steps/assertions/cleanup, virtual-time/headless and recording adapters,
closed pass/fail/skip/quarantined states with permitted reasons,
first-difference artifacts, exact environment records, result integrity over
canonical JSON, and a bounded local artifact directory.

Import this package without side effects; the ``avui``-dependent adapters
live in :mod:`framework.adapters` and import lazily from the caller's view.
"""

from .artifacts import BoundedArtifactDir
from .environment import (
    HARNESS_NAME,
    HARNESS_VERSION,
    build_environment,
    capture_local_environment,
    environment_drift,
    environment_id,
    validate_environment,
)
from .errors import (
    ArtifactBudgetError,
    FrameworkError,
    QuarantineExpiredError,
    RegistrationError,
    ResultError,
    ScenarioAssertionError,
    ScenarioTimeoutError,
)
from .identifiers import (
    REQUIREMENT_ID_PATTERN,
    SCENARIO_ID_PATTERN,
    validate_requirement_ids,
    validate_scenario_id,
)
from .registry import (
    SUPPORTED_CAPABILITIES,
    QuarantineEntry,
    ScenarioDefinition,
    ScenarioRegistry,
    Step,
)
from .result import (
    QUARANTINE_REASONS,
    SCHEMA_ID,
    SKIP_REASONS,
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_QUARANTINED,
    STATUS_SKIP,
    canonical_result_json,
    finalize_result,
    first_difference_path,
    result_digest,
    schema_document,
    schema_json,
    validate_result,
    verify_result_integrity,
    write_result,
)
from .runner import (
    ScenarioContext,
    StepClock,
    run_scenario,
)

__all__ = [
    "HARNESS_NAME",
    "HARNESS_VERSION",
    "QUARANTINE_REASONS",
    "REQUIREMENT_ID_PATTERN",
    "SCHEMA_ID",
    "SCENARIO_ID_PATTERN",
    "SKIP_REASONS",
    "SUPPORTED_CAPABILITIES",
    "STATUS_FAIL",
    "STATUS_PASS",
    "STATUS_QUARANTINED",
    "STATUS_SKIP",
    "ArtifactBudgetError",
    "BoundedArtifactDir",
    "FrameworkError",
    "QuarantineEntry",
    "QuarantineExpiredError",
    "RegistrationError",
    "ResultError",
    "ScenarioAssertionError",
    "ScenarioContext",
    "ScenarioDefinition",
    "ScenarioRegistry",
    "ScenarioTimeoutError",
    "Step",
    "StepClock",
    "build_environment",
    "canonical_result_json",
    "capture_local_environment",
    "environment_drift",
    "environment_id",
    "finalize_result",
    "first_difference_path",
    "result_digest",
    "run_scenario",
    "schema_document",
    "schema_json",
    "validate_environment",
    "validate_requirement_ids",
    "validate_result",
    "validate_scenario_id",
    "verify_result_integrity",
    "write_result",
]
