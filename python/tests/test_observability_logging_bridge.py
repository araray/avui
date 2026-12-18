"""The stdlib logging bridge onto the observability pipeline
(OBS-034, AVUI-OBS-035).

Also covers the AVUI-TEST-049 channel-bounding obligation for this
bridge: extras overflow is counted on both sides and non-scalar extras
are counted, never silently dropped.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from avui.errors import ArgumentError
from avui.observability import (
    MAX_LOG_HANDLER_FIELDS,
    MAX_LOG_HANDLER_PREFIXES,
    AvuiLogHandler,
    LogCategory,
    LogLevel,
    LogRecord,
    ObservabilityConfig,
    ObservabilitySession,
)

ROOT = Path(__file__).resolve().parents[2]
BRIDGE_CASES = [
    json.loads(line)
    for line in (
        ROOT / "tests/observability/logging_bridge_corpus.jsonl"
    ).read_text(encoding="utf-8").splitlines()
    if line
]


def _emit(
    handler: AvuiLogHandler,
    name: str,
    levelno: int,
    msg: str,
    extra: dict[str, Any] | None = None,
) -> None:
    record = logging.LogRecord(
        name=name,
        level=levelno,
        pathname="test_observability_logging_bridge.py",
        lineno=1,
        msg=msg,
        args=(),
        exc_info=None,
    )
    for key, value in (extra or {}).items():
        record.__dict__[key] = value
    handler.emit(record)


def test_construction_is_keyword_only_with_plugin_default() -> None:
    session = ObservabilitySession()
    handler = AvuiLogHandler(session)
    assert handler.counters == {
        "emitted": 0,
        "suppressed": 0,
        "droppedClosed": 0,
        "droppedFields": 0,
        "droppedInvalid": 0,
    }
    _emit(handler, "anything", logging.INFO, "m")
    retained = session._rings[LogCategory.PLUGIN].entries()
    assert [r.category for r in retained] == [LogCategory.PLUGIN]
    with pytest.raises(TypeError):
        AvuiLogHandler(session, LogCategory.RENDER)  # type: ignore[call-arg]


def test_prefix_map_is_bounded_and_typed() -> None:
    session = ObservabilitySession()
    with pytest.raises(ArgumentError, match="prefix map exceeds"):
        AvuiLogHandler(
            session,
            prefix_map={("p%02d" % i): LogCategory.PLUGIN for i in range(MAX_LOG_HANDLER_PREFIXES + 1)},
        )
    with pytest.raises(ArgumentError, match="LogCategory values"):
        AvuiLogHandler(session, prefix_map={"avui": "avui.render"})
    with pytest.raises(ArgumentError, match="non-empty strings"):
        AvuiLogHandler(session, prefix_map={"": LogCategory.RENDER})
    with pytest.raises(ArgumentError, match="ObservabilitySession"):
        AvuiLogHandler(object())  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="LogCategory"):
        AvuiLogHandler(session, category="avui.render")  # type: ignore[arg-type]


def test_longest_prefix_wins_and_unmatched_falls_back() -> None:
    session = ObservabilitySession()
    handler = AvuiLogHandler(
        session,
        category=LogCategory.PLUGIN,
        prefix_map={
            "avui": LogCategory.LIFECYCLE,
            "avui.render": LogCategory.RENDER,
            "avui.render.deep": LogCategory.BACKEND,
        },
    )
    for name, want in [
        ("avui.render.deep.frame", LogCategory.BACKEND),
        ("avui.render.paint", LogCategory.RENDER),
        ("avui.lifecycle.start", LogCategory.LIFECYCLE),
        ("thirdparty.module", LogCategory.PLUGIN),
    ]:
        _emit(handler, name, logging.WARNING, name)
    seen = [
        record.category
        for ring in (
            session._rings[LogCategory.BACKEND],
            session._rings[LogCategory.RENDER],
            session._rings[LogCategory.LIFECYCLE],
            session._rings[LogCategory.PLUGIN],
        )
        for record in ring.entries()
    ]
    assert seen == [
        LogCategory.BACKEND,
        LogCategory.RENDER,
        LogCategory.LIFECYCLE,
        LogCategory.PLUGIN,
    ]


@pytest.mark.parametrize(
    ("levelno", "want"),
    [
        (logging.DEBUG, LogLevel.DEBUG),
        (19, LogLevel.DEBUG),
        (logging.INFO, LogLevel.INFO),
        (25, LogLevel.INFO),
        (29, LogLevel.INFO),
        (logging.WARNING, LogLevel.WARNING),
        (35, LogLevel.WARNING),
        (39, LogLevel.WARNING),
        (logging.ERROR, LogLevel.ERROR),
        (logging.CRITICAL, LogLevel.ERROR),
    ],
)
def test_levelno_maps_onto_the_closed_level_set(levelno: int, want: LogLevel) -> None:
    session = ObservabilitySession(
        ObservabilityConfig(log_default_level=LogLevel.DEBUG)
    )
    handler = AvuiLogHandler(session)
    _emit(handler, "lvl", levelno, "m")
    retained = session._rings[LogCategory.PLUGIN].entries()
    assert [r.level for r in retained] == [want]


def test_message_is_sanitized_and_nul_flattened() -> None:
    session = ObservabilitySession()
    handler = AvuiLogHandler(session)
    _emit(handler, "san", logging.ERROR, "bad\x00nul\ttab\ncr\rhere", extra={"k": "v"})
    retained = session._rings[LogCategory.PLUGIN].entries()
    assert len(retained) == 1
    message = retained[0].message
    assert "\x00" not in message
    assert "bad nul" in message
    assert len(message.encode("utf-8")) <= 512


def test_extras_overflow_is_counted_on_both_sides() -> None:
    session = ObservabilitySession()
    handler = AvuiLogHandler(session)
    _emit(
        handler,
        "many",
        logging.INFO,
        "m",
        extra={("f%02d" % i): i for i in range(MAX_LOG_HANDLER_FIELDS + 8)},
    )
    assert handler.counters["droppedFields"] == 8
    assert handler.counters["emitted"] == 1
    retained = session._rings[LogCategory.PLUGIN].entries()
    assert len(retained[0].fields) == 16
    assert retained[0].fields_overflow == 16


def test_non_scalar_extras_are_counted_not_dropped_silently() -> None:
    session = ObservabilitySession()
    handler = AvuiLogHandler(session)
    _emit(handler, "objs", logging.INFO, "m", extra={"payload": {"deep": 1}, "ok": 1})
    assert handler.counters["droppedFields"] == 1
    retained = session._rings[LogCategory.PLUGIN].entries()
    assert retained[0].fields == {"ok": 1}


def test_sinks_drain_only_on_writer_owned_publish() -> None:
    delivered: list[LogRecord] = []
    session = ObservabilitySession(sinks=[delivered.append])
    handler = AvuiLogHandler(session)
    _emit(handler, "pub", logging.INFO, "one")
    _emit(handler, "pub", logging.INFO, "two")
    assert delivered == []
    assert session.publish() == 2
    assert [r.message for r in delivered] == ["one", "two"]
    assert session.publish() == 0


def test_closed_session_counts_dropped_closed_without_raising() -> None:
    session = ObservabilitySession()
    handler = AvuiLogHandler(session)
    session.close()
    _emit(handler, "closed", logging.ERROR, "after close")
    assert handler.counters["droppedClosed"] == 1
    assert handler.counters["emitted"] == 0
    handler.close()
    handler.close()
    handler.flush()
    assert handler.counters["droppedClosed"] == 1


def test_handler_close_drops_further_records_visibly() -> None:
    session = ObservabilitySession()
    handler = AvuiLogHandler(session)
    handler.close()
    _emit(handler, "closed", logging.ERROR, "after handler close")
    assert handler.counters["droppedClosed"] == 1
    assert session._rings[LogCategory.PLUGIN].entries() == ()


def test_emit_never_raises_on_garbage() -> None:
    session = ObservabilitySession()
    handler = AvuiLogHandler(session)
    handler.emit(object())  # type: ignore[arg-type]
    handler.emit("not a record")  # type: ignore[arg-type]
    assert handler.counters["droppedInvalid"] == 2


def test_emit_is_thread_safe_under_concurrency() -> None:
    session = ObservabilitySession(
        ObservabilityConfig(log_ring_capacity=256)
    )
    handler = AvuiLogHandler(session)
    total = 128

    def worker(index: int) -> None:
        _emit(handler, "worker.%d" % index, logging.INFO, "message %d" % index)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(total)))
    counters = handler.counters
    assert counters["emitted"] == total
    assert counters["droppedClosed"] == 0
    assert counters["droppedInvalid"] == 0
    assert len(session._rings[LogCategory.PLUGIN].entries()) == total


@pytest.mark.parametrize("case", BRIDGE_CASES, ids=lambda case: case["name"])
def test_shared_logging_bridge_corpus_replays(case: dict[str, Any]) -> None:
    config = ObservabilityConfig(
        log_default_level=(
            LogLevel(case["defaultLevel"]) if case["defaultLevel"] else LogLevel.INFO
        )
    )
    session = ObservabilitySession(config)
    prefix_map = case["prefixMap"]
    handler = AvuiLogHandler(
        session,
        category=LogCategory.PLUGIN,
        prefix_map={k: LogCategory(v) for k, v in prefix_map.items()} if prefix_map else None,
    )
    record = logging.LogRecord(
        name=case["logger"],
        level=case["levelno"],
        pathname="corpus.py",
        lineno=1,
        msg=case["msg"],
        args=tuple(case["args"]),
        exc_info=None,
    )
    for key, value in case["extra"].items():
        record.__dict__[key] = value
    handler.emit(record)
    retained = session._rings[LogCategory(case["category"])].entries() if case["category"] else []
    if case["expect"] is None:
        assert retained == []
        assert handler.counters["suppressed"] == 1
        return
    assert len(retained) == 1
    log = retained[0]
    assert log.category.value == case["category"]
    assert log.level.value == case["level"]
    assert log.message == case["expect"]["message"]
    assert log.fields == case["expect"]["fields"]
    assert log.fields_overflow == case["expect"]["fieldsOverflow"]
