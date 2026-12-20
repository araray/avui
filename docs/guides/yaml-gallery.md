# A terminal gallery in YAML

[![Farol showing live CPU, RAM and disk readings, a sunset on the Guaíba and a process table](../assets/screens/farol.png)](../../examples/declarative/farol.yaml)

**One file defines the whole screen.** Open [Farol](../../examples/declarative/farol.yaml)
to see the commands behind the numbers, the bindings that move those
numbers into controls, and the labels that draw a sunset on the Guaíba.
Each example runs directly under either command-line program. No library
consumer, plugin or extra script is needed for these screens.

| Open the source | What to try | Capture size |
|---|---|---|
| [Farol](../../examples/declarative/farol.yaml) | Watch three Linux collectors update at different intervals. Filter the layout by tag | 100 × 28 |
| [Arco](../../examples/declarative/studio/arco.yaml) | Read the festival programme. Compare the skyline and pulse with the data that draws them | 96 × 26 |
| [Ramo](../../examples/declarative/git_activity.yaml) | Inspect a repository and follow changes in the State column as you edit files | 122 × 36 |
| [Pulso](../../examples/declarative/live_stream.yaml) | Watch live samples change color as they cross the alert threshold | 126 × 30 |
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
clock and the three gauges to populate. Press **Ctrl+X** to quit when
focus is outside an editor. Use a real terminal
for live interaction. A pipe cannot supply an interactive terminal.

Farol, Travessia and Disco use the named theme `sul`. The eight other
screens declare their own inline theme named `default`.
They open in color without a theme flag. An explicit theme takes precedence. On a terminal with a smaller palette try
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

<a id="arco"></a>

## Arco · a festival at the water’s edge

[![Arco in a terminal with a two-tone skyline, a green pulse, the evening programme and ticket availability](../assets/screens/arco.png)](../../examples/declarative/studio/arco.yaml)

Open [the complete file](../../examples/declarative/studio/arco.yaml) at
96 × 26. All the data lives in the file, so the same concert is on every
night. Press **Tab** to visit the panes and **Up** or **Down** in the list
to follow a different venue.

```sh
avui run examples/declarative/studio/arco.yaml --colors truecolor --no-persist --trust trusted
```

### Draw with numbers

The towers on either side of the sun are two canvases. The pulse below is
a third. Start with [the small canvas](../demos/yaml/canvas.yaml) and try
this child in its place.

```yaml
- type: canvas
  id: pulse
  renderer: sparkline
  series: [2, 2, 3, 7, 3, 2, 2, 5, 2]
```

Change the renderer to `bar-chart` to fill the columns under the peaks.
For a limited font choose `sparkline-ascii` or `bar-chart-ascii`.
Use at most 1,024 finite numbers. A narrow canvas keeps the most recent
samples and scales them against the visible minimum and maximum. A flat
series sits at the midpoint. The renderer exposes the `plot` part for
color. These are inline samples. The live example below uses a provider
and a separate data binding.

### Give each column a job

Arco keeps ticket counts numeric and formats them at paint time.
Here are three independent ways to present records. Follow the model
names back to their declarations in the full file.

```yaml
- {type: list-view, id: bus, model: model:venues, row_key: label, item_renderer: avui.badge}
- {type: table, id: sets, model: model:acts, row_key: name, row_renderer: avui.badge, header: false}
```

The third choice keeps the table grid and applies a renderer by column key.
Copy the following property into the table with the seats and sound data.

```yaml
renderers: {seats: avui.bar, sound: avui.percent}
```

| Renderer | Input and result |
|---|---|
| `avui.label` | A cell displays its value. For a record the first available field wins in the order `label`, `title`, `name`, `text`, `value`, `id`. Otherwise the record is printed as JSON |
| `avui.badge` | The same text framed as `[ Orla ]` |
| `avui.percent` | A numeric value from 0 to 100, rounded to a whole percentage |
| `avui.bar` | A ten-cell meter and its percentage, for example `#######... 70%` |

A column declaration can specify `cell_renderer` directly. The host checks
its own registrations first, then the built-ins. A renderer name selects
a known implementation. YAML cannot inject executable drawing code.

### Color a value before formatting it

Arco compares the raw number of occupied seats with two thresholds.
The bar and its printed percentage share the resulting cell style. At
82% the background is coral. At 46% the regular table style shows
through. At 19% the cell turns mint. Change a value in `models.gates.values`
and reopen the file to check both sides of a boundary.

