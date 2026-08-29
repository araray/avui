"""Backend-neutral stable input names and normalized key chords."""

from .keys import (
    MODIFIER_ORDER,
    KeyChord,
    KeyError,
    is_known_key_base,
    make_chord,
    normalize_key_base,
    parse_key_chord,
)
from .normalizer import (
    ESC_DELAY_MS,
    MAX_SEQUENCE_BYTES,
    PASTE_CAP_BYTES,
    InputNormalizer,
    NormalizeResult,
    NormalizerConfig,
)

__all__ = [
    "MODIFIER_ORDER",
    "KeyChord",
    "KeyError",
    "InputNormalizer",
    "NormalizeResult",
    "NormalizerConfig",
    "ESC_DELAY_MS",
    "MAX_SEQUENCE_BYTES",
    "is_known_key_base",
    "make_chord",
    "normalize_key_base",
    "parse_key_chord",
    "PASTE_CAP_BYTES",
]
