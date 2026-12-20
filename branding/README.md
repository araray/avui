# AVUI · Trama

![AVUI in woven block lettering above a rider crossing the pampa at sunset](logo/avui-trama-woven.png)

[Read the six-page identity guide](identity/avui-trama.pdf) · [Editable emblem](logo/avui-trama.svg) · [Terminal motion study](logo/avui-trama-terminal.gif) · [Palette](identity/palette.json)

Trama takes two familiar grids, the rows of a gaúcho pala and the cells of a
text terminal, and draws the same title on both. The little amber block after
the I carries the cursor into the landscape. The rider’s scarf, sunset and
lower edges of the type share the warm inks.

The woven image above is the approved original concept, generated with
ImageGen. The vector emblem is a new drawing of the design. It retains the
lettering, palette, landscape and textile bands in flat shapes. Use the
original for the wool texture and the vector for crisp edges in a header,
poster or print job. Neither SVG lettering nor the rider requires a font.

## Choose the artwork

| Surface | Editable | Raster | Print |
|---|---|---|---|
| Complete scene | [SVG](logo/avui-trama.svg) | [PNG](logo/avui-trama.png) | [PDF](logo/avui-trama.pdf) |
| Dark background | [SVG](logo/avui-wordmark.svg) | [PNG](logo/avui-wordmark.png) | [PDF](logo/avui-wordmark.pdf) |
| Light background | [SVG](logo/avui-wordmark-light.svg) | [PNG](logo/avui-wordmark-light.png) | [PDF](logo/avui-wordmark-light.pdf) |
| One dark ink | [SVG](logo/avui-ink.svg) | [PNG](logo/avui-ink.png) | [PDF](logo/avui-ink.pdf) |
| Reversed ink | [SVG](logo/avui-reverse.svg) | [PNG](logo/avui-reverse.png) | [PDF](logo/avui-reverse.pdf) |
| Small icon | [SVG](logo/avui-icon.svg) | [PNG](logo/avui-icon.png) | [PDF](logo/avui-icon.pdf) |
| Woven band | [SVG](logo/avui-border.svg) | [PNG](logo/avui-border.png) | [PDF](logo/avui-border.pdf) |
| Rider on dark | [SVG](logo/avui-rider.svg) | [PNG](logo/avui-rider.png) | [PDF](logo/avui-rider.pdf) |

For dark and light Markdown readers, use the complete scene with its own
background, or use a picture element that swaps the transparent wordmark.
Leave six grid units of space on each side of the freestanding wordmark.
At a width of 294 px, that means 12 px of padding. Between 147 and 293 px
use a single ink. Below that size use the A icon. Give a linked logo the
accessible name “AVUI”. Keep purely decorative bands out of the reading order.

## Identity sheets

| Plate | Original | Preview | Print |
|---|---|---|---|
| 01-trama | [SVG](identity/01-trama.svg) | [PNG](identity/01-trama.png) | [PDF](identity/01-trama.pdf) |
| 02-construction | [SVG](identity/02-construction.svg) | [PNG](identity/02-construction.png) | [PDF](identity/02-construction.pdf) |
| 03-variants | [SVG](identity/03-variants.svg) | [PNG](identity/03-variants.png) | [PDF](identity/03-variants.pdf) |
| 04-palette | [SVG](identity/04-palette.svg) | [PNG](identity/04-palette.png) | [PDF](identity/04-palette.pdf) |
| 05-type | [SVG](identity/05-type.svg) | [PNG](identity/05-type.png) | [PDF](identity/05-type.pdf) |
| 06-applications | [SVG](identity/06-applications.svg) | [PNG](identity/06-applications.png) | [PDF](identity/06-applications.pdf) |

The sheets use Lato and JetBrains Mono for editable copy. Install these before
reflowing text. Use the PDF to preserve the intended appearance. The six
principal swatches are joined by a deeper ridge blue and a lighter paper
color for reading surfaces. The downloadable colors are sRGB. They do not
change the runtime’s default theme.

## Export and check

From the repository root, with VectorCraft CLI on the path, export the master
at one pixel per document unit. For a larger raster change the scale to 2.

```sh
vectorcraft-cli run --in branding/logo/avui-trama.svg \
  --export branding/logo/avui-trama.png \
  --export branding/logo/avui-trama.pdf --scale 1
```

For a sheet with live text, use the same installed fonts and librsvg.

```sh
sheet=branding/identity/02-construction
rsvg-convert -o "$sheet.png" "$sheet.svg"
rsvg-convert -f pdf -o "$sheet.pdf" "$sheet.svg"
pdfunite branding/identity/0*.pdf branding/identity/avui-trama.pdf
```

Check the A counter, gap before the cursor and both edges of the woven
repeat at final size. Confirm that the light-ground wordmark still has a
dark face. Print a monochrome proof before using a single-ink version.