```yaml
renderers: {seats: avui.bar, sound: avui.percent}
conditional_styles:
  - column: seats
    op: ge
    value: 80
    style: {fg: {r: 23, g: 16, b: 49}, bg: {r: 255, g: 126, b: 167}, attrs: [bold]}
  - column: seats
    op: lt
    value: 25
    style: {fg: {r: 23, g: 16, b: 49}, bg: {r: 131, g: 255, b: 216}, attrs: [bold]}
```

Use the column **key** in each rule. Up to 256 rules can target a table.
Rules merge in declaration order on the matching cell, so a later
background can replace an earlier one. Selection can add further styling.

| Operator | Useful for | Example |
|---|---|---|
| `eq`, `ne` | Equality or inequality against a literal of the same type | `{column: uid, op: eq, value: "0"}` matches the string returned by the account collector |
| `lt`, `le`, `gt`, `ge` | Strict or inclusive comparisons of numbers or strings | Use numeric columns for percentages. Text compares lexically, so `"9"` sorts after `"80"` |
| `contains` | Case-sensitive substring in a string | `{column: state, op: contains, value: "M"}` also catches `"MM"` |
| `isnull` | A missing field or a JSON null | Omit `value`. A zero or an empty string still counts as a value |

The last column shows the predicate only. Add a nonempty `style` containing
`fg`, `bg` or `attrs`. A misspelled column, operator or member produces a
construction diagnostic with the table ID and rule path.

### Ramo · follow a working tree

[![Ramo displaying a Git tree, violet and amber branches, color-coded status cells and striped commit history](../assets/screens/ramo.png)](../../examples/declarative/git_activity.yaml)

The screenshot uses a local demonstration repository with fictional radio
station commits. The data comes from real `git status --short`, `git branch`
and `git log` calls. Save the absolute path to the screen before moving to
the repository you want to inspect.

```sh
screen="$PWD/examples/declarative/git_activity.yaml"
avui run "$screen" --trust trusted --colors truecolor --no-persist
```

Edit a tracked file in a second terminal. The next status refresh shows
an amber `M`. A new untracked path gets a violet `??`, an addition a
mint `A`, and a deletion a coral `D`. The codes stay readable in plain
text. **Tab** twice from the changes table, then press **Right** to open
the repository tree. The `ledger` tag shares the headers and cursor style
between the changes and history tables. Only the changes table declares
status rules.

The same pattern applies to the other command dashboards.

| Open the source | Watch for |
|---|---|
| [Vento](../../examples/declarative/process_monitor.yaml) | Process states containing `R`, `D` or `Z` use lime, blue or coral |
| [Roda](../../examples/declarative/user_accounts.yaml) | UID zero and shells containing `nologin` stand out in separate columns |
| [Lume](../../examples/declarative/environment_browser.yaml) | Locale values containing `UTF-8` turn mint. Check the environment data before sharing a screenshot |
| [Aurora](../../examples/declarative/morning_briefing.yaml) | The `meter` tag gives the memory and disk gauges gold fills and peach tracks |
| [Duna](../../examples/declarative/disk_usage.yaml) | Tab between the warm-toned panels and follow the active row |

### Publish a programme in Markdown

The [Markdown viewer](../demos/yaml/markdown-view.yaml) reads a stream with
a `text` field. The YAML block scalar preserves the blank line between a
heading and its paragraph. Point the viewer’s `source` at that stream.
The title, emphasis and list are part of one document. Replacing a
document also replaces its link and heading targets.

```yaml
models:
  bulletin:
    type: stream
    values:
      - text: |
          # Baile da Orla

          **20h** • Palco do cais
views:
  main:
    children:
      - {type: markdown-view, id: programme, source: model:bulletin, wrap: word, toc: true}
```

### Make a reading change color

[![Pulso showing turquoise nominal samples followed by coral alerts at the 80 percent boundary](../assets/screens/pulso.png)](../../examples/declarative/live_stream.yaml)

Read the left column from the top down. Tick 7 is still nominal at 79.5.
Tick 8 is hot at 82.6. Both states remain visible because the viewer
retains earlier samples. The frame was captured in the Python runner at
126 × 30. The event table at right records a fictional radio broadcast,
and the lower table updates the same four stations in place.

<details>
<summary>Watch Pulso cross 80% in both directions (10 seconds)</summary>

![The Pulso gauge rises, coral hot labels enter the log, and turquoise nominal labels return as the gauge falls](../assets/animation/pulso.gif)

