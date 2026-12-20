"""Managed process execution and redaction conformance."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import cast

import pytest

from avui import ArgumentError, ValidationError
from avui.data.execution import (
    DEFAULT_MAX_OUTPUT,
    STDERR_HEAD_BYTES,
    ExecOutcome,
    ExecResult,
    ExecSpec,
    ProcessCancellation,
    ProcessExecutor,
    SandboxHook,
    SandboxHookError,
    SandboxHookRegistry,
    StderrDisposition,
    TokenizeError,
    run_process,
    run_process_async,
    shlex_quote,
    shlex_split,
)
from avui.data.redaction import (
    REDACTION_MASK,
    ExplicitValueStreamRedactor,
    RedactionPolicy,
    Redactor,
)


def _python(
    code: str,
    *arguments: str,
    cwd: str = "",
    env: Mapping[str, str] | None = None,
    env_clear: bool = False,
    max_output: int = DEFAULT_MAX_OUTPUT,
    ok_exit_codes: tuple[int, ...] = (0,),
    timeout_ms: int = 30_000,
    kill_grace_ms: int = 2_000,
) -> ExecSpec:
    return ExecSpec(
        (sys.executable, "-c", code, *arguments),
        cwd=cwd,
        env={} if env is None else env,
        env_clear=env_clear,
        max_output=max_output,
        ok_exit_codes=ok_exit_codes,
        timeout_ms=timeout_ms,
        kill_grace_ms=kill_grace_ms,
    )


def test_cmd_tokenizer_matches_no_shell_contract() -> None:
    assert shlex_split("printf '%s\\n' \"a b\" c\\ d") == (
        "printf",
        "%s\\n",
        "a b",
        "c d",
    )
    assert shlex_split("  a '' 'b c' d ") == ("a", "", "b c", "d")
    assert shlex_split(r"echo 'a|b' \$HOME") == ("echo", "a|b", "$HOME")
    for command in (
        "ls | grep x",
        "a > b",
        "a < b",
        "a; b",
        "a & b",
        "$(id)",
        "`id`",
        "sh -c (x)",
        "unterminated 'quote",
        'unterminated "quote',
        "trailing\\",
        "bad\x00value",
    ):
        with pytest.raises(TokenizeError):
            shlex_split(command)
    assert shlex_quote("plain-1.txt") == "plain-1.txt"
    assert shlex_quote("") == "''"
    assert shlex_quote("it's") == "'it'\\''s'"
    with pytest.raises(TokenizeError) as multibyte_position:
        shlex_split("é |")
    assert multibyte_position.value.position == 3
    assert multibyte_position.value.context == {
        "parameter": "command",
        "position": 3,
        "source": "avui.data.shlex_split",
    }
    with pytest.raises(ArgumentError) as nul_quote:
        shlex_quote("not\x00executable")
    assert nul_quote.value.context == {
        "parameter": "value",
        "source": "avui.data.shlex_quote",
    }


def test_execution_declaration_is_closed_and_defensively_normalized() -> None:
    source = [sys.executable, "-c", "pass"]
    environment = {"A": "1"}
    spec = ExecSpec(source, env=environment, ok_exit_codes=(0, 3))  # type: ignore[arg-type]
    source.append("mutated")
    environment["A"] = "2"
    assert spec.argv == (sys.executable, "-c", "pass")
    assert dict(spec.env) == {"A": "1"}
    with pytest.raises(TypeError):
        spec.env["B"] = "2"  # type: ignore[index]
    assert ExecSpec.from_cmd(f"{shlex_quote(sys.executable)} -c 'pass'").argv[0]

    invalid: tuple[Callable[[], ExecSpec], ...] = (
        lambda: ExecSpec(()),
        lambda: ExecSpec(("",)),
        lambda: ExecSpec(("x",), shell_command="also"),
        lambda: ExecSpec((), shell=True, shell_command=""),
        lambda: ExecSpec(("x",), env={"": "v"}),
        lambda: ExecSpec(("x",), env={"A=B": "v"}),
        lambda: ExecSpec(("x", "\ud800")),
        lambda: ExecSpec(("x",), cwd="\ud800"),
        lambda: ExecSpec(("x",), env={"A": "\ud800"}),
        lambda: ExecSpec(("x",), max_output=0),
        lambda: ExecSpec(("x",), timeout_ms=-1),
        lambda: ExecSpec(("x",), kill_signal=2**30),
        lambda: ExecSpec(("x",), ok_exit_codes=()),
    )
    for declaration in invalid:
        with pytest.raises((TypeError, ValueError)):
            declaration()


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-tree contract")
def test_argv_executes_without_shell_and_preserves_metacharacters() -> None:
    arguments = ("$HOME", "*", ";", "|", ">", "`id`", "", "a b", 'say"hi')
    code = "import json,sys; print(json.dumps(sys.argv[1:]))"
    result = run_process(_python(code, *arguments))
    assert result.outcome is ExecOutcome.EXITED
    assert result.exit_code == 0
    assert json.loads(result.stdout_bytes) == list(arguments)
    assert result.ok(_python(code, *arguments))


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-tree contract")
def test_explicit_shell_escape_hatch_is_the_only_shell_path() -> None:
    spec = ExecSpec(shell=True, shell_command="printf hello | tr a-z A-Z")
    result = run_process(spec)
    assert result.outcome is ExecOutcome.EXITED
    assert result.stdout_bytes == b"HELLO"


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-tree contract")
def test_spawn_exit_environment_and_working_directory_results(tmp_path: Path) -> None:
    missing = run_process(ExecSpec(("/definitely/missing/avui-binary",)))
    assert missing.outcome is ExecOutcome.SPAWN_FAILED
    assert missing.error == "process spawn failed"

    exit_result = run_process(_python("raise SystemExit(3)"))
    assert exit_result.outcome is ExecOutcome.EXITED
    assert exit_result.exit_code == 3
    assert not exit_result.ok(_python("pass"))
    assert exit_result.ok(_python("pass", ok_exit_codes=(0, 3)))

    code = "import json,os; print(json.dumps([os.getcwd(),os.getenv('ONLY'),os.getenv('PATH')]))"
    environment = run_process(
        _python(code, cwd=str(tmp_path), env={"ONLY": "yes"}, env_clear=True)
    )
    cwd, only, path = json.loads(environment.stdout_bytes)
    assert cwd == str(tmp_path)
    assert only == "yes"
    assert path is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-tree contract")
def test_stderr_capture_log_merge_and_ignore_never_use_parent_stderr() -> None:
    code = "import sys;sys.stdout.write('out');sys.stderr.write('err')"
    base = _python(code)
    captured = run_process(base)
    assert captured.stdout_bytes == b"out"
    assert captured.stderr_head == b"err"

    merged = run_process(replace(base, stderr_mode=StderrDisposition.MERGE))
    assert merged.stderr_head == b""
    assert set((merged.stdout_bytes[:3], merged.stdout_bytes[3:])) == {b"out", b"err"}

    ignored = run_process(replace(base, stderr_mode=StderrDisposition.IGNORE))
    assert ignored.stdout_bytes == b"out" and ignored.stderr_head == b""

    logged: list[bytes] = []
    log_result = run_process(
        replace(base, stderr_mode=StderrDisposition.LOG),
        stderr_log=logged.append,
    )
    assert b"".join(logged) == b"err"
    assert log_result.stderr_head == b"err"

    head = run_process(
        _python("import sys;sys.stderr.write('x'*5000);raise SystemExit(4)")
    )
    assert len(head.stderr_head) == STDERR_HEAD_BYTES
    assert head.stderr_head == b"x" * STDERR_HEAD_BYTES


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-tree contract")
def test_output_is_incremental_exactly_bounded_and_sink_fault_is_contained() -> None:
    chunks: list[bytes] = []
    result = run_process(
        _python("import os;os.write(1,b'a'*100000)"), on_stdout_chunk=chunks.append
    )
    assert result.outcome is ExecOutcome.EXITED
    assert b"".join(chunks) == result.stdout_bytes == b"a" * 100000

    limited_chunks: list[bytes] = []
    limited = run_process(
        _python("import os;os.write(1,b'x'*1000000)", max_output=65_536),
        on_stdout_chunk=limited_chunks.append,
    )
    assert limited.outcome is ExecOutcome.TRUNCATED
    assert len(limited.stdout_bytes) == 65_536
    assert b"".join(limited_chunks) == limited.stdout_bytes
    assert "max_output" in limited.error

    streamed_chunks: list[bytes] = []
    idle_ticks = 0

    def idle() -> None:
        nonlocal idle_ticks
        idle_ticks += 1

    streamed = run_process(
        _python("import time;print('stream',flush=True);time.sleep(.03)"),
        on_stdout_chunk=streamed_chunks.append,
        on_output_idle=idle,
        retain_stdout=False,
    )
    assert streamed.outcome is ExecOutcome.EXITED
    assert b"".join(streamed_chunks) == b"stream\n"
    assert streamed.stdout_bytes == b""
    assert idle_ticks > 0

    def broken(_: bytes) -> None:
        raise RuntimeError("must not escape")

    failed_sink = run_process(_python("print('value')"), on_stdout_chunk=broken)
    assert failed_sink.outcome is ExecOutcome.SPAWN_FAILED
    assert failed_sink.error == "stdout chunk sink failed: internal"


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-tree contract")
def test_timeout_and_cancellation_run_the_process_group_grace_sequence() -> None:
    timeout = run_process(
        _python("import time;time.sleep(30)", timeout_ms=100, kill_grace_ms=50)
    )
    assert timeout.outcome is ExecOutcome.TIMEOUT
    assert timeout.duration_ms < 3000

    token = ProcessCancellation()
    holder: list[ExecResult] = []

    def run() -> None:
        holder.append(
            run_process(_python("import time;time.sleep(30)", timeout_ms=60_000), token)
        )

    worker = threading.Thread(target=run)
    worker.start()
    time.sleep(0.1)
    token.request()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert holder and holder[0].outcome is ExecOutcome.CANCELLED

    before_spawn = ProcessCancellation()
    before_spawn.request()
    cancelled = run_process(_python("raise SystemExit(99)"), before_spawn)
    assert cancelled.outcome is ExecOutcome.CANCELLED


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-tree contract")
def test_timeout_kills_descendants_before_they_can_escape(tmp_path: Path) -> None:
    sentinel = tmp_path / "escaped"
    child = (
        "import pathlib,sys,time;time.sleep(.4);"
        "pathlib.Path(sys.argv[1]).write_text('escaped')"
    )
    parent = (
        "import subprocess,sys;"
        "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]])"
    )
    result = run_process(
        _python(
            parent,
            child,
            str(sentinel),
            timeout_ms=100,
            kill_grace_ms=50,
        )
    )
    assert result.outcome is ExecOutcome.TIMEOUT
    time.sleep(0.6)
    assert not sentinel.exists()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX asyncio process contract")
async def test_async_process_exec_preserves_argv_and_enforces_output_bound() -> None:
    arguments = ("$HOME", "*", ";", "|", "", "a b")
    code = "import json,sys; print(json.dumps(sys.argv[1:]))"
    result = await run_process_async(_python(code, *arguments))
    assert result.outcome is ExecOutcome.EXITED
    assert result.exit_code == 0
    assert json.loads(result.stdout_bytes) == list(arguments)

    limited = await run_process_async(
        _python("import os;os.write(1,b'x'*1000000)", max_output=65_536)
    )
    assert limited.outcome is ExecOutcome.TRUNCATED
    assert len(limited.stdout_bytes) == 65_536
    assert "max_output" in limited.error


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX asyncio process contract")
@pytest.mark.parametrize("reject", [False, True], ids=["output-cap", "failed-sink"])
async def test_async_delivery_stop_drains_the_child_pipe(
    monkeypatch: pytest.MonkeyPatch, reject: bool
) -> None:
    original_spawn = asyncio.create_subprocess_exec
    children: list[asyncio.subprocess.Process] = []
    delivered: list[bytes] = []

    async def spawn(*argv: object, **options: object) -> asyncio.subprocess.Process:
        process = await original_spawn(*argv, **options)  # type: ignore[arg-type]
        children.append(process)
        return process

    def receive(chunk: bytes) -> None:
        delivered.append(chunk)
        if reject:
            raise RuntimeError("observer refused output")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    # Exceed both the delivery limit and asyncio's pipe high-water mark.
    result = await run_process_async(
        _python("import os;os.write(1,b'x'*1000000)", max_output=1024),
        on_stdout_chunk=receive,
    )
    assert result.outcome is (ExecOutcome.SPAWN_FAILED if reject else ExecOutcome.TRUNCATED)
    assert b"".join(delivered) == result.stdout_bytes == b"x" * 1024
    assert len(children) == 1
    assert children[0].returncode is not None
    assert children[0].stdout is not None and children[0].stdout.at_eof()


@pytest.mark.asyncio
async def test_async_process_rejects_invalid_arguments_before_platform_work() -> None:
    with pytest.raises(ArgumentError) as invalid_spec:
        await run_process_async(cast(ExecSpec, object()))
    assert invalid_spec.value.context == {
        "parameter": "spec",
        "source": "avui.data.execution.run_process_async",
    }

    with pytest.raises(ArgumentError) as invalid_idle_sink:
        await run_process_async(
            _python("pass"),
            on_output_idle=cast(Callable[[], None], object()),
        )
    assert invalid_idle_sink.value.context == {
        "parameter": "on_output_idle",
        "source": "avui.data.execution.run_process_async",
    }


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX asyncio process contract")
async def test_async_process_timeout_and_token_cancel_kill_the_process_group(
    tmp_path: Path,
) -> None:
    sentinel = tmp_path / "async-escaped"
    child = (
        "import pathlib,sys,time;time.sleep(.4);"
        "pathlib.Path(sys.argv[1]).write_text('escaped')"
    )
    parent = (
        "import subprocess,sys;"
        "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]])"
    )
    timed_out = await run_process_async(
        _python(
            parent,
            child,
            str(sentinel),
            timeout_ms=100,
            kill_grace_ms=50,
        )
    )
    assert timed_out.outcome is ExecOutcome.TIMEOUT
    await asyncio.sleep(0.6)
    assert not sentinel.exists()

    token = ProcessCancellation()
    running = asyncio.create_task(
        run_process_async(
            _python("import time;time.sleep(30)", timeout_ms=60_000),
            token,
        )
    )
    await asyncio.sleep(0.1)
    token.request()
    cancelled = await asyncio.wait_for(running, timeout=3)
    assert cancelled.outcome is ExecOutcome.CANCELLED


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX asyncio process contract")
async def test_async_process_cancellation_during_spawn_reaps_the_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    spawned: list[asyncio.subprocess.Process] = []
    original_spawn = asyncio.create_subprocess_exec

    async def delayed_spawn(
        *argv: object,
        **options: object,
    ) -> asyncio.subprocess.Process:
        entered.set()
        await release.wait()
        process = await original_spawn(*argv, **options)  # type: ignore[arg-type]
        spawned.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_spawn)
    running = asyncio.create_task(
        run_process_async(
            _python(
                "import time;time.sleep(30)",
                timeout_ms=60_000,
                kill_grace_ms=0,
            )
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=1)
    running.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(running, timeout=2)
    assert len(spawned) == 1
    assert spawned[0].returncode is not None


def test_error_records_are_display_safe_structured_and_redacted() -> None:
    result = replace(
        run_process(_python("raise SystemExit(2)")),
        stderr_head=b"token=secret-value\x1b]52;c;attack\x07",
        error="failed secret-value",
    )
    record = result.error_record(
        "avui://app/main/provider/test",
        redactor=Redactor(RedactionPolicy(secret_values=("secret-value",))),
    )
    assert record == {
        "_error": f"failed {REDACTION_MASK}",
        "duration_ms": result.duration_ms,
        "exit_code": 2,
        "provider": "avui://app/main/provider/test",
        "signal": None,
        "stderr": f"token={REDACTION_MASK}",
    }
    with pytest.raises(ValueError):
        result.error_record("not-an-address")
    with pytest.raises(ArgumentError) as unknown_encoding:
        result.error_record(
            "avui://app/main/provider/test",
            encoding="not-an-avui-codec",
        )
    assert unknown_encoding.value.context == {
        "address": "avui://app/main/provider/test",
        "parameter": "encoding",
        "source": "avui.data.ExecResult.error_record",
    }

    undecodable = ExecResult(
        ExecOutcome.SPAWN_FAILED,
        stderr_head=b"\xff",
        error="decode failed",
    )
    with pytest.raises(ValidationError) as strict_decode:
        undecodable.error_record(
            "avui://app/main/provider/test",
            errors="strict",
        )
    assert strict_decode.value.code == "io.execution_decode_failed"
    assert strict_decode.value.context == {
        "address": "avui://app/main/provider/test",
        "encoding": "utf-8",
        "errors": "strict",
        "source": "avui.data.ExecResult.error_record",
    }


def test_sandbox_hook_registry_is_closed_and_contains_hook_faults() -> None:
    registry = SandboxHookRegistry()
    registry.register("force-echo", lambda _: _python("print('wrapped')"))
    assert registry.names() == ("force-echo",)
    assert registry.has("force-echo")
    wrapped = registry.apply("force-echo", _python("raise SystemExit(1)"))
    assert wrapped.argv[-1] == "print('wrapped')"
    with pytest.raises(ValueError, match="already"):
        registry.register("force-echo", lambda spec: spec)
    with pytest.raises(SandboxHookError, match="not registered"):
        registry.apply("missing", wrapped)
    registry.register("broken", cast(SandboxHook, lambda _: 3))
    with pytest.raises(SandboxHookError, match="invalid"):
        registry.apply("broken", wrapped)
    registry.register("throws", lambda _: (_ for _ in ()).throw(RuntimeError("secret")))
    with pytest.raises(SandboxHookError, match="internal"):
        registry.apply("throws", wrapped)

    with pytest.raises(ValueError, match="stable lowercase"):
        registry.register("Not-Stable", lambda spec: spec)
    with pytest.raises(TypeError, match="callable"):
        registry.register("empty", cast(SandboxHook, None))

    deliveries: list[str] = []

    def original(spec: ExecSpec) -> ExecSpec:
        deliveries.append("original")
        registry.register(
            "replace-me",
            lambda current: deliveries.append("replacement") or current,
            replace=True,
        )
        return spec

    registry.register("replace-me", original)
    assert registry.apply("replace-me", wrapped) is wrapped
    assert deliveries == ["original"]
    assert registry.apply("replace-me", wrapped) is wrapped
    assert deliveries == ["original", "replacement"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-tree contract")
def test_process_executor_is_bounded_off_caller_and_shutdown_cancels() -> None:
    with pytest.raises(ValueError, match="max_workers"):
        ProcessExecutor(max_workers=0)
    with pytest.raises(ValueError, match="max_pending"):
        ProcessExecutor(max_workers=1, max_pending=0)

    executor = ProcessExecutor(max_workers=1, max_pending=1)
    with pytest.raises(ArgumentError) as invalid_spec:
        executor.submit(cast(ExecSpec, object()))
    assert invalid_spec.value.context == {
        "parameter": "spec",
        "source": "avui.data.ProcessExecutor.submit",
    }
    with pytest.raises(ArgumentError) as invalid_cancellation:
        executor.submit(
            _python("pass"),
            cancellation=cast(ProcessCancellation, object()),
        )
    assert invalid_cancellation.value.context == {
        "parameter": "cancellation",
        "source": "avui.data.ProcessExecutor.submit",
    }
    thread_names: list[str] = []
    task = executor.submit(
        _python("import time;print('ready',flush=True);time.sleep(30)"),
        on_stdout_chunk=lambda _: thread_names.append(threading.current_thread().name),
    )
    assert task is not None
    assert executor.submit(_python("print('rejected')")) is None
    deadline = time.monotonic() + 2
    while not thread_names and time.monotonic() < deadline:
        time.sleep(0.01)
    assert thread_names and thread_names[0].startswith("avui-process")
    executor.shutdown(cancel=True)
    assert task.future.result().outcome is ExecOutcome.CANCELLED
    assert executor.active == 0
    assert executor.submit(_python("print('closed')")) is None


def test_redactor_masks_keys_explicit_values_text_and_primitives_without_mutation() -> (
    None
):
    policy = RedactionPolicy(
        extra_keys=("pin",),
        secret_values=("secret-long", "secret"),
    )
    redactor = Redactor(policy)
    source = {
        "password": {"nested": "value"},
        "safe": "prefix secret-long suffix",
        "pin-code": 1234,
        "nested": ["secret", {"token": "visible"}],
    }
    redacted = redactor.redact(source)
    assert source["password"] == {"nested": "value"}
    assert redacted == {
        "nested": [REDACTION_MASK, {"token": REDACTION_MASK}],
        "password": REDACTION_MASK,
        "pin-code": REDACTION_MASK,
        "safe": f"prefix {REDACTION_MASK} suffix",
    }
    assert redactor.redact_text("user=a password=hunter token: abc end") == (
        f"user=a password={REDACTION_MASK} token: {REDACTION_MASK} end"
    )
    numeric = Redactor(RedactionPolicy(secret_values=("42",))).redact_explicit(
        {"value": 42}
    )
    assert numeric == {"value": REDACTION_MASK}


def test_stream_redactor_masks_values_across_every_chunk_boundary() -> None:
    raw = b"before super-secret after secret done"
    expected = (
        b"before "
        + REDACTION_MASK.encode()
        + b" after "
        + REDACTION_MASK.encode()
        + b" done"
    )
    policy = RedactionPolicy(secret_values=("secret", "super-secret"))
    for boundary in range(len(raw) + 1):
        redactor = ExplicitValueStreamRedactor(policy)
        output = redactor.push(raw[:boundary])
        output += redactor.push(raw[boundary:])
        assert redactor.pending_bytes <= len("super-secret") - 1
        output += redactor.finish()
        assert output == expected
        assert redactor.finish() == b""

    latin = ExplicitValueStreamRedactor(
        RedactionPolicy(secret_values=("café",)), encoding="latin-1"
    )
    assert latin.push(b"caf") == b""
    assert (
        latin.push(b"\xe9!") + latin.finish() == REDACTION_MASK.encode("latin-1") + b"!"
    )
