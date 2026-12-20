"""Build standalone, provider-free YAML controls from the widget reference."""

from pathlib import Path
import re
from textwrap import indent

import yaml

# Load only the model the reference fragment actually uses. Keep these
# snippets human-readable in each generated, independently runnable file.
MODELS = {
    "demo.cpu": "  demo.cpu: {type: scalar, value_type: float, value: 68}",
    "demo.items": """  demo.items:
    type: keyed-list
    key: label
    values: [{label: Orla}, {label: Redenção}, {label: Bom Fim}]""",
    "demo.table": """  demo.table:
    type: table
    key: mount
    columns:
      - {key: mount, name: Location, type: string, width: "fr(1)"}
      - {key: used, name: Used, type: string, width: "cells(12)"}
    values: [{mount: /, used: 42G}, {mount: /data, used: 18G}]""",
    "demo.tree": """  demo.tree:
    type: tree
    node_key: id
    parent_key: parent
    values:
      - {id: poa, parent: null, label: Porto Alegre}
      - {id: orla, parent: poa, label: Orla}""",
    "demo.stream": """  demo.stream:
    type: stream
    key: id
    values:
      - {id: 1, text: "First stop: Orla"}
      - {id: 2, text: "Next stop: Redenção"}""",
}

NOTES = {
    "agent-approval": "The first frame is empty until an approval request arrives.",
    "agent-composer": "Start with an empty composer. The Python plate includes a draft.",
    "agent-transcript": "No agent is attached. The empty transcript has no messages.",
    "canvas": "Each cell plots a number from the visible window. Try bar-chart or sparkline-ascii.",
    "dialog": "The dialog starts closed. The Python plate opens it after mounting.",
    "markdown-view": "The heading creates a TOC entry. The link emits an intent and opens no browser.",
    "notification-center": "An empty notification queue has no visible message.",
    "text-area": "An empty editor starts with no text. Type into the live control.",
}


def documents(reference: Path):
    for section in reference.read_text(encoding="utf-8").split("\n### `")[1:]:
        name = section.split("`", 1)[0]
        block = re.search(r"```yaml\n(.*?)```", section, re.S)
        if not block:
            raise ValueError(f"Missing YAML for {name}")
        fragment = block[1].strip()
        # Reference actions can require an application service. Use built-in
        # behavior here so a stand-alone example has no unresolved handlers.
        if name == "button":
            fragment = (
                "- type: button\n  id: close\n  text: Quit\n  command: command:app.quit"
            )
        elif name in ("checkbox", "radio-group"):
            fragment = re.sub(r"\n  command: [^\n]+", "", fragment)
        fragment = fragment.replace("\n  id:", "\n  tags: [sample]\n  id:", 1)
        if yaml.safe_load(fragment)[0]["type"] != name:
            raise ValueError(f"Wrong YAML for {name}")
        models = [s for k, s in MODELS.items() if f"model:{k}" in fragment]
        if name == "markdown-view":
            models = [
                """  demo.stream:
    type: stream
    values:
      - text: |
          # Orla ao entardecer

          **Next stop** • Redenção

          - 18h  Feira
          - 20h  Música no cais

          [See the programme](https://example.org/agenda)"""
            ]
        if name == "menu":
            models = [
                """  demo.items:
    type: keyed-list
    key: label
    values: [{label: tools}, {label: divider}, {label: Help}]"""
            ]
        model_block = "\nmodels:\n" + "\n".join(models) + "\n" if models else ""
        note = NOTES.get(name, "")
        header = f"# {note}\n" if note else ""
        screen = f"""{header}schema: avui.app/v1
application: {{name: {name}, id: org.avui.sample-{name}, profile: trusted}}
{model_block}
keymaps:
  - {{key: Ctrl+X, command: command:app.quit}}

views:
  main:
    children:
{indent(fragment, "      ")}
"""
        yield name, (fragment, screen, note)
