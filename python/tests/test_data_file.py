"""Native file read/tail execution, parsing, rotation, and lifecycle tests."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
import json
import os
from pathlib import Path
import threading
import time

import pytest

from avui.data import (
    CoalesceMode,
    EvictionPolicy,
    FileExecutor,
    FileMode,
    FileProvider,
    FileRunResult,
    FileSpec,
    FileStreamBatch,
    FileTailCursor,
    JsonObject,
    ParserSpec,
    ProcessCancellation,
    ProviderConfig,
    ProviderFactoryServices,
    ProviderManager,
    ProviderError,
    ProviderRegistry,
    ProviderState,
    RetryConfig,
    Sample,
    StreamBatchReason,
    register_native_providers,
    run_file_read,
)
from avui.data.redaction import REDACTION_MASK
from avui.runtime import Application, Lane, Message, VirtualClock, lane_capacity
from avui.secrets import (
    SecretError,
    SecretProbeResult,
    SecretProvider,
    SecretResult,
)


class MapSecrets(SecretProvider):
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], SecretResult] = {}
        self.calls: Counter[tuple[str, str]] = Counter()
        self.threads: list[str] = []

    def resolve(self, provider: str, path: str) -> SecretResult:
        self.threads.append(threading.current_thread().name)
        key = (provider, path)
        self.calls[key] += 1
        return self.values.get(key, SecretResult.failure(SecretError.NOT_FOUND))

    def configured_providers(self) -> tuple[str, ...]:
        return tuple(sorted({provider for provider, _path in self.values}))

    def probe(self, provider: str) -> SecretProbeResult:
        return SecretProbeResult.reachable_result()


class BlockingSecrets(SecretProvider):
    def __init__(self, resolved_path: str) -> None:
        self.resolved_path = resolved_path
        self.entered = threading.Event()
        self.release = threading.Event()

    def resolve(self, provider: str, path: str) -> SecretResult:
        self.entered.set()
        self.release.wait(3)
        if provider != "vault" or path != "path":
            return SecretResult.failure(SecretError.NOT_FOUND)
        return SecretResult.success(self.resolved_path)

    def configured_providers(self) -> tuple[str, ...]:
        return ("vault",)

    def probe(self, provider: str) -> SecretProbeResult:
        return SecretProbeResult.reachable_result()


@pytest.fixture
def executor_factory() -> Iterator[Callable[[int, int | None], FileExecutor]]:
    executors: list[FileExecutor] = []

    def create(workers: int = 2, pending: int | None = None) -> FileExecutor:
        executor = FileExecutor(workers, pending)
        executors.append(executor)
        return executor

    yield create
    for executor in executors:
        executor.shutdown(cancel=True)


def _fixture(
    provider: FileProvider,
) -> tuple[VirtualClock, Application, ProviderManager, list[Sample]]:
    clock = VirtualClock()
    application = Application("files", clock)
    manager = ProviderManager(application)
    samples: list[Sample] = []
    manager.add(provider)
    manager.subscribe(provider.id, samples.append)
    manager.start(provider.id)
    return clock, application, manager, samples


def _wait_until(
    application: Application,
    predicate: Callable[[], bool],
    timeout: float = 4.0,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        application.drain(4096)
        time.sleep(0.002)
    application.drain(4096)
    assert predicate()


def _records(batches: list[FileStreamBatch]) -> list[JsonObject]:
    return [record for item in batches for record in item.batch.records]


def test_file_spec_executor_and_registry_are_closed_and_typed(
    tmp_path: Path,
    executor_factory: Callable[[int, int | None], FileExecutor],
) -> None:
    with pytest.raises(ValueError, match="path"):
        FileSpec("")
    with pytest.raises(ValueError, match="max_bytes"):
        FileSpec("x", max_bytes=0)
    with pytest.raises(ValueError, match="max_workers"):
        FileExecutor(max_workers=0)
    with pytest.raises(ValueError, match="max_pending"):
        FileExecutor(max_workers=1, max_pending=0)

    registry = ProviderRegistry()
    assert register_native_providers(registry).ok
    read = registry.create(
        "file",
        ProviderConfig("read"),
        {
            "path": str(tmp_path / "read.jsonl"),
            "mode": "read",
            "max_bytes": 1024,
            "parser": {"kind": "jsonl", "strict": True},
        },
        ProviderFactoryServices(file_executor=executor_factory(1, 1)),
    )
    tail = registry.create(
        "file",
        ProviderConfig("tail", interval_ms=25),
        {
            "path": str(tmp_path / "tail.log"),
            "mode": "tail",
            "buffer": {"capacity": 7, "eviction": "block"},
        },
        ProviderFactoryServices(file_executor=executor_factory(1, 1)),
    )
    assert isinstance(read, FileProvider)
    assert read.mode.value == "pull" and read.config.default_merge == "replace"
    assert isinstance(tail, FileProvider)
    assert tail.mode.value == "push" and tail.config.default_merge == "append"
    assert tail.config.coalesce is CoalesceMode.APPEND_CONCAT
    assert tail.buffer.capacity == 7
    assert tail.buffer.policy is EvictionPolicy.BLOCK
    with pytest.raises(ProviderError, match=r"read\|tail"):
        registry.create(
            "file",
            ProviderConfig("bad"),
            {"path": "x", "mode": "push"},
        )


def test_whole_file_read_parses_bounds_and_redacts_secret_path(
    tmp_path: Path,
) -> None:
    path = tmp_path / "secret.jsonl"
    path.write_text(json.dumps({"path": str(path)}) + "\n", encoding="utf-8")
    secrets = MapSecrets()
    secrets.values[("vault", "path")] = SecretResult.success(str(path))
    reference = "${secret:vault/path}"
    result = run_file_read(
        FileSpec(reference, parser=ParserSpec("jsonl")),
        secret_provider=secrets,
    )
    assert result.poll is not None and result.poll.ok
    assert result.poll.value == [{"path": REDACTION_MASK}]
    assert result.poll.metadata["path"] == reference
    assert result.poll.metadata["bytes"] == path.stat().st_size
    assert secrets.calls[("vault", "path")] == 1

    too_small = run_file_read(FileSpec(str(path), max_bytes=2))
    assert too_small.poll is not None and not too_small.poll.ok
    assert too_small.poll.metadata["truncated"] is True
    assert too_small.poll.metadata["path"] == str(path)

    strict = tmp_path / "strict.jsonl"
    strict.write_text("bad\n", encoding="utf-8")
    failed = run_file_read(
        FileSpec(
            str(strict),
            parser=ParserSpec("jsonl", {"strict": True}),
        )
    )
    assert failed.poll is not None and not failed.poll.ok
    assert failed.poll.error == "jsonl: malformed line under strict mode"
    assert failed.poll.malformed == 1


def test_file_secret_failure_never_reaches_filesystem() -> None:
    reference = "${secret:vault/path}"
    result = run_file_read(FileSpec(reference))
    assert result.poll is not None and not result.poll.ok
    assert result.poll.metadata == {
        "path": reference,
        "secret_error": "provider-unavailable",
    }
    assert result.poll.error == (
        "secret reference resolution failed: provider-unavailable"
    )


def test_tail_cursor_preserves_split_utf8_and_line_state_between_sweeps(
    tmp_path: Path,
) -> None:
    path = tmp_path / "split.log"
    path.write_bytes(b"price=\xe2\x82")
    cursor = FileTailCursor(
        FileSpec(str(path), FileMode.TAIL, parser=ParserSpec("lines"))
    )
    batches: list[FileStreamBatch] = []
    first = cursor.sweep(batches.append, now_ms=lambda: 0)
    assert first.poll is not None and first.poll.no_sample
    assert batches == [] and cursor.offset == len(path.read_bytes())

    with path.open("ab") as stream:
        stream.write(b"\xac\nnext")
    second = cursor.sweep(batches.append, now_ms=lambda: 10)
    assert second.poll is not None and second.poll.no_sample
    assert _records(batches) == [{"line": "price=€"}]
    assert batches[-1].batch.reason is StreamBatchReason.FINAL

    with path.open("ab") as stream:
        stream.write(b"\n")
    cursor.sweep(batches.append, now_ms=lambda: 20)
    assert _records(batches)[-1] == {"line": "next"}


def test_tail_cursor_detects_inode_replacement_and_size_shrink(
    tmp_path: Path,
) -> None:
    path = tmp_path / "rotate.log"
    path.write_text("old\n", encoding="utf-8")
    cursor = FileTailCursor(
        FileSpec(str(path), FileMode.TAIL, parser=ParserSpec("lines"))
    )
    batches: list[FileStreamBatch] = []
    initial = cursor.sweep(batches.append, now_ms=lambda: 0)
    assert initial.facts is not None and not initial.facts.rotated

    replacement = tmp_path / "replacement.log"
    replacement.write_text("new\n", encoding="utf-8")
    os.replace(replacement, path)
    replaced = cursor.sweep(batches.append, now_ms=lambda: 1)
    assert replaced.facts is not None and replaced.facts.rotated
    assert replaced.facts.offset_before == 0

    path.write_text("x", encoding="utf-8")
    shrunk = cursor.sweep(batches.append, now_ms=lambda: 2)
    assert shrunk.facts is not None and shrunk.facts.rotated
    assert _records(batches) == [
        {"line": "old"},
        {"line": "new"},
    ]
    path.write_text("x\n", encoding="utf-8")
    cursor.sweep(batches.append, now_ms=lambda: 3)
    assert _records(batches)[-1] == {"line": "x"}


def test_tail_parser_rearms_only_after_an_incomplete_record_is_released(
    tmp_path: Path,
) -> None:
    progressing = tmp_path / "progress.log"
    progressing.write_text("a\n", encoding="utf-8")
    cursor = FileTailCursor(
        FileSpec(
            str(progressing),
            FileMode.TAIL,
            parser=ParserSpec("lines"),
            max_parse_bytes=4,
        )
    )
    batches: list[FileStreamBatch] = []
    for value in range(12):
        if value:
            with progressing.open("a", encoding="utf-8") as stream:
                stream.write("b\n")
        result = cursor.sweep(batches.append, now_ms=lambda: value)
        assert result.poll is not None and result.poll.ok
    assert len(_records(batches)) == 12

    incomplete = tmp_path / "incomplete.csv"
    incomplete.write_text('1,2\n"open', encoding="utf-8")
    bounded = FileTailCursor(
        FileSpec(
            str(incomplete),
            FileMode.TAIL,
            parser=ParserSpec("csv"),
            max_parse_bytes=12,
        )
    )
    partial_batches: list[FileStreamBatch] = []
    first = bounded.sweep(partial_batches.append, now_ms=lambda: 0)
    assert first.poll is not None and first.poll.ok
    with incomplete.open("a", encoding="utf-8") as stream:
        stream.write("abcdef")
    failed = bounded.sweep(partial_batches.append, now_ms=lambda: 1)
    assert failed.poll is not None and not failed.poll.ok
    assert failed.poll.error == "parser input exceeded 12 bytes"


def test_read_provider_runs_secret_and_parser_work_off_writer_and_recovers(
    tmp_path: Path,
    executor_factory: Callable[[int, int | None], FileExecutor],
) -> None:
    path = tmp_path / "late.jsonl"
    secrets = MapSecrets()
    secrets.values[("vault", "path")] = SecretResult.success(str(path))
    provider = FileProvider(
        ProviderConfig(
            "read",
            jitter=0.0,
            retry=RetryConfig(base_ms=100, cap_ms=100),
        ),
        FileSpec("${secret:vault/path}", parser=ParserSpec("jsonl")),
        executor=executor_factory(1, 1),
        secret_provider=secrets,
    )
    clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, lambda: bool(samples))
    assert samples[0].quality.value == "error"
    assert provider.state is ProviderState.DEGRADED
    assert secrets.threads and all(
        name.startswith("avui-file") for name in secrets.threads
    )

    path.write_text('{"ready":true}\n', encoding="utf-8")
    clock.advance(100)
    _wait_until(application, lambda: len(samples) == 2)
    assert samples[1].value == [{"ready": True}]
    assert samples[1].quality.value == "good"
    assert provider.state.value == ProviderState.READY.value
    assert provider.file_counters.sweeps == 2


def test_tail_failure_uses_slow_probe_and_recovers_at_the_cap(
    tmp_path: Path,
    executor_factory: Callable[[int, int | None], FileExecutor],
) -> None:
    path = tmp_path / "late-tail.log"
    provider = FileProvider(
        ProviderConfig(
            "late-tail",
            interval_ms=10,
            jitter=0.0,
            retry=RetryConfig(max_failures=1, base_ms=20, cap_ms=100),
        ),
        FileSpec(str(path), FileMode.TAIL, parser=ParserSpec("lines")),
        executor=executor_factory(1, 1),
    )
    clock, application, _manager, samples = _fixture(provider)
    clock.advance(10)
    _wait_until(application, lambda: len(samples) == 1)
    assert provider.state is ProviderState.FAILED
    assert provider.counters.probes == 0

    path.write_text("ready\n", encoding="utf-8")
    clock.advance(99)
    application.drain(4096)
    assert len(samples) == 1
    clock.advance(1)
    _wait_until(application, lambda: len(samples) == 2)
    assert samples[1].value == [{"line": "ready"}]
    assert provider.state.value == ProviderState.READY.value
    assert provider.counters.probes == 1


def test_tail_provider_schedules_append_quiet_and_rotation_samples(
    tmp_path: Path,
    executor_factory: Callable[[int, int | None], FileExecutor],
) -> None:
    path = tmp_path / "tail.log"
    path.write_text("a\n", encoding="utf-8")
    provider = FileProvider(
        ProviderConfig("tail", interval_ms=100, jitter=0.0),
        FileSpec(str(path), FileMode.TAIL, parser=ParserSpec("lines")),
        executor=executor_factory(1, 1),
    )
    clock, application, _manager, samples = _fixture(provider)
    application.drain(4096)
    assert samples == []

    clock.advance(100)
    _wait_until(application, lambda: len(samples) == 1)
    assert samples[0].value == [{"line": "a"}]
    assert samples[0].metadata["offset_before"] == 0

    clock.advance(100)
    application.drain(4096)
    time.sleep(0.02)
    application.drain(4096)
    assert len(samples) == 1

    with path.open("a", encoding="utf-8") as stream:
        stream.write("b\n")
    clock.advance(100)
    _wait_until(application, lambda: len(samples) == 2)
    assert samples[1].value == [{"line": "b"}]

    path.write_text("x\n", encoding="utf-8")
    clock.advance(100)
    _wait_until(application, lambda: len(samples) == 3)
    assert samples[2].value == [{"line": "x"}]
    assert samples[2].metadata["rotated"] is True
    assert provider.file_counters.rotations == 1


def test_tail_firehose_buffer_is_bounded_with_exact_drop_accounting(
    tmp_path: Path,
    executor_factory: Callable[[int, int | None], FileExecutor],
) -> None:
    count = 1_200
    path = tmp_path / "flood.log"
    path.write_text(
        "".join(f"line-{value}\n" for value in range(count)),
        encoding="utf-8",
    )
    executor = executor_factory(1, 1)
    provider = FileProvider(
        ProviderConfig("flood", interval_ms=1),
        FileSpec(str(path), FileMode.TAIL, parser=ParserSpec("lines")),
        executor=executor,
        buffer_capacity=100,
        eviction=EvictionPolicy.DROP_OLDEST,
    )
    clock, application, _manager, samples = _fixture(provider)
    clock.advance(1)
    application.drain(4096)
    deadline = time.monotonic() + 3
    while executor.active and time.monotonic() < deadline:
        time.sleep(0.002)
    assert executor.active == 0
    application.drain(4096)
    records = [record for sample in samples for record in sample.value]
    assert len(records) == 100
    assert records[-1] == {"line": f"line-{count - 1}"}
    assert len(records) + provider.buffer.dropped == count
    assert provider.buffer.ingested == count
    assert provider.file_counters.records == count


def test_tail_block_policy_drains_every_record_and_stop_wakes_waiter(
    tmp_path: Path,
    executor_factory: Callable[[int, int | None], FileExecutor],
) -> None:
    path = tmp_path / "block.log"
    path.write_text(
        "".join(f"line-{value}\n" for value in range(20)),
        encoding="utf-8",
    )
    provider = FileProvider(
        ProviderConfig("block", interval_ms=1),
        FileSpec(str(path), FileMode.TAIL, parser=ParserSpec("lines")),
        executor=executor_factory(1, 1),
        buffer_capacity=8,
        eviction=EvictionPolicy.BLOCK,
    )
    clock, application, _manager, samples = _fixture(provider)
    clock.advance(1)
    _wait_until(
        application,
        lambda: sum(len(sample.value) for sample in samples) == 20,
    )
    records = [record for sample in samples for record in sample.value]
    assert records == [{"line": f"line-{value}"} for value in range(20)]
    assert provider.buffer.dropped == 0

    blocked_path = tmp_path / "stop.log"
    blocked_path.write_text(
        "".join(f"blocked-{value}\n" for value in range(512)),
        encoding="utf-8",
    )
    blocked_executor = executor_factory(1, 1)
    blocked = FileProvider(
        ProviderConfig("stop", interval_ms=1),
        FileSpec(str(blocked_path), FileMode.TAIL, parser=ParserSpec("lines")),
        executor=blocked_executor,
        buffer_capacity=1,
        eviction=EvictionPolicy.BLOCK,
    )
    stop_clock, stop_app, stop_manager, _samples = _fixture(blocked)
    stop_clock.advance(1)
    stop_app.drain(4096)
    deadline = time.monotonic() + 2
    while blocked.buffer.size != 1 and time.monotonic() < deadline:
        time.sleep(0.002)
    assert blocked.buffer.size == 1 and blocked_executor.active == 1
    stop_manager.stop("stop")
    deadline = time.monotonic() + 2
    while blocked_executor.active and time.monotonic() < deadline:
        time.sleep(0.002)
    assert blocked_executor.active == 0
    assert blocked.state is ProviderState.STOPPED


def test_file_executor_rejection_is_a_typed_provider_failure(
    tmp_path: Path,
    executor_factory: Callable[[int, int | None], FileExecutor],
) -> None:
    executor = executor_factory(1, 1)
    started = threading.Event()
    release = threading.Event()
    token = ProcessCancellation()

    def occupied() -> FileRunResult:
        started.set()
        release.wait(3)
        return run_file_read(FileSpec(str(tmp_path / "missing")), cancellation=token)

    task = executor.submit(occupied, token)
    assert task is not None and started.wait(2)
    path = tmp_path / "read.log"
    path.write_text("value\n", encoding="utf-8")
    provider = FileProvider(
        ProviderConfig("rejected", jitter=0.0),
        FileSpec(str(path)),
        executor=executor,
    )
    _clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, lambda: bool(samples))
    assert samples[0].quality.value == "error"
    assert "queue full" in samples[0].metadata["error"]
    assert provider.file_counters.executor_rejected == 1
    release.set()


def test_file_deadline_recovers_from_noncooperative_secret_lookup(
    tmp_path: Path,
    executor_factory: Callable[[int, int | None], FileExecutor],
) -> None:
    path = tmp_path / "deadline.log"
    path.write_text("too late\n", encoding="utf-8")
    secrets = BlockingSecrets(str(path))
    executor = executor_factory(1, 1)
    provider = FileProvider(
        ProviderConfig(
            "file-deadline",
            timeout_ms=50,
            retry=RetryConfig(base_ms=1_000, cap_ms=1_000),
            jitter=0.0,
        ),
        FileSpec("${secret:vault/path}"),
        executor=executor,
        secret_provider=secrets,
    )
    clock, application, _manager, samples = _fixture(provider)
    application.drain(4096)
    assert secrets.entered.wait(2)

    clock.advance(50)
    application.drain(4096)
    assert len(samples) == 1
    assert samples[0].quality.value == "error"
    assert samples[0].metadata["timeout"] is True
    assert provider.file_counters.timed_out == 1
    assert provider.file_counters.late_discarded == 1
    assert provider.file_counters.active == 0

    secrets.release.set()
    deadline = time.monotonic() + 2
    while executor.active and time.monotonic() < deadline:
        application.drain(4096)
        time.sleep(0.002)
    application.drain(4096)
    assert executor.active == 0
    assert len(samples) == 1


def test_file_evicted_completion_recovers_at_deadline(
    tmp_path: Path,
    executor_factory: Callable[[int, int | None], FileExecutor],
) -> None:
    path = tmp_path / "evicted.log"
    path.write_text("undeliverable\n", encoding="utf-8")
    secrets = BlockingSecrets(str(path))
    provider = FileProvider(
        ProviderConfig(
            "file-evicted",
            timeout_ms=50,
            retry=RetryConfig(base_ms=1_000, cap_ms=1_000),
            jitter=0.0,
        ),
        FileSpec("${secret:vault/path}"),
        executor=executor_factory(1, 1),
        secret_provider=secrets,
    )
    clock, application, _manager, samples = _fixture(provider)
    application.drain(4096)
    assert secrets.entered.wait(2)

    capacity = lane_capacity(Lane.PROVIDER)
    for _ in range(capacity):
        application.queue.post(Message(Lane.PROVIDER, lambda: None))
    secrets.release.set()
    deadline = time.monotonic() + 2
    while (
        application.queue.counters(Lane.PROVIDER).dropped == 0
        and time.monotonic() < deadline
    ):
        time.sleep(0.002)
    assert application.queue.counters(Lane.PROVIDER).dropped == 1
    for index in range(capacity):
        application.queue.post(
            Message(
                Lane.PROVIDER,
                lambda: None,
                coalesce_key=f"evict-file-{index}",
            )
        )

    clock.advance(50)
    application.drain(4096)
    assert len(samples) == 1
    assert samples[0].metadata["timeout"] is True
    assert provider.file_counters.timed_out == 1
    assert provider.file_counters.active == 0
