# The AVUI component manual

[Browse the searchable offline edition](components.html) · [Property tables](widget-reference.md) · [Full applications](../guides/gallery.md)

[![How a widget receives space and paints](../assets/diagrams/widget.svg)](../assets/diagrams/widget.png)

## How to read a plate

Each entry shows a real committed frame, the Python builder and the corresponding
C++ construction block. The source examples include the surrounding runtime.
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
Capture the committed screen as [described here](../guides/gallery.md)
and run `python examples/components/build_manual.py`. The builder checks the
catalog against `core_widget_registrations()`, verifies a nonempty Python
frame and checks for a PNG and native construction block. Compile and run
the C++ program separately. The check does not compare image pixels.

## Index
