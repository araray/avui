# A terminal gallery in YAML

[![Farol showing live CPU, RAM and disk readings, a sunset on the Guaíba and a process table](../assets/screens/farol.png)](../../examples/declarative/farol.yaml)

**One file defines the whole screen.** Open [Farol](../../examples/declarative/farol.yaml)
to see the commands behind the numbers, the bindings that move those
numbers into controls, and the labels that draw a sunset on the Guaíba.
Each example runs directly under either command-line program. No library
consumer, plugin or extra script is needed for these three applications.

| Open the source | What to try | Capture size |
|---|---|---|
| [Farol](../../examples/declarative/farol.yaml) | Watch three Linux collectors update at different intervals. Filter the layout by tag | 100 × 28 |
| [Travessia](../../examples/declarative/studio/travessia.yaml) | Take a bike across the lake. Reuse a shortcut on two different buttons | 80 × 20 |
| [Disco](../../examples/declarative/studio/disco.yaml) | Change two controls by ID while leaving focus where it is | 82 × 21 |
| [35 individual screens](../demos/yaml/) | Isolate a single widget. Select YAML in the [interactive manual](../reference/components.html) to compare code and first frame | 80 × 24 for the preview |

## Start a screen

Run the examples from the checkout in a UTF-8 terminal. Install the
[Python CLI or the native runner](getting-started.md). The commands use
`avui`. Substitute `build/cpp/avui-run` for the native executable.
The two programs read the same files. Preview the tree first.

```sh
file=examples/declarative/farol.yaml
avui validate "$file"
avui inspect "$file" --format json
avui explain-layout "$file" --widget '.meter'
```

Farol requests `process.execute`. Read the three `argv` blocks before
granting trust. Each starts Bash explicitly with a fixed program. The
`shell: false` setting prevents an extra shell wrapper. It still runs the
Bash program in the argument list. Run it as your normal user. No root
privileges are needed. The two studio files contain no command providers.
They use the trusted profile to include form controls.

```sh
avui run "$file" --trust trusted --theme sul --colors truecolor --render-once
avui run "$file" --trust trusted --theme sul --colors truecolor --no-persist
```

The first command prints one plain, provider-inactive frame. You should see
`sampling CPU…`. The second starts an interactive session. Wait for the
clock and the three gauges to populate. **F10** exits all three examples.
Ctrl+X also quits when an editor has not consumed it. Use a real terminal
for live interaction. A pipe cannot supply an interactive terminal.

The theme is named `sul` inside each file. Omitting `--theme sul` uses
the default appearance. On a terminal with a smaller palette try
`--colors 256`. The field names and numeric values remain useful even
without the hues. A width below 100 columns can truncate the legends,
and a height below 27 rows can hide the last process states.

## Read the dashboard from left to right

[![How provider data, tag colors, layout queries and focused shortcuts reach a screen](../assets/diagrams/yaml.svg)](../assets/diagrams/yaml.png)

The [source](../../examples/declarative/farol.yaml) has three independent
command providers. Each has a timeout, a 4 KiB output limit, a stale
interval and zero jitter. The Bash programs use a fixed tool search path
and a C locale. You need Linux procfs, Bash, GNU coreutils, procps
and an awk implementation. Check the inputs directly if a value looks odd.

```sh
/usr/bin/bash --version
head -n 1 /proc/stat
cat /proc/loadavg /proc/uptime
nproc
free -b
df -B1 --output=size,used /
ps -e -o state= | sort | uniq -c
```

| Provider | Schedule | Meaning of the sample |
|---|---|---|
| `pulse` | Every 2 s, 1 s timeout | Reads aggregate CPU counters twice, 250 ms apart. It also publishes local time, uptime, machine architecture, available CPU count and the 1, 5 and 15 minute load averages |
| `capacity` | Every 5 s, 2 s timeout | Sends a single JSON record containing memory and root filesystem measurements. Values for the bars are integers. The adjacent labels retain one decimal place in GiB |
| `census` | Every 3 s, 2 s timeout | Counts five process states from `ps`. Sends only a code, description and count for each row. Process names, arguments and usernames never enter the model |

**CPU.** The denominator is the change in the first eight counters in the
aggregate `cpu` row. Guest time is already counted. Subtract the changes
in idle and I/O wait before converting the remainder to a percentage.
The result describes this short sample. The three load averages measure
different windows and are not percentages. In a container, `nproc` may
report a smaller allocation than the machine represented by procfs.

**Capacity.** The RAM numerator is total memory minus available memory.
For disk, divide the used bytes by total bytes reported for `/`. GNU
`df` can compute its own displayed use percentage with a different
denominator because of reserved space. A difference of a few points is
possible. The bars truncate to integer percentages. GiB means bytes
divided by 1,073,741,824.

