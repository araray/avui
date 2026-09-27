"""AC-11 (AC-PERF) acceptance scenario pack: sustained provider flood.

Table 16.7 scenario AC-11 — provider flood, backpressure, and soak — realized
through the B01-V2 soak harness (the sanctioned fixture environment for the
flood scenario) under the B06 F0 acceptance runner: the real 500 MiB
firehose over the ten-minute soak window with shutdown-under-stream, plus a
developer-mode smoke run of the same assertion matrix for fast local
regression. Responsiveness, drop accounting, RSS/fd/thread/task/process
ceilings, and the ≤2 s graceful shutdown are asserted from the soak
document's checks (AVUI-DAT-027, AVUI-RUN-039, AVUI-TEST-007).
"""

from .scenarios import (
    CHECK_MATRIX,
    DECLARED_SOAK_FAILURES,
    MILESTONE,
    PROFILE,
    ac11_environment,
    build_firehose_scenario,
    build_registry,
    run_ac11_scenario,
)

__all__ = [
    "CHECK_MATRIX",
    "DECLARED_SOAK_FAILURES",
    "MILESTONE",
    "PROFILE",
    "ac11_environment",
    "build_firehose_scenario",
    "build_registry",
    "run_ac11_scenario",
]
