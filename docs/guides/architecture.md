# Inside AVUI

[![The configuration document reaches independent Python and native hosts that share conformance fixtures](../assets/diagrams/architecture.svg)](../assets/diagrams/architecture.png)

AVUI takes two kinds of input. An application author supplies a widget tree
or a document from which one can be built. A running application receives a
stream of events and values. The engine must turn both into an ordered series
of terminal changes while letting a host keep control of its own loop,
threads and terminal. The unit of output worth testing is a **committed
frame**. Several state changes can contribute to one frame and a state change
can be valid even when the terminal has failed to display it.

Start with [hello.yaml](../../examples/hello.yaml). Keep the IDs `greeting`,
`greeting-text` and `quit` in view as you move between the layers.

## 1. Find the owner of a behavior

The Python package implements its own runtime. The native engine also exposes
a versioned C facade. A bug seen in Python does not necessarily involve that
facade. The quickest way to isolate a cross-engine difference is to hold the
document, profile, viewport and clock constant and compare the first
intermediate result that differs.

| Question | Python entry | C++ entry |
|---|---|---|
| Which spelling did the user invoke? | [Command parser](../../python/avui/cli.py) | [Dispatch and installed hooks](../../cpp/apps/cli/main.cpp) |
| Where did a value originate? | [Source loader](../../python/avui/config/source.py), [composition](../../python/avui/config/composition.py) | [Source loader](../../cpp/src/config/source.cpp), [composition](../../cpp/src/config/composition.cpp) |
| Which nodes are legal and how are they connected? | [Validation](../../python/avui/config/validation.py), [planning](../../python/avui/config/construction.py) | [Validation](../../cpp/src/config/validation.cpp), [planning](../../cpp/src/config/construction.cpp) |
| Who activates a document? | [Runtime host](../../python/avui/config/runtime_host.py) | [Runtime host](../../cpp/src/config/runtime_host.cpp) |
| Who owns an embedded application? | [Application](../../python/avui/_application.py) | [Runtime](../../cpp/src/runtime/embedding.cpp), [session](../../cpp/src/runtime/terminal_session.cpp) |
| Where does a worker return? | [Queue](../../python/avui/runtime/queue.py) | [Queue](../../cpp/src/runtime/queue.cpp) |
| Who installs children and routes invalidations? | [Widget tree](../../python/avui/widget/tree.py) | [Widget tree](../../cpp/include/avui/widget/widget_tree.hpp) |
| How are cells selected for output? | [Pipeline](../../python/avui/render/pipeline.py), [diff](../../python/avui/render/diff.py) | [Pipeline](../../cpp/src/render/pipeline.cpp), [diff](../../cpp/src/render/diff.cpp) |
| What survives a restart? | [Persistence](../../python/avui/persistence/) | [Persistence](../../cpp/src/persistence/) |
| Can this action be requested externally? | [Control services](../../python/avui/control/) | [Control services](../../cpp/src/control/) |

### Names that mean different things

In Python, `from avui import Application` gives the high-level embedding API
used in [the provider example](../../examples/python/provider_table_app.py).
The lower-level `avui.runtime.Application` in [Orla](../demos/porto.py)
provides runtime services to a scene that drives its own pipeline. The C++
consumer in [the native manual](embedding-cpp.md) instead owns a
`Runtime` and an acquired `TerminalSession`. Match an example's import or
include before copying a method name across these boundaries.

## 2. Trace the inert document

[![Source, composition, checking and construction](../assets/diagrams/document.svg)](../assets/diagrams/document.png)

Reading and composing the source retains locations. The validator can
therefore point to a particular reference in an imported file. The registry
checks names and schemas. Reference and semantic checks connect objects and
reject incompatible shapes. The resulting construction plan describes
what the host should instantiate. The following commands stop at different
observation points.

```sh
avui validate examples/hello.yaml --format json
avui inspect examples/hello.yaml --format json
avui explain-layout examples/hello.yaml --format json
avui run examples/hello.yaml --render-once
```

