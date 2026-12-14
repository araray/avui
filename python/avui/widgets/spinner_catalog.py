"""Registered spinner catalog (AVUI-WID-056, OBS-022 backing registry).

A bounded, closed-name registry of frame sequences for the LOADING
presentation state. Entries are data, never code: an unknown name renders
the static placeholder, never an import or a hang. Frames are plain
text glyphs so every spinner survives mono terminals and TERM=dumb
(AVUI-WID-008); the frame advance itself is owned by the scoped
scheduler (file 16 §16.3), never by this module.
"""

from __future__ import annotations

from dataclasses import dataclass

from avui.errors import ArgumentError, ValidationError

MAX_SPINNER_NAMES = 64
MAX_SPINNER_NAME_BYTES = 64
MAX_SPINNER_FRAMES = 16
MAX_SPINNER_FRAME_BYTES = 256
MAX_SPINNER_INTERVAL_FRAMES = 16
DEFAULT_SPINNER_NAME = "dots"

_SOURCE = "avui.widgets.spinner_catalog"


class SpinnerError(ValidationError):
    """Invalid registry mutation; render-time lookups degrade to placeholders."""


def _spinner_argument(message: str, parameter: str, source: str) -> ArgumentError:
    return ArgumentError(message, parameter=parameter, source=source)


@dataclass(frozen=True, slots=True)
class SpinnerSpec:
    """One catalog entry: named frame cycle with a tick stride."""

    name: str
    frames: tuple[str, ...]
    interval_frames: int = 1


@dataclass(frozen=True, slots=True)
class SpinnerRegistrationResult:
    ok: bool = False
    diagnostic: str = ""

    def __post_init__(self) -> None:
        source = f"{_SOURCE}.SpinnerRegistrationResult"
        if type(self.ok) is not bool:
            raise _spinner_argument(
                "spinner registration result ok must be a boolean",
                "ok",
                source,
            )
        if not isinstance(self.diagnostic, str):
            raise _spinner_argument(
                "spinner registration result diagnostic must be a string",
                "diagnostic",
                source,
            )


def _validate_spec(spec: object) -> SpinnerRegistrationResult:
    source = f"{_SOURCE}._validate_spec"
    if not isinstance(spec, SpinnerSpec):
        return SpinnerRegistrationResult(
            False, "spinner registry: a SpinnerSpec is required"
        )
    if not isinstance(spec.name, str) or not spec.name:
        return SpinnerRegistrationResult(
            False, "spinner registry: a bounded name is required"
        )
    try:
        spec.name.encode("utf-8")
    except UnicodeEncodeError:
        return SpinnerRegistrationResult(
            False, "spinner registry: name must be valid UTF-8"
        )
    if len(spec.name.encode("utf-8")) > MAX_SPINNER_NAME_BYTES:
        return SpinnerRegistrationResult(
            False,
            f"spinner registry: name exceeds {MAX_SPINNER_NAME_BYTES} bytes",
        )
    if not isinstance(spec.frames, tuple) or not (
        1 <= len(spec.frames) <= MAX_SPINNER_FRAMES
    ):
        return SpinnerRegistrationResult(
            False,
            f"spinner registry: {spec.name!r} needs 1 to "
            f"{MAX_SPINNER_FRAMES} frames",
        )
    for frame in spec.frames:
        if not isinstance(frame, str) or not frame:
            return SpinnerRegistrationResult(
                False,
                f"spinner registry: {spec.name!r} frames must be non-empty "
                "strings",
            )
        try:
            frame.encode("utf-8")
        except UnicodeEncodeError:
            return SpinnerRegistrationResult(
                False,
                f"spinner registry: {spec.name!r} frames must be valid UTF-8",
            )
        if len(frame.encode("utf-8")) > MAX_SPINNER_FRAME_BYTES:
            return SpinnerRegistrationResult(
                False,
                f"spinner registry: {spec.name!r} frames exceed "
                f"{MAX_SPINNER_FRAME_BYTES} bytes",
            )
    if type(spec.interval_frames) is not int or not (
        1 <= spec.interval_frames <= MAX_SPINNER_INTERVAL_FRAMES
    ):
        return SpinnerRegistrationResult(
            False,
            f"spinner registry: {spec.name!r} interval_frames must be an "
            f"integer in [1, {MAX_SPINNER_INTERVAL_FRAMES}]",
        )
    return SpinnerRegistrationResult(True, "")


