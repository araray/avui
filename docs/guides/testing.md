# From a frame to a regression test

[![Mount a specimen, inject input, advance time and assert the committed frame](../assets/diagrams/testing.svg)](../assets/diagrams/testing.png)

Pick an observation that would fail if your change broke. An accepted
post tells you about admission. A changed model tells you about delivery.
A committed canvas tells you what reached the display. A PTY test tells
you whether the user got the terminal back. A strong test can connect two
of these observations and explain which one failed.

## Exercise one surface locally

From a checkout with `python -m pip install -e './python[dev]'` and a
configured native build, start with small deterministic checks.

```sh
python docs/demos/handoff.py
python examples/components/gallery.py radio-group
python examples/components/build_manual.py --check
python -m pytest -q python/tests/test_api_references.py python/tests/test_reference_docs.py
ctest --test-dir build -N -R 'Headless|Embedding'
ctest --test-dir build --output-on-failure -R 'Headless|Embedding'
```

![The radio group specimen with pointer and current selection](../assets/widgets/radio-group.png)

The widget builder establishes the labels, stable option values and current
selection. The host creates a fresh queue, scheduler, virtual clock, focus
manager, registry, router and pipeline per example. It opens transient UI
only after mounting. Compare the C++ and Python functions in the
[component manual](../reference/components.md). For a bug involving an
expired permission, exercise the approval registry too. Painting the
two buttons cannot establish that either decision is legal.

### Drive virtual time and input

The [headless harness](../../python/avui/testing/harness.py) exposes an
asynchronous context manager. The root must be a widget. Set the terminal
size explicitly so layout cannot inherit your shell dimensions.

| Operation | What to check |
|---|---|
| `screen.inject_key(chord)` | Does the normalized chord reach the currently focused target? |
| `screen.inject_text(text)` | Does the editor accept the text and move its cursor? |
| `screen.advance(milliseconds)` / `advance_to(target)` | Did the intended scheduler deadline become due? |
| `await screen.wait_for_text(text)` | Has the backend actually displayed that string? |
| `await screen.settle()` | Have pending lanes and work due now drained through a commit? |
| `screen.assert_text(expected)` | Does the plain projection agree? |
| `screen.assert_display(expected)` | Do display operations match the expected display list? |

Advancing the virtual clock changes the time seen by scheduled work. It
cannot finish a real filesystem operation. Give external work a finite
deadline and an observable completion. Conversely, sleeping for a real
second cannot make a stopped virtual clock reach its next tick.
[The handoff test](../demos/handoff.py) uses a text predicate and a writer
identity check. [The timer example](../../examples/python/focus_timer.py)
drives a larger sequence of deadlines.

![Timer, queue and the state reached on a scheduled tick](../assets/animation/focus_timer.gif)

## Compare implementations fairly

Use the [installed consumer recipe](embedding-cpp.md#build-and-verify-the-installation-boundary)
to create `build/prefix`. The examples below use that package, so a missing
exported header is observable.

```sh
cmake -S examples/components -B build/components -DCMAKE_PREFIX_PATH="$PWD/build/prefix"
cmake --build build/components
build/components/gallery all > build/native-components.txt
python examples/components/gallery.py all > build/python-components.txt
```

The native program writes the complete terminal height. Python strips
trailing whitespace. For a content-only comparison, group by the
`--- NAME ---` headers, strip line endings and trailing spaces and omit blank
rows. Keep the original output for a geometry comparison. At the audit
revision this procedure isolated two differences, the diff heading and
tool inspector widths. The next step is to compare grapheme bytes for the
first case and arranged column widths for the second.

For actual end-user input, run [Sul](../../examples/sul/README.md) inside
a sized PTY. Save termios state, wait for the initial caption, send one key
at a time and wait for the expected caption after each key. Test `2`,
`3`, `d`, Space, `q`. The expected markers are LADO A, GATO, Aurora and
PAUSA, followed by a zero exit. Compare termios before and after. Read the
PTY continuously so the output buffer can drain. Include a resize and a
shutdown during a repaint in a separate fault test.

## Review a changed golden

[![Reproduce, inspect, approve and verify a changed frame](../assets/diagrams/golden.svg)](../assets/diagrams/golden.png)

```sh
avui-test-golden check
python scripts/check_corpus_manifest.py
python scripts/generate_api_references.py --check
python scripts/generate_reference_docs.py --check
PYTHONPATH=python python -m avui.testing.coverage --check
python scripts/audit_governance.py
```

1. Freeze the input, terminal profile, viewport, virtual time and initial
   state. Save the first divergent frame and the operation that led to it.
2. Inspect changed coordinates, grapheme widths, attributes and cursor
   state. A plain-text match can conceal a broken selection highlight.
3. Compare the other implementation under equivalent conditions. Look up
   declared differences before treating one runtime as the absolute oracle.
4. If the new output is intentional, review the modified fixture and
   run `avui-test-golden update NAME` for that entry. Use the exact name
   in the [manifest](../../cpp/tests/golden/golden_manifest.json).
   An unqualified update has a much larger scope.
5. Inspect the diff and rerun `check`. A changed digest proves the bytes
   changed. Keep the behavioral assertion that explains why they should.

## Read a complete suite result

```sh
ctest --test-dir build --output-on-failure --output-junit build/ctest.xml
(cd python && python -m pytest -q -rs)
```

The polyglot tests launch external toolchains. [Stage their native
dependencies](abi-bindings.md#reproduce-a-six-language-comparison) before
timing them. Use `--ignore=tests/test_polyglot_examples.py` from the Python
directory only when running that matrix separately. Preserve the first
failure, including crashes, even if an isolated test later passes.
Report the revision, build switches, OS, skips, initial result and retries
separately. A typed baseline failure, a stale generated file and a slow
filesystem can all appear in one run and require different repairs.
