"""Dev-tool report assembly (Table 13.1 of spec file 12; provisional).

Owns the ``doctor`` report assembly and the other file 13 dev-tool
projections (inspector panes, debug overlays) that depend only on public
introspection APIs. Modules here never import plugins, never start a
provider, and never acquire a terminal; every runtime observation is
injected by the embedding host or the standalone CLI.
"""

from __future__ import annotations

from .doctor import (
    MAX_ENV_TEXT_BYTES,
    MAX_PROVIDERS,
    MAX_REGISTRY_ENTRIES,
    MAX_SECRET_PROVIDERS,
    build_doctor_report,
    write_doctor_report,
)

__all__ = [
    "MAX_ENV_TEXT_BYTES",
    "MAX_PROVIDERS",
    "MAX_REGISTRY_ENTRIES",
    "MAX_SECRET_PROVIDERS",
    "build_doctor_report",
    "write_doctor_report",
]