**Process states.** The `columns` parser names each field in a line.
`merge: replace` replaces the snapshot and `row_key: state` keeps a row's
identity stable as its count changes. Try the arrow keys. The five rows
cover running, sleeping, idle, uninterruptible sleep and zombie states.
The table omits other states such as stopped processes. It is not a
total process count.

### Follow one number into a gauge

Read these excerpts alongside the [complete file](../../examples/declarative/farol.yaml).
The parser turns a JSON object into a row. The transform reads that row's
`memory` field. The binding checks the range before delivering it into
the scalar. The widget's `model` property establishes the final link.

```yaml
models:
  memory: {type: scalar, value_type: float, value: 0}

bindings:
  - id: ram-ratio
    source: provider:capacity
    target: model:memory
    type: number
    transform: ["value[0].memory"]
    validate: {min: 0, max: 100}
```

```yaml
- type: progress-bar
  id: ram-bar
  tags: [meter, lago]
  model: model:memory
  formatter: percent
```

The adjacent label takes a different path. `widget:ram-text.text` receives
`value[0].ram` directly as a formatted string. Splitting numeric and
formatted values allows the gauge to clamp and size its fill while the
label shows a quantity with units. A zero bar before the first successful
sample is the initial scalar. Check the companion label for a waiting
message before interpreting it as a measurement.

### Rebuild the skyline

The top band contains a horizontal stack. Its left track reserves 40
columns for eight ordinary labels. Each label carries `scene` plus a
palette tag. Half-block characters place the shore, the sun and the
water between cell boundaries. In the right track, live labels use the
remaining width. The lower stack divides its space into three equal
fractional tracks, separated by one column.

Change the `.water` rule in a copy of the file, then inspect the row
with `--widget '#ripples'`. Change the left track width next. The
first edit affects ink. The second can clip a drawing, even when every
provider still succeeds. Use the [layout and paint guide](architecture.md)
to distinguish the two paths.

## Select widgets by tag

AVUI uses different notation for styling and keyboard predicates. The
selector in a theme rule and the selector passed to `explain-layout`
share a grammar. A key binding's `when` field uses a tag query against
the **focused widget**. A binding destination or explicit command target
uses a stable ID.

| Expression | Where to use it | Actual matches in these files |
|---|---|---|
| `#state-table` | Layout or style | The Farol process table |
| `.meter` | Layout or style | `cpu-bar`, `ram-bar`, `disk-bar` |
| `.meter.lago` | Layout or style | Only `ram-bar`, which carries both tags |
| `Frame.instrument ProgressBar.meter` | Layout or style | Three bars inside instrument frames. The intermediate stack is allowed |
| `#editor .switch` | Layout or style | Disco's `shuffle` and `fade` |
| `Button.ticket.gate` | Layout or style | `embarcar` in the first Travessia view |
| `ticket,gate` | Keymap `when` | The focused control must carry both tags |
| `widget:bike` | Alias `args.widget` | The checkbox receives the command even when the gate has focus |

Use the registered type spelling `ProgressBar` in a selector, and the
configuration spelling `progress-bar` in a widget declaration. Quote the
selector in the shell so `#` and spaces survive intact. A tag on the frame
does not automatically become a tag on its children. Use a descendant
selector when ancestry matters.

```sh
file=examples/declarative/farol.yaml
avui explain-layout "$file" --widget '#state-table'
avui explain-layout "$file" --widget '.meter.lago'
avui explain-layout "$file" --widget 'Frame.instrument ProgressBar.meter' --format json |
  jq -r '.. | objects | select(.selected == true) | .id'
```

The optional `jq` filter returns `cpu-bar`, `ram-bar` and `disk-bar`.
Layout output also includes ancestors for context. Counting all returned
nodes would overcount the matches. Remove the filter to inspect the
rectangles and source locations. Layout explanation operates on the **first
view**. Asking for `#voltar` in Travessia exits 1 in both runners because
the return button belongs to the second view.

Two easy mistakes are worth trying in a private copy. Replacing
`widget:ram-text.text` with `widget:.meter.text` fails validation.
To feed several controls, declare several bindings or share a model.
Changing the shortcut predicate to `when: ".ticket.gate"` passes validation
but Ctrl+G no longer crosses the lake. Use `ticket,gate` for that predicate.

### Recolor a group with one rule

```yaml
themes:
  - name: sul
    styles:
      rules:
        - selector: ".lago"
          style: {fg: {r: 74, g: 232, b: 213}, attrs: [bold]}
```

