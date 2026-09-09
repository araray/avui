"""Deterministic seeded property-testing harness (AVUI-TEST-003, PY-030).

This is a small, dependency-free stand-in for a hypothesis-style library:
seeded generation, counterexample shrinking, and exact replay.

Determinism and replay protocol
------------------------------

Every property declares a stable ``label``. Its seed is derived as::

    seed = (BASE_SEED + crc32(label)) & 0xFFFFFFFF

where ``BASE_SEED`` is ``0xB06C01`` unless the environment variable
``AVUI_PROPERTY_SEED`` is set. Generation consumes a single
``random.Random(seed)`` stream and stops at the first failing case, so a
failure is exactly reproducible::

    AVUI_PROPERTY_SEED=<base seed from the failure message> \
        pytest python/tests/property/test_property_text.py

re-runs the identical generated sequence and hits the same counterexample
before shrinking starts. Shrinking itself never consumes the RNG, so the
reported minimal counterexample is also deterministic.

Bounds
------

Properties set their own case bounds (``max_cases``) and wall-clock budget
(``max_seconds``); when the time budget is exhausted the property passes
with the cases generated so far, which keeps the suite bounded. Shrinking
is additionally bounded by ``MAX_SHRINK_STEPS``.
"""

from __future__ import annotations

import os
import random
import time
import zlib
from collections.abc import Callable, Iterator, Sequence
from typing import Any, Generic, TypeVar

T = TypeVar("T")
S = TypeVar("S")

BASE_SEED = 0xB06C01
MAX_SHRINK_STEPS = 512


def property_seed(label: str) -> int:
    """Return the deterministic seed for a property label."""

    base = int(os.environ.get("AVUI_PROPERTY_SEED", str(BASE_SEED)))
    return (base + zlib.crc32(label.encode("utf-8"))) & 0xFFFFFFFF


class _AssumeFailed(Exception):
    """Internal: the current case was skipped, not failed."""


def assume(condition: object) -> None:
    """Skip the current case when *condition* is falsy (no shrink)."""

    if not condition:
        raise _AssumeFailed


class Gen(Generic[T]):
    """A value generator with a deterministic shrinker."""

    def draw(self, rng: random.Random) -> T:
        raise NotImplementedError

    def shrink(self, value: T) -> Iterator[T]:
        return iter(())

    def map(self, function: Callable[[T], S]) -> Gen[S]:
        return _Mapped(self, function)


class _Mapped(Gen[S]):
    __slots__ = ("_source", "_function")

    def __init__(self, source: Gen[T], function: Callable[[T], S]) -> None:
        self._source = source
        self._function = function

    def draw(self, rng: random.Random) -> S:
        return self._function(self._source.draw(rng))

    def shrink(self, value: S) -> Iterator[S]:
        # A bare map has no inverse, so attempt the source shrinker and skip
        # any candidate the source cannot handle.
        try:
            for candidate in self._source.shrink(value):
                yield self._function(candidate)
        except (TypeError, KeyError, ValueError):
            return


class Integers(Gen[int]):
    """Integers in ``[low, high]``, shrunk toward the closest of 0/low."""

    __slots__ = ("_low", "_high")

    def __init__(self, low: int, high: int) -> None:
        if low > high:
            raise ValueError("Integers range must be non-empty")
        self._low = low
        self._high = high

    def draw(self, rng: random.Random) -> int:
        return rng.randint(self._low, self._high)

    def shrink(self, value: int) -> Iterator[int]:
        origin = min(max(0, self._low), self._high)
        if value == origin:
            return
        yield origin
        seen: set[int] = set()
        step = abs(value - origin) // 2
        while step > 0:
            candidate = value - (value - origin) // step
            if candidate not in seen and self._low <= candidate <= self._high:
                seen.add(candidate)
                yield candidate
            step //= 2


class SampledFrom(Gen[T]):
    """Values from a fixed sequence, shrunk toward the first entry."""

    __slots__ = ("_values",)

    def __init__(self, values: Sequence[T]) -> None:
        if not values:
            raise ValueError("SampledFrom requires at least one value")
        self._values = tuple(values)

    def draw(self, rng: random.Random) -> T:
        return self._values[rng.randrange(len(self._values))]

    def shrink(self, value: T) -> Iterator[T]:
        for index, candidate in enumerate(self._values):
            if candidate == value:
                break
            yield candidate


