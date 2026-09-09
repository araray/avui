"""Property tests for snapshot canonicalization and cross-runtime-safe JSON.

Covers AVUI-TEST-003 / PY-030 property portion for snapshot/record/control
canonicalization and cross-runtime JSON. Seeds, bounds, and replay
instructions: see ``_harness``.
"""

from __future__ import annotations

import json

from _harness import (
    Integers,
    JsonValue,
    Lists,
    OneOf,
    SampledFrom,
    Text,
    Tuples,
    for_all,
)

from avui.persistence import (
    SnapshotEnvelope,
    SnapshotError,
    SnapshotSection,
    decode_snapshot,
    encode_snapshot,
)

_SAFE_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
NAME = Text(_SAFE_ALPHABET, 1, 10)
SCHEMA = OneOf(Text(_SAFE_ALPHABET, 1, 10).map(lambda t: f"{t}.v1"))
FIELDS = Lists(
    Tuples(Text(_SAFE_ALPHABET, 1, 6), JsonValue(max_depth=2, max_size=2)), 0, 4
)

INT64_MIN = -(2**63)
UINT64_MAX = 2**64 - 1


class SnapshotGen:
    """Valid snapshot envelopes with JSON-domain section payloads."""

    def draw(self, rng) -> SnapshotEnvelope:
        sections: dict[str, SnapshotSection] = {}
        for _ in range(rng.randint(0, 3)):
            name = NAME.draw(rng)
            sections[name] = SnapshotSection(
                schema=SCHEMA.draw(rng),
                version=rng.randint(1, 2**31),
                fields=dict(FIELDS.draw(rng)),
            )
        return SnapshotEnvelope(
            snapshot_id="snap-" + NAME.draw(rng),
            app=NAME.draw(rng),
            created_ms=rng.randint(0, 2**53),
            app_version="1." + NAME.draw(rng),
            sections=sections,
        )

    def shrink(self, value: SnapshotEnvelope):
        yield SnapshotEnvelope(
            snapshot_id=value.snapshot_id,
            app=value.app,
            created_ms=value.created_ms,
            app_version=value.app_version,
            sections={},
        )
        for name, section in value.sections.items():
            for smaller_fields in FIELDS.shrink(list(section.fields.items())):
                try:
                    section = SnapshotSection(
                        schema=section.schema,
                        version=section.version,
                        fields=dict(smaller_fields),
                    )
                except SnapshotError:
                    continue
                yield SnapshotEnvelope(
                    snapshot_id=value.snapshot_id,
                    app=value.app,
                    created_ms=value.created_ms,
                    app_version=value.app_version,
                    sections={name: section},
                )
            break


def test_snapshot_encode_decode_roundtrip() -> None:
    """Canonical bytes decode back to the exact same envelope and digest."""

    def check(snapshot: SnapshotEnvelope) -> None:
        payload = encode_snapshot(snapshot)
        decoded = decode_snapshot(payload, expected_app=snapshot.app)
        assert decoded.unsigned_json() == snapshot.unsigned_json()
        assert decoded.digest == snapshot.digest
        # Encoding is deterministic.
        assert encode_snapshot(decoded) == payload

    for_all(SnapshotGen(), check, label="snapshot/roundtrip", max_cases=200)


def test_snapshot_bytes_are_canonical_across_key_order() -> None:
    """Key insertion order never leaks into canonical bytes or digests."""

    def check(snapshot: SnapshotEnvelope) -> None:
        reordered_sections = {
            name: SnapshotSection(
                schema=section.schema,
                version=section.version,
                fields=dict(reversed(list(section.fields.items()))),
            )
            for name, section in reversed(list(snapshot.sections.items()))
        }
        reordered = SnapshotEnvelope(
            snapshot_id=snapshot.snapshot_id,
            app=snapshot.app,
            created_ms=snapshot.created_ms,
            app_version=snapshot.app_version,
            sections=reordered_sections,
        )
        assert encode_snapshot(reordered) == encode_snapshot(snapshot)
        assert reordered.digest == snapshot.digest

    for_all(
        SnapshotGen(),
        check,
        label="snapshot/canonical key order",
        max_cases=200,
    )


