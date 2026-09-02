# Migrating AVUI2 configuration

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
ranges, table columns, and legacy geometry/state/color data. Windows become
responsive `View` → `Frame` → vertical `Stack` trees. Known component classes
become current Label, ProgressBar, Table, or Button widgets. Unknown fields are
retained under explicit `x-avui2-*` extension keys and listed as manual work;
they are not silently discarded.

Safe string commands are tokenized into `argv` command providers with shell
mode absent. Progress values and table rows receive current bindings and model
declarations. The report assigns `high`, `medium`, or `low` confidence to each
mapping and separately counts manual actions.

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

## Current acceptance boundary

Both real AVUI2 dialect fixtures, safe command conversion, shell quarantine,
callback/unmapped-field reporting, source preservation, report shape, and
current-schema validation are automated. The larger AC-21 qualification set
still needs normalized-tree goldens, headless visual snapshots, interactive
action/focus/navigation cases, provider-output fixtures, and a terminal-size
matrix. Those remaining checks are tracked explicitly in
[`progress_matrix.md`](progress_matrix.md); the migration command does not
claim they are complete.