class OneOf(Gen[T]):
    """Weighted union of generators; shrinks try every branch defensively."""

    __slots__ = ("_gens", "_weights")

    def __init__(self, *gens: Gen[T], weights: Sequence[int] | None = None) -> None:
        if not gens:
            raise ValueError("OneOf requires at least one generator")
        self._gens = tuple(gens)
        self._weights = tuple(weights) if weights is not None else None

    def draw(self, rng: random.Random) -> T:
        if self._weights is None:
            return self._gens[rng.randrange(len(self._gens))].draw(rng)
        return rng.choices(self._gens, weights=self._weights, k=1)[0].draw(rng)

    def shrink(self, value: T) -> Iterator[T]:
        seen: set[Any] = set()
        for gen in self._gens:
            try:
                for candidate in gen.shrink(value):
                    marker = repr(candidate)
                    if marker not in seen:
                        seen.add(marker)
                        yield candidate
            except (TypeError, ValueError):
                continue


class Lists(Gen[list[T]]):
    """Lists of ``element`` values with bounded length."""

    __slots__ = ("_element", "_min", "_max")

    def __init__(self, element: Gen[T], min_len: int = 0, max_len: int = 8) -> None:
        if not 0 <= min_len <= max_len:
            raise ValueError("Lists length bounds must satisfy 0 <= min <= max")
        self._element = element
        self._min = min_len
        self._max = max_len

    def draw(self, rng: random.Random) -> list[T]:
        length = rng.randint(self._min, self._max)
        return [self._element.draw(rng) for _ in range(length)]

    def shrink(self, value: list[T]) -> Iterator[list[T]]:
        if not value:
            return
        half = len(value) // 2
        for candidate in (
            value[:half],
            value[half:],
            value[1:],
            value[:-1],
        ):
            yield candidate
        for index in range(len(value)):
            yield value[:index] + value[index + 1 :]
        for index, item in enumerate(value):
            for replacement in self._element.shrink(item):
                yield value[:index] + [replacement] + value[index + 1 :]


class Text(Gen[str]):
    """Strings over a fixed alphabet with chunk-based shrinking."""

    __slots__ = ("_alphabet", "_min", "_max")

    def __init__(self, alphabet: str, min_len: int = 0, max_len: int = 12) -> None:
        if not alphabet:
            raise ValueError("Text requires a non-empty alphabet")
        if not 0 <= min_len <= max_len:
            raise ValueError("Text length bounds must satisfy 0 <= min <= max")
        self._alphabet = alphabet
        self._min = min_len
        self._max = max_len

    def draw(self, rng: random.Random) -> str:
        length = rng.randint(self._min, self._max)
        return "".join(rng.choice(self._alphabet) for _ in range(length))

    def shrink(self, value: str) -> Iterator[str]:
        if not value:
            return
        yield ""
        half = len(value) // 2
        yield value[:half] + value[half * 2 :]
        yield value[1:]
        yield value[:-1]
        for index in range(len(value)):
            yield value[:index] + value[index + 1 :]
        simple = self._alphabet[0]
        for index, character in enumerate(value):
            if character != simple:
                yield value[:index] + simple + value[index + 1 :]


# Interesting codepoints for Unicode-domain generators: ASCII, combining
# marks, ZWJ, variation selectors, regional indicators, Hangul jamo, CJK,
# emoji, controls, lone surrogates, and noncharacters.
INTERESTING_CODEPOINTS: tuple[int, ...] = (
    0x00, 0x07, 0x09, 0x0A, 0x0D, 0x1B, 0x1F, 0x20, 0x41, 0x7E, 0x7F,
    0x85, 0x9F, 0xA0, 0xAD, 0xD7FF, 0xE000, 0xFFFD, 0xFFFE, 0xFFFF,
    0x0301, 0x0327, 0x05D0, 0x0900, 0x0E33, 0x1100, 0x1160, 0x11A8,
    0x200D, 0x2011, 0x2190, 0x231A, 0x2600, 0x2764, 0x2E18,
    0x1F1E6, 0x1F1FF, 0x1F3FB, 0x1F468, 0x1F469, 0x1F4A9, 0x1F600,
    0xFE00, 0xFE0E, 0xFE0F, 0xFF41, 0xFF21, 0xFF65, 0xFF9E,
    0x1F600 + 0x10000, 0x10FFFD, 0x10FFFF, 0xE01EF,
    0xD800, 0xDBFF, 0xDC00, 0xDFFF,
)


