# Python blocking workers

Use `Application.workers.run_blocking()` for synchronous work that would stall
the asyncio UI-writer loop:

```python
result = await app.workers.run_blocking(read_large_log, path)
```

The call must be made while `app.run_until_stopped()` is active. It inherits
the current application, view, widget, provider, or command scope; cancelling
that scope cancels queued work immediately and cancels the awaiting task. A
Python thread that has already entered user code cannot be force-stopped, so
AVUI waits for the configured grace and then records it as abandoned. Any late
result is discarded.

Configure the bounded facility when constructing the application:

```python
app = Application(
    blocking_workers=4,
    blocking_queue_capacity=128,
    blocking_overflow="fail-fast",
    blocking_cancel_grace_ms=2_000,
)
```

| Option | Default | Accepted values |
|---|---:|---|
| `blocking_workers` | automatic: `min(32, (os.cpu_count() or 1) + 4)` | `0` selects automatic; otherwise 1–256 |
| `blocking_queue_capacity` | 1024 | 1–65,536 pending calls |
| `blocking_overflow` | `"fail-fast"` | `"fail-fast"` or `"wait"` |
| `blocking_cancel_grace_ms` | 2000 | 0–60,000 ms |

`"fail-fast"` raises retry-safe `BlockingWorkRejectedError`, a structured
`CommandError` with code `runtime.blocking_worker_capacity_exhausted`.
`"wait"` applies asynchronous backpressure: it suspends only the calling task,
never the event-loop thread, and never expands the executor queue.

The worker service is inert until its first accepted call. Its immutable
`counters` snapshot exposes submitted, rejected, active, completed, failed,
cancelled, abandoned, and late-result totals. `executor` additionally exposes
the resolved thread count, pending depth, queue bound, task states, and
low-level executor counters for diagnostics.

Only synchronous callables belong in `run_blocking`. Coroutine functions and
callables returning awaitables are rejected. After the await completes, code
runs on the UI-writer loop again and may safely update mounted state. See
[`examples/python/scoped_blocking_work.py`](../examples/python/scoped_blocking_work.py)
for a complete headless application.
