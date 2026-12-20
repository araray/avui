# Python API surface compatibility

[![Python application ownership](assets/diagrams/python.svg)](assets/diagrams/python.png)

AVUI publishes its generated Python API manifest inside the wheel as
`avui/api_surface.json`. It expands the six curated facades named by
AVUI-PY-003 into one sorted record per exported spelling, including its
stable/provisional classification, definition source, runtime kind, and
callable signature.

The classification source is `python/api_surface_policy.toml`. Core surfaces
default to stable; the policy maps the file-04/file-05 staged layout and widget
families to provisional and explicitly preserves the baseline container and
widget spellings that share those modules. Every policy rule and override must
match a live export, so stale classification entries fail generation.

Use the generator directly:

```console
python scripts/generate_python_api_surface.py          # intentional refresh
python scripts/generate_python_api_surface.py --check  # fail on drift
python scripts/generate_python_api_surface.py --stdout
python scripts/generate_python_api_surface.py --compare previous.json
```

The comparison command permits provisional changes in a minor release. A
stable removal, downgrade, kind change, or breaking signature change requires
a major version increase; appending optional parameters is compatible. A
deprecation policy entry must name a distinct stable
replacement, a future semantic-version removal release, `DeprecationWarning`,
and a structured AVUI diagnostic code. Runtime code introducing that entry
must emit both the warning and diagnostic; there are currently no deprecated
curated names.

The ordinary Python test suite runs the drift, exact-export coverage,
classification, package-data, compatibility, and deprecation checks. CI
workflow changes remain intentionally deferred by the project owner.