class UnicodeText(Gen[str]):
    """Strings mixing ordinary and edge-case codepoints, including surrogates."""

    __slots__ = ("_min", "_max")

    def __init__(self, min_len: int = 0, max_len: int = 16) -> None:
        if not 0 <= min_len <= max_len:
            raise ValueError("UnicodeText length bounds must satisfy 0 <= min <= max")
        self._min = min_len
        self._max = max_len

    def draw(self, rng: random.Random) -> str:
        length = rng.randint(self._min, self._max)
        parts: list[str] = []
        for _ in range(length):
            if rng.random() < 0.55:
                parts.append(chr(rng.randint(0x20, 0x7E)))
            else:
                parts.append(chr(rng.choice(INTERESTING_CODEPOINTS)))
        return "".join(parts)

    def shrink(self, value: str) -> Iterator[str]:
        if not value:
            return
        yield ""
        half = len(value) // 2
        yield value[:half] + value[half * 2 :]
        yield value[1:]
        yield value[:-1]
        for index in range(len(value)):
            yield value[:index] + value[index + 1 :]
        for index, character in enumerate(value):
            if ord(character) > 0x7F and not 0xD800 <= ord(character) <= 0xDFFF:
                yield value[:index] + "a" + value[index + 1 :]


class ScalarText(Gen[str]):
    """Surrogate-free text; the safe-JSON / cross-runtime string domain."""

    __slots__ = ("_min", "_max")

    def __init__(self, min_len: int = 0, max_len: int = 12) -> None:
        if not 0 <= min_len <= max_len:
            raise ValueError("ScalarText length bounds must satisfy 0 <= min <= max")
        self._min = min_len
        self._max = max_len

    def draw(self, rng: random.Random) -> str:
        length = rng.randint(self._min, self._max)
        parts: list[str] = []
        for _ in range(length):
            roll = rng.random()
            if roll < 0.6:
                parts.append(chr(rng.randint(0x20, 0x7E)))
            elif roll < 0.8:
                parts.append(chr(rng.choice((0x09, 0x0A, 0x1B, 0x7F, 0xE9, 0x4E2D))))
            else:
                parts.append(chr(rng.choice((0x1F468, 0x1F469, 0x200D, 0xFE0F, 0x1F1E6))))
        return "".join(parts)

    def shrink(self, value: str) -> Iterator[str]:
        if not value:
            return
        yield ""
        half = len(value) // 2
        yield value[:half] + value[half * 2 :]
        yield value[1:]
        yield value[:-1]
        for index in range(len(value)):
            yield value[:index] + value[index + 1 :]


class Fixed(Gen[dict[str, Any]]):
    """Products of named generators; shrinks one field at a time."""

    __slots__ = ("_fields",)

    def __init__(self, fields: dict[str, Gen[Any]]) -> None:
        if not fields:
            raise ValueError("Fixed requires at least one field")
        self._fields = dict(fields)

    def draw(self, rng: random.Random) -> dict[str, Any]:
        return {name: gen.draw(rng) for name, gen in self._fields.items()}

    def shrink(self, value: dict[str, Any]) -> Iterator[dict[str, Any]]:
        for name, gen in self._fields.items():
            for replacement in gen.shrink(value[name]):
                candidate = dict(value)
                candidate[name] = replacement
                yield candidate


class Tuples(Gen[tuple[Any, ...]]):
    """Positional products of generators; shrinks one component at a time."""

    __slots__ = ("_gens",)

    def __init__(self, *gens: Gen[Any]) -> None:
        if not gens:
            raise ValueError("Tuples requires at least one generator")
        self._gens = gens

    def draw(self, rng: random.Random) -> tuple[Any, ...]:
        return tuple(gen.draw(rng) for gen in self._gens)

    def shrink(self, value: tuple[Any, ...]) -> Iterator[tuple[Any, ...]]:
        for index, gen in enumerate(self._gens):
            for replacement in gen.shrink(value[index]):
                yield value[:index] + (replacement,) + value[index + 1 :]