Find `provider:greeting` and `widget:greeting.text`. Identical local names
are unambiguous because the reference includes a namespace. The latter
also specifies a property. The binding has a separate ID so a diagnostic
can identify the connection. When the static renderer produces `Loading…`,
the source label has been constructed successfully. No active provider
has replaced its initial value. To exercise that second path, use the
[recording recipe](usage.md#headless-testing).

For reusable screens, composition also resolves
[locked local packages](#local-packages) before interpolating application
references. The [Python resolver](../../python/avui/config/_packages.py)
and [native resolver](../../cpp/src/config/packages.hpp) check the same
directory, entry bytes, version range and parameter bindings.

### Local packages

Start with [Jardim](../../tests/fixtures/config/locked/app.yaml). The app
owns the title and one flower label. The package owns the frame and its
position. An import gives the contributed view the name `field/main`.

```yaml
imports:
  - from: "pkg:flowers@^1.4"
    as: field
    with: {title: "Jardim do Sul"}
    slots:
      flowers:
        - {type: label, id: flower, text: "Flor de maio"}
```

The lockfile pins one local directory per reachable package. From the
repository root, run the following checks without changing any files.

```sh
garden=tests/fixtures/config/locked
python scripts/lock_packages.py "$garden/app.yaml" "$garden/flowers" --check
avui validate "$garden/app.yaml"
build/cpp/avui-run run "$garden/app.yaml" --render-once --trust trusted
```

To publish a changed local package, review its manifest and entry, then
run the first command without `--check` and supply the candidate directories
for the whole dependency graph. The tool considers imports in document
order and tries the highest compatible SemVer first. A tie goes to the
lexically first resolved path, regardless of command line order. Only
reachable packages enter the lock. Discovery is entirely offline.

For example, suppose `flowers@1.8.0` imports `leaves@^2` while
`flowers@1.4.2` imports `leaves@^1`. If you supply both flowers directories
and only `leaves@1.2.0`, the solver returns to the earlier choice and pins
`flowers@1.4.2`. An incompatible second import, a cycle with no alternative,
or exhaustion of the 512-trial search budget leaves the previous lock
untouched. Narrow the candidate list if the search reaches that limit.
Review the lockfile diff and run both validators. Neither rewrites it.

| Step | Contract |
|---|---|
| Locate | The root app’s `avui.lock.json` uses `avui.lock/v1`. Its `packages` keys form the allowlist. The relative directory must resolve inside the app tree |
| Check | Compare the exact locked version with the requested SemVer range using the existing plugin range evaluator. Check identity in [avui.pkg.json](../../tests/fixtures/config/locked/flowers/avui.pkg.json) |
| Verify bytes | The digest covers raw manifest bytes, one LF byte and raw entry bytes, in that order. Both readers parse the entry from the verified buffer. Even a comment changes the digest |
| Bind | The [entry](../../tests/fixtures/config/locked/flowers/garden.yaml) uses a whole scalar `${param:title}`. A declared parameter accepts `string`, `boolean`, `integer` or `number`. An omitted parameter needs a typed default |
| Insert | A whole `${slot:flowers}` receives a list of child declarations. An omitted slot supplies an empty list. Extra keys in `with` or `slots` fail. Inserted values undergo no second round of package substitution |
| Compose | Imported widgets and references follow normal alias expansion. Nested package dependencies need their own pins. An entry cannot reach additional unpinned YAML by relative import |

In a copy, change `^1.4` to `^2`, then try passing a number as the title.
Each failure produces `AVC-IMPORT-PACKAGE` at the import’s `from` field.
Correct the cause before updating the lock. A lockfile records a reviewed
choice and detects drift. Treat it as part of the same trust boundary as
the application. This implementation supports local directories only.

## 3. Trace a live sample

[![Provider result, model and binding reach a keyed view](../assets/diagrams/data.svg)](../assets/diagrams/data.png)

The [provider table app](../../examples/python/provider_table_app.py)
registers an asynchronous callable as `cpu`. Its result contains records
with a core number and utilization. `provider:cpu.records` selects the
collection and `widget:cpu-table.rows` names the destination. The example
waits until **both** the model contains two records and the backend contains
`12.5`. That conjunction distinguishes a delivered value from a visible
value.

For a changing table, give the model a logical row key. In the
[table specimen](../reference/components.md#table) the song name identifies
a row and the tempo is an integer. If the name can change, introduce an
immutable ID. Otherwise a rename looks like a removal followed by insertion
and selection may move. Replacement is suitable for complete snapshots.
Appending an entire snapshot on every poll grows history and duplicates
records. For incrementally changing feeds, choose merge and retention
policies deliberately. The [data reference](../reference/data-reference.md)
lists the available provider kinds and transformations.

When the queue grows, look at four separate rates. How often does the
producer sample, how quickly do callbacks drain, how many changes survive
coalescing, and how often does the screen commit? Increasing the frame rate
cannot repair an invalid binding. Faster sampling can make a blocked
writer less responsive.

## 4. Trace input and the writer

[![Queue capacities and per-lane batches](../assets/diagrams/queue.svg)](../assets/diagrams/queue.png)

The default cycle budget is 256 messages. Lane capacities describe storage.
Batch limits describe service. The latter are not guaranteed shares of the
256. In [Python's drain loop](../../python/avui/runtime/queue.py), lifecycle
messages go first. Suspension or shutdown admission can end that cycle
before the other lanes. Input is drained before providers, timers and
internal work. A pending input can also be dispatched immediately before a
non-input callback. That interleave helps when a provider keeps posting.
It cannot preempt a callback that is already blocking the writer.

| Admission result | What the caller can infer | Suitable reaction |
|---|---|---|
| `ACCEPTED` | A slot was obtained. The work can still be waiting | Observe a completion or state predicate |
| `COALESCED` | A pending item matched the same key in this lane | Confirm whether replacement was requested before assuming the new payload will run |
| `OVERFLOW_COLLAPSED` | An overflowing lifecycle intent was counted | Inspect the diagnostic and shutdown state |
| `REJECTED` | No new delivery was admitted | Stop, retry with a bound if safe, or report backpressure |

In the lower-level Python queue, an unkeyed input or provider post to a
full lane is rejected. A keyed post that cannot coalesce may discard the
oldest record in that lane. Timers and internal work reject at capacity.
Lifecycle has a reserved emergency slot. Never use a coalescing policy for
an operation that must run once for every incoming item. See the
[checked handoff](../demos/handoff.py) for the higher-level API.

[![An input event and an alternative activation meet at a semantic command](../assets/diagrams/input.svg)](../assets/diagrams/input.png)

The focused button in hello and the Ctrl+X keymap both refer to
`command:quit`, which in turn selects `command:app.quit`. Route new
activation paths to that same semantic command when they share a policy.
If a shortcut works and a click fails, inspect target, capture/bubble
handling, overlay geometry and focus. If both fail, inspect command
registration, enablement and scope before changing the backend decoder.

## 5. Trace paint, commit and repair

[![Measurement, paint, changed runs and a backend transaction](../assets/diagrams/frame.svg)](../assets/diagrams/frame.png)

The widget tree mounts roots into a frame pipeline. Measurement computes
desired size under constraints. Arrangement assigns actual rectangles.
Painting runs in local coordinates with inherited clipping. Color roles can
be resolved against the active style engine. A display-list comparison is a
better place to debug a missing border than a raw stream of escape codes.

The Python pipeline skips work when there is no damage, structural change,
size change or repair request. A frame can also be pending while its rate
limit has yet to expire. `render_frame_now()` bypasses the FPS check for
pending work. An absent return value and a failed commit therefore mean
different things. At commit the pipeline can clear for repair, writes
changed runs at absolute positions, sets or hides the cursor, applies a
title when present and asks the backend to commit.

A shared model can change two widgets before both rectangles have been
invalidated. Imagine a task tree and a summary, each initially showing
`a`. Both now paint `b`. The tree receives damage first. The backend and
frame observer must agree on `ba` until the summary receives damage and
the second commit changes it to `bb`. C++ and Python apply the successful
transaction to the previous canvas for partial frames. A full redraw can
replace it outright. Invalidate each dependent widget when its visible
state changes, including when motion is disabled. The
[Python](../../python/tests/test_render_pipeline.py) and
[native](../../cpp/tests/test_render_pipeline.cpp) split-damage tests
exercise both commits.

[![Replacing a wide cluster requires both terminal cells to be repaired](../assets/diagrams/cells.svg)](../assets/diagrams/cells.png)

One visible grapheme can occupy two cells. Replacing it with a narrow letter
must repair the old continuation. Inspect the lead cell, width and
continuation flags before attributing a gap to text shaping. Use the
[Unicode helpers](../../cpp/include/avui/text/) for real strings. The ASCII
loop in the headless C++ example deliberately has simpler inputs.

A backend may request full damage after external terminal changes.
`request_full_repair()` forgets the committed image, promotes damage and
allows immediate repair. A custom direct-backend client such as
[Sul](../../examples/sul/README.md) must handle its own redraw decisions.
That client keeps the previous rows and invalidates them on `view.resized`.
The framework pipeline handles this work in normal widget applications.

## 6. Change a feature without losing its boundary

| Change | Edit first | Verification route |
|---|---|---|
| New widget property | Widget implementation, schema, registration and profile | Invalid input fixture, focused widget specimen, generated property reference |
| New provider | Admission and parsing, model contract, construction and teardown | Empty input, malformed records, slow consumer, stop with work outstanding |
| New CLI option | Both parsers and the option's consumer, including capture if supported | Bad value, normal run, redirected run, recorded run, incompatible replay |
| New native API | Installed public header, target export and classification | Compile a separate consumer and check the [API manifest](../../cpp/api_surface.json) |
| New agent action | Catalog, target, permission, approval, audit and result projection | Denial, timeout, cancellation, redacted capture and a replay stub |

Start teardown by closing admission to new work. Resolve or cancel outstanding
requests and detach listeners before destroying their targets. Release the
terminal before writing diagnostics to the user's screen. Reacquisition can
create a fresh application lifetime even under the same native runtime ID.
The [testing guide](testing.md) shows how to separate those boundaries in a
regression test.
