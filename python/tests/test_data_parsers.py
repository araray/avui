"""Python parser-matrix, preprocessing, and bounded-regex conformance."""

from __future__ import annotations

from pathlib import Path
import json
import math

import pytest

from avui.data import (
    PARSER_KINDS,
    STRUCTURED_PARSER_KINDS,
    BudgetRegex,
    ParserError,
    ParserPipeline,
    ParserSpec,
    RecordParser,
    RegexCompileError,
    default_keep_raw,
    is_parser_kind,
    parse_bytes,
    sanitize_for_parsing,
)


def _assert_corpus_records(
    expected: list[dict[str, object]], actual: tuple[dict[str, object], ...]
) -> None:
    assert len(actual) == len(expected)
    for wanted, observed in zip(expected, actual):
        if wanted == {"_error": True}:
            assert "_error" in observed
        else:
            assert observed == wanted


def test_shared_cpp_python_parser_corpus() -> None:
    repository = Path(__file__).resolve().parents[2]
    corpus = repository / "cpp/tests/data/parsers/parser_corpus.jsonl"
    cases = 0
    for line in corpus.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        case = json.loads(line)
        parser = RecordParser.create(
            ParserSpec(case["parser"], case.get("options", {}), case.get("keep_raw"))
        )
        parser.feed(case["input"])
        outcome = parser.finish()
        _assert_corpus_records(case["records"], outcome.records)
        assert outcome.skipped == case.get("skipped", 0), case["name"]
        assert outcome.malformed == case.get("malformed", 0), case["name"]
        assert outcome.short_rows == case.get("short_rows", 0), case["name"]
        assert outcome.run_error is case.get("run_error", False), case["name"]
        cases += 1
    assert cases == 41


def test_parser_set_and_keep_raw_defaults_are_closed() -> None:
    assert PARSER_KINDS == {
        "raw",
        "lines",
        "columns",
        "csv",
        "tsv",
        "json",
        "jsonl",
        "regex",
        "kv",
        "proc",
        "passthrough",
    }
    assert STRUCTURED_PARSER_KINDS == PARSER_KINDS - {"raw", "lines"}
    assert all(is_parser_kind(kind) for kind in PARSER_KINDS)
    assert not is_parser_kind("JSONL")
    assert not is_parser_kind(3)
    assert default_keep_raw("raw")
    assert default_keep_raw("lines")
    assert all(not default_keep_raw(kind) for kind in STRUCTURED_PARSER_KINDS)
    with pytest.raises(ParserError, match="unknown parser kind"):
        default_keep_raw("missing")


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        (ParserSpec("missing"), "unknown parser kind"),
        (ParserSpec("lines", {"strip": 1}), "must be a boolean"),
        (ParserSpec("lines", {"skip_pattern": "("}), "does not compile"),
        (ParserSpec("columns", {"sep": ""}), "sep must"),
        (ParserSpec("columns", {"skip_rows": -1}), "non-negative"),
        (ParserSpec("columns", {"maxsplit": -1}), "non-negative"),
        (ParserSpec("columns", {"short_rows": "lose"}), "pad.*skip"),
        (ParserSpec("columns", {"names": ["a", "a"]}), "duplicate"),
        (ParserSpec("csv", {"delimiter": "::"}), "one character"),
        (ParserSpec("csv", {"delimiter": ",", "quotechar": ","}), "distinct"),
        (ParserSpec("csv", {"dialect": "unix"}), "unsupported dialect"),
        (ParserSpec("regex", {}), "pattern.*required"),
        (ParserSpec("regex", {"pattern": "x", "on_nomatch": "drop"}), "skip"),
        (ParserSpec("regex", {"pattern": "x", "budget": -1}), "non-negative"),
        (ParserSpec("kv", {"sep": ""}), "must not be empty"),
        (ParserSpec("kv", {"pair_sep": ""}), "must not be empty"),
        (ParserSpec("proc", {"format": "loadavg"}), "stat.*meminfo"),
    ],
)
def test_parser_declarations_fail_before_a_run(spec: ParserSpec, message: str) -> None:
    with pytest.raises(ParserError, match=message):
        RecordParser.create(spec)


