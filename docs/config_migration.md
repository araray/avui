# Migrating AVUI2 configuration

[![A reversible migration](assets/diagrams/migrate.svg)](assets/diagrams/migrate.png)

AVUI/Python can migrate the two legacy AVUI2 YAML forms documented by the
restored specification:

- serialized window layouts using `class`, monolithic `state`, and named color
  enums;
- runnable system-monitor layouts using `type`, nested `command` objects, and
  raw color-pair numbers.

Run:

```sh
avui config migrate legacy-layout.yaml --to avui.app/v1
```

The command never changes the source. By default it creates
`legacy-layout.avui.yaml` beside it. Use `--out PATH` to choose another new
file; an existing destination is refused. A `.json` destination selects JSON,
and every other suffix selects YAML. The generated document passes the current
ten-stage v1 validation pipeline before it is published.

Use `--format json` for the stable `avui.migration-report/v1` report:

```sh
avui config migrate system-monitor.yaml \
  --to v1 \
  --out migrated/system-monitor.yaml \
  --format json
```

`1`, `v1`, and `avui.app/v1` select the same current target. No v1-to-v1
identity migration is reported: the applied chain names the detected legacy
dialect and the v1 target.

## What is automatic

The migrator preserves stable IDs, tags, titles, label content, progress
ranges, list items, static table rows, multiline text, and legacy
geometry/state/color data. Windows become responsive `View` → `Frame` →
vertical `Stack` trees, with legacy heights retained as bounded track hints.
All six shipped AVUI2 component classes map to current widgets: Label, Button,
ListView, ProgressBar, Table, and TextView. Unknown fields are retained under
explicit `x-avui2-*` extension keys and listed as manual work; they are not
silently discarded. An unknown custom component class fails with
`config.migration_widget_unsupported` instead of producing a placeholder.

AVUI2 did not serialize Button callables. Such buttons keep their label but are
disabled until a registered command is assigned. Editable legacy TextBox
content is preserved visibly in a TextView and reported for manual selection of
an application-owned TextArea buffer; the migrator does not invent an editor
ownership/lifetime policy. Index-based list/table cursor and selection state is
preserved as inert extension data for conversion to stable keys.

Safe string commands are tokenized into `argv` command providers with shell
mode absent. Scalar output is projected from the parser record before numeric
conversion, while table batches bind directly to their model. Progress values
and table rows therefore receive executable current bindings rather than only
schema-valid declarations. The report assigns `high`, `medium`, or `low`
confidence to each mapping and separately counts manual actions.

## Security quarantine

Commands containing shell syntax, invoking a shell interpreter, or failing
safe tokenization are not converted into executable providers. Their source is
retained only in `x-avui2-quarantined-command` with `enabled: false`, and the
report requires manual security review. Legacy callbacks and unresolved
behavior fields are likewise reported as manual actions and never serialized
as executable callables.

Review quarantined process capabilities before reconstructing behavior. Prefer
an explicit `argv` provider and a typed parser/binding when the command can run
without a shell.

## Library API

The pure transformation is also available without filesystem effects:

```python
from avui.config import migrate_legacy_document

result = migrate_legacy_document(
    legacy_mapping,
    source="legacy-layout.yaml",
    target="avui.app/v1",
)

current_document = result.document
machine_report = result.report.to_json()
manual_actions = result.report.manual_actions
```

`detect_legacy_dialect()` is available for inspection. Unsupported targets,
non-mapping sources, and unrecognized dialects raise `ConfigMigrationError`, a
structured `ConfigurationError` with a stable code, JSON context, and
remediation.

## AVUI2 acceptance coverage

AVUI/Python's AC-21 set now covers both real dialects and every archived
component class, normalized-tree comparison, an exact headless visual golden,
40×12 through 120×40 terminal sizes, focus/list navigation, unresolved action
behavior, live safe-provider output reaching a bound ProgressBar, shell
quarantine, callback/unmapped-field reporting, source preservation, report
shape, and complete current-schema validation. The required human-readable
shell/process decision record is in
[`migration_security_review.md`](migration_security_review.md).

This completes the AVUI2 fixture-validation portion of AC-21 for the Python
migrator. AC-21 and AVUI-MAINT-027 remain partial overall because the restored
scenario also requires original AVUI 1.x fixtures, legacy tag-operation
migrations, and an unattended machine-readable scenario result. The native C++
migration command is also separate remaining work, as tracked in
[`progress_matrix.md`](progress_matrix.md).
