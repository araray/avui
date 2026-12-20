# Sul • three scenes in two languages

![Pampa. A capybara balancing a bergamota under a bright sky](../../docs/assets/screens/pampa.png)

Welcome to an afternoon in the south of Brazil. Butterflies pass a sleepy
capivara. Switch the cartridge and the meadow becomes a record shop, then a
space station. All three scenes run from a terminal. The Portuguese prompts,
imaginary tracks and destinations are local fixtures. The player animates
meters without producing audio.

## Play

Use a UTF-8 truecolor terminal at least **108 columns × 36 rows**. The
Python live path uses POSIX. From the repository root with Python 3.11+
and the [native prerequisites](../../docs/guides/getting-started.md) available,
choose either implementation.

```sh
python -m pip install ./python
python examples/sul/sul.py pampa --live
```

```sh
cmake -S . -B build -DAVUI_BUILD_ANSI_VT=ON
cmake --build build --parallel 2
cmake --install build --prefix "$PWD/build/prefix"
cmake -S examples/sul -B build/sul -DCMAKE_PREFIX_PATH="$PWD/build/prefix"
cmake --build build/sul
build/sul/sul baile --live
```

| Key | Try this |
|---|---|
| `1`, `2`, `3` | Switch between [Pampa](../../docs/assets/animation/pampa.gif), [Baile](../../docs/assets/animation/baile.gif) and [Cosmos](../../docs/assets/animation/cosmos.gif) |
| `a` / `d` | Step through three choices. Read the location, artist or destination under the highlight. Selection wraps and restarts the motion cycle |
| Space | Freeze the current animation. Watch the footer change from ATIVO to PAUSA |
| `q` | Release the terminal and exit |

![Baile. A smiling record, playlist and equalizer](../../docs/assets/animation/baile.gif)

## Rebuild one screen in your head

Both [Python](sul.py) and [C++](sul.cpp) read [the same art book](art.json).
A palette letter indexes one RGB triplet. Two rows become one row of `▀`
characters, with the upper color in the foreground and lower color in the
background. The art is **108 × 72 samples**. A moving butterfly changes
just a few samples. A song choice changes the highlighted line and the
heights of the 23 equalizer bars.

Each implementation builds its own cell rows, inserts the captions and
groups adjacent cells of the same style in a single `write_run`. All captions
use one-column graphemes. Revisit [cell width](../../docs/assets/diagrams/cells.svg)
before adding emoji or wide text. The selection stripes here are hand-drawn
art. Use the [built-in controls](../../docs/reference/widget-reference.md)
when a surface needs focus, selection models and command dispatch.

On a live terminal the driver skips unchanged rows. Each changed scanline has
a separate commit, with bounded retries for a busy terminal. This limits
the burst of truecolor bytes sent through a nonblocking PTY. A scene switch
can therefore appear progressively. In memory the whole scene commits in
one transaction. Both drivers release the backend on exceptional exits.

![Cosmos. An astronaut cat waving under the rings](../../docs/assets/screens/cosmos.png)

## Compare a frame

Omit `--live` for deterministic plain text. Choose `--tick 0` through `15`
and `--choice 0` through `2`. The headless output deliberately loses color,
so half-block art becomes a field of identical glyphs. Use this check for
captions, placement and width. Compare the stored cell styles separately
when changing a palette.

```sh
python examples/sul/sul.py cosmos --choice 2 --tick 13 > build/python.txt
build/sul/sul cosmos --choice 2 --tick 13 > build/native.txt
diff -u build/python.txt build/native.txt
```

The [gallery](../../docs/guides/gallery.md) explains how a successful
headless commit becomes a color screenshot. The stills use choice zero at
ticks 2, 4 and 3 respectively. The animations also advance the selection at
ticks 6 and 12 to demonstrate the control.
