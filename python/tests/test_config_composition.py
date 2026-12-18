"""Python composition/interpolation parity tests (AVUI-CFG-016…020/027)."""

from __future__ import annotations

from pathlib import Path

from avui.config import (
    CompositionOptions,
    Diagnostic,
    SourceResult,
    load_composed_app,
)


def write(root: Path, relative: str, contents: str | bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(contents, bytes):
        path.write_bytes(contents)
    else:
        path.write_text(contents, encoding="utf-8")
    return path


def diagnostic_count(result: SourceResult, code: str) -> int:
    return sum(item.code == code for item in result.diagnostics)


def diagnostic(result: SourceResult, code: str) -> Diagnostic | None:
    return next((item for item in result.diagnostics if item.code == code), None)


# Covers AVUI-CFG-018: typed overlay substitution — mappings
# deep-merge, sequences/scalars replace, !append concatenates, and
# type mismatches name both files (two tests below).
def test_imports_deep_merge_replace_and_namespace_declarations(
    tmp_path: Path,
) -> None:
    child = write(
        tmp_path,
        "child.yaml",
        """
schema: avui.app/v1
application: {name: Child, id: com.example.child, profile: core}
providers: {source: {type: static}}
models: {rows: {type: table, source: "provider:source"}}
bindings:
  - {id: feed, source: "provider:source", target: "widget:status.text"}
themes: [{name: slate, styles: {}}]
views:
  main:
    children: [{type: label, id: status, text: "provider:source"}]
x-list: [child]
x-map: {from-child: true}
""",
    )
    root = write(
        tmp_path,
        "app.yaml",
        """
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports: [{from: "file:child.yaml", as: metrics}]
x-list: [root]
x-map: {from-root: true}
""",
    )
    result = load_composed_app(root)
    assert result.ok
    assert result.document is not None
    value = result.document.value
    assert value["application"]["name"] == "Root"
    assert "metrics/source" in value["providers"]
    assert value["models"]["metrics/rows"]["source"] == "provider:metrics/source"
    assert value["bindings"][0] == {
        "id": "metrics/feed",
        "source": "provider:metrics/source",
        "target": "widget:metrics/status.text",
    }
    assert value["themes"][0]["name"] == "metrics/slate"
    assert value["views"]["metrics/main"]["children"][0]["id"] == "metrics/status"
    assert value["x-list"] == ["root"]
    assert value["x-map"] == {"from-child": True, "from-root": True}
    provider_path = "/providers/metrics~1source/type"
    assert result.document.location_for(provider_path).file == str(child)
    assert result.document.import_chain_for(provider_path)[0].file == str(root)


def test_append_tag_concatenates_at_either_overlay_boundary(tmp_path: Path) -> None:
    write(
        tmp_path,
        "base.yaml",
        "schema: avui.app/v1\napplication: {name: Base, id: com.example.base, profile: core}\nx-values: [base]\n",
    )
    write(
        tmp_path,
        "extra.yaml",
        "schema: avui.app/v1\napplication: {name: Extra, id: com.example.extra, profile: core}\nx-values: !append [extra]\n",
    )
    root = write(
        tmp_path,
        "app.yaml",
        """
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports: [{from: base.yaml}, {from: extra.yaml}]
x-values: !append [root]
""",
    )
    result = load_composed_app(root)
    assert result.ok
    assert result.document is not None
    assert result.document.value["x-values"] == ["base", "extra", "root"]


def test_merge_type_mismatch_names_both_locations(tmp_path: Path) -> None:
    child = write(
        tmp_path,
        "child.yaml",
        "schema: avui.app/v1\napplication: {name: Child, id: com.example.child, profile: core}\nx-shape: [one]\n",
    )
    root = write(
        tmp_path,
        "app.yaml",
        "schema: avui.app/v1\napplication: {name: Root, id: com.example.root, profile: core}\nimports: [{from: child.yaml}]\nx-shape: {two: true}\n",
    )
    result = load_composed_app(root)
    mismatch = diagnostic(result, "AVC-IMPORT-TYPE")
    assert mismatch is not None
    assert mismatch.object_path == "/x-shape"
    assert str(child) in mismatch.message
    assert str(root) in mismatch.message


def test_import_cycle_reports_full_path_and_chain(tmp_path: Path) -> None:
    first = write(
        tmp_path,
        "first.yaml",
        "schema: avui.app/v1\napplication: {name: First, id: com.example.first, profile: core}\nimports: [{from: second.yaml}]\n",
    )
    second = write(
        tmp_path,
        "second.yaml",
        "schema: avui.app/v1\napplication: {name: Second, id: com.example.second, profile: core}\nimports: [{from: first.yaml}]\n",
    )
    result = load_composed_app(first)
    cycle = diagnostic(result, "AVC-IMPORT-CYCLE")
    assert cycle is not None
    assert str(first) in cycle.message and str(second) in cycle.message
    assert [site.file for site in cycle.import_chain] == [str(first), str(second)]


# Covers AVUI-CFG-017: network imports are disabled by default — the
# https:// source fails closed as AVC-IMPORT-NETWORK.
def test_import_sources_roots_and_bounds_are_closed(tmp_path: Path) -> None:
    write(
        tmp_path,
        "child.yaml",
        "schema: avui.app/v1\napplication: {name: Child, id: com.example.child, profile: core}\nx-child: true\n",
    )
    root = write(
        tmp_path,
        "nested/app.yaml",
        """
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports:
  - {from: ../../outside.yaml}
  - {from: ""}
  - {from: "https://example.invalid/config.yaml"}
  - {from: "pkg:charts@^1.4", as: charts}
""",
    )
    result = load_composed_app(
        root, CompositionOptions(file_roots=[tmp_path / "nested"])
    )
    assert diagnostic_count(result, "AVC-IMPORT-PATH") == 2
    assert diagnostic(result, "AVC-IMPORT-NETWORK") is not None
    assert diagnostic(result, "AVC-IMPORT-PACKAGE") is not None

    limited_root = write(
        tmp_path,
        "limit.yaml",
        "schema: avui.app/v1\napplication: {name: Root, id: com.example.root, profile: core}\nimports: [{from: child.yaml}]\n",
    )
    depth = load_composed_app(limited_root, CompositionOptions(max_import_depth=0))
    assert diagnostic(depth, "AVC-IMPORT-LIMIT") is not None
    byte_limit = (
        limited_root.stat().st_size + (tmp_path / "child.yaml").stat().st_size - 1
    )
    bounded = load_composed_app(
        limited_root, CompositionOptions(max_expanded_bytes=byte_limit)
    )
    assert diagnostic(bounded, "AVC-IMPORT-LIMIT") is not None
    assert bounded.document is not None
    assert "x-child" not in bounded.document.value


def test_interpolation_is_typed_explicit_and_non_recursive(tmp_path: Path) -> None:
    root = write(
        tmp_path,
        "app.yaml",
        """
schema: avui.app/v1
application: {name: Interpolation, id: com.example.interpolation, profile: core}
x-values:
  env_whole: "${env:USER_NAME}"
  arg_whole: "${arg:answer}"
  arg_object: "${arg:structured}"
  cfg_whole: "${cfg:x-values.arg_whole}"
  cfg_pointer: "${cfg:/x-values/arg_whole}"
  cfg_secret: "${cfg:x-values.secret}"
  cfg_secret_embedded: "copy ${cfg:x-values.secret}"
  copied_object: "${cfg:x-values.original_object}"
  embedded: "hello ${env:USER_NAME}; answer=${arg:answer}"
  fallback: "${env:ABSENT:-safe-default}"
  non_recursive: "${env:LITERAL_EXPRESSION}"
  original_object: {nested: "${secret:vault/object-key}"}
  secret: "${secret:vault/database/password}"
  secret_embedded: "token ${secret:vault/api-token}"
""",
    )
    environment = {
        "USER_NAME": "Ada",
        "LITERAL_EXPRESSION": "${arg:answer}",
    }
    options = CompositionOptions(
        arguments={"answer": 42, "structured": {"nested": True}},
        environment=environment.get,
    )
    result = load_composed_app(root, options)
    assert result.ok
    assert result.document is not None
    values = result.document.value["x-values"]
    assert values["env_whole"] == "Ada"
    assert values["arg_whole"] == values["cfg_whole"] == values["cfg_pointer"] == 42
    assert values["arg_object"] == {"nested": True}
    assert values["embedded"] == "hello Ada; answer=42"
    assert values["fallback"] == "safe-default"
    assert values["non_recursive"] == "${arg:answer}"
    assert values["cfg_secret"] == "${secret:vault/database/password}"
    assert values["cfg_secret_embedded"] == "copy ${secret:vault/database/password}"
    assert values["copied_object"] == values["original_object"]
    assert result.document.secret_paths == {
        "/x-values/cfg_secret",
        "/x-values/cfg_secret_embedded",
        "/x-values/copied_object/nested",
        "/x-values/original_object/nested",
        "/x-values/secret",
        "/x-values/secret_embedded",
    }


def test_cfg_interpolation_cycle_reports_reference_path(tmp_path: Path) -> None:
    root = write(
        tmp_path,
        "app.yaml",
        "schema: avui.app/v1\napplication: {name: Cycle, id: com.example.cycle, profile: core}\nx-a: '${cfg:x-b}'\nx-b: '${cfg:x-a}'\n",
    )
    result = load_composed_app(root)
    cycle = diagnostic(result, "AVC-INTERPOLATION-CYCLE")
    assert cycle is not None
    assert "/x-a -> /x-b -> /x-a" in cycle.message


def test_file_interpolation_uses_origin_and_enforces_bound(tmp_path: Path) -> None:
    write(tmp_path, "component/payload.txt", "${arg:answer}")
    child = write(
        tmp_path,
        "component/child.yaml",
        "schema: avui.app/v1\napplication: {name: Child, id: com.example.child, profile: core}\nx-file: '${file:payload.txt}'\n",
    )
    root = write(
        tmp_path,
        "app.yaml",
        "schema: avui.app/v1\napplication: {name: Root, id: com.example.root, profile: core}\nimports: [{from: component/child.yaml}]\n",
    )
    result = load_composed_app(root, CompositionOptions(arguments={"answer": 42}))
    assert result.ok
    assert result.document is not None
    assert result.document.value["x-file"] == "${arg:answer}"
    assert result.document.location_for("/x-file").file == str(child)

    bounded = load_composed_app(
        root, CompositionOptions(max_interpolation_file_bytes=4)
    )
    assert diagnostic(bounded, "AVC-INTERPOLATION-FILE") is not None
    assert not bounded.environment_error

    write(tmp_path, "component/payload.txt", b"\xc0\xaf")
    invalid = load_composed_app(root)
    failure = diagnostic(invalid, "AVC-INTERPOLATION-FILE")
    assert failure is not None and "UTF-8" in failure.message


def test_interpolation_faults_accumulate_without_reading_secrets(
    tmp_path: Path,
) -> None:
    root = write(
        tmp_path,
        "nested/app.yaml",
        """
schema: avui.app/v1
application: {name: Faults, id: com.example.faults, profile: core}
x-missing-env: "${env:ABSENT}"
x-missing-arg: "${arg:absent}"
x-missing-cfg: "${cfg:no.such.path}"
x-unknown: "${network:anywhere}"
x-traversal: "${file:../../outside.txt}"
x-secret: "${secret:missing-separator}"
x-syntax: "${env:}"
""",
    )
    result = load_composed_app(root, CompositionOptions(environment=lambda _: None))
    assert diagnostic_count(result, "AVC-INTERPOLATION-UNRESOLVED") == 3
    assert diagnostic_count(result, "AVC-INTERPOLATION-SOURCE") == 1
    assert diagnostic_count(result, "AVC-INTERPOLATION-PATH") == 1
    assert diagnostic_count(result, "AVC-INTERPOLATION-SYNTAX") == 2
    assert result.document is not None and not result.document.secret_paths
    assert not result.environment_error


def test_aliased_non_mapping_import_is_diagnosed_without_crashing(
    tmp_path: Path,
) -> None:
    write(tmp_path, "scalar.yaml", "42\n")
    root = write(
        tmp_path,
        "app.yaml",
        """
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports: [{from: scalar.yaml, as: broken}]
""",
    )

    result = load_composed_app(root)

    assert diagnostic_count(result, "AVC-SCHEMA-MISSING") == 1
    assert result.document is not None
    assert result.document.value["application"]["name"] == "Root"
