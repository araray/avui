"""Schema 3.1 address-codec parity (AVUI-CTL-003/004/007)."""

from __future__ import annotations

import pytest

from avui.core import (
    Address,
    AddressError,
    AddressErrorReason,
    address_to_string,
    canonicalize_address,
    decode_segment,
    encode_segment,
    parse_address,
    validate_address,
)


def test_segment_codec_uses_one_pass_utf8_and_uppercase_hex() -> None:
    assert encode_segment("abcXYZ019-._~") == "abcXYZ019-._~"
    assert encode_segment("a/b") == "a%2Fb"
    assert encode_segment("100%") == "100%25"
    assert encode_segment("agent:planner") == "agent%3Aplanner"
    assert encode_segment(" ") == "%20"

    for identifier in (
        "log/errors",
        "100%",
        "a b",
        "agent:planner",
        "été",
        "中文",
        "%2F",
        "🚀",
    ):
        assert decode_segment(encode_segment(identifier)) == identifier


def test_decode_accepts_lowercase_hex_and_never_inferrs_double_encoding() -> None:
    assert decode_segment("a%2fb") == "a/b"
    assert decode_segment("%3a") == ":"
    assert decode_segment("%252F") == "%2F"
    assert decode_segment("%252E") == "%2E"


@pytest.mark.parametrize("encoded", ["%", "%2", "%zz", "a%", "%x1", "é"])
def test_decode_rejects_malformed_or_raw_non_unreserved_segments(encoded: str) -> None:
    with pytest.raises(AddressError) as raised:
        decode_segment(encoded)
    assert raised.value.reason is AddressErrorReason.MALFORMED_PERCENT_ESCAPE


@pytest.mark.parametrize(
    "encoded",
    ["%FF%FE", "%C3", "%C0%80", "%ED%A0%80", "%F4%90%80%80"],
)
def test_decode_rejects_non_utf8_octets(encoded: str) -> None:
    with pytest.raises(AddressError) as raised:
        decode_segment(encoded)
    assert raised.value.reason is AddressErrorReason.INVALID_UTF8


@pytest.mark.parametrize("encoded", [".", "..", "%2E", "%2e%2E"])
def test_decode_rejects_reserved_ids_after_exactly_one_decode(encoded: str) -> None:
    with pytest.raises(AddressError) as raised:
        decode_segment(encoded)
    assert raised.value.reason is AddressErrorReason.RESERVED_SEGMENT


def test_canonical_comparison_decodes_then_minimally_reencodes() -> None:
    upper = "avui://app/ops/view/main/widget/log%2Ferrors"
    lower = "avui://app/ops/view/main/widget/log%2ferrors"
    assert canonicalize_address(upper) == canonicalize_address(lower) == upper
    assert canonicalize_address("avui://app/%6Fps") == "avui://app/ops"
    assert canonicalize_address("avui://app/ops/view/a") != canonicalize_address(
        "avui://app/ops/view/b"
    )


def test_all_table_3_10_address_chains_are_accepted() -> None:
    valid = (
        "avui://app/ops",
        "avui://app/ops/session/s1",
        "avui://app/ops/view/dashboard",
        "avui://app/ops/overlay/menu",
        "avui://app/ops/view/dashboard/widget/process_table",
        "avui://app/ops/overlay/menu/widget/item3",
        "avui://app/ops/provider/proc_poll",
        "avui://app/ops/model/metrics",
        "avui://app/ops/binding/b7",
        "avui://app/ops/command/table.sort",
        "avui://app/ops/selection/current",
        "avui://app/ops/tag/agent%3Aplanner",
        "avui://app/ops/snapshot/snap1",
        "avui://app/ops/approval/ap9",
        "avui://app/ops/diagnostic/d42",
        "avui://app/ops/semantree/dashboard",
    )
    assert all(validate_address(address) for address in valid)


def test_invalid_schemes_segments_and_chains_are_rejected() -> None:
    invalid: tuple[object, ...] = (
        None,
        "http://app/ops",
        "avui://",
        "avui://view/v",
        "avui://app/",
        "avui://app/ops/widget/w",
        "avui://app/ops/provider/x/widget/y",
        "avui://app/ops/view/a/view/b",
        "avui://app/ops/session/a/session/b",
        "avui://app/ops/view/v/widget/w/tag/t",
        "avui://app/ops/unknown/x",
        "avui://app/ops/view",
        "avui://app/ops/view/v/extra",
        "avui://app/ops//view/v",
        "avui://app/..",
        "avui://app/ops/view/%zz",
    )
    assert all(not validate_address(address) for address in invalid)


# Covers AVUI-CTL-006: the avui:// grammar carries identity and the
# terminal class only — envelopes, capabilities, and result schemas are
# owned by the control plane, never by addresses.
def test_parse_exposes_decoded_identity_and_terminal_class() -> None:
    address = parse_address("avui://app/ops/view/main/widget/log%2Ferrors")
    assert address == Address(
        "ops", (("view", "main"), ("widget", "log/errors"))
    )
    assert address.object_class == "widget"
    assert parse_address("avui://app/ops").object_class == "app"
    assert address_to_string(address) == (
        "avui://app/ops/view/main/widget/log%2Ferrors"
    )


def test_error_reasons_and_runtime_types_are_explicit() -> None:
    with pytest.raises(AddressError) as bad_chain:
        parse_address("avui://app/ops/widget/w")
    assert bad_chain.value.reason is AddressErrorReason.INVALID_CHAIN

    with pytest.raises(AddressError) as invalid_utf8:
        parse_address("avui://app/ops/view/%FF")
    assert invalid_utf8.value.reason is AddressErrorReason.INVALID_UTF8

    with pytest.raises(TypeError):
        encode_segment(1)  # type: ignore[arg-type]
    with pytest.raises(AddressError) as surrogate:
        encode_segment("\ud800")
    assert surrogate.value.reason is AddressErrorReason.INVALID_UTF8
    with pytest.raises(TypeError):
        address_to_string("avui://app/ops")  # type: ignore[arg-type]