class JsonValue(Gen[Any]):
    """Cross-runtime-safe JSON values: finite numbers, str keys, no surrogates."""

    __slots__ = ("_max_depth", "_max_size")

    def __init__(self, max_depth: int = 3, max_size: int = 5) -> None:
        if max_depth < 0:
            raise ValueError("JsonValue depth must be non-negative")
        self._max_depth = max_depth
        self._max_size = max_size

    def draw(self, rng: random.Random) -> Any:
        if self._max_depth == 0:
            return self._leaf(rng)
        roll = rng.random()
        if roll < 0.55:
            return self._leaf(rng)
        if roll < 0.8:
            return [
                JsonValue(self._max_depth - 1, self._max_size).draw(rng)
                for _ in range(rng.randint(0, self._max_size))
            ]
        return {
            (ScalarText(1, 6).draw(rng) or "k"): JsonValue(
                self._max_depth - 1, self._max_size
            ).draw(rng)
            for _ in range(rng.randint(0, self._max_size))
        }

    def _leaf(self, rng: random.Random) -> Any:
        roll = rng.randrange(6)
        if roll == 0:
            return None
        if roll == 1:
            return rng.random() < 0.5
        if roll == 2:
            return rng.randint(-(2**31), 2**31)
        if roll == 3:
            value = rng.random() * 10 ** rng.randint(-3, 3)
            return value if value != 0.0 else 1.5
        if roll == 4:
            return ScalarText(0, 8).draw(rng)
        return rng.choice((None, True, False))

    def shrink(self, value: Any) -> Iterator[Any]:
        if isinstance(value, list):
            yield from Lists(_AnyGen(self), 0, self._max_size).shrink(value)
        elif isinstance(value, dict):
            for key in list(value):
                candidate = {name: item for name, item in value.items() if name != key}
                yield candidate
            for name, item in value.items():
                for replacement in self.shrink(item):
                    candidate = dict(value)
                    candidate[name] = replacement
                    yield candidate
        elif isinstance(value, bool) or value is None:
            return
        elif isinstance(value, int):
            yield from Integers(-(2**31), 2**31).shrink(value)
        elif isinstance(value, float):
            yield 0.0 if value != 0.0 else 1.5
        elif isinstance(value, str):
            yield from ScalarText(0, 8).shrink(value)


class _AnyGen(Gen[Any]):
    __slots__ = ("_inner",)

    def __init__(self, inner: Gen[Any]) -> None:
        self._inner = inner

    def draw(self, rng: random.Random) -> Any:
        return self._inner.draw(rng)

    def shrink(self, value: Any) -> Iterator[Any]:
        return self._inner.shrink(value)


class PropertyFailure(AssertionError):
    """A property failure carrying its seed, bounds, and replay command."""


def _shrink(
    gen: Gen[T],
    prop: Callable[[T], None],
    value: T,
    max_steps: int,
) -> tuple[T, int]:
    current = value
    steps = 0
    while steps < max_steps:
        improved = False
        for candidate in gen.shrink(current):
            steps += 1
            if steps >= max_steps:
                break
            try:
                prop(candidate)
            except _AssumeFailed:
                continue
            except Exception:
                current = candidate
                improved = True
                break
        if not improved:
            break
    return current, steps


def for_all(
    gen: Gen[T],
    prop: Callable[[T], None],
    *,
    label: str,
    max_cases: int = 256,
    max_seconds: float = 15.0,
) -> None:
    """Run ``prop`` over seeded generated values; shrink on first failure.

    The seed derives from ``label`` (see module docstring). When the
    wall-clock budget runs out the property passes with the cases generated
    so far; the case bound always applies.
    """

    seed = property_seed(label)
    rng = random.Random(seed)
    started = time.monotonic()
    for case_index in range(max_cases):
        if case_index and case_index % 16 == 0:
            if time.monotonic() - started > max_seconds:
                return
        value = gen.draw(rng)
        try:
            prop(value)
        except _AssumeFailed:
            continue
        except Exception as error:
            minimal, steps = _shrink(gen, prop, value, MAX_SHRINK_STEPS)
            base = os.environ.get("AVUI_PROPERTY_SEED", str(BASE_SEED))
            raise PropertyFailure(
                f"property {label!r} failed on case {case_index}\n"
                f"  seed: {seed} (base {base})\n"
                f"  replay: AVUI_PROPERTY_SEED={base} "
                f"pytest python/tests/property -k {label.split('/')[0].replace(' ', '_')}"
                f"  # or rerun this test module verbatim; generation is deterministic\n"
                f"  counterexample (shrunk {steps} step(s)): {minimal!r}\n"
                f"  original value: {value!r}\n"
                f"  error: {type(error).__name__}: {error}"
            ) from error


__all__ = [
    "BASE_SEED",
    "Fixed",
    "Gen",
    "INTERESTING_CODEPOINTS",
    "Integers",
    "JsonValue",
    "Lists",
    "OneOf",
    "PropertyFailure",
    "SampledFrom",
    "ScalarText",
    "Text",
    "Tuples",
    "UnicodeText",
    "assume",
    "for_all",
    "property_seed",
]
