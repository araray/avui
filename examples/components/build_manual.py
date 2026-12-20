"""Build the Markdown and offline component manuals from the runnable examples."""

import argparse
from html import escape
import inspect
import json
from pathlib import Path
import re
from textwrap import dedent

from avui.config import load_fully_validated_app
from avui.config.plain_render import render_plain_frame
from avui.registry import core_widget_registrations
from gallery import PAGES, render
from yaml_screens import documents

HERE = Path(__file__).resolve().parent
DOC = HERE.parents[1] / "docs" / "reference"
SOURCES = "../../examples/components"
CHAPTERS = {
    0: "Text and input",
    9: "Feedback",
    11: "Layout",
    20: "Collections",
    23: "Choices and overlays",
    28: "Drawing",
    29: "Agent sessions",
}


def pages(check):
    notes = json.loads((HERE / "notes.json").read_text(encoding="utf8"))
    cpp = (HERE / "gallery.cpp").read_text(encoding="utf8")
    registered = {widget.name for widget in core_widget_registrations()}
    if set(PAGES) != registered or set(notes) != registered:
        raise ValueError("Gallery, notes and registered widget names differ")
    screens = dict(documents(DOC / "widget-reference.md"))
    if set(screens) != registered:
        raise ValueError("YAML screen catalog differs from public widget types")
    destination = DOC.parent / "demos" / "yaml"
    if not check:
        destination.mkdir(parents=True, exist_ok=True)
    for i, (name, fn) in enumerate(PAGES.items()):
        if i in CHAPTERS:
            chapter = CHAPTERS[i]
        sample = re.search(
            r'  if \(name == "' + name + r'"\) \{\n(.*?)\n  \}', cpp, re.S
        )
        if not sample:
            raise ValueError(f"Missing C++ example for {name}")
        source, line = inspect.getsourcelines(fn)
        frame = DOC.parent / "assets" / "widgets" / (name + ".png")
        if not frame.is_file() or not render(name).plain_text().strip():
            raise ValueError(f"Missing frame for {name}")
        fragment, screen, note = screens[name]
        path = destination / f"{name}.yaml"
        if check:
            if path.read_text(encoding="utf8") != screen:
                raise SystemExit(f"Out of date: {path}")
        else:
            path.write_text(screen, encoding="utf8")
        app = load_fully_validated_app(path)
        if not app.ok or app.plan is None or app.source.document is None:
            raise ValueError(f"Invalid YAML screen: {path}")
        preview = "\n".join(
            line.rstrip()
            for line in render_plain_frame(
                app.plan, app.source.document, path
            ).splitlines()
        ).rstrip()
        if not preview and not note:
            raise ValueError(f"Empty first frame needs an explanation: {name}")
        yield dict(
            fragment=fragment,
            screen=screen,
            note=note,
            preview=preview,
            name=name,
            number=f"{i + 1:02}",
            chapter=chapter,
            py="".join(source).strip(),
            cpp=dedent(sample[1]),
            pyline=line,
            cppLine=cpp[: sample.start()].count("\n") + 1,
            purpose=notes[name][0],
            tryit=notes[name][1],
        )


def build(check):
    entries = list(pages(check))
    home = (HERE / "introduction.md.in").read_text(encoding="utf8").strip()
    md = [home]
    for heading in CHAPTERS.values():
        selected = [e for e in entries if e["chapter"] == heading]
        md.append(
            "**"
            + heading
            + "** · "
            + " · ".join(f"[{e['name']}](#{e['name']})" for e in selected)
        )
    sections = []
    for e in entries:
        n = e["name"]
        py = f"{SOURCES}/gallery.py#L{e['pyline']}"
        cc = f"{SOURCES}/gallery.cpp#L{e['cppLine']}"
        pic = f"../assets/widgets/{n}.png"
        yaml_path = f"../demos/yaml/{n}.yaml"
        note = f"<p>{escape(e['note'])}</p>" if e["note"] else ""
        preview = escape(e["preview"] or "(empty first frame)")
        md += [
            f"## {n}",
            e["purpose"],
            f"![{n} rendered by the headless gallery]({pic})",
            f"**{e['number']} / {e['chapter']}** · [Properties and profiles](widget-reference.md#{n}) · [Python]({py}) · [C++]({cc}) · [Index](#index)",
            f"```python\n{e['py']}\n```",
            f"```cpp\n{e['cpp']}\n```",
            (f"[Standalone YAML screen]({yaml_path}) " + e["note"]).rstrip(),
            f"```yaml\n{e['fragment']}\n```",
            "**Try it.** " + e["tryit"],
        ]
        sections.append(f"""<article id="{n}" data-section="{e["chapter"]}">
<div class="description"><small>{e["number"]} / {e["chapter"]}</small>
<h2><a href="#{n}">{n}</a></h2><p>{escape(e["purpose"])}</p>
<img src="{pic}" alt="{n} committed terminal frame from the Python gallery">
<div class="yaml-preview" hidden><strong>YAML · Python CLI first frame</strong>{note}<pre><code>{preview}</code></pre>
<a href="{yaml_path}" download>Download {n}.yaml</a></div>
<p class="hint"><strong>Try it</strong> {escape(e["tryit"])}</p>
<a href="widget-reference.md#{n}">Property reference ↗</a></div>
<div class="code"><div class="switch"><button data-lang="py" aria-pressed="true">Python</button>
<button data-lang="cpp" aria-pressed="false">C++17</button>
<button data-lang="yaml" aria-pressed="false">YAML</button></div>
<pre class="py"><code>{escape(e["py"])}</code></pre>
<pre class="yaml" hidden><code>{escape(e["screen"])}</code></pre>
<pre class="cpp" hidden><code>{escape(e["cpp"])}</code></pre></div></article>""")
    template = (HERE / "template.html").read_text(encoding="utf8")
    options = "".join(f"<option>{v}</option>" for v in CHAPTERS.values())
    page = template.replace("<!--OPTIONS-->", options).replace(
        "<!--ARTICLES-->", "\n".join(sections)
    )
    for filepath, content in [
        (DOC / "components.md", "\n\n".join(md) + "\n"),
        (DOC / "components.html", page),
    ]:
        if check:
            if filepath.read_text(encoding="utf8") != content:
                raise SystemExit(f"Out of date: {filepath}")
        else:
            filepath.write_text(content, encoding="utf8")
    print(f"Checked {len(entries)} registered components")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    build(parser.parse_args().check)
