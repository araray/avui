"""AC-07 (AC-DATA) acceptance scenario pack: models and tables.

Table 16.7 scenario AC-07 — model operations and selection stability,
exercised headlessly through the B06 F0 acceptance framework with real
keyed list/table/tree models bound to real widgets: stable-key selection,
cursor, and scroll anchors surviving replace, upsert-merge, sort, and filter
streams (AVUI-DAT-031); the exact ``↑ older data evicted`` marker lifecycle
under bounded-buffer eviction (AVUI-DAT-026); and the real ``model.export``
command with explicit scope, declared-field projection, and audited,
non-overwriting writes (AVUI-SER-028).

The pack splits catalog row AC-07 into three named sub-scenarios registered
in one registry: ``AC-07-SELECTION``, ``AC-07-EVICTION``, and
``AC-07-EXPORT``.
"""

from .scenarios import (
    MILESTONE,
    PROFILE,
    ac07_environment,
    build_eviction_scenario,
    build_export_scenario,
    build_registry,
    build_selection_scenario,
    run_ac07_scenario,
)

__all__ = [
    "MILESTONE",
    "PROFILE",
    "ac07_environment",
    "build_eviction_scenario",
    "build_export_scenario",
    "build_registry",
    "build_selection_scenario",
    "run_ac07_scenario",
]