class SpinnerRegistry:
    """Deterministic closed-name spinner registry (≤64 bounded entries)."""

    def __init__(self) -> None:
        self._entries: dict[str, SpinnerSpec] = {}

    def register(self, spec: SpinnerSpec) -> SpinnerRegistrationResult:
        validation = _validate_spec(spec)
        if not validation.ok:
            return validation
        existing = self._entries.get(spec.name)
        if existing is None and len(self._entries) >= MAX_SPINNER_NAMES:
            return SpinnerRegistrationResult(
                False,
                f"spinner registry: at most {MAX_SPINNER_NAMES} spinners "
                "are allowed",
            )
        if existing is not None and existing != spec:
            return SpinnerRegistrationResult(
                False,
                f"spinner registry: duplicate spinner {spec.name!r}",
            )
        self._entries[spec.name] = spec
        return SpinnerRegistrationResult(True, "")

    def lookup(self, name: str) -> SpinnerSpec | None:
        if not isinstance(name, str):
            raise _spinner_argument(
                "spinner lookup name must be a string",
                "name",
                f"{_SOURCE}.SpinnerRegistry.lookup",
            )
        return self._entries.get(name)

    def contains(self, name: str) -> bool:
        return self.lookup(name) is not None

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._entries)

    def frame_at(self, name: str, phase: int) -> str | None:
        """The frame at a tick count; None for unknown names (degrade)."""
        spec = self.lookup(name)
        if spec is None:
            return None
        if type(phase) is not int:
            raise _spinner_argument(
                "spinner phase must be an integer",
                "phase",
                f"{_SOURCE}.SpinnerRegistry.frame_at",
            )
        return spec.frames[
            (phase // spec.interval_frames) % len(spec.frames)
        ]


# Shipped catalog (rich-compatible naming); frames are byte-identical in
# both runtimes. ASCII fallbacks exist for every mood: line, simpleDots,
# simpleDotsScrolling and bouncingBar are pure ASCII.
_BUILT_IN_SPINNERS: tuple[SpinnerSpec, ...] = (
    SpinnerSpec(
        "dots",
        ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"),
        1,
    ),
    SpinnerSpec(
        "dots2",
        ("⣾", "⣽", "⣻", "⢿", "⡿", "⡟", "⣹", "⣷"),
        1,
    ),
    SpinnerSpec("line", ("|", "/", "-", "\\"), 2),
    SpinnerSpec("line2", ("⠂", "-", "–", "—", "–", "-"), 2),
    SpinnerSpec(
        "pipe", ("┤", "┘", "┴", "└", "├", "┌", "┬", "┐"), 1
    ),
    SpinnerSpec("simpleDots", (".  ", ".. ", "..."), 4),
    SpinnerSpec(
        "simpleDotsScrolling",
        (".  ", ".. ", "...", " ..", "  .", "   "),
        2,
    ),
    SpinnerSpec("arrow", ("←", "↖", "↑", "↗", "→", "↘", "↓", "↙"), 1),
    SpinnerSpec(
        "bouncingBar",
        (
            "[    ]",
            "[=   ]",
            "[==  ]",
            "[=== ]",
            "[ ===]",
            "[  ==]",
            "[   =]",
            "[    ]",
            "[   =]",
            "[  ==]",
            "[ ===]",
            "[=== ]",
            "[==  ]",
            "[=   ]",
        ),
        1,
    ),
    SpinnerSpec("toggle", ("⊶", "⊷"), 3),
)

_DEFAULT_REGISTRY = SpinnerRegistry()
for _built_in in _BUILT_IN_SPINNERS:
    _registered = _DEFAULT_REGISTRY.register(_built_in)
    if not _registered.ok:  # pragma: no cover - shipped entries are valid
        raise SpinnerError(_registered.diagnostic)


def default_spinner_registry() -> SpinnerRegistry:
    """The process-wide catalog with the shipped entries registered."""
    return _DEFAULT_REGISTRY


__all__ = [
    "DEFAULT_SPINNER_NAME",
    "MAX_SPINNER_FRAME_BYTES",
    "MAX_SPINNER_FRAMES",
    "MAX_SPINNER_INTERVAL_FRAMES",
    "MAX_SPINNER_NAME_BYTES",
    "MAX_SPINNER_NAMES",
    "SpinnerError",
    "SpinnerRegistrationResult",
    "SpinnerRegistry",
    "SpinnerSpec",
    "default_spinner_registry",
]
