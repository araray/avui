# Python scoped workers

[![Returning from a worker](assets/diagrams/worker.svg)](assets/diagrams/worker.png)

## Blocking calls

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

## CPU-heavy calls

Use `run_cpu()` for synchronous CPU-heavy functions:

```python
summary = await app.workers.run_cpu(summarize_series, samples)
```

The function must be reachable through an importable module-level qualified
name. Lambdas, closures, bound methods, callable instances, classes, coroutine
functions, and awaitable results are rejected. Each accepted active call gets a
fresh spawn-equivalent interpreter process; process concurrency and pending
calls are bounded independently:

```python
app = Application(
    cpu_workers=4,
    cpu_queue_capacity=16,
    cpu_overflow="wait",
    cpu_cancel_grace_ms=2_000,
    cpu_payload_limit=16 * 1024 * 1024,
)
```

| Option | Default | Accepted values |
|---|---:|---|
| `cpu_workers` | automatic: one per detected CPU | `0` selects automatic; otherwise 1–1024 |
| `cpu_queue_capacity` | 16 | 1–4096 pending calls |
| `cpu_overflow` | `"fail-fast"` | `"fail-fast"` or `"wait"` |
| `cpu_cancel_grace_ms` | 2000 | 0–60,000 ms |
| `cpu_payload_limit` | 16 MiB | 1 KiB–16 MiB; lowering is allowed, raising requires a stream provider |

Arguments and results receive a picklability preflight, but pickle is never
used as the IPC format. The worker receives only an importable callable name
and a closed, length-framed JSON value protocol. Supported values are `None`,
booleans, finite integers/floats, strings, bytes/bytearrays, lists, tuples,
sets/frozensets, and mappings recursively composed from those types. The
protocol preserves these container/byte types, bounds depth, nodes, and bytes,
and never transports callable objects or executable object graphs. Function
failure details stay inside the worker; the parent receives a structured error
kind and exception type without the potentially sensitive exception message.

Worker standard streams are pipes or the null device, unrelated descriptors
are closed, and the worker entry module imports only the standard library.
POSIX workers run in a new process group and Linux adds a parent-death signal;
Windows workers use no console window plus a kill-on-close Job Object. Scope or
caller cancellation sends graceful process-tree termination, waits one
absolute grace, then force-kills and reaps the process. Queued cancellation
removes only that call and never crosses upward to a parent scope.

Fail-fast saturation raises retry-safe `CpuWorkRejectedError` with code
`runtime.cpu_worker_capacity_exhausted`. `cpu_counters`, `cpu_pending`, and
`cpu_process_ids` expose bounded service state without payload values. See
[`examples/python/scoped_cpu_work.py`](../examples/python/scoped_cpu_work.py)
for three concurrent isolated computations rendered through a live headless
application.

## Foreign-thread callbacks

Native libraries and blocking SDKs sometimes invoke callbacks on threads they
own. Mounted widget or model state must not be changed from those callbacks.
Use the application adapters instead:

```python
post = app.post_to_ui(
    lambda widget: widget.set_text("sample ready"),
    target=status_label,
)
future = app.call_in_loop(
    lambda widget: (widget.id, widget.text),
    target=status_label,
)
```

`post_to_ui()` returns the existing `PostResult` immediately. It uses the
bounded internal runtime lane, so saturation is visible as `REJECTED`; it never
grows a hidden callback queue. `call_in_loop()` uses the same admission path
and returns an `asyncio.Future` bound to the application loop. Callback results
and exceptions settle that Future on the UI writer. A rejected call completes
with retry-safe `LifecycleError` code `runtime.ui_post_rejected`, while
application shutdown cancels calls whose queued callbacks are discarded.

Pass mounted widget targets through `target=` rather than capturing them in a
closure. The adapter stores that target weakly, verifies at delivery that it is
still mounted in this application, and drops the callback (or cancels the
result Future) after collection, unmount, or disposal. A bound widget method is
also converted to `WeakMethod` automatically. Calls without a widget target
remain ordinary zero-argument synchronous callbacks. Awaitable-returning
callbacks fail fast; async work belongs in an application-owned scoped task.

Direct mutation from a foreign thread still raises
`runtime.writer_context_violation` in development and tests. The queue wake-up
uses `loop.call_soon_threadsafe`, but callback execution remains ordered with
ordinary runtime work and occurs only when that bounded queue is drained. See
[`examples/python/foreign_thread_updates.py`](../examples/python/foreign_thread_updates.py)
for a complete headless example.
