"""Parse and project a bounded diff through AVUI's library API."""

from __future__ import annotations

from avui.widget import WidgetConfig
from avui.widgets import AgentDiffModel, AgentDiffView, DiffViewMode


PATCH = """\
--- a/src/report.py
+++ b/src/report.py
@@ -1,5 +1,6 @@
 def render(records):
-    title = "Daily report"
+    title = "Live report"
     rows = normalize(records)
+    rows.sort(key=lambda row: row["severity"])
     return template(title, rows)
"""


def main() -> None:
    model = AgentDiffModel()
    model.load_unified(PATCH, "example-change", "example-trace")
    review = AgentDiffView(WidgetConfig("review"), model)

    print("INLINE")
    print(review.inline_view.export_text)

    review.set_mode(DiffViewMode.SIDE_BY_SIDE)
    print("\nOLD")
    print(review.old_view.export_text)
    print("\nNEW")
    print(review.new_view.export_text)

    state = review.inspect()["diff_view"]
    print(
        f"\n{state['hunk_position']} | projected rows={state['materialized_rows']} "
        f"| filesystem read-only={state['filesystem_read_only']}"
    )


if __name__ == "__main__":
    main()