The native runner supplied all 25 frames. Watch the last few rows of
the metric stream. Tick 21 is still hot at 80.4. Tick 22 reads 77.0
and returns to turquoise. The earlier alerts keep their coral backgrounds.
Meanwhile the event table appends messages and the station table updates
existing rows, so the three panels move at different rates.

</details>

[Pulso](../../examples/declarative/live_stream.yaml) streams synthetic
load every 400 ms. Review the embedded Python command before granting
trust. In a few seconds the reading will cross 80 and then fall again.

```sh
avui run examples/declarative/live_stream.yaml --trust trusted --colors truecolor --no-persist
```

The producer emits `hot` at or above 80 and `nominal` below it. The text
view carries `tags: [thermal]`. Its two literal matches name the parts
that the theme can paint. Keeping the word in the record makes the
transition legible in monochrome too.

```yaml
highlight:
  - {name: hot, needle: hot}
  - {name: nominal, needle: nominal}
```

The matching class under `themes[].styles.classes` gives **hot** dark ink
on coral and **nominal** turquoise ink. Change the threshold in the
producer to 60 to spend more of each cycle in the alert state.

```yaml
- class: thermal
  parts:
    - {part: highlight-hot, style: {bg: {r: 255, g: 133, b: 141}, fg: {r: 17, g: 22, b: 46}, attrs: [bold]}}
    - {part: highlight-nominal, style: {fg: {r: 83, g: 231, b: 214}, attrs: [bold]}}
```

For real readings explore [Vento’s process and memory panels](../../examples/declarative/process_monitor.yaml)
and [Duna’s filesystem dashboard](../../examples/declarative/disk_usage.yaml).
Move through their tables to see the difference between the cursor,
the selected row and alternating row backgrounds.

## Select widgets by tag

A theme rule and `explain-layout` share a selector grammar. A key binding’s
`when` field tests the **focused widget**. Use a tag query or start with
`.` or `#` to opt into the style selector grammar. A binding destination or explicit command target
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
rectangles and source locations. The first view is the default. To inspect the return
button without running the app, select the second view explicitly.

```sh
avui explain-layout examples/declarative/studio/travessia.yaml --view return --widget '#voltar'
```

Try `when: ".ticket.gate"` in place of `when: "ticket,gate"`. Both
require the focused control to carry the two tags. A binding destination
requires one stable ID. Replacing `widget:ram-text.text` with
`widget:.meter.text` fails validation. To feed several controls,
declare several bindings or share a model.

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
Use a theme rule for a group. A single widget can also specify
`style: {fg: {n: 2}, attrs: [bold]}` or select an inline theme with
`theme: theme:custom`. Use `constraints: {width: "cells(15)", min_height: 1}`
to influence its measured size. The parent still allocates the final rectangle.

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

Press **Tab** on the departure screen. Focus moves to `bike` and
**Ctrl+G** no longer matches. Press **Shift+Tab** to return to
`embarcar`, then **Ctrl+G** to cross.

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

Tab from Shuffle to Crossfade and press Space to toggle it.
Tab again, move down and press Enter to select Lua cheia. Tab once more
and type a dedication. **F10** quits even when the input has focus.
Type a space in the dedication to see the editor insert it as text.

[Full-size frame](../assets/screens/disco.png) · [Complete YAML](../../examples/declarative/studio/disco.yaml)

## What the screenshots establish

The featured applications ran in Linux pseudoterminals with
`TERM=xterm-256color`, `COLORTERM=truecolor` and persistence disabled.
Farol, Travessia and Disco used `sul`. Arco, Ramo and Pulso used their
inline palettes. A terminal decoder read the ANSI output. The
images use the resulting cells, JetBrains Mono, a 12 × 24 pixel grid,
24 pixels of margin and a dark terminal background. The Python runner
produced the stills of Farol, Ramo and Pulso. The native runner produced
the studio images and all three animations. The GIF timing is for reading. Your machine's clock,
counters and process population will differ.

The [individual documents](../demos/yaml/) exercise all 35 registered
widget types. Both validators accepted all 35 and both runners
rendered all 35. Six first frames had no visible text in plain mode.
These were the approval, composer, transcript, dialog, notification
center and text area examples. A successful first paint alone says
nothing about subsequent input, overlays or incoming messages.

For further experiments, start with the [property tables](../reference/widget-reference.md),
[CLI options](cli.md), [provider and model reference](../reference/data-reference.md)
and [the original command dashboards](../../examples/README.md#declarative-gallery).
