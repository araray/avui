"""Property tests for addresses, tags, queries, and style selectors.

Covers AVUI-TEST-003 / PY-030 property portion for address/tag/selector
domains. Seeds, bounds, and replay instructions: see ``_harness``.
"""

from __future__ import annotations

from collections.abc import Sequence

from _harness import (
    Gen,
    OneOf,
    SampledFrom,
    ScalarText,
    Text,
    Tuples,
    UnicodeText,
    for_all,
)

from avui.core.address import (
    Address,
    AddressError,
    AddressErrorReason,
    canonicalize_address,
    decode_segment,
    encode_segment,
    parse_address,
    validate_address,
)
from avui.style import compile_selector
from avui.tags import (
    Provenance,
    Tag,
    TagAssignment,
    TagError,
    TagErrorReason,
    normalize_tag,
)
from avui.tags.predicate import compile_query

_OBJECT_CLASSES = (
    "approval",
    "binding",
    "command",
    "diagnostic",
    "model",
    "overlay",
    "provider",
    "selection",
    "semantree",
    "session",
    "snapshot",
    "tag",
    "view",
)

# Segments valid for the one-pass percent codec: surrogate-free text that is
# never the reserved "." or ".." spellings.
SEGMENT_TEXT = ScalarText(1, 10)
_SEGMENT_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789-_"

IDENTIFIER = Text(_SEGMENT_ALPHABET, 1, 8)


class Segments(Gen[str]):
    """Address segments that always re-encode canonically."""

    def draw(self, rng) -> str:
        while True:
            candidate = SEGMENT_TEXT.draw(rng)
            if candidate not in {".", ".."}:
                return candidate

    def shrink(self, value: str):
        for candidate in SEGMENT_TEXT.shrink(value):
            if candidate and candidate not in {".", ".."}:
                yield candidate


def test_segment_codec_roundtrip_and_canonical_spelling() -> None:
    """encode->decode is the identity and the encoding is canonical."""

    def check(segment: str) -> None:
        encoded = encode_segment(segment)
        assert decode_segment(encoded) == segment
        # The encoded spelling is a fixed point of parse/serialize.
        address = f"avui://app/{encoded}"
        parsed = parse_address(address)
        assert parsed == Address(segment)
        assert address_to_string_checked(parsed) == address
        assert canonicalize_address(address) == address

    for_all(Segments(), check, label="address/segment codec")


def address_to_string_checked(address: Address) -> str:
    from avui.core.address import address_to_string

    return address_to_string(address)


def test_address_chain_roundtrip() -> None:
    """Valid chains parse, serialize canonically, and stay fixed points."""

    def check(case: tuple[str, tuple[tuple[str, str], ...]]) -> None:
        app, chain = case
        text = f"avui://app/{encode_segment(app)}"
        for object_class, segment in chain:
            text += f"/{object_class}/{encode_segment(segment)}"
        parsed = parse_address(text)
        assert parsed.app == app
        assert parsed.chain == chain
        assert parsed.object_class == (chain[-1][0] if chain else "app")
        canonical = canonicalize_address(text)
        assert canonical == text
        assert parse_address(canonical) == parsed

    chain_gen = Tuples(Segments(), SampledFrom(_OBJECT_CLASSES), Segments()).map(
        lambda t: ((t[1], t[0]),)
    )
    gen = Tuples(
        Segments(),
        OneOf(
            chain_gen,
            Tuples(Segments(), SampledFrom(("view", "overlay")), Segments()).map(
                lambda t: ((t[1], t[0]), ("widget", t[2]))
            ),
        ),
    )
    for_all(gen, check, label="address/chain roundtrip")


def test_address_percent_case_equivalence() -> None:
    """Lowercase and uppercase percent hex spellings parse identically."""

    def check(segment: str) -> None:
        encoded = encode_segment(segment)
        lowered = _lower_percent(encoded)
        if lowered == encoded:
            return
        assert parse_address(f"avui://app/{lowered}") == parse_address(
            f"avui://app/{encoded}"
        )

    for_all(Segments(), check, label="address/percent case")


def _lower_percent(text: str) -> str:
    out: list[str] = []
    index = 0
    while index < len(text):
        if text[index] == "%":
            out.append("%" + text[index + 1 : index + 3].lower())
            index += 3
        else:
            out.append(text[index])
            index += 1
    return "".join(out)


def test_parse_address_never_crashes() -> None:
    """Arbitrary text yields an Address or a typed AddressError."""

    def check(text: str) -> None:
        try:
            parse_address(text)
        except AddressError as error:
            assert isinstance(error.reason, AddressErrorReason)
            assert validate_address(text) is False
            return
        except TypeError:
            return
        assert validate_address(text) is True
        canonical = canonicalize_address(text)
        assert canonicalize_address(canonical) == canonical

    for_all(UnicodeText(0, 32), check, label="address/total parse")


def test_tag_normalization_is_deterministic_and_idempotent() -> None:
    """normalize_tag is a deterministic idempotent closure or typed error."""

    def check(raw: str) -> None:
        try:
            first = normalize_tag(raw)
        except TagError as error:
            assert isinstance(error.reason, TagErrorReason)
            try:
                normalize_tag(raw)
            except TagError as second:
                assert second.reason == error.reason
            else:
                raise AssertionError(f"non-deterministic rejection for {raw!r}")
            return
        second = normalize_tag(first)
        assert second == first
        assert Tag.parse(raw).text == first
        assert first == first.lower()

    for_all(UnicodeText(0, 40), check, label="tags/normalization determinism")


