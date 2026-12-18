"""Acceptance-gate tooling for AVUI API promotion (AVUI-TEST-058).

The promotion gate proves that every public ``avui.testing`` facade symbol
is classified ``provisional`` in each runtime's API manifest
(AVUI-API-006) and validates the both-runtime evidence bundle that
promotion out of provisional requires.
"""

from .promotion import (
    BUNDLE_SCHEMA,
    CPP_MANIFEST,
    EXIT_FINDINGS,
    EXIT_OK,
    EXIT_USAGE,
    PY_MANIFEST,
    PY_REFERENCE,
    PROMOTED_CLASSIFICATION,
    REQUIRED_CLASSIFICATION,
    RUNTIMES,
    PromotionError,
    classification_issues,
    cpp_testing_symbols,
    facade_symbols,
    promotion_issues,
    python_testing_symbols,
    reference_classifications,
    reference_issues,
    validate_promotion_bundle,
)

__all__ = [
    "BUNDLE_SCHEMA",
    "CPP_MANIFEST",
    "EXIT_FINDINGS",
    "EXIT_OK",
    "EXIT_USAGE",
    "PY_MANIFEST",
    "PY_REFERENCE",
    "PROMOTED_CLASSIFICATION",
    "REQUIRED_CLASSIFICATION",
    "RUNTIMES",
    "PromotionError",
    "classification_issues",
    "cpp_testing_symbols",
    "facade_symbols",
    "promotion_issues",
    "python_testing_symbols",
    "reference_classifications",
    "reference_issues",
    "validate_promotion_bundle",
]
