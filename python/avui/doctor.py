"""Compatibility facade for the doctor report assembly.

The implementation lives in :mod:`avui.tools.doctor` (Table 13.1 of spec
file 12). This module remains the explicit stable import path for the
standalone CLI and existing embedders; it re-exports the public surface
unchanged and carries no logic of its own.
"""

from __future__ import annotations

from .tools.doctor import (
    MAX_ENV_TEXT_BYTES as MAX_ENV_TEXT_BYTES,
    MAX_PROVIDERS as MAX_PROVIDERS,
    MAX_REGISTRY_ENTRIES as MAX_REGISTRY_ENTRIES,
    MAX_SECRET_PROVIDERS as MAX_SECRET_PROVIDERS,
    build_doctor_report,
    write_doctor_report,
)

__all__ = ["build_doctor_report", "write_doctor_report"]
