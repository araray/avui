"""Command-line entry point for the promotion acceptance gate.

Usage::

    python -m avui.acceptance --check
    python -m avui.acceptance --validate-bundle bundle.json

Exit codes: 0 no findings, 1 findings (a classified-but-stable facade
symbol is a loud defect), 2 invalid invocation (AVUI-TEST-058).
"""

from __future__ import annotations

from .promotion import main

if __name__ == "__main__":
    raise SystemExit(main())