def test_streaming_feed_drain_and_tail_lifecycle() -> None:
    parser = RecordParser.create(ParserSpec("jsonl"))
    parser.feed('{"a":1}\n{"a"')
    assert parser.take_records() == ({"a": 1},)
    parser.feed(':2}\n{"a":3}')
    outcome = parser.finish()
    assert outcome.records == ({"a": 2}, {"a": 3})
    assert outcome.malformed == 0
    with pytest.raises(ParserError, match="finished"):
        parser.feed("{}\n")
    with pytest.raises(ParserError, match="finished"):
        parser.finish()


def test_passthrough_is_total_and_defensively_copies_exact_json_objects() -> None:
    parser = RecordParser.create(ParserSpec("passthrough"))
    original = {"a": [1, {"b": True}]}
    parser.feed_record(original)
    original["a"] = []
    parser.feed_record(42)
    parser.feed_record([1, 2])
    parser.feed_record({"bad": math.nan})
    cyclic: list[object] = []
    cyclic.append(cyclic)
    parser.feed_record(cyclic)
    parser.feed("raw\n")
    outcome = parser.finish()
    assert outcome.records[0] == {"a": [1, {"b": True}]}
    assert all("_error" in record for record in outcome.records[1:])
    assert outcome.malformed == 5


def test_columns_support_explicit_header_names_and_exact_maxsplit_rules() -> None:
    named_header = RecordParser.create(
        ParserSpec("columns", {"header": ["pid", "command"]})
    )
    named_header.feed("1 a command with spaces\n")
    assert named_header.finish().records == (
        {"pid": "1", "command": "a command with spaces"},
    )

    explicit_zero = RecordParser.create(
        ParserSpec("columns", {"names": ["a", "b"], "maxsplit": 0})
    )
    explicit_zero.feed("one two\n")
    outcome = explicit_zero.finish()
    assert outcome.records == ({"a": "one two", "b": None},)
    assert outcome.short_rows == 1


def test_delimited_parser_handles_multiline_raw_and_rejects_non_rfc_quotes() -> None:
    parser = RecordParser.create(ParserSpec("csv", keep_raw=True))
    parser.feed('"line one\nline two",ok\n')
    parser.feed('bad"quote,x\n')
    parser.feed('"closed"junk,x\n')
    outcome = parser.finish()
    assert outcome.records[0] == {
        "c0": "line one\nline two",
        "c1": "ok",
        "_raw": '"line one\nline two",ok',
    }
    assert all("_error" in record for record in outcome.records[1:])
    assert outcome.malformed == 2


def test_json_exactness_paths_array_contract_and_raw_opt_in() -> None:
    parser = RecordParser.create(
        ParserSpec("json", {"path": "/a~1b/~0key", "array": True}, True)
    )
    document = '{"a/b":{"~key":[{"v":1}]}}'
    parser.feed(document)
    outcome = parser.finish()
    assert outcome.records == ({"v": 1, "_raw": document},)

    wrong_shape = RecordParser.create(ParserSpec("json", {"array": True}))
    wrong_shape.feed('{"a":1}')
    assert wrong_shape.finish().run_error

    for hostile in ("NaN", "Infinity", "1e9999", str(2**80)):
        invalid = RecordParser.create(ParserSpec("json"))
        invalid.feed(hostile)
        rejected = invalid.finish()
        assert rejected.run_error
        assert rejected.malformed == 1

    missing = RecordParser.create(ParserSpec("json", {"path": "a.missing"}))
    missing.feed('{"a":{}}')
    failed = missing.finish()
    assert failed.run_error
    assert "not found" in failed.error


