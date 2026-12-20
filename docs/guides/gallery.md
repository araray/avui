# Frames you can reproduce

## Launch from a YAML file

[![Farol reads Linux counters into a table and three gauges](../assets/screens/farol.png)](yaml-gallery.md)

Read the [Farol source](../../examples/declarative/farol.yaml) before
granting trust. In a Linux terminal, run the commands below with the
installed `avui` or replace it with `build/cpp/avui-run`.

```sh
avui explain-layout examples/declarative/farol.yaml --widget '.meter.lago'
avui run examples/declarative/farol.yaml --trust trusted --theme sul --colors truecolor --no-persist
```

| [Travessia · cross the Guaíba](../../examples/declarative/studio/travessia.yaml) | [Disco · edit a mixtape](../../examples/declarative/studio/disco.yaml) |
|---|---|
| [![A boat crosses to the moonlit shore](../assets/animation/travessia.gif)](yaml-gallery.md#travessia--a-focused-shortcut-across-two-views) | [![Shuffle, crossfade and dedication edits](../assets/animation/disco.gif)](yaml-gallery.md#disco--target-a-control-without-moving-focus) |

Follow the [YAML walkthrough](yaml-gallery.md) for the data path, tag
queries and keyboard checks. The [component book](../reference/components.html)
has a downloadable YAML screen and a first-frame preview for each widget.

## Draw a custom scene

[![A cheerful capivara and a bergamota in Pampa](../assets/screens/pampa.png)](../../examples/sul/README.md)

## Play the Sul collection

Choose a language and run [Sul](../../examples/sul/README.md) in a 108 × 36
truecolor terminal. In Python, `python examples/sul/sul.py pampa --live`
opens the meadow. With the standalone consumer built, `build/sul/sul pampa --live`
starts the C++ version. Press **2** for Baile, **3** for Cosmos and **1**
to return. Use **a** and **d** to change the highlighted row, **Space** to
freeze a frame and **q** to quit. These are custom cell surfaces. For an
ordinary selection list or a button, start with the
[35-component manual](../reference/components.md) instead.

| Baile · change a track | Cosmos · select a destination |
|---|---|
| ![Dancing color bars on a pink record deck](../assets/animation/baile.gif) | ![A kitten in orbit under a mint planet](../assets/animation/cosmos.gif) |

[Python drawing and input](../../examples/sul/sul.py) · [C++ drawing and input](../../examples/sul/sul.cpp) · [Play the Pampa loop](../assets/animation/pampa.gif)

## The waterfront

![Orla, a sunset over water with a weather panel, a chart and a list of crossings](../assets/screens/porto.png)

[Watch the water and the chart move](../assets/animation/porto.gif) · [Read the complete application](../demos/porto.py)

The skyline and water occupy **64 columns by 12 rows**. Each cell holds an
upper half block, `▀`. AVUI sets its foreground to one sample of the sky and
its background to the next. The 12 rows give the landscape 24 vertical
samples. The clock, numbers, destinations and bars are illustrative data.
Nothing here queries a weather service or a ferry schedule.

## Draw the waterfront

Run these commands from the repository root with an activated Python
environment containing the AVUI dependencies.

```sh
PYTHONPATH=python python docs/demos/porto.py --tick 7
PYTHONPATH=python python docs/demos/porto.py --live
```

The first command writes a plain-text projection. Color carries the two
samples in each cell, so a file of that text shows a rectangle of half blocks.
The second command needs a POSIX terminal with at least **108 × 32** cells.
Use a UTF-8 font with continuous block glyphs and truecolor for the pictured
result. Press a key to leave. On a smaller screen the demo asks for a resize.

Inspect `Orla.paint`. The top coordinate for cell `(x, y)` is `(x, 2*y)`.
A time-dependent value only changes the water below the horizon and the
heights of the bars. A blank space in the status panel still has a background.
The status names convey information without relying on the dot color.

Try changing the wave period in `scenery`. Capture ticks 0, 6, 12 and 18.
Compare **styles** in the water region. Comparing just `plain_text()` will
miss a color-only change. A good regression test fixes the sunset position
and checks that a foreground or background in the water changed.

![Frame lifecycle from layout through the backend transaction](../assets/diagrams/frame.svg)

`FramePipeline.mount` retains a paintable. The sample invalidates the viewport
on each tick to keep the example small. The pipeline still compares the
resulting cells before sending runs to the backend. For a large view, keep
the last and next bounds of a moving object and damage their union instead.
When a live commit reports a recoverable failure, the demo keeps the current
tick for a bounded retry. Notice the `finally` block that gives the terminal
back even after a failed frame.

## One dashboard, four kinds of state

![Seven synthetic shards, task dependencies, progress and a diff](../assets/screens/showcase.png)

[Source](../../examples/python/showcase.py) · `PYTHONPATH=python python examples/python/showcase.py --live`

Follow a single row across the table. Its shard name is the identity. A sort
can change its position without changing that identity. On the right, the
highlight belongs to a task waiting for approval. A status gauge represents
a quantity, and the diff has its own file and hunk cursor. A single global
“current row” would lose at least three of these meanings.

## See which state survives a change

| Exercise | Reproduce from the root | What to look for |
|---|---|---|
| [Move a card](../assets/animation/kanban_deck.gif) | `PYTHONPATH=python python examples/python/kanban_deck.py` | Compare the same card before and after the command. A lane count changes with it. |
| [Follow one timer](../assets/animation/focus_timer.gif) | `PYTHONPATH=python python examples/python/focus_timer.py` | The queue and the current phase belong to one timeline. |
| [Boot on virtual time](../assets/animation/boot_cinematic.gif) | `PYTHONPATH=python python examples/python/boot_cinematic.py` | Compare the last ordinary frame with the reduced-motion capture. |
| [Walk ten themes](../assets/animation/theme_parade.gif) | `PYTHONPATH=python python examples/python/theme_parade.py --live` | Layout stays recognizable when the token palette changes. |
| [Move through a million rows](../../examples/python/million_rows.py) | `PYTHONPATH=python python examples/python/million_rows.py` | The logical row count is much larger than the rendered viewport. |

![A middle viewport into the virtualized million-row ledger](../assets/screens/million_rows.png)

### Reproduce a cell capture

These screens are renderings of successful `HeadlessBackend` commits. The
capture reads `committed_canvas.rows()` from the committed frame. It
maps each lead cell to a column, uses the stored foreground, background and
attributes, and skips continuation cells. The PNG renderer uses 12 × 24
pixel cells, JetBrains Mono at 20 px, 24 px of outer margin and the Trama
ink/wool pair for terminal defaults. No extra UI text was painted over the
captures. The tour GIFs step through captured frames, so playback speed is
illustrative. Orla shows all 24 ticks. The example tours use their sampled
checkpoints.

For the palette tour use a truecolor profile. The default headless profile
has eight colors. On this checkout Solarized Light can reduce both text and
surface to the same index. To test that choice explicitly, create the backend
as follows before constructing the style engine.

```python
from dataclasses import replace
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.backend.capabilities import ColorLevel
from avui.core import Size

cfg = HeadlessConfig(Size(120, 30))
base = HeadlessBackend(cfg).capabilities
rgb = replace(base, color=replace(base.color, level=ColorLevel.TRUECOLOR))
backend = HeadlessBackend(cfg, profile=rgb)
```

### Refresh the component screenshots

The [capture command](../../examples/components/capture.py) calls the same
Python builders as the [component manual](../reference/components.md).
It reads the last committed grid and renders the rows containing content,
including any blank rows between them. A wide glyph occupies its original
number of columns. A cell with default colors inherits the Trama foreground
and background. A styled cell keeps the resolved colors from AVUI.

Use an environment with AVUI installed. Only screenshot maintenance requires
Playwright, a Chromium browser and the JetBrains Mono font. To try a single
control without changing the book, run these commands from the project root.

```sh
python -m pip install playwright
python -m playwright install chromium
python examples/components/capture.py frame --output build/preview
python examples/components/gallery.py frame
```

Compare `build/preview/frame.png` with the printed frame. Change the title
in the example and repeat. The label should move or clip according to the
assigned area. The canvas should keep its original width. For an installed
browser, skip the browser download and add `--browser /path/to/chrome` to
the capture commands.

Run the first command below to compare the whole collection without
writing files. The next two replace one approved image and rebuild the
manual. Omit the widget name to regenerate all images.

```sh
python examples/components/capture.py --check
python examples/components/capture.py frame
python examples/components/build_manual.py
```

The image check compares PNG bytes. Browser, font and platform changes
can affect antialiasing or compression. When a comparison fails, compare
the plain text, inspect the cells and regenerate into a preview directory
before replacing any pictures. The lighter `build_manual.py --check`
verifies the text and the presence of the frames without launching a browser.

![Dracula theme applied to a keyed table, token samples, gauges and labels](../assets/screens/theme_parade.png)

[Theme source](../../examples/python/theme_parade.py) · [Example catalog](../../examples/README.md) · [Debug a terminal](troubleshooting.md)
