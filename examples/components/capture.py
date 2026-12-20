"""Render the component manual's PNGs from the examples' committed cell grids.

Only this optional maintainer command needs Playwright, Chromium and fonts.
The regular examples and manual reader have no browser dependency.
"""

import argparse
import asyncio
from pathlib import Path

from avui.render import Attr, ColorKind, xterm_256_rgb
from gallery import PAGES, render

ASSETS = Path(__file__).resolve().parents[2] / "docs" / "assets" / "widgets"


def rgb(color, default):
    if color is None or color.kind == ColorKind.DEFAULT:
        return default
    if color.kind == ColorKind.RGB:
        channels = color.red, color.green, color.blue
    else:
        channels = xterm_256_rgb(color.index)
    return "#%02x%02x%02x" % channels


def snapshot(name):
    screen = render(name)
    rows = []
    visible = []
    for y, row in enumerate(screen.committed_canvas.rows()):
        runs = []
        for x, cell in enumerate(row):
            if cell.continuation:
                continue
            style = cell.style
            fg = rgb(style.fg, "#FFE4B3")
            bg = rgb(style.bg, "#101529")
            if style.attrs & Attr.REVERSE:
                fg, bg = bg, fg
            key = [fg, bg, int(style.attrs)]
            # Join adjacent cells with identical style, preserving blank columns.
            if runs and cell.width == 1 and runs[-1][3:] == key:
                runs[-1][1] += cell.grapheme
                runs[-1][2] += 1
            else:
                runs.append([x, cell.grapheme, cell.width, *key])
        if any(run[1].strip() for run in runs):
            visible.append(y)
        rows.append(runs)
    if not visible:
        raise ValueError(f"No visible rows in {name}")
    return screen.size.width, rows[visible[0] : visible[-1] + 1]


PAINT = r"""
({rows, flags}) => {
  const ctx = document.querySelector('canvas').getContext('2d', {alpha: false});
  ctx.fillStyle = '#101529';
  ctx.fillRect(0, 0, innerWidth, innerHeight);
  rows.forEach((row, index) => {
    const y = 24 + index * 24;
    for (const [column, text, columns, fg, bg, attrs] of row) {
      const x = 24 + column * 12, width = columns * 12;
      ctx.fillStyle = bg;
      ctx.fillRect(x, y, width, 24);
      if (attrs & flags.CONCEAL) continue;
      ctx.fillStyle = fg;
      ctx.globalAlpha = attrs & flags.DIM ? 0.7 : 1;
      ctx.font = (attrs & flags.ITALIC ? 'italic ' : '')
        + (attrs & flags.BOLD ? 700 : 500) + ' 20px "JetBrains Mono", monospace';
      if (/^▀+$/.test(text)) ctx.fillRect(x, y, width, 12);
      else if (/^█+$/.test(text)) ctx.fillRect(x, y, width, 24);
      else if (text.trim()) ctx.fillText(text, x, y + 19, width);
      if (attrs & (flags.UNDERLINE | flags.UNDERLINE_DOUBLE)) ctx.fillRect(x, y+22, width, 1);
      if (attrs & flags.UNDERLINE_DOUBLE) ctx.fillRect(x, y+20, width, 1);
      if (attrs & flags.STRIKE) ctx.fillRect(x, y+12, width, 1);
      ctx.globalAlpha = 1;
    }
  });
}
"""


async def capture(page, name):
    columns, rows = snapshot(name)
    width, height = columns * 12 + 48, len(rows) * 24 + 48
    await page.set_viewport_size({"width": width, "height": height})
    await page.set_content(
        "<style>body{margin:0;background:#101529}canvas{display:block}</style>"
        f'<canvas width="{width}" height="{height}"></canvas>'
    )
    await page.evaluate(PAINT, {"rows": rows, "flags": {a.name: int(a) for a in Attr}})
    return await page.screenshot(type="png")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("page", nargs="?", choices=[*PAGES, "all"], default="all")
    parser.add_argument("--output", type=Path, default=ASSETS, help="PNG directory")
    parser.add_argument("--browser", help="Path to an installed Chromium or Chrome")
    parser.add_argument(
        "--check", action="store_true", help="Compare bytes without writing"
    )
    args = parser.parse_args()
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        parser.error(
            "Install Playwright to capture images. See docs/guides/gallery.md."
        )

    if not args.check:
        args.output.mkdir(parents=True, exist_ok=True)
    names = list(PAGES) if args.page == "all" else [args.page]
    mismatches = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=args.browser)
        try:
            page = await browser.new_page()
            for name in names:
                png = await capture(page, name)
                target = args.output / (name + ".png")
                if args.check:
                    if not target.is_file() or target.read_bytes() != png:
                        mismatches.append(name)
                else:
                    target.write_bytes(png)
        finally:
            await browser.close()
    if mismatches:
        raise SystemExit("Different or missing PNGs: " + ", ".join(mismatches))
    print("Verified" if args.check else "Wrote", len(names), "component screenshots")


if __name__ == "__main__":
    asyncio.run(main())