def test_jsonl_nonfinite_and_oversized_numbers_follow_strict_policy() -> None:
    non_strict = RecordParser.create(ParserSpec("jsonl"))
    non_strict.feed('NaN\n18446744073709551616\n{"ok":1}\n')
    outcome = non_strict.finish()
    assert outcome.records[-1] == {"ok": 1}
    assert all("_error" in record for record in outcome.records[:2])
    assert outcome.malformed == 2

    strict = RecordParser.create(ParserSpec("jsonl", {"strict": True}))
    strict.feed("{}\nNaN\n{}\n")
    failed = strict.finish()
    assert failed.records == ({},)
    assert failed.run_error and failed.malformed == 1


def test_proc_integer_domain_and_format_failures_are_counted() -> None:
    meminfo = RecordParser.create(ParserSpec("proc", {"format": "meminfo"}))
    meminfo.feed(f"Huge: {2**80} kB\nMissing:\n")
    outcome = meminfo.finish()
    assert outcome.malformed == 2
    assert all("_error" in record for record in outcome.records)

    stat = RecordParser.create(ParserSpec("proc", {"format": "stat"}))
    stat.feed("1 (name with ) paren) S 2 3\n")
    assert stat.finish().records == (
        {"pid": 1, "comm": "name with ) paren", "state": "S", "ppid": 2},
    )


def test_one_shot_sanitization_strips_terminal_controls_and_expands_tabs() -> None:
    hostile = (
        b"a\x1b[31mred\x1b[0m\t"
        b"\x1b]52;c;c2VjcmV0\x07"
        b"\x1b]8;;https://evil\x1b\\link\x1b]8;;\x1b\\"
        b"\x1bPpayload\x1b\\z\x01\n"
    )
    assert sanitize_for_parsing(hostile) == "ared    linkz\ufffd\n"
    assert sanitize_for_parsing(b"caf\xe9", encoding="latin-1") == "café"
    assert sanitize_for_parsing(b"a\xffb", errors="ignore") == "ab"
    assert sanitize_for_parsing(b"a\xffb", errors="replace") == "a\ufffdb"
    with pytest.raises(UnicodeDecodeError):
        sanitize_for_parsing(b"\xff", errors="strict")
    with pytest.raises(ParserError, match="unknown parser encoding"):
        sanitize_for_parsing(b"x", encoding="not-an-encoding")


def test_incremental_pipeline_contains_split_utf8_ansi_osc_and_string_sequences() -> (
    None
):
    raw = (
        "你".encode()
        + b'\x1b[31m{"a":"safe"}\x1b[0m\n'
        + b"\x1b]52;c;ATTACK\x1b\\"
        + b'{"a":"after"}\n'
        + b"\x1bPpayload\x1b\\"
    )
    # Prefix the first JSON record with a multibyte value on its own raw line.
    pipeline = ParserPipeline(ParserSpec("raw"))
    for byte in raw:
        pipeline.feed_bytes(bytes([byte]))
    outcome = pipeline.finish()
    assert outcome.records == (
        {"line": '你{"a":"safe"}'},
        {"line": '{"a":"after"}'},
    )
    assert "ATTACK" not in repr(outcome.records)
    assert "payload" not in repr(outcome.records)


def test_pipeline_strict_decode_limit_and_tsv_separator_behavior() -> None:
    strict = ParserPipeline(ParserSpec("raw"), errors="strict")
    strict.feed_bytes(b"ok\n")
    strict.feed_bytes(b"\xff")
    failed = strict.finish()
    assert failed.run_error and failed.malformed == 1
    assert failed.records == ({"line": "ok"},)

    bounded = ParserPipeline(ParserSpec("raw"), max_bytes=3)
    bounded.feed_bytes(b"abcd")
    overflow = bounded.finish()
    assert overflow.run_error and overflow.malformed == 1
    assert "exceeded 3 bytes" in overflow.error

    tsv = parse_bytes(b"a\tb\n1\t2\n", ParserSpec("tsv", {"header": True}))
    assert tsv.records == ({"a": "1", "b": "2"},)
    columns = parse_bytes(
        b"a\tb\n", ParserSpec("columns", {"sep": "\t", "names": ["x", "y"]})
    )
    assert columns.records == ({"x": "a", "y": "b"},)
    raw = parse_bytes(b"a\tb\n", ParserSpec("raw"))
    assert raw.records == ({"line": "a       b"},)

    multiline = ParserPipeline(
        ParserSpec("regex", {"pattern": ".*", "multiline": True}),
        max_bytes=5,
    )
    multiline.feed_bytes(b"a\n")
    assert not multiline.checkpoint_stream_progress()
    multiline.feed_bytes(b"b\nc\n")
    multiline_overflow = multiline.finish()
    assert multiline_overflow.run_error
    assert multiline_overflow.malformed == 1
    assert "exceeded 5 bytes" in multiline_overflow.error


