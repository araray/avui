"""AC-04 (AC-DATA) acceptance scenario pack: provider lifecycle and freshness.

Table 16.7 scenario AC-04 — provider lifecycle and freshness presentation,
exercised headlessly through the B06 F0 acceptance framework with scripted
``test`` providers over deterministic virtual time: the complete eight-state
FSM of [file 06, Table 7.2/7.3] including crash and recovery paths, the
four-state freshness mapping of Table 7.20 with mono-safe non-color
indicators and last-good retention (AVUI-DAT-038), and the scripted fault
matrix of the conformance provider (AVUI-DAT-011).

The pack splits catalog row AC-04 into two named sub-scenarios, registered in
one registry: ``AC-04-FSM`` (lifecycle machine, event stream, restart) and
``AC-04-FRESHNESS`` (Table 7.20 mapping, retention, mono distinctness). Both
emit closed ``avui.acceptance-result/v1`` records through the F0 runner.
"""

from .scenarios import (
    MILESTONE,
    PROFILE,
    ac04_environment,
    build_freshness_scenario,
    build_fsm_scenario,
    build_registry,
    run_ac04_scenario,
)

__all__ = [
    "MILESTONE",
    "PROFILE",
    "ac04_environment",
    "build_freshness_scenario",
    "build_fsm_scenario",
    "build_registry",
    "run_ac04_scenario",
]