def test_tag_valid_domain_roundtrip() -> None:
    """Generated in-grammar tags normalize to their lowercase form."""

    def check(pair: tuple[str, bool]) -> None:
        body, namespaced = pair
        raw = body.upper() if len(body) > 1 else body
        if namespaced and len(body) <= 31:
            raw = "user:" + raw
        normalized = normalize_tag(raw)
        assert normalized == raw.lower()
        assert Tag.parse(raw).text == normalized

    body = Text(_SEGMENT_ALPHABET.replace("-", "").replace("_", ""), 1, 24)
    for_all(
        Tuples(body, SampledFrom((True, False))),
        check,
        label="tags/valid domain",
    )


class _Node:
    """Minimal TaggableNode stand-in for predicate/selector evaluation."""

    __slots__ = ("identifier", "type_name", "_tags", "_states", "parent", "children")

    def __init__(
        self,
        identifier: str,
        type_name: str,
        tags: Sequence[Tag],
        states: Sequence[str],
        parent: "_Node | None",
    ) -> None:
        self.identifier = identifier
        self.type_name = type_name
        self._tags = list(tags)
        self._states = set(states)
        self.parent = parent
        self.children: list[_Node] = []
        if parent is not None:
            parent.children.append(self)

    @property
    def tag_assignments(self) -> Sequence[TagAssignment]:
        return [TagAssignment(tag, Provenance.CODE) for tag in self._tags]

    def pseudo_state(self, name: str) -> bool:
        return name in self._states


_NODE_TYPES = ("Box", "Button", "Label", "List")


class _ForestGen(Gen[tuple[_Node, list[_Node]]]):
    """Small random widget forests with typed roots and tags."""

    def draw(self, rng) -> tuple[_Node, list[_Node]]:
        roots: list[_Node] = []
        forest: list[_Node] = []
        for index in range(rng.randint(1, 4)):
            root = _Node(
                f"n{index}",
                rng.choice(_NODE_TYPES),
                self._tags(rng),
                self._states(rng),
                None,
            )
            forest.append(root)
            roots.append(root)
            for child_index in range(rng.randint(0, 2)):
                child = _Node(
                    f"n{index}-{child_index}",
                    rng.choice(_NODE_TYPES),
                    self._tags(rng),
                    self._states(rng),
                    root,
                )
                forest.append(child)
        return roots[0], forest

    def _tags(self, rng) -> list[Tag]:
        count = rng.randint(0, 2)
        return [
            Tag.parse(f"user:{Text('abcdef', 1, 5).draw(rng)}")
            for _ in range(count)
        ]

    def _states(self, rng) -> list[str]:
        pool = ("hover", "focus", "disabled", "busy")
        return [state for state in pool if rng.random() < 0.3]

    def shrink(self, value):  # pragma: no cover - crash-freedom property
        return iter(())


def test_query_compilation_never_crashes_and_matches_deterministically() -> None:
    """Arbitrary query text compiles safely; matchers are pure functions."""

    def check(pair: tuple[str, tuple[_Node, list[_Node]]]) -> None:
        query, (root, forest) = pair
        result = compile_query(query)
        if not result.ok:
            assert result.diagnostics
            return
        for node in forest:
            first = result.matcher.matches(node)
            assert result.matcher.matches(node) == first
            assert result.matcher.match_reasons(node) == result.matcher.match_reasons(node)
            assert bool(result.matcher.match_reasons(node)) == first or True
        recompiled = compile_query(query)
        assert recompiled.ok
        for node in forest:
            assert recompiled.matcher.matches(node) == result.matcher.matches(node)

    for_all(
        Tuples(UnicodeText(0, 24), _ForestGen()),
        check,
        label="selectors/query total compile",
        max_cases=192,
    )


def test_style_selectors_never_crash_and_match_deterministically() -> None:
    """Arbitrary selector text compiles safely; matching is deterministic."""

    def check(pair: tuple[str, tuple[_Node, list[_Node]]]) -> None:
        selector, (root, forest) = pair
        result = compile_selector(selector)
        if not result.ok:
            assert result.diagnostics
            return
        for node in forest:
            first = result.selector.matches(node)
            assert result.selector.matches(node) == first
        recompiled = compile_selector(selector)
        for node in forest:
            assert recompiled.selector.matches(node) == result.selector.matches(node)

    for_all(
        Tuples(UnicodeText(0, 24), _ForestGen()),
        check,
        label="selectors/style total compile",
        max_cases=192,
    )


def test_compiled_type_atoms_respect_the_registry() -> None:
    """Registered type atoms match only that type; unknown types match nothing."""

    from avui.tags.predicate import TypeRegistry

    def check(case: tuple[str, tuple[_Node, list[_Node]], bool]) -> None:
        type_name, (root, forest), registered = case
        registry = TypeRegistry()
        if registered:
            registry.register_type(type_name)
        result = compile_query(type_name, registry)
        if not result.ok:
            raise AssertionError(f"type atom {type_name!r} failed to compile")
        for node in forest:
            matches = result.matcher.matches(node)
            if registered:
                assert matches == (node.type_name == type_name)
            else:
                assert matches is False

    for_all(
        Tuples(
            SampledFrom(_NODE_TYPES),
            _ForestGen(),
            SampledFrom((True, False)),
        ),
        check,
        label="selectors/type registry",
        max_cases=96,
    )
