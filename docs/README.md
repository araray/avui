# AVUI documentation

[![Pampa, the first cartridge in the Sul collection](assets/screens/pampa.png)](../examples/sul/README.md)

[Getting started](guides/getting-started.md) · [Search the component book](https://x-y.dev/projects/avui/components/) · [Markdown edition](reference/components.md) · [Print the reference card](reference/card/avui.pdf) · [All guides](guides/README.md)

## Pick a starting point

| I want to… | Follow this route | Where to see the result |
|---|---|---|
| Run a screen entirely from YAML | [Illustrated applications](guides/yaml-gallery.md) → [select by tag](guides/yaml-gallery.md#select-widgets-by-tag) | [Farol](assets/screens/farol.png) · [35 standalone YAML files](demos/yaml/) |
| Build a first application | [Install](guides/getting-started.md) → [change a binding](guides/recipes.md) → [run and inspect](guides/usage.md) | [hello.yaml](../examples/hello.yaml) |
| Learn the controls one by one | [Component manual](reference/components.md) → [properties by type](reference/widget-reference.md) → [keyboard and focus](guides/keyboard-input.md) | [Python and C++ specimen programs](../examples/components/) |
| Build a dashboard | [Data sources](reference/data-reference.md) → [configuration](reference/config-reference.md) → [commands](reference/command-reference.md) | [Morning briefing](../examples/declarative/morning_briefing.yaml) |
| Embed a native screen | [Install targets](guides/embedding-cpp.md) → [header index](reference/api-cpp.md) → [ABI and bindings](guides/abi-bindings.md) | [Writer handoff](demos/native/) |
| Integrate an asyncio host | [Python package](guides/python-package.md) → [API index](reference/api-python.md) → [workers](python_workers.md) | [Tested callback](demos/handoff.py) |
| Build an agent console | [Agent surfaces](guides/agent-harness.md) → [protocols](guides/protocols.md) → [permissions](guides/security.md) | [Approval presenter](reference/components.md#agent-approval) |
| Diagnose an installation | [Command manual](guides/cli.md) → [troubleshooting](guides/troubleshooting.md) → [platform behavior](guides/portability.md) | `avui doctor --format json` |
| Preserve a session | [Snapshots and replay](guides/persistence.md) → [recovery](crash_recovery.md) → [migration](guides/migration.md) | [Paired recording recipe](guides/usage.md#headless-testing) |
| Contribute a feature | [Architecture](guides/architecture.md) → [extension points](guides/plugins.md) → [testing](guides/testing.md) | [Contributor guide](../CONTRIBUTING.md) |

## A page from the component book

![A framed record sleeve with a caption and footer](assets/widgets/frame.png)

The border, title and footer come from the built-in `Frame`. The label
is a child. To see which cells belong to the frame, remove the padding
and rerun either builder. Then replace the label with a stack and ask
the parent for more height. The [frame entry](reference/components.md#frame)
shows both builders. The [layout diagram](assets/diagrams/widget.svg)
explains how the child gets its final rectangle.

## Three ways to inspect the same change

[![The frame pipeline between layout and backend commit](assets/diagrams/frame.svg)](assets/diagrams/frame.png)

1. Inspect the **document**. `validate` checks it, `inspect` exposes its
   structure and `explain-layout` isolates the requested rectangle.
2. Inspect the **runtime**. Observe model state, focus and command
   enablement. Use [observability](guides/observability.md) to distinguish
   a delayed producer from a blocked writer.
3. Inspect the **frame**. Compare the text projection first, then the
   styles and widths of the cells that changed. The [gallery](guides/gallery.md)
   explains how the images and short loops were captured.

## Explore a full application

[Wairu NEXT](https://x-y.dev/projects/wairu/next/) presents the same agent
workflows in four different views. Switch the view while keeping the screen
fixed, then compare the [agent components](guides/agent-harness.md) with
the [YAML gallery](guides/yaml-gallery.md).

For a local copy of the component book, open [components.html](reference/components.html)
from your checkout. Keep the accompanying image and demo directories in place.

For illustration sources see [the workflow collection](assets/README.md).
For logos, palette, print files and the six identity plates see
[Trama](../branding/README.md).
