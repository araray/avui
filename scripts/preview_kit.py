"""Build reproducible downloads for a tagged source preview from the current checkout."""

import argparse
import hashlib
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SCREENS = (
    "hello",
    "declarative/farol",
    "declarative/git_activity",
    "declarative/live_stream",
    "declarative/studio/arco",
    "declarative/studio/disco",
    "declarative/studio/travessia",
)

README = """# AVUI {tag} · component book and gallery

Open `docs/reference/components.html` in a browser. Search by name and
switch between Python, C++ and YAML beside each specimen. Screenshots,
snippets and YAML downloads work offline. Further reading opens the
matching source on GitHub.

## Run a screen

Install the runner from the [same source tag]({source}/README.md#quick-start).
Use a terminal in the extracted kit directory and try these commands.

```sh
avui validate examples/hello.yaml
avui run examples/hello.yaml --render-once
avui explain-layout docs/demos/yaml/frame.yaml --widget '.sample'
```

Use `avui-run` in place of `avui` for the C++ runner. To explore the
35 individual controls, start in `docs/demos/yaml`. Each specimen has a
Ctrl+X binding to exit. Review each document before granting trust.

For a larger screen, try Arco, a festival timetable with Markdown and
charts, or Travessia, a ferry ticket counter.

```sh
avui run examples/declarative/studio/arco.yaml --trust trusted --theme sul --colors truecolor --no-persist
```

Farol reads live Linux data using Bash. Ramo uses Git in the current
directory. Check the provider arguments before running them. For setup,
key bindings and explanations see the [YAML guide]({source}/docs/guides/yaml-gallery.md).
"""


def kit(tag: str, out: Path) -> None:
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+", tag):
        raise ValueError("Expected a tag such as v1.0.0-rc.1")
    out.mkdir(parents=True, exist_ok=True)
    source = f"https://github.com/araray/avui/blob/{tag}"
    book = ROOT / "docs/reference/components.html"
    html = book.read_text(encoding="utf-8")
    files = {"LICENSE": (ROOT / "LICENSE").read_bytes()}
    # Keep the book's relative media and downloads. Point further reading
    # at the matching tag so a small kit can stand alone.
    for ref in sorted(set(re.findall(r'(?:src|href)="([^"]+)"', html))):
        if ref.startswith("#"):
            continue
        location, sep, fragment = ref.partition("#")
        path = (book.parent / location).resolve(strict=True)
        name = path.relative_to(ROOT).as_posix()
        if path.suffix in {".yaml", ".png", ".svg"}:
            files[name] = path.read_bytes()
        else:
            url = f"{source}/{name}{sep}{fragment}"
            html = html.replace(f'href="{ref}"', f'href="{url}"')
    for path in (ROOT / "docs/demos/yaml").glob("*.yaml"):
        if path.relative_to(ROOT).as_posix() not in files:
            raise ValueError(f"Specimen missing from the book: {path.name}")
    files["docs/reference/components.html"] = html.encode()
    files["README.md"] = README.format(tag=tag, source=source).encode()
    for screen in SCREENS:
        name = f"examples/{screen}.yaml"
        files[name] = (ROOT / name).read_bytes()
    base = f"avui-{tag}-examples"
    bundle = out / f"{base}.zip"
    with ZipFile(bundle, "w") as archive:
        for name, data in sorted(files.items()):
            entry = ZipInfo(f"{base}/{name}")
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    downloads = [bundle]
    for label, path in (
        ("reference-card", "docs/reference/card/avui.pdf"),
        ("trama", "branding/identity/avui-trama.pdf"),
    ):
        pdf = out / f"avui-{tag}-{label}.pdf"
        pdf.write_bytes((ROOT / path).read_bytes())
        downloads.append(pdf)
    (out / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
            for p in downloads
        ),
        encoding="ascii",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    kit(args.tag, args.output)