The name `lago` means lake. The RAM frame, its bar, a load reading and
a legend line all carry this tag. Replace the RGB values once to change
all four. Add `meter` to another control only if it should also join the
meter queries. When an edit should affect just one item, use its ID.

Both implementations collect `tags` and `classes` as configuration tags.
Keep the shared theme under `themes`. Nonempty widget-level `style` and
`constraints` objects and per-widget `theme` references pass structural
checks in the probes but fail when the host builds the tree. Use parent
tracks for dimensions and theme rules for appearance.

## Travessia · a focused shortcut across two views

[![A ferry ticket changes as a bicycle is added, crosses to a moonlit Guaíba and returns](../assets/animation/travessia.gif)](../../examples/declarative/studio/travessia.yaml)

```sh
file=examples/declarative/studio/travessia.yaml
avui run "$file" --trust trusted --theme sul --colors truecolor --no-persist
```

Press **Ctrl+B** on the departure ticket. The bike checkbox changes while
the button keeps focus. Press **Ctrl+G** to cross, then **Ctrl+G** again.
The return view has a different button with the same two gate tags, so
the same shortcut works on both shores. The bike choice survives the
round trip within this session.

If your terminal multiplexer intercepts Ctrl+B, send its prefix through
to the application or change the binding in a copy of the YAML file.

```yaml
commands:
  bicycle: {command: command:form.toggle, args: {widget: widget:bike}}
  cross: {command: command:view.next}
keymaps:
  - {key: Ctrl+B, command: command:bicycle, when: "ticket,outbound"}
  - {key: Ctrl+G, command: command:cross, when: "ticket,gate"}
```

There are two independent decisions here. The focused widget determines
whether the shortcut is available. The alias can then direct the operation
to another widget. The return button lacks `outbound`, so the shortcut for
the bike does not apply there.

Try **Tab** and **Ctrl+G** on the departure screen with the native runner.
Focus moves to `bike` and the query no longer matches. On the audited
Python runner, Tab left focus on `embarcar` and Ctrl+G crossed again.
Use the direct shortcuts for the portable route. The visible focus color
alone can lag a native focus move.

[Day ticket](../assets/screens/travessia.png) · [Night ticket](../assets/screens/travessia-night.png) · [Complete YAML](../../examples/declarative/studio/travessia.yaml)

## Disco · target a control without moving focus

[![Shuffle and crossfade change on a bright record sleeve, followed by mood and dedication edits](../assets/animation/disco.gif)](../../examples/declarative/studio/disco.yaml)

```sh
file=examples/declarative/studio/disco.yaml
avui explain-layout "$file" --widget '#editor .switch'
avui run "$file" --trust trusted --theme sul --colors truecolor --no-persist
```

Press **Ctrl+G** to toggle Shuffle and **Ctrl+F** to toggle Crossfade.
The two aliases target different controls by ID. Try editing the
`#vinyl .groove` rule. Only the vinyl artwork should change. The three
progress bars are fixed example levels. This screen plays no audio and
saves no changes.

In the native runner, Tab from Shuffle to Crossfade and press Enter.
Tab again, move down and press Enter to select Lua cheia. Tab once more
and type a dedication. **F10** quits even when the input has focus.
The Python focus issue described above also affects this sequence. A
literal Space did not toggle the focused control in either tested PTY.
The two explicit commands worked on both.

[Full-size frame](../assets/screens/disco.png) · [Complete YAML](../../examples/declarative/studio/disco.yaml)

## What the screenshots establish

The three applications were launched in Linux pseudoterminals with
`TERM=xterm-256color`, `COLORTERM=truecolor`, the named theme and
persistence disabled. A terminal decoder read the ANSI output. The
images use the resulting cells, JetBrains Mono, a 12 × 24 pixel grid,
24 pixels of margin and a dark terminal background. The Farol image is
a live Python run. The studio images and animated steps are from the
native runner. The GIF timing is for reading. Your machine's clock,
counters and process population will differ.

The [individual documents](../demos/yaml/) exercise all 35 registered
widget types. Both validators accepted all 35. Python opened all 35.
The native runner opened 34 and failed while constructing `markdown-view`.
Six initial screens contain no visible text. The canvas needs a host
registration for `sparkline`. Opening a screen does not exercise its
entire interaction contract. A closed dialog, idle agent surface and
unregistered drawing callback are useful examples of the limits of a
first-frame comparison.

For further experiments, start with the [property tables](../reference/widget-reference.md),
[CLI options](cli.md), [provider and model reference](../reference/data-reference.md)
and [the original command dashboards](../../examples/README.md#declarative-gallery).
