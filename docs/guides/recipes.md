# Recipes for real applications

[![A provider feeds a model and updates a visible row](../assets/diagrams/data.svg)](../assets/diagrams/data.png)

Start at the checkout root with the Python package installed. The
[build instructions](getting-started.md) also produce the native CLI.
For the first three recipes, keep the original [hello.yaml](../../examples/hello.yaml)
unchanged so you can compare your result with a known frame.

## 1. Make a greeting configurable

Copy the application into your working directory. Replace the `text` of
the **title** label, leaving the separate `greeting` label and its binding
intact. The edited child in `greet.yaml` should read as follows.

```yaml
- type: label
  id: title
  text: "Olá, ${arg:who}"
```

Validate once before supplying the new argument. Both validators report
`AVC-INTERPOLATION-UNRESOLVED` with an object path ending in
`/children/0/text` and return 1. That is useful evidence that the
interpolation was recognized. Now give the argument a value.

```sh
avui validate greet.yaml --set who=Porto
avui run greet.yaml --set who=Porto --render-once
build/cpp/avui-run run greet.yaml --set who=Porto --render-once
```

The nonblank rows of stdout should match in both programs.

```text
Olá, Porto
Loading…
[Quit]
```

The argument changes the initial title. Only a provider update can
replace the second label through `greeting-text`. If a title appears
correctly at first and then reverts, inspect bindings for a second writer
to that property before investigating the renderer.

## 2. Explain a missing or clipped label

```sh
avui explain-layout examples/hello.yaml --widget '#greeting'
build/cpp/avui-run explain-layout examples/hello.yaml --widget '#greeting'
```

The selector grammar uses `#` for identity. Quote it so the shell passes
the whole value. A bare `greeting` is a malformed selector in this build
and exits 2. The filtered tree still includes `root` because it explains
the child allocation. The sample at 80 × 24 settled on pass two.

[![The parent measures, arranges and invalidates a child](../assets/diagrams/widget.svg)](../assets/diagrams/widget.png)

Read the rows from the outside inward. A parent might allocate zero rows
to the child despite a positive measured height. A nonzero rectangle can
still be clipped by a viewport or painted over by a later overlay. Compare
the [dock](../reference/components.md#dock), [split](../reference/components.md#split)
and [overlay](../reference/components.md#overlay) specimens at the same
width before swapping container types.

## 3. Choose the right inspection mode

| Symptom | First observation | If it looks right |
|---|---|---|
| The document will not load | `validate` diagnostics, including source and object path | Inspect the effective capability and trust profile |
| The right widget shows the wrong data | `inspect` and follow the source and target names | Inspect the provider's projected value and the transform chain |
| The empty state never changes | Compare `--render-once` with a headless recording | Check provider sample count, admission and stale policy |
| Text draws in the wrong place | `explain-layout --widget '#greeting'` | Inspect the enclosing clip, decorations and paint order |
| Only the real terminal misbehaves | `doctor --format json` | Compare a fixed headless profile and a sized PTY |

Run `avui record examples/hello.yaml hello.rec </dev/null` with a fresh
filename, then `avui replay hello.rec --format json`. The redirected
capture of this fixture reports a provider sample. To capture actual
keystrokes with Python, remove the redirection, keep output attached
and quit with Ctrl+X. [Capture mode details](cli.md#what-changes-when-you-redirect-a-stream).

## 4. Change one control without rebuilding a dashboard

![A table with a text key and an integer tempo](../assets/widgets/table.png)

Run `python examples/components/gallery.py table` and open the
[paired builders](../reference/components.md#table). Replace one tempo
with 99. The column type string is `int` in this model. A type named
`integer` is rejected here. A schema document elsewhere using a JSON
Schema type with the same meaning does not change this constructor's
accepted values.

The isolated widget receives its model before mounting. In C++, keep
the model alive while the table borrows it. In both engines give each
record a unique row key. When moving to a live provider, retain these
columns and update the model on the writer. Check the displayed value
after a merge. Simply counting records misses a stale row with the same ID.

For a second experiment compare [checkbox](../reference/components.md#checkbox)
and [radio group](../reference/components.md#radio-group). Use independent
booleans when both choices can be true. For a single mutually exclusive
choice keep its stable value separate from the translated text.

## 5. Accept a callback from a foreign thread

[![Worker result passes through a bounded queue to the live widget](../assets/diagrams/worker.svg)](../assets/diagrams/worker.png)

Run `python docs/demos/handoff.py`. The [complete program](../demos/handoff.py)
starts a real application with a virtual clock and a headless backend.
It waits for the initial text, then posts from a thread managed by asyncio.

```python
result = await asyncio.to_thread(
    screen.application.post_to_ui, apply, target=label
)
assert result is PostResult.ACCEPTED, result
await screen.wait_for_text("Boarding at gate 2")
await screen.settle()
```

`ACCEPTED` has integer value zero. A truth check would invert the common
success case. Requesting a target lets the runtime resolve a live widget
before calling `apply(live)`. The example verifies the callback thread ID,
the new text and disappearance of the old text independently. This prevents
a test from passing because an old frame still contained a matching substring.

For a completion value rather than fire-and-observe delivery, see the
[foreign callback example](../../examples/python/foreign_thread_updates.py).
For native hosts use the [bounded writer turn](embedding-cpp.md#follow-one-post-across-a-thread-boundary).
Do not join a thread that waits synchronously for your writer to run its
queued callback. The two waits would depend on each other.

## 6. Give a custom view a color fallback

[![Style choice, capability reduction and display](../assets/diagrams/style.svg)](../assets/diagrams/style.png)

The [Sul player](../../examples/sul/README.md) uses foreground and background
RGB as two independent samples. This is effective for large art.
For a control, make the state readable with all colors removed. The player
also marks the current choice with a triangle and prints PAUSA when frozen.
Use a label, sign or state word wherever a decision depends on color.

![A collection of built-in widgets under a deterministic theme](../assets/screens/theme_parade.png)

Run the [theme parade](../../examples/python/theme_parade.py) and compare
the same rows at full color and with an eight-color capability profile.
A palette can map two distinct roles to the same named index. Check the
final foreground and background in the committed canvas, then repeat the
measurement after changing the token. A truecolor screenshot alone can
hide that failure. See [the capture recipe](gallery.md#reproduce-a-cell-capture).
