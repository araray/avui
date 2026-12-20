# Illustration and capture index

[![A worker outcome reaches the UI](diagrams/worker.svg)](diagrams/worker.png)

The diagrams use editable SVG text, Lato and JetBrains Mono. Choose the
PNG column when your viewer lacks those fonts or blocks SVG. Each PNG
has the same base name and layout as its vector original. The diagrams
describe AVUI's code paths. The [component book](../reference/components.md)
shows real widget output, and the [application gallery](../guides/gallery.md)
explains the capture and animation settings.

| Subject | Editable source | Raster |
|---|---|---|
| Crossing the ABI boundary | [abi.svg](diagrams/abi.svg) | [PNG](diagrams/abi.png) |
| A transcript with a live draft | [agent.svg](diagrams/agent.svg) | [PNG](diagrams/agent.png) |
| Two independent AVUI engines | [architecture.svg](diagrams/architecture.svg) | [PNG](diagrams/architecture.png) |
| Select the least demanding output | [backend.svg](diagrams/backend.svg) | [PNG](diagrams/backend.png) |
| Replacing a two-cell grapheme | [cells.svg](diagrams/cells.svg) | [PNG](diagrams/cells.png) |
| Pick a runner by what you need | [cli.svg](diagrams/cli.svg) | [PNG](diagrams/cli.png) |
| Consent belongs to a specific action | [control.svg](diagrams/control.svg) | [PNG](diagrams/control.png) |
| Owning a native embedding | [cpp.svg](diagrams/cpp.svg) | [PNG](diagrams/cpp.png) |
| A sample becomes a visible row | [data.svg](diagrams/data.svg) | [PNG](diagrams/data.png) |
| From document to first frame | [document.svg](diagrams/document.svg) | [PNG](diagrams/document.png) |
| What reaches the terminal | [frame.svg](diagrams/frame.svg) | [PNG](diagrams/frame.png) |
| Review a changed snapshot | [golden.svg](diagrams/golden.svg) | [PNG](diagrams/golden.png) |
| One command, several ways in | [input.svg](diagrams/input.svg) | [PNG](diagrams/input.png) |
| A reversible migration | [migrate.svg](diagrams/migrate.svg) | [PNG](diagrams/migrate.png) |
| Locating latency in a frame | [observe.svg](diagrams/observe.svg) | [PNG](diagrams/observe.png) |
| Loading trusted extensions | [plugin.svg](diagrams/plugin.svg) | [PNG](diagrams/plugin.png) |
| Transport and control are separate | [protocol.svg](diagrams/protocol.svg) | [PNG](diagrams/protocol.png) |
| Python application ownership | [python.svg](diagrams/python.svg) | [PNG](diagrams/python.png) |
| Queue capacities and per-cycle budgets | [queue.svg](diagrams/queue.svg) | [PNG](diagrams/queue.png) |
| A recording is a test input | [record.svg](diagrams/record.svg) | [PNG](diagrams/record.png) |
| Which build is running? | [release.svg](diagrams/release.svg) | [PNG](diagrams/release.png) |
| Closing a session safely | [session.svg](diagrams/session.svg) | [PNG](diagrams/session.png) |
| From token to visible style | [style.svg](diagrams/style.svg) | [PNG](diagrams/style.png) |
| A deterministic test turn | [testing.svg](diagrams/testing.svg) | [PNG](diagrams/testing.png) |
| Reduce a failure to one boundary | [trouble.svg](diagrams/trouble.svg) | [PNG](diagrams/trouble.png) |
| A widget receives its rectangle | [widget.svg](diagrams/widget.svg) | [PNG](diagrams/widget.png) |
| Returning from a worker | [worker.svg](diagrams/worker.svg) | [PNG](diagrams/worker.png) |
| Selecting and updating YAML controls | [yaml.svg](diagrams/yaml.svg) | [PNG](diagrams/yaml.png) |

## Reusable frames

The [YAML applications](../guides/yaml-gallery.md) use live CLI output.
[Farol](screens/farol.png) shows local Linux telemetry.
[Travessia](animation/travessia.gif) and [Disco](animation/disco.gif)
animate actual keyboard interactions.

The controls in [widgets/](widgets/) are cropped vertically at the first
and last nonblank rows. Their retained horizontal space is useful for
checking alignment. [screens/](screens/) contains complete example frames.
The [animations](animation/) play through sampled commits. For exact timing
use a live example and the runtime's clock.

![The animated waterfront at Porto Alegre](animation/porto.gif)

The [brand masters](../../branding/README.md) and [print card](../reference/card/avui.pdf)
are kept separately so the application artwork can change without replacing
a logo or a print original.
