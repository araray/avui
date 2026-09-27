# Diff review (reference application)

The fifth agent reference app (Table 16.14 row 13): the side-by-side
`AgentDiffView` with keyboard-complete review. A bounded
`AgentDiffModel` loads a unified diff in one pass; the view projects it
in **inline** and **side-by-side** modes with syntax-agnostic line
classes and intra-line **changed spans** computed from the diff itself;
**hunk-index navigation** (`diff.hunk.next`/`diff.hunk.previous`,
`]`/`[`) reports an honest `hunk N/M` position and clamps at the ends;
scrolling is synchronized across the paired panes; and
`diff.apply`/`diff.reject` are routed through a host
`DiffReviewActionService` into the approval overlay, where the **same
diff is the preview payload** — the operator reviews one rendering, not
two — before any decision is recorded. The viewer is read-only by
construction; nothing is ever written except through the approved
command.

The corpus is deterministic text: a three-hunk review diff across two
files with intra-line changes, an empty source, and an oversize
six-hunk diff against a hunk bound of four (dropped hunks counted,
model marked truncated, apply refused outright).

## Run

```sh
# Python (from the repository root)
PYTHONPATH=python python examples/reference/diff_review/diff_review.py
```

```sh
# C++ twin (against a built or installed AVUI package)
cmake -S examples/reference/diff_review -B build-diff-review \
      -DCMAKE_BUILD_TYPE=Debug -DCMAKE_PREFIX_PATH=<avui-install>
cmake --build build-diff-review -j4
./build-diff-review/diff_review
```

Both realizations print phase frames (empty, inline, side-by-side,
hunk-3, approval-pending, applied, empty-diff, oversize, too-small)
followed by one canonical JSON summary. Exit code 0 only when every
scenario outcome holds. In the C++ twin the apply/reject route is
exercised through the same `DiffReviewActionService` seam (decisions
recorded by the host route); the full overlay lifecycle around that
seam is exercised end to end by the approval-flow app.

## Test

```sh
cd python && pytest ../examples/reference/diff_review -q
```

## Scenario families

AC-AGENT (Table 16.6): the diff-viewer contract of [file 09, §10.3.3] —
side-by-side and inline modes, syntax-agnostic highlighting,
hunk-index navigation, virtualized bounded rendering, apply/reject
routed through the approval overlay, and no direct write path
(AVUI-AGT-014 — AC-12 fixtures). AC-INPUT (Table 16.6):
keyboard-complete review actions through the semantic commands and the
keymap (AC-05 fixtures). Cited by the acceptance pack for reference
apps once registered (I07).

## Visible states

empty (no diff — the shared empty presentation state), inline,
side-by-side with synchronized scroll and changed spans,
approval-pending (the apply request presented over the review with the
same diff), decided (applied `allow` / rejected `deny`), empty-diff
(load of an empty source; apply refused), oversize/truncated (dropped
hunks counted; apply refused), too-small (below the 20x5 minimum;
shared centered message).

## Language coverage

Python (primary) and the C++ twin (`diff_review.cpp` +
`CMakeLists.txt`), both verified headlessly: projections, navigation,
changed spans, empty and oversize refusals, and the export round trip
run in both realizations. Note: the C++ twin's rendered frames show a
mojibake line-number separator inherited from the C++ `numbered()`
helper (`cpp/src/widgets/agent_diff_view.cpp`) where the Python
realization renders U+2502 — a cross-realization display parity
defect reported to the owning subsystem (see the B07-R3 handoff), not
worked around here.
