"""Local sustained-load acceptance (soak) harness for AVUI-DAT-027/AC-11.

Importing this package has no side effects. Run the harness explicitly via
``python -m avui.testing.soak`` or by driving :class:`SoakRun` from a test.
"""

from .config import SoakConfig
from .harness import SoakRun
from .result import (
    canonical_result_json,
    validate_result,
    write_result,
)
from .supervision import DeadlineWatchdog

__all__ = [
    "DeadlineWatchdog",
    "SoakConfig",
    "SoakRun",
    "canonical_result_json",
    "validate_result",
    "write_result",
]