def test_snapshot_digest_is_content_sensitive() -> None:
    """Any payload change alters the digest; digest tampering is rejected."""

    def check(snapshot: SnapshotEnvelope) -> None:
        section = SnapshotSection(
            schema="probe.v1", version=1, fields={"probe": True}
        )
        mutated = SnapshotEnvelope(
            snapshot_id=snapshot.snapshot_id,
            app=snapshot.app,
            created_ms=snapshot.created_ms,
            app_version=snapshot.app_version,
            sections={**snapshot.sections, "zz-probe": section},
        )
        assert mutated.digest != snapshot.digest
        payload = encode_snapshot(snapshot)
        # The canonical trailer ends with the 64-hex digest before "}}".
        tampered = payload[:-66] + b"0" * 64 + payload[-2:]
        try:
            decode_snapshot(tampered, expected_app=snapshot.app)
        except SnapshotError:
            return
        raise AssertionError("tampered digest accepted")

    for_all(SnapshotGen(), check, label="snapshot/digest sensitivity", max_cases=120)


def test_snapshot_size_ceiling_is_enforced() -> None:
    """Encoding refuses envelopes above the configured byte ceiling."""

    def check(case: tuple[SnapshotEnvelope, int]) -> None:
        snapshot, ceiling = case
        actual = len(encode_snapshot(snapshot))
        if actual > ceiling:
            try:
                encode_snapshot(snapshot, max_bytes=ceiling)
            except SnapshotError as error:
                assert "ceiling" in str(error)
            else:
                raise AssertionError("oversize snapshot encoded successfully")

    gen = Tuples(SnapshotGen(), Integers(1, 2048))
    for_all(gen, check, label="snapshot/size ceiling", max_cases=120)


def test_snapshot_rejects_out_of_domain_json() -> None:
    """Section values outside the exact JSON domain are refused."""

    def check(pair: tuple[int, int]) -> None:
        value, kind = pair
        out_of_domain: object
        if kind == 0:
            out_of_domain = value * (2**64)
        elif kind == 1:
            out_of_domain = -(value * (2**63) + 2)
        else:
            out_of_domain = float("inf")
        try:
            SnapshotSection(schema="p.v1", version=1, fields={"v": out_of_domain})
        except SnapshotError:
            return
        raise AssertionError(f"accepted out-of-domain JSON value {out_of_domain!r}")

    gen = Tuples(Integers(1, 8), SampledFrom((0, 1, 2)))
    for_all(gen, check, label="snapshot/json domain", max_cases=60)


def test_cross_runtime_json_roundtrip_is_stable_and_ascii_safe() -> None:
    """Generated JSON values roundtrip identically through stdlib JSON."""

    def check(value: object) -> None:
        text = json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True)
        assert text.isascii(), text
        reparsed = json.loads(text)
        assert reparsed == value
        again = json.dumps(
            reparsed, ensure_ascii=True, allow_nan=False, sort_keys=True
        )
        assert again == text
        # Canonical sort_keys form is byte-stable regardless of dict order.
        if isinstance(value, dict):
            reversed_form = json.dumps(
                {key: value[key] for key in reversed(list(value))},
                ensure_ascii=True,
                allow_nan=False,
                sort_keys=True,
            )
            assert reversed_form == text

    for_all(JsonValue(max_depth=3, max_size=4), check, label="json/roundtrip stability")


def _plain(value: object) -> object:
    """Recursively convert frozen mappings/tuples back to plain containers."""

    from collections.abc import Mapping, Sequence

    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str):
        return [_plain(item) for item in value]
    return value


def test_snapshot_sections_preserve_generated_json_exactly() -> None:
    """Generated JSON payloads survive the snapshot codec bit-for-bit."""

    def check(fields: list) -> None:
        fields_dict = dict(fields)
        section = SnapshotSection(schema="gen.v1", version=7, fields=fields_dict)
        snapshot = SnapshotEnvelope(
            snapshot_id="snap-gen",
            app="genapp",
            created_ms=42,
            app_version="1.0",
            sections={"payload": section},
        )
        payload = encode_snapshot(snapshot)
        decoded = decode_snapshot(payload, expected_app="genapp")
        decoded_fields = _plain(decoded.sections["payload"].fields)
        assert decoded_fields == fields_dict
        canonical = json.dumps(fields_dict, sort_keys=True, ensure_ascii=True)
        assert canonical.isascii()

    for_all(FIELDS, check, label="snapshot/json fidelity", max_cases=200)