@pytest.mark.parametrize(
    ("pattern", "subject", "matched", "text"),
    [
        ("world", "hello world", True, "world"),
        ("^[0-9]+$", "12345", True, "12345"),
        ("^[0-9]+$", "1234a", False, ""),
        ("[^0-9]+", "123abc", True, "abc"),
        ("a{2,3}", "caaaab", True, "aaa"),
        ("a{2,}", "caaaaab", True, "aaaaa"),
        ("colou?r", "color", True, "color"),
        ("(?:ab)+", "ababab", True, "ababab"),
        ("a.*?b", "aXXbYYb", True, "aXXb"),
        ("^.$", "é", True, "é"),
        ("^..$", "é", False, ""),
        ("(a*)*b", "aaab", True, "aaab"),
        ("(a*)*", "zzz", True, ""),
        (r"\bcat\b", "a cat!", True, "cat"),
        (r"^\s+$", " \t\n\r", True, " \t\n\r"),
    ],
)
def test_budget_regex_cpp_surface(
    pattern: str, subject: str, matched: bool, text: str
) -> None:
    result = BudgetRegex(pattern).search(subject)
    assert result.matched is matched
    assert result.matched_text == text


def test_budget_regex_named_groups_multiline_and_deterministic_exhaustion() -> None:
    result = BudgetRegex(r"(?P<k>\w+)=(?P<v>\d+)").search("set alpha=42 done")
    assert result.named == {"k": "alpha", "v": "42"}
    assert result.groups == ((4, 9), (10, 12))
    assert BudgetRegex("^b", multiline=True).search("a\nb").matched
    assert not BudgetRegex("^b").search("a\nb").matched
    exhausted = BudgetRegex("(a+)+$").search("a" * 28 + "!", budget=5_000)
    assert exhausted.budget_exceeded and not exhausted.matched


@pytest.mark.parametrize(
    "pattern",
    [
        "(unclosed",
        "a{999}",
        "*x",
        "(?i)flags",
        "[z-a]",
        "a{3,2}",
        "a**",
        "a{2}{3}",
    ],
)
def test_budget_regex_rejects_unsupported_or_unbounded_declarations(
    pattern: str,
) -> None:
    with pytest.raises(RegexCompileError):
        BudgetRegex(pattern)


def test_every_parser_is_total_over_arbitrary_byte_chunks() -> None:
    hostile = bytes(range(256)) + b"\n" + b"[" * 512 + b"\n"
    specs = {
        "raw": ParserSpec("raw"),
        "lines": ParserSpec("lines", {"skip_pattern": "^#"}),
        "columns": ParserSpec("columns", {"names": ["a", "b"]}),
        "csv": ParserSpec("csv"),
        "tsv": ParserSpec("tsv"),
        "json": ParserSpec("json"),
        "jsonl": ParserSpec("jsonl"),
        "regex": ParserSpec("regex", {"pattern": r"(?P<v>\w+)"}),
        "kv": ParserSpec("kv"),
        "proc": ParserSpec("proc", {"format": "meminfo"}),
        "passthrough": ParserSpec("passthrough"),
    }
    for kind, spec in specs.items():
        pipeline = ParserPipeline(spec)
        for start in range(0, len(hostile), 7):
            pipeline.feed_bytes(hostile[start : start + 7])
        outcome = pipeline.finish()
        assert outcome.skipped >= 0, kind
        assert outcome.malformed >= 0, kind
        assert outcome.short_rows >= 0, kind
        assert isinstance(outcome.error, str), kind
