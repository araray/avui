# The AVUI component manual

[Browse the searchable offline edition](components.html) · [Property tables](widget-reference.md) · [Full applications](../guides/gallery.md)

[![How a widget receives space and paints](../assets/diagrams/widget.svg)](../assets/diagrams/widget.png)

## How to read a plate

Each entry shows a real committed frame, the Python builder, the corresponding
C++ construction block and a YAML definition. The source examples include
the surrounding runtime.
Start with the smallest component that already has the behavior you need.
A popup needs a mounted tree and a focus scope. A table needs a model whose
lifetime covers its rows. A label can stand alone.

The screenshots use the [Python host](../../examples/components/gallery.py)
with a truecolor headless profile, the built-in `avui-default` theme and an
instance foreground per level of nesting. The capture removes empty rows
above and below the content and preserves horizontal positions. The snippets
are extracted directly from the programs. In Python, `w` is `avui.widgets`
and `C` is `WidgetConfig`. For a popup, the second return value runs **after**
mounting and draining the queue. The approval example receives the host's
registry at that point. No decision is taken.

In [C++](../../examples/components/gallery.cpp), `config` builds a `WidgetConfig`
with an ID, `caption` returns an owned label, `root` is a `std::unique_ptr<Widget>`
and `after` carries the post-mount operation. Moving `item` into `root` transfers
ownership without moving the widget. The captured reference stays valid
until teardown. The table host owns `songs` separately. The demo requests
no external services.

### Run any example

**Start with YAML to use the CLI directly.** Select YAML in the
[offline edition](components.html) to see the complete document, the first
plain frame from the Python renderer and a download link. Each Markdown
entry links to the same complete file and shows its widget subtree. The
YAML samples have small local fixtures. Their initial data and open or
closed state can differ from the programmatic examples.

```sh
avui validate docs/demos/yaml/frame.yaml
avui explain-layout docs/demos/yaml/frame.yaml --widget '.sample'
avui run docs/demos/yaml/frame.yaml --trust trusted --render-once
```

