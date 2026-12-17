"""Shared access to AVUI's exact Unicode Character Database version."""

from __future__ import annotations

import warnings
from typing import Any

UNICODE_VERSION = "15.1.0"

# CPython's free-threaded build warns when importing extensions that have not
# yet opted into no-GIL execution. The warning is operational rather than a
# Unicode-data mismatch, and importing the module safely enables the GIL.
with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message=(
            "The global interpreter lock .* has been enabled to load module "
            "'unicodedataplus'.*"
        ),
        category=RuntimeWarning,
    )
    import unicodedataplus as _ucd  # type: ignore[import-not-found]

ucd: Any = _ucd

if ucd.unidata_version != UNICODE_VERSION:
    raise RuntimeError(
        f"AVUI requires Unicode {UNICODE_VERSION}, got {ucd.unidata_version}"
    )


def scalar_text(text: str) -> str:
    """Replace Python-only surrogate code points with U+FFFD scalars."""

    if type(text) is str and text.isascii():
        return text
    return "".join(
        "\ufffd" if 0xD800 <= ord(character) <= 0xDFFF else character
        for character in text
    )