The samples use the trusted profile to cover the complete registry.
Review a file before granting trust. Omit `--render-once` to interact.
Press F10 to quit. For live data, color themes and tag-based controls,
open the [YAML gallery](../guides/yaml-gallery.md). An empty first frame
can be appropriate for a closed dialog or empty transcript. Both runners
include charts and Markdown. Open [Arco](../guides/yaml-gallery.md#arco)
to see the canvas, list, table and Markdown renderers working together.

### Compare Python and C++

From the checkout with Python installed and a C++ prefix created using
[the embedding guide](../guides/embedding-cpp.md), run the following commands.
Replace `frame` with an index entry, or use `all` to print the entire set.
The command-line output is plain text. Consult the screenshot for color.

```sh
python examples/components/gallery.py frame
cmake -S examples/components -B build/components -DCMAKE_PREFIX_PATH="$PWD/build/prefix"
cmake --build build/components
build/components/gallery frame
python examples/components/build_manual.py --check
```

In the paired Linux run, 33 of 35 examples had identical nonblank lines
after trimming trailing spaces. The native diff heading contained a garbled
arrow and the tool inspector used different column widths. Compare those
two native outputs before using them as golden frames. Matching text alone
does not establish equal styles, keyboard behavior or accessibility.

### Extend the book

Add a builder to both source files and register it in `PAGES`. Add an
explanation and an experiment in [notes.json](../../examples/components/notes.json).
Run `python examples/components/capture.py NAME` with the new widget name
using the [screenshot setup](../guides/gallery.md#refresh-the-component-screenshots)
and run `python examples/components/build_manual.py`. The builder checks the
catalog against `core_widget_registrations()`, verifies a nonempty Python
frame and checks for a PNG and native construction block. Compile and run
the C++ program separately. The check does not compare image pixels.
For YAML, edit the example in `scripts/reference_metadata.py` and any
fixture in [yaml_screens.py](../../examples/components/yaml_screens.py).
Regenerate the reference with `python scripts/generate_reference_docs.py`
before rebuilding the manual. The builder writes each YAML file, validates
it, then renders the first frame with providers inactive.

## Index

**Text and input** · [label](#label) · [button](#button) · [checkbox](#checkbox) · [toggle](#toggle) · [radio-group](#radio-group) · [text-input](#text-input) · [text-area](#text-area) · [text-view](#text-view) · [markdown-view](#markdown-view)

**Feedback** · [progress-bar](#progress-bar) · [status-bar](#status-bar)

**Layout** · [frame](#frame) · [stack](#stack) · [flex](#flex) · [grid](#grid) · [dock](#dock) · [split](#split) · [overlay](#overlay) · [tabs](#tabs) · [scroll-view](#scroll-view)

**Collections** · [list-view](#list-view) · [table](#table) · [tree-view](#tree-view)

**Choices and overlays** · [select](#select) · [menu](#menu) · [command-palette](#command-palette) · [dialog](#dialog) · [notification-center](#notification-center)

**Drawing** · [canvas](#canvas)

**Agent sessions** · [agent-graph](#agent-graph) · [agent-composer](#agent-composer) · [agent-transcript](#agent-transcript) · [agent-diff-view](#agent-diff-view) · [agent-tool-inspector](#agent-tool-inspector) · [agent-approval](#agent-approval)

## label

Show a short, read-only caption. The text constructor gives the label content and a stable ID in one step.

![label rendered by the headless gallery](../assets/widgets/label.png)

**01 / Text and input** · [Properties and profiles](widget-reference.md#label) · [Python](../../examples/components/gallery.py#L38) · [C++](../../examples/components/gallery.cpp#L98) · [Index](#index)

```python
def label():
    return w.Label("Bom dia, Porto Alegre!", id="welcome")
```

```cpp
auto item = std::make_unique<Label>(config("sample"));
auto &v = *item;
v.set_text("Bom dia, Porto Alegre!");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/label.yaml)

```yaml
- type: label
  tags: [sample]
  id: title
  text: "Storage explorer"
  align: center
  max_length: 60
```

**Try it.** Narrow the viewport until the greeting no longer fits. Compare wrapping with ellipsis. Keep the same ID when translating the caption.

## button

Present a single action. The brackets belong to the widget. Its text describes the outcome of activation.

![button rendered by the headless gallery](../assets/widgets/button.png)

**02 / Text and input** · [Properties and profiles](widget-reference.md#button) · [Python](../../examples/components/gallery.py#L42) · [C++](../../examples/components/gallery.cpp#L104) · [Index](#index)

```python
def button():
    v = w.Button(C("play"))
    v.set_text("Play next track")
    return v
```

```cpp
auto item = std::make_unique<Button>(config("sample"));
auto &v = *item;
v.set_text("Play next track");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/button.yaml)

```yaml
- type: button
  tags: [sample]
  id: close
  text: Quit
  command: command:app.quit
```

**Try it.** The sample only paints a button. In an application bind it to a registered command, then test focused Enter, pointer activation and a second press while busy.

## checkbox

Represent an independent decision. The mark carries the state even when the terminal drops color.

![checkbox rendered by the headless gallery](../assets/widgets/checkbox.png)

**03 / Text and input** · [Properties and profiles](widget-reference.md#checkbox) · [Python](../../examples/components/gallery.py#L48) · [C++](../../examples/components/gallery.cpp#L110) · [Index](#index)

```python
def checkbox():
    v = w.Checkbox(C("picnic"))
    v.set_label("Pack the picnic basket")
    v.set_checked(True)
    return v
```

```cpp
auto item = std::make_unique<Checkbox>(config("sample"));
auto &v = *item;
v.set_label("Pack the picnic basket");
v.set_checked(true);
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/checkbox.yaml)

```yaml
- type: checkbox
  tags: [sample]
  id: verbose
  label: Verbose output
```

**Try it.** Clear the initial check and compare the two frames. Use separate IDs for independent choices so one change cannot overwrite another.

## toggle

Expose a persistent on/off mode with an explicit word. The label names the thing being switched.

![toggle rendered by the headless gallery](../assets/widgets/toggle.png)

**04 / Text and input** · [Properties and profiles](widget-reference.md#toggle) · [Python](../../examples/components/gallery.py#L55) · [C++](../../examples/components/gallery.cpp#L117) · [Index](#index)

```python
def toggle():
    v = w.Toggle(C("radio"))
    v.set_label("Radio Sul")
    v.set_checked(True)
    return v
```

```cpp
auto item = std::make_unique<Toggle>(config("sample"));
auto &v = *item;
v.set_label("Radio Sul");
v.set_checked(true);
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/toggle.yaml)

```yaml
- type: toggle
  tags: [sample]
  id: follow
  label: Follow output
  checked: false
```

**Try it.** Switch the value to false. If applying that change can fail, restore the last confirmed state and show the reason near the control.

## radio-group

Offer mutually exclusive options with stable values. The filled circle identifies the selection and the leading pointer marks the cursor.

![radio-group rendered by the headless gallery](../assets/widgets/radio-group.png)

**05 / Text and input** · [Properties and profiles](widget-reference.md#radio-group) · [Python](../../examples/components/gallery.py#L62) · [C++](../../examples/components/gallery.cpp#L124) · [Index](#index)

```python
def radio_group():
    v = w.RadioGroup(C("drink"))
    v.set_options(
        [w.RadioOption("tea", "Mate"), w.RadioOption("juice", "Orange juice")]
    )
    v.set_value("juice")
    return v
```

```cpp
auto item = std::make_unique<RadioGroup>(config("sample"));
auto &v = *item;
v.set_options({{"tea", "Mate"}, {"juice", "Orange juice"}});
v.set_value("juice");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/radio-group.yaml)

```yaml
- type: radio-group
  tags: [sample]
  id: window
  options:
    - {value: "5m", label: Five minutes}
    - {value: "1h", label: One hour}
  value: "5m"
```

**Try it.** Reorder the options after selecting juice. A saved value should follow the drink across translation and reordering.

## text-input

Edit a single line. The value takes precedence over placeholder text. Accented characters here exercise the UTF-8 path.

![text-input rendered by the headless gallery](../assets/widgets/text-input.png)

**06 / Text and input** · [Properties and profiles](widget-reference.md#text-input) · [Python](../../examples/components/gallery.py#L71) · [C++](../../examples/components/gallery.cpp#L131) · [Index](#index)

```python
def text_input():
    v = w.TextInput(C("name"))
    v.set_placeholder("Station name")
    v.set_value("Rádio Guaíba")
    return v
```

```cpp
auto item = std::make_unique<TextInput>(config("sample"));
auto &v = *item;
v.set_placeholder("Station name");
v.set_value("Rádio Guaíba");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/text-input.yaml)

```yaml
- type: text-input
  tags: [sample]
  id: query
  placeholder: filter items
  max_length: 120
  mode: uncontrolled
```

**Try it.** Clear the value to see the hint. Test deletion around an accented grapheme. Give the field a persistent visible label when the hint disappears.

## text-area

Keep a multiline draft. The line-number gutter reduces the width left for content.

![text-area rendered by the headless gallery](../assets/widgets/text-area.png)

**07 / Text and input** · [Properties and profiles](widget-reference.md#text-area) · [Python](../../examples/components/gallery.py#L78) · [C++](../../examples/components/gallery.cpp#L138) · [Index](#index)

```python
def text_area():
    v = w.TextArea(C("draft"))
    v.set_line_numbers(True)
    v.set_text(
        "Things for the trail\nWater, map, bergamotas\nMeet at the pier at 09:00"
    )
    return v
```

```cpp
auto item = std::make_unique<TextArea>(config("sample"));
auto &v = *item;
v.set_line_numbers(true);
v.set_text("Things for the trail\nWater, map, bergamotas\nMeet at the pier "
           "at 09:00");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/text-area.yaml) An empty editor starts with no text. Type into the live control.

```yaml
- type: text-area
  tags: [sample]
  id: notes
  wrap: word
  selectable: true
```

**Try it.** Try a long third line and narrow the viewport. Compare a wrapped continuation with a stored newline before using screen rows as document positions.

## text-view

Present a read-only log. The example supplies a complete string to the text buffer in one operation.

![text-view rendered by the headless gallery](../assets/widgets/text-view.png)

**08 / Text and input** · [Properties and profiles](widget-reference.md#text-view) · [Python](../../examples/components/gallery.py#L87) · [C++](../../examples/components/gallery.cpp#L146) · [Index](#index)

```python
def text_view():
    v = w.TextView(C("log"))
    v.set_text("08:15   Opened the studio\n08:18   Tuned to Radio Sul\n08:20   On air!")
    return v
```

```cpp
auto item = std::make_unique<TextView>(config("sample"));
auto &v = *item;
v.set_text("08:15   Opened the studio\n08:18   Tuned to Radio Sul\n08:20   "
           "On air!");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/text-view.yaml)

```yaml
- type: text-view
  tags: [sample]
  id: log-view
  model: model:demo.stream
  wrap: none
  follow: true
```

**Try it.** Append another line after scrolling back. Decide whether the view should follow the tail or preserve the reader’s earlier position.

## markdown-view

Render structured prose in terminal cells. The source includes a heading, list, emphasis and inline code.

![markdown-view rendered by the headless gallery](../assets/widgets/markdown-view.png)

**09 / Text and input** · [Properties and profiles](widget-reference.md#markdown-view) · [Python](../../examples/components/gallery.py#L93) · [C++](../../examples/components/gallery.cpp#L153) · [Index](#index)

```python
def markdown_view():
    v = w.MarkdownView(C("notes"))
    v.set_markdown(
        "# Weekend in the south\n\n* Bring **fruit**\n* Take the ferry\n\n`meet 09:00`"
    )
    return v
```

```cpp
auto item = std::make_unique<markdown_view>(config("sample"));
auto &v = *item;
v.set_markdown("# Weekend in the south\n\n* Bring **fruit**\n* Take the "
               "ferry\n\n`meet 09:00`");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/markdown-view.yaml) The heading creates a TOC entry. The link emits an intent and opens no browser.

```yaml
- type: markdown-view
  tags: [sample]
  id: answer
  source: model:demo.stream
  wrap: word
  toc: true
```

**Try it.** Inspect the actual projected lines. Test a narrow width and an oversized block before relying on desktop Markdown conventions. The native class name is lowercase markdown_view.

## progress-bar

Express bounded progress in domain units. Nine of twelve produces a three-quarter fill. The label is laid over the bar.

![progress-bar rendered by the headless gallery](../assets/widgets/progress-bar.png)

**10 / Feedback** · [Properties and profiles](widget-reference.md#progress-bar) · [Python](../../examples/components/gallery.py#L101) · [C++](../../examples/components/gallery.cpp#L160) · [Index](#index)

```python
def progress_bar():
    v = w.ProgressBar(C("mix"))
    v.set_range(0, 12)
    v.set_value(9)
    v.set_label("Mixing 9 of 12")
    return v
```

```cpp
auto item = std::make_unique<ProgressBar>(config("sample"));
auto &v = *item;
v.set_range(0, 12);
v.set_value(9);
v.set_label("Mixing 9 of 12");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/progress-bar.yaml)

```yaml
- type: progress-bar
  tags: [sample]
  id: cpu
  model: model:demo.cpu
  min: 0
  max: 100
  formatter: percent
```

**Try it.** Set the value to zero and then to twelve. Distinguish an unknown total from zero progress. Use indeterminate mode while an operation discovers its size.

## status-bar

Anchor a compact field to the right while a flexible title takes the remaining space. Field IDs separate updates from position.

![status-bar rendered by the headless gallery](../assets/widgets/status-bar.png)

**11 / Feedback** · [Properties and profiles](widget-reference.md#status-bar) · [Python](../../examples/components/gallery.py#L109) · [C++](../../examples/components/gallery.cpp#L168) · [Index](#index)

```python
def status_bar():
    v = w.StatusBar(C("status"))
    v.set_fields(
        [
            {"id": "track", "text": "Side A  /  Doce de sol", "width": "flex"},
            {"id": "time", "text": "02:31", "width": "auto", "align": "right"},
        ]
    )
    return v
```

```cpp
auto item = std::make_unique<StatusBar>(config("sample"));
auto &v = *item;
v.set_fields({{{"id", "track"},
               {"text", "Side A  /  Doce de sol"},
               {"width", "flex"}},
              {{"id", "time"},
               {"text", "02:31"},
               {"width", "auto"},
               {"align", "right"}}});
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/status-bar.yaml)

```yaml
- type: status-bar
  tags: [sample]
  id: status
  fields:
    - {id: mode, text: NORMAL, align: left, width: auto}
    - {id: health, state: loading, align: right, width: flex, detail: connecting}
```

**Try it.** Replace the title with a long track name. Check which field loses space and whether the elapsed time is still readable.

## frame

Surround one child with a title, inset and footer. Padding is inside the border and consumes real rows and columns.

![frame rendered by the headless gallery](../assets/widgets/frame.png)

**12 / Layout** · [Properties and profiles](widget-reference.md#frame) · [Python](../../examples/components/gallery.py#L120) · [C++](../../examples/components/gallery.cpp#L180) · [Index](#index)

```python
def frame():
    v = w.Frame(C("sleeve"))
    v.set_title("Vinyl club")
    v.set_footer("Side B")
    v.set_padding(1)
    v.add_child(w.Label("Samba lunar", id="artist"))
    return v
```

```cpp
auto item = std::make_unique<Frame>(config("sample"));
auto &v = *item;
v.set_title("Vinyl club");
v.set_footer("Side B");
v.set_padding(1);
v.add_child(caption("artist", "Samba lunar"));
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/frame.yaml)

```yaml
- type: frame
  tags: [sample]
  id: panel
  title: Sensors
  children:
    - type: label
      id: body
      text: (empty)
```

**Try it.** Change the padding from one to zero. Count how many rows return to the child. Avoid adding a second frame just to create a gap.

## stack

Place children in source order on a single axis. This example leaves one empty row between independent labels.

![stack rendered by the headless gallery](../assets/widgets/stack.png)

**13 / Layout** · [Properties and profiles](widget-reference.md#stack) · [Python](../../examples/components/gallery.py#L129) · [C++](../../examples/components/gallery.cpp#L189) · [Index](#index)

```python
def stack():
    v = w.Stack(id="shelf")
    v.set_gap(1)
    v.add_child(w.Label("01  Dawn at the pier", id="first"))
    v.add_child(w.Label("02  Sunset in the hills", id="second"))
    return v
```

```cpp
auto item = std::make_unique<Stack>(config("sample"));
auto &v = *item;
v.set_gap(1);
v.add_child(caption("first", "01  Dawn at the pier"));
v.add_child(caption("second", "02  Sunset in the hills"));
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/stack.yaml)

```yaml
- type: stack
  tags: [sample]
  id: column
  axis: vertical
  gap: 0
  children:
    - type: label
      id: first
      text: First
    - type: label
      id: second
      text: Second
```

**Try it.** Add a third child, then specify tracks if one needs a fixed extent. Gaps consume space before any flexible track can take the remainder.

## flex

Share spare width among three captions. The first two children have different grow weights while the last retains its natural width.

![flex rendered by the headless gallery](../assets/widgets/flex.png)

**14 / Layout** · [Properties and profiles](widget-reference.md#flex) · [Python](../../examples/components/gallery.py#L137) · [C++](../../examples/components/gallery.cpp#L197) · [Index](#index)

```python
def flex():
    v = w.Flex(C("line"))
    v.set_gap(2)
    for i, title in enumerate(("Track", "Artist", "Time")):
        v.add_child(w.Label(title, id=f"field-{i}"))
    v.set_items([FlexItem(grow=2), FlexItem(grow=1), FlexItem()])
    return v
```

```cpp
auto item = std::make_unique<Flex>(config("sample"));
auto &v = *item;
v.set_gap(2);
v.add_child(caption("track", "Track"));
v.add_child(caption("artist", "Artist"));
v.add_child(caption("time", "Time"));
v.set_items({{2}, {1}, {}});
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/flex.yaml)

```yaml
- type: flex
  tags: [sample]
  id: row
  axis: horizontal
  gap: 1
  items:
    - {grow: 1}
    - {grow: 2}
  children:
    - type: label
      id: left
      text: One third
    - type: label
      id: right
      text: Two thirds
```

**Try it.** Make the artist name longer. Growth weights distribute spare space after measurement, so the final widths need not have a two-to-one ratio.

## grid

Set up two tracks in each direction, then place four cells by row and column. The first column is fixed at 18 cells.

![grid rendered by the headless gallery](../assets/widgets/grid.png)

**15 / Layout** · [Properties and profiles](widget-reference.md#grid) · [Python](../../examples/components/gallery.py#L146) · [C++](../../examples/components/gallery.cpp#L207) · [Index](#index)

```python
def grid():
    v = w.Grid(C("squares"))
    v.set_columns([Length.cells(18), Length.fill()])
    v.set_rows([Length.cells(2), Length.cells(2)])
    for i, title in enumerate(
        ("North  /  24 C", "East  /  22 C", "South  /  20 C", "West  /  29 C")
    ):
        v.add_child(w.Label(title, id=f"zone-{i}"))
    v.set_placements([GridPlacement(i // 2, i % 2) for i in range(4)])
    return v
```

```cpp
auto item = std::make_unique<Grid>(config("sample"));
auto &v = *item;
v.set_columns({Length::cells(18), Length::fill()});
v.set_rows({Length::cells(2), Length::cells(2)});
v.add_child(caption("n", "North  /  24 C"));
v.add_child(caption("e", "East  /  22 C"));
v.add_child(caption("s", "South  /  20 C"));
v.add_child(caption("w", "West  /  29 C"));
v.set_placements({{0, 0}, {0, 1}, {1, 0}, {1, 1}});
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/grid.yaml)

```yaml
- type: grid
  tags: [sample]
  id: sheet
  rows: ["cells(3)", "cells(3)"]
  columns: ["cells(20)", "fr(1)"]
  placements:
    - {row: 0, column: 0}
    - {row: 0, column: 1}
    - {row: 1, column: 0, column_span: 2}
  children:
    - type: label
      id: a
      text: A
    - type: label
      id: b
      text: B
    - type: label
      id: c
      text: C
```

**Try it.** Increase the first track and watch the second move. Keep data order separate from visual placement if the reading order matters.

## dock

Reserve a header and footer at opposite edges before giving a body the remaining rectangle. All three arrays follow child order.

![dock rendered by the headless gallery](../assets/widgets/dock.png)

**16 / Layout** · [Properties and profiles](widget-reference.md#dock) · [Python](../../examples/components/gallery.py#L158) · [C++](../../examples/components/gallery.cpp#L219) · [Index](#index)

```python
def dock():
    v = w.Dock(C("page"))
    v.set_edges([DockEdge.TOP, DockEdge.BOTTOM, DockEdge.FILL])
    v.set_extents([Length.cells(1), Length.cells(1), Length.fill()])
    for key, text in [
        ("title", "ORLA"),
        ("footer", "Last boat  18:30"),
        ("body", "  Cais  >  Centro  >  Cristal"),
    ]:
        v.add_child(w.Label(text, id=key))
    return v
```

```cpp
auto item = std::make_unique<Dock>(config("sample"));
auto &v = *item;
v.set_edges({DockEdge::Top, DockEdge::Bottom, DockEdge::Fill});
v.set_extents({Length::cells(1), Length::cells(1), Length::fill()});
v.add_child(caption("title", "ORLA"));
v.add_child(caption("footer", "Last boat  18:30"));
v.add_child(caption("body", "  Cais  >  Centro  >  Cristal"));
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/dock.yaml)

```yaml
- type: dock
  tags: [sample]
  id: chrome
  edges: [top, fill, bottom]
  extents: ["cells(1)", fill, "cells(1)"]
  children:
    - {type: label, id: title, text: Header}
    - {type: label, id: middle, text: Workspace}
    - {type: label, id: end, text: Footer}
```

**Try it.** Reduce the height to three rows. Keep the fill child last so earlier reservations remain visible.

## split

Divide a surface into a narrow list and a wider preview. The divider uses part of the available width.

![split rendered by the headless gallery](../assets/widgets/split.png)

**17 / Layout** · [Properties and profiles](widget-reference.md#split) · [Python](../../examples/components/gallery.py#L171) · [C++](../../examples/components/gallery.cpp#L229) · [Index](#index)

```python
def split():
    v = w.SplitPane(C("splitter"))
    v.set_weights([1, 2])
    v.add_child(w.Label("01  Pampa", id="item"))
    v.add_child(w.Label("A walk in the morning sun", id="preview"))
    return v
```

```cpp
auto item = std::make_unique<SplitPane>(config("sample"));
auto &v = *item;
v.set_weights({1, 2});
v.add_child(caption("item", "01  Pampa"));
v.add_child(caption("preview", "A walk in the morning sun"));
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/split.yaml)

```yaml
- type: split
  tags: [sample]
  id: workspace
  axis: horizontal
  weights: [1, 2]
  minima: [24, 48]
  children:
    - type: label
      id: side
      text: Side
    - type: label
      id: main
      text: Main
```

**Try it.** Adjust weights and minima together. Dragging a divider or restoring its position on a smaller terminal can expose an impossible minimum.

## overlay

Paint a badge over an existing row. The second child occupies a rectangle starting at column 22.

![overlay rendered by the headless gallery](../assets/widgets/overlay.png)

**18 / Layout** · [Properties and profiles](widget-reference.md#overlay) · [Python](../../examples/components/gallery.py#L179) · [C++](../../examples/components/gallery.cpp#L237) · [Index](#index)

```python
def overlay():
    v = w.Overlay(C("layers"))
    v.add_child(w.Label("Street market ............................", id="base"))
    v.add_child(w.Label("[ Open now ]", id="badge"))
    v.set_placements(
        [
            OverlayPlacement(Point(0, 0), Size(46, 1)),
            OverlayPlacement(Point(22, 0), Size(12, 1)),
        ]
    )
    return v
```

```cpp
auto item = std::make_unique<Overlay>(config("sample"));
auto &v = *item;
v.add_child(caption("base", "Street market ............................"));
v.add_child(caption("badge", "[ Open now ]"));
v.set_placements({{{0, 0}, {46, 1}}, {{22, 0}, {12, 1}}});
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/overlay.yaml)

```yaml
- type: overlay
  tags: [sample]
  id: badges
  placements:
    - {x: 0, y: 0, width: 20, height: 1}
  children:
    - type: label
      id: badge
      text: live
```

**Try it.** Reverse child order and inspect what disappears. A visual overlay alone provides no focus trap. Use a dialog when the user must make a decision first.

## tabs

Hold multiple pages in one region. Index one selects the second page before the initial paint. This example shows the active content.

![tabs rendered by the headless gallery](../assets/widgets/tabs.png)

**19 / Layout** · [Properties and profiles](widget-reference.md#tabs) · [Python](../../examples/components/gallery.py#L192) · [C++](../../examples/components/gallery.cpp#L245) · [Index](#index)

```python
def tabs():
    v = w.Tabs(C("albums"))
    v.add_child(w.Label("Sunrise at the pier", id="first"))
    v.add_child(w.Label("Now playing   /   Samba lunar", id="second"))
    v.set_active_index(1)
    return v
```

```cpp
auto item = std::make_unique<Tabs>(config("sample"));
auto &v = *item;
v.add_child(caption("first", "Sunrise at the pier"));
v.add_child(caption("second", "Now playing   /   Samba lunar"));
v.set_active_index(1);
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/tabs.yaml)

```yaml
- type: tabs
  tags: [sample]
  id: panes
  active_index: 0
  children:
    - type: label
      id: first
      text: First tab
    - type: label
      id: second
      text: Second tab
```

**Try it.** Change the index to zero. If you need visible navigation chrome, compose it with the page region and wire the activation command explicitly.

## scroll-view

Clip a stack of twenty stops to seven rows. The child owns the content, while the viewport controls which portion is visible.

![scroll-view rendered by the headless gallery](../assets/widgets/scroll-view.png)

**20 / Layout** · [Properties and profiles](widget-reference.md#scroll-view) · [Python](../../examples/components/gallery.py#L200) · [C++](../../examples/components/gallery.cpp#L253) · [Index](#index)

```python
def scroll_view():
    v = w.ScrollView(C("viewport"))
    v.add_child(
        w.Stack(
            *(
                w.Label(f"Stop {i:02}   Tram line B", id=f"stop-{i}")
                for i in range(1, 21)
            ),
            id="stations",
        )
    )
    return v
```

```cpp
auto item = std::make_unique<ScrollView>(config("sample"));
auto &v = *item;
auto list = std::make_unique<Stack>(config("stations"));
for (int i = 1; i <= 20; ++i) {
  auto id = std::to_string(i);
  list->add_child(caption("stop-" + id, "Stop " +
                                            std::string(i < 10 ? "0" : "") +
                                            id + "   Tram line B"));
}
v.add_child(std::move(list));
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/scroll-view.yaml)

```yaml
- type: scroll-view
  tags: [sample]
  id: scroller
  scroll_y: true
  offset_y: 0
  children:
    - type: label
      id: tall
      text: long content
```

**Try it.** Move the viewport until the last stop appears. Test a resize while scrolled. For a large keyed collection, prefer a virtualized list over thousands of child labels.

## list-view

Display records from a keyed model. Each record supplies a stable identity and a human-readable caption.

![list-view rendered by the headless gallery](../assets/widgets/list-view.png)

**21 / Collections** · [Properties and profiles](widget-reference.md#list-view) · [Python](../../examples/components/gallery.py#L214) · [C++](../../examples/components/gallery.cpp#L266) · [Index](#index)

```python
def list_view():
    model = KeyedListModel("fruit", "id")
    model.replace_all(
        [
            {"id": str(i), "label": name, "text": name}
            for i, name in enumerate(("Bergamota", "Pitanga", "Goiaba"))
        ]
    )
    return w.ListView(C("list"), model)
```

```cpp
auto item = std::make_unique<ListView>(config("sample"));
auto &v = *item;
v.model().replace_all(
    {{{"id", "b"}, {"label", "Bergamota"}, {"text", "Bergamota"}},
     {{"id", "p"}, {"label", "Pitanga"}, {"text", "Pitanga"}},
     {{"id", "g"}, {"label", "Goiaba"}, {"text", "Goiaba"}}});
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/list-view.yaml)

```yaml
- type: list-view
  tags: [sample]
  id: mounts
  model: model:demo.items
  row_key: label
  selection: single
  filter_mode: substring
```

**Try it.** Replace the records in reverse order while keeping the keys. A selected item should retain its identity. Avoid deriving keys from positions in real feeds.

## table

Declare the row key, column types and width policies before applying a replacement batch. Sorting can then use numeric tempo values.

![table rendered by the headless gallery](../assets/widgets/table.png)

**22 / Collections** · [Properties and profiles](widget-reference.md#table) · [Python](../../examples/components/gallery.py#L225) · [C++](../../examples/components/gallery.cpp#L275) · [Index](#index)

```python
def table():
    model = TableModel(
        "mixes",
        "name",
        (
            ColumnMeta("name", "string", "fixed(19)"),
            ColumnMeta("bpm", "int", "fixed(7)"),
        ),
    )
    model.apply_merge(
        [{"name": "Samba lunar", "bpm": 106}, {"name": "Vem dançar", "bpm": 122}],
        MergePolicy.REPLACE,
    )
    return w.Table(C("songs"), model)
```

```cpp
songs = std::make_unique<data::TableModel>(
    "mixes", "name",
    std::vector<data::ColumnMeta>{
        {"name", "string", "fixed(19)", true, true},
        {"bpm", "int", "fixed(7)", true, true}});
auto item = std::make_unique<Table>(config("sample"), *songs);
auto &v = *item;
v.model().apply_merge({{{"name", "Samba lunar"}, {"bpm", 106}},
                       {{"name", "Vem dançar"}, {"bpm", 122}}},
                      data::MergePolicy::Replace);
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/table.yaml)

```yaml
- type: table
  tags: [sample]
  id: filesystem-table
  model: model:demo.table
  row_key: mount
  selection: row
  pin_columns: 0
  extra_cells: ignore
```

**Try it.** Try 99 and 106 to reveal accidental string sorting. In C++ the model is borrowed, so its owner stays alive until the tree has unmounted the table.

## tree-view

Build a parent first, add two children under its key and expand the branch. The connectors show hierarchy independently of color.

![tree-view rendered by the headless gallery](../assets/widgets/tree-view.png)

**23 / Collections** · [Properties and profiles](widget-reference.md#tree-view) · [Python](../../examples/components/gallery.py#L241) · [C++](../../examples/components/gallery.cpp#L288) · [Index](#index)

```python
def tree_view():
    model = TreeModel("music", "id")
    model.add_node({"id": "albums", "label": "Albums"})
    model.add_node({"id": "jazz", "label": "Jazz at the pier"}, "albums")
    model.add_node({"id": "pop", "label": "Pop tropical"}, "albums")
    v = w.TreeView(C("tree"), model)
    v.expand("albums")
    return v
```

```cpp
auto item = std::make_unique<TreeView>(config("sample"));
auto &v = *item;
std::string error;
auto &m = v.model();
if (!m.add_node({{"id", "albums"}, {"label", "Albums"}}, nullptr, error) ||
    !m.add_node({{"id", "jazz"}, {"label", "Jazz at the pier"}}, "albums",
                error) ||
    !m.add_node({{"id", "pop"}, {"label", "Pop tropical"}}, "albums",
                error))
  throw std::runtime_error(error);
v.expand("albums");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/tree-view.yaml)

```yaml
- type: tree-view
  tags: [sample]
  id: repository-tree
  nodes: model:demo.tree
  node_key: id
  lazy: false
  connectors: auto
```

**Try it.** Collapse the parent and count the visible rows. A missing parent or duplicate key is a model error. Handle that error before requesting expansion.

## select

Show a compact selection field and its expanded options. Populate the model first and open the popup after mounting.

![select rendered by the headless gallery](../assets/widgets/select.png)

**24 / Choices and overlays** · [Properties and profiles](widget-reference.md#select) · [Python](../../examples/components/gallery.py#L251) · [C++](../../examples/components/gallery.cpp#L302) · [Index](#index)

```python
def select():
    v = w.Select(C("path"))
    v.model.replace_all(
        [{"id": "lake", "label": "Lake"}, {"id": "hill", "label": "Hill"}]
    )
    v.set_placeholder("Trail")
    return v, v.open_popup
```

```cpp
auto item = std::make_unique<Select>(config("sample"));
auto &v = *item;
v.model().replace_all({{{"id", "lake"}, {"label", "Lake"}},
                       {{"id", "hill"}, {"label", "Hill"}}});
v.set_placeholder("Trail");
after = [&v] { v.open_popup(); };
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/select.yaml)

```yaml
- type: select
  tags: [sample]
  id: mount-point
  items: model:demo.items
  placeholder: Choose a mount
  filter: ""
```

**Try it.** Compare placeholder, cursor and committed value. Moving the cursor is a preview. Verify that dismissing the popup leaves an earlier choice intact.

## menu

Group actions in a popup. An attached command registry, focus scope and router let the menu participate in normal event delivery.

![menu rendered by the headless gallery](../assets/widgets/menu.png)

**25 / Choices and overlays** · [Properties and profiles](widget-reference.md#menu) · [Python](../../examples/components/gallery.py#L260) · [C++](../../examples/components/gallery.cpp#L311) · [Index](#index)

```python
def menu():
    v = w.Menu(C("file"))
    v.model.replace_all(
        [{"id": "save", "label": "Save mix"}, {"id": "new", "label": "New mix"}]
    )
    return v, v.open_popup
```

```cpp
auto item = std::make_unique<Menu>(config("sample"));
auto &v = *item;
v.model().replace_all({{{"id", "save"}, {"label", "Save mix"}},
                       {{"id", "new"}, {"label", "New mix"}}});
after = [&v] { v.open_popup(); };
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/menu.yaml)

```yaml
- type: menu
  tags: [sample]
  id: actions
  # Seed the keyed list with label keys tools and divider before mount.
  items: model:demo.items
  separators: [divider]
  submenus:
    - parent: tools
      items:
        - {label: Quit, command: app.quit}
```

**Try it.** This menu demonstrates presentation. Wire commands before expecting file operations. Test dismissal and focus return to the opening control.

## command-palette

Put searchable actions in a transient surface. The small model makes it easy to see which rows remain when the query changes.

![command-palette rendered by the headless gallery](../assets/widgets/command-palette.png)

**26 / Choices and overlays** · [Properties and profiles](widget-reference.md#command-palette) · [Python](../../examples/components/gallery.py#L268) · [C++](../../examples/components/gallery.cpp#L319) · [Index](#index)

```python
def command_palette():
    v = w.CommandPalette(C("palette"))
    v.model.replace_all(
        [
            {"id": "shuffle", "label": "Shuffle tracks"},
            {"id": "show", "label": "Show queue"},
        ]
    )
    return v, v.open_popup
```

```cpp
auto item = std::make_unique<CommandPalette>(config("sample"));
auto &v = *item;
v.model().replace_all({{{"id", "shuffle"}, {"label", "Shuffle tracks"}},
                       {{"id", "show"}, {"label", "Show queue"}}});
after = [&v] { v.open_popup(); };
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/command-palette.yaml)

```yaml
- type: command-palette
  tags: [sample]
  id: palette
  items: model:demo.items
  filter: ""
```

**Try it.** Filter for a substring with no matches and then clear it. Validate any arguments and permission checks at command execution as well as in the picker.

## dialog

Ask a focused question with explicit default and cancel actions. The action array is JSON-shaped in both implementations.

![dialog rendered by the headless gallery](../assets/widgets/dialog.png)

**27 / Choices and overlays** · [Properties and profiles](widget-reference.md#dialog) · [Python](../../examples/components/gallery.py#L279) · [C++](../../examples/components/gallery.cpp#L327) · [Index](#index)

```python
def dialog():
    v = w.Dialog(C("confirm"))
    v.set_title("Vinyl club")
    v.set_body("Keep this record in your collection?")
    v.set_actions(
        [{"label": "Keep", "role": "default"}, {"label": "Cancel", "role": "cancel"}]
    )
    return v, v.open
```

```cpp
auto item = std::make_unique<Dialog>(config("sample"));
auto &v = *item;
v.set_title("Vinyl club");
v.set_body("Keep this record in your collection?");
v.set_actions({{{"label", "Keep"}, {"role", "default"}},
               {{"label", "Cancel"}, {"role", "cancel"}}});
after = [&v] { v.open(); };
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/dialog.yaml) The dialog starts closed. The Python plate opens it after mounting.

```yaml
- type: dialog
  tags: [sample]
  id: confirm-quit
  title: Quit?
  body: Unsaved panels will close.
  actions:
    - {label: Cancel, command: "", role: cancel}
    - {label: Quit, command: command:app.quit, role: default, variant: danger}
```

**Try it.** Swap the action order while retaining the roles. Test Enter and Escape, then ensure the opener receives focus again. Reserve default activation for a safe choice.

## notification-center

Post a transient status message after the notification center joins the tree. Its title supplies context and its body reports the result.

![notification-center rendered by the headless gallery](../assets/widgets/notification-center.png)

**28 / Choices and overlays** · [Properties and profiles](widget-reference.md#notification-center) · [Python](../../examples/components/gallery.py#L289) · [C++](../../examples/components/gallery.cpp#L337) · [Index](#index)

```python
def notification_center():
    v = w.NotificationCenter(C("notices"))
    return v, lambda: v.post(
        w.NotificationRequest("Saved 12 tracks", title="Mix ready")
    )
```

```cpp
auto item = std::make_unique<NotificationCenter>(config("sample"));
auto &v = *item;
after = [&v] {
  NotificationRequest r;
  r.message = "Saved 12 tracks";
  r.title = "Mix ready";
  v.post(r);
};
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/notification-center.yaml) An empty notification queue has no visible message.

```yaml
- type: notification-center
  tags: [sample]
  id: toasts
  max_visible: 3
  duration: 5
  position: top-right
```

**Try it.** Post several messages, advance the scheduler and inspect visible and historical counts. A choice that must be answered belongs in a dialog.

## canvas

Draw a miniature spectrum with a custom paint callback inside the built-in canvas. Each bar uses local coordinates and a second color for the peak.

![canvas rendered by the headless gallery](../assets/widgets/canvas.png)

**29 / Drawing** · [Properties and profiles](widget-reference.md#canvas) · [Python](../../examples/components/gallery.py#L296) · [C++](../../examples/components/gallery.cpp#L348) · [Index](#index)

```python
def canvas():
    v = w.CanvasWidget(C("equalizer"))

    def paint(painter, context):
        for x, height in enumerate([2, 3, 4, 2, 5, 4, 1, 3, 4, 2, 1, 3, 2, 5, 3, 2]):
            for y in range(height):
                color = Color.rgb(255, 185, 55) if y >= 3 else Color.rgb(80, 233, 197)
                painter.put(Point(2 * x, 4 - y), "█", 1, Style(fg=color))

    v.set_paint_callback(paint)
    return v
```

```cpp
auto item = std::make_unique<CanvasWidget>(config("sample"));
auto &v = *item;
v.set_paint_callback([](Painter &p, const CanvasRenderContext &) {
  int x = 0;
  for (int height : {2, 3, 4, 2, 5, 4, 1, 3, 4, 2, 1, 3, 2, 5, 3, 2}) {
    for (int y = 0; y < height; ++y) {
      Style s;
      s.fg = y >= 3 ? Color::rgb(255, 185, 55) : Color::rgb(80, 233, 197);
      p.put({x, 4 - y}, "█", 1, s);
    }
    x += 2;
  }
});
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/canvas.yaml) Each cell plots a number from the visible window. Try bar-chart or sparkline-ascii.

```yaml
- type: canvas
  tags: [sample]
  id: spark
  renderer: sparkline
  series: [0, 1, 2, 3, 4, 5, 6, 7, 6, 4, 2, 3, 6, 4, 1]
```

**Try it.** Shorten the available rectangle and check clipping. Keep I/O and state mutation out of paint. Compute new samples elsewhere and invalidate the view on the writer.

## agent-graph

Connect two tasks by ID. The second node depends on the first. The graph also projects state and details for the current selection.

![agent-graph rendered by the headless gallery](../assets/widgets/agent-graph.png)

**30 / Agent sessions** · [Properties and profiles](widget-reference.md#agent-graph) · [Python](../../examples/components/gallery.py#L309) · [C++](../../examples/components/gallery.cpp#L364) · [Index](#index)

```python
def agent_graph():
    v = w.AgentGraph(C("itinerary"))
    v.model.add_node(
        w.AgentGraphNode("plan", "Plan a picnic", state=w.AgentTaskState.SUCCEEDED)
    )
    v.model.add_node(
        w.AgentGraphNode(
            "pack", "Pack lunch", state=w.AgentTaskState.RUNNING, dependencies=("plan",)
        )
    )
    return v
```

```cpp
auto item = std::make_unique<AgentGraph>(config("sample"));
auto &v = *item;
AgentGraphNode plan{"plan", "Plan a picnic"}, pack{"pack", "Pack lunch"};
plan.state = AgentTaskState::Succeeded;
pack.state = AgentTaskState::Running;
pack.dependencies = {"plan"};
std::string error;
if (!v.model().add_node(plan, error) || !v.model().add_node(pack, error))
  throw std::runtime_error(error);
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/agent-graph.yaml)

```yaml
- type: agent-graph
  tags: [sample]
  id: tasks
```

**Try it.** Change the second task to a waiting state. Preserve the dependency ID when changing the label. Introduce a missing dependency in an isolated test and check the diagnostic.

## agent-composer

Edit a multiline request before handing it to a session. This example leaves the draft unsent.

![agent-composer rendered by the headless gallery](../assets/widgets/agent-composer.png)

**31 / Agent sessions** · [Properties and profiles](widget-reference.md#agent-composer) · [Python](../../examples/components/gallery.py#L322) · [C++](../../examples/components/gallery.cpp#L376) · [Index](#index)

```python
def agent_composer():
    v = w.AgentComposer(C("draft"))
    v.set_text("Plan a day trip by ferry.\nStart at the public market.")
    return v
```

```cpp
auto item = std::make_unique<AgentComposer>(config("sample"));
auto &v = *item;
v.set_text("Plan a day trip by ferry.\nStart at the public market.");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/agent-composer.yaml) Start with an empty composer. The Python plate includes a draft.

```yaml
- type: agent-composer
  tags: [sample]
  id: prompt
  history_capacity: 500
  persist_history: true
```

**Try it.** Check newline insertion separately from submit. Preserve the draft when admission fails. Do not clear it solely because a key reached the editor.

## agent-transcript

Append speaker-tagged blocks to a bounded conversation model. Explicit fixture timestamps explain the 1970 date in this capture.

![agent-transcript rendered by the headless gallery](../assets/widgets/agent-transcript.png)

**32 / Agent sessions** · [Properties and profiles](widget-reference.md#agent-transcript) · [Python](../../examples/components/gallery.py#L328) · [C++](../../examples/components/gallery.cpp#L382) · [Index](#index)

```python
def agent_transcript():
    v = w.AgentTranscript(C("messages"))
    v.model.append_block(w.TranscriptRole.USER, "Where do we meet?", 0)
    v.model.append_block(w.TranscriptRole.ASSISTANT, "By the pier, at sunrise.", 300)
    return v
```

```cpp
auto item = std::make_unique<AgentTranscript>(config("sample"));
auto &v = *item;
v.model().append_block(TranscriptRole::User, "Where do we meet?", 0);
v.model().append_block(TranscriptRole::Assistant,
                       "By the pier, at sunrise.", 300);
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/agent-transcript.yaml) No agent is attached. The empty transcript has no messages.

```yaml
- type: agent-transcript
  tags: [sample]
  id: session-log
  follow: true
  timestamp_mode: relative
```

**Try it.** Append another assistant block and compare it with streaming a chunk into the existing block. Keep message identity stable while rendering partial output.

## agent-diff-view

Load a one-hunk unified patch. The old and new line numbers belong to different files. A trace ID ties the preview to its operation.

![agent-diff-view rendered by the headless gallery](../assets/widgets/agent-diff-view.png)

**33 / Agent sessions** · [Properties and profiles](widget-reference.md#agent-diff-view) · [Python](../../examples/components/gallery.py#L335) · [C++](../../examples/components/gallery.cpp#L390) · [Index](#index)

```python
def agent_diff_view():
    v = w.AgentDiffView(C("review"))
    v.model.load_unified(
        "--- a/set.txt\n+++ b/set.txt\n@@ -1 +1 @@\n-Morning\n+Sunrise\n",
        "set.txt",
        "mix-1",
    )
    return v
```

```cpp
auto item = std::make_unique<AgentDiffView>(config("sample"));
auto &v = *item;
v.model().load_unified(
    "--- a/set.txt\n+++ b/set.txt\n@@ -1 +1 @@\n-Morning\n+Sunrise\n",
    "set.txt", "mix-1");
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/agent-diff-view.yaml)

```yaml
- type: agent-diff-view
  tags: [sample]
  id: patch
  mode: side-by-side
```

**Try it.** Change a hunk count and inspect the parse result. This is a review surface. Loading the patch leaves the filesystem untouched. Check the native file-heading encoding on this revision.

## agent-tool-inspector

Open a call, append its output and close it using monotonic timestamps. The duration column shows 155 minus 100 milliseconds.

![agent-tool-inspector rendered by the headless gallery](../assets/widgets/agent-tool-inspector.png)

**34 / Agent sessions** · [Properties and profiles](widget-reference.md#agent-tool-inspector) · [Python](../../examples/components/gallery.py#L345) · [C++](../../examples/components/gallery.cpp#L398) · [Index](#index)

```python
def agent_tool_inspector():
    v = w.AgentToolInspector(C("calls"))
    v.model.begin_call("c1", "playlist", "music.list", {}, "trace-1", 100)
    v.model.append_stdout("c1", "12 tracks")
    v.model.finish_call("c1", w.ToolCallStatus.SUCCEEDED, 155)
    return v
```

```cpp
auto item = std::make_unique<AgentToolInspector>(config("sample"));
auto &v = *item;
v.model().begin_call("c1", "playlist", "music.list",
                     nlohmann::json::object(), "trace-1", 100);
v.model().append_stdout("c1", "12 tracks");
v.model().finish_call("c1", ToolCallStatus::Succeeded, 155);
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/agent-tool-inspector.yaml)

```yaml
- type: agent-tool-inspector
  tags: [sample]
  id: tools
```

**Try it.** Compare the running row with the terminal state. The engines allocate narrow columns differently. Use the detail view for long arguments and sanitize them before display.

## agent-approval

Present a high-risk request through an attached approval registry. The example supplies an origin, operation, target, arguments, trace and timeout. It never performs a write.

![agent-approval rendered by the headless gallery](../assets/widgets/agent-approval.png)

**35 / Agent sessions** · [Properties and profiles](widget-reference.md#agent-approval) · [Python](../../examples/components/gallery.py#L353) · [C++](../../examples/components/gallery.cpp#L407) · [Index](#index)

```python
def agent_approval():
    v = w.AgentApproval(C("approval"))

    def request(registry):
        registry.create(
            ApprovalRequest(
                "export",
                "filesystem.write",
                "save-mix",
                "avui://app/demo/view/main/widget/editor",
                {"path": "mix.txt"},
                ApprovalOrigin(
                    ApprovalOriginKind.EXTERNAL,
                    "radio",
                    "1.0",
                    "stdio",
                    "mcp",
                    "local-process",
                ),
                ApprovalRisk.HIGH,
                "mix-1",
                "Write a playlist to disk",
                timeout_ms=60000,
            )
        )

    return v, request
```

```cpp
auto item = std::make_unique<AgentApproval>(config("sample"));
after = [&approvals] {
  using namespace avui::control;
  ApprovalRequest r;
  r.identifier = "export";
  r.capability = "filesystem.write";
  r.operation = "save-mix";
  r.target = "avui://app/demo/view/main/widget/editor";
  r.arguments = {{"path", "mix.txt"}};
  r.origin = {ApprovalOriginKind::External,
              "radio",
              "1.0",
              "stdio",
              "mcp",
              "local-process"};
  r.risk = ApprovalRisk::High;
  r.trace_id = "mix-1";
  r.consequences = "Write a playlist to disk";
  r.timeout_ms = 60000;
  approvals.create(r);
};
root = std::move(item);
```

[Standalone YAML screen](../demos/yaml/agent-approval.yaml) The first frame is empty until an approval request arrives.

```yaml
- type: agent-approval
  tags: [sample]
  id: consent
```

**Try it.** Let the request expire before submitting an answer. Recheck request identity and scope before execution. Never treat a highlighted Allow button as a grant.
