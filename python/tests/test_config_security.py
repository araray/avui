"""Python security/capability parity tests (Table 8.8 stage 9)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from avui.config import (
    RegistryValidationOptions,
    SecurityValidationOptions,
    SourceResult,
    TrustStance,
    classify_app_security,
    load_app_source,
    load_security_validated_app,
    parse_app_source,
    validate_app_security,
)


def security_validate(
    source: str, options: SecurityValidationOptions | None = None
) -> SourceResult:
    parsed = parse_app_source(source, "security-test.yaml")
    assert parsed.document is not None
    return validate_app_security(parsed.document, options)


def diagnostic_count(result: SourceResult, code: str) -> int:
    return sum(item.code == code for item in result.diagnostics)


def test_trust_stance_spellings_are_stable() -> None:
    assert str(TrustStance.INSPECT_ONLY) == "inspect-only"
    assert str(TrustStance.RESTRICTED) == "restricted"
    assert str(TrustStance.TRUSTED) == "trusted"


def test_classification_is_explicit_and_deterministic() -> None:
    parsed = parse_app_source(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
settings: {capabilities: [network.http, process.execute]}
commands: {refresh: {command: "command:table.sort"}}
providers:
  job: {type: command, cmd: "printf ok", shell: true}
  web: {type: http, url: "https://example.invalid"}
plugins: [{name: charts, path: ./charts}]
control: {mcp: {enabled: true}}
""",
        "classification.yaml",
    )
    assert parsed.document is not None
    parsed.document.secret_paths.add("/providers/job/env/TOKEN")

    classification = classify_app_security(parsed.document)
    assert classification.executable_artifact
    assert classification.requested_capabilities == frozenset(
        {"network.http", "process.execute"}
    )
    assert classification.required_capabilities == frozenset(
        {
            "control.mcp",
            "network.http",
            "plugins.load",
            "process.execute",
            "process.shell",
            "secrets.read",
        }
    )
    assert classification.to_json() == {
        "executable_artifact": True,
        "requested_capabilities": ["network.http", "process.execute"],
        "required_capabilities": [
            "control.mcp",
            "network.http",
            "plugins.load",
            "process.execute",
            "process.shell",
            "secrets.read",
        ],
    }


def test_inspect_only_can_safely_inspect_command_metadata() -> None:
    result = security_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {job: {type: command, argv: [/bin/true]}}
"""
    )
    assert result.ok
    assert result.document is not None
    assert classify_app_security(result.document).executable_artifact


def test_restricted_stance_rejects_powerful_declarations() -> None:
    result = security_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers:
  job: {type: command, argv: [/bin/true]}
  web: {type: http, url: "https://example.invalid"}
  socket: {type: stream-socket, path: ./agent.sock}
plugins: [{name: charts}]
control: {mcp: {enabled: true}}
""",
        SecurityValidationOptions(trust=TrustStance.RESTRICTED),
    )
    assert diagnostic_count(result, "AVC-SECURITY-TRUST") >= 5


def test_trusted_allowlisted_features_need_attributable_grants() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers:
  job: {type: command, argv: [/bin/true]}
  web: {type: http, url: "https://example.invalid"}
plugins: [{name: charts}]
control: {mcp: {enabled: true}}
"""
    assert (
        diagnostic_count(
            security_validate(
                source, SecurityValidationOptions(trust=TrustStance.TRUSTED)
            ),
            "AVC-SECURITY-CAPABILITY",
        )
        >= 4
    )

    options = SecurityValidationOptions(
        trust=TrustStance.TRUSTED,
        granted_capabilities=frozenset(
            {"control.mcp", "network.http", "plugins.load", "process.execute"}
        ),
    )
    assert security_validate(source, options).ok


def test_document_capability_requests_never_self_grant() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
settings: {capabilities: [process.execute]}
providers: {job: {type: command, argv: [/bin/true]}}
"""
    options = SecurityValidationOptions(trust=TrustStance.TRUSTED)
    assert (
        diagnostic_count(security_validate(source, options), "AVC-SECURITY-CAPABILITY")
        == 1
    )
    granted = SecurityValidationOptions(
        trust=TrustStance.TRUSTED,
        granted_capabilities=frozenset({"process.execute"}),
    )
    assert security_validate(source, granted).ok


def test_command_capabilities_are_attributed_and_need_deployment_grants() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
commands:
  deploy: {command: command:app.quit, capabilities: [process.execute]}
"""
    options = SecurityValidationOptions(trust=TrustStance.TRUSTED)
    result = security_validate(source, options)
    assert diagnostic_count(result, "AVC-SECURITY-CAPABILITY") == 1
    assert result.document is not None
    assert classify_app_security(result.document).required_capabilities == frozenset(
        {"process.execute"}
    )
    granted = SecurityValidationOptions(
        trust=TrustStance.TRUSTED,
        granted_capabilities=frozenset({"process.execute"}),
    )
    assert security_validate(source, granted).ok


def test_unknown_and_profile_denied_requests_are_rejected() -> None:
    result = security_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {capabilities: [not.real, network.http]}
"""
    )
    assert diagnostic_count(result, "AVC-SECURITY-CAPABILITY") == 2


def test_plugin_capability_requests_use_the_profile_matrix() -> None:
    options = SecurityValidationOptions(
        trust=TrustStance.TRUSTED,
        granted_capabilities=frozenset({"plugins.load"}),
    )
    result = security_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
plugins: [{name: charts, capabilities: [not.real]}]
""",
        options,
    )
    assert diagnostic_count(result, "AVC-SECURITY-CAPABILITY") == 1


def test_control_enablement_checks_stance_and_listed_capabilities() -> None:
    trusted = SecurityValidationOptions(
        trust=TrustStance.TRUSTED,
        granted_capabilities=frozenset({"control.mcp"}),
    )
    result = security_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
control:
  mcp: {enabled: true, capabilities: [not.real]}
""",
        trusted,
    )
    assert diagnostic_count(result, "AVC-SECURITY-CONTROL") == 1

    inspect = security_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
control: {mcp: {enabled: true}}
""",
        SecurityValidationOptions(
            trust=TrustStance.INSPECT_ONLY,
            granted_capabilities=frozenset({"control.mcp"}),
        ),
    )
    assert diagnostic_count(inspect, "AVC-SECURITY-CONTROL") == 1


def test_shell_honors_no_shell_profile_and_trust_gates() -> None:
    core_source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {job: {type: command, cmd: "printf ok", shell: true}}
"""
    core = security_validate(core_source, SecurityValidationOptions(no_shell=True))
    assert diagnostic_count(core, "AVC-SECURITY-SHELL") >= 1
    assert diagnostic_count(core, "AVC-SECURITY-CAPABILITY") >= 1

    trusted_source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers: {job: {type: command, cmd: "printf ok", shell: true}}
"""
    inspect = security_validate(
        trusted_source,
        SecurityValidationOptions(trust=TrustStance.INSPECT_ONLY),
    )
    assert diagnostic_count(inspect, "AVC-SECURITY-SHELL") == 1

    trusted = SecurityValidationOptions(
        trust=TrustStance.TRUSTED,
        granted_capabilities=frozenset({"process.execute", "process.shell"}),
    )
    assert security_validate(trusted_source, trusted).ok


def test_approval_persistence_and_timeout_defaults_respect_trust() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
settings:
  persist: false
  approvals:
    remembered: true
    timeouts:
      model.export: {timeout_ms: 12000, on_timeout: allow}
"""
    denied = security_validate(
        source, SecurityValidationOptions(trust=TrustStance.RESTRICTED)
    )
    assert diagnostic_count(denied, "AVC-SECURITY-TRUST") == 3

    missing_persistence = security_validate(
        source, SecurityValidationOptions(trust=TrustStance.TRUSTED)
    )
    assert diagnostic_count(missing_persistence, "AVC-SECURITY-TRUST") == 1

    trusted = security_validate(
        source.replace("persist: false", "persist: true"),
        SecurityValidationOptions(trust=TrustStance.TRUSTED),
    )
    assert trusted.ok


def test_declared_paths_stay_within_injected_roots(tmp_path: Path) -> None:
    config = tmp_path / "app.yaml"
    config.write_text(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  inside: {type: file, path: data/input.json}
  escape: {type: file, path: ../../outside.json}
""",
        encoding="utf-8",
    )
    loaded = load_app_source(config)
    assert loaded.document is not None
    result = validate_app_security(
        loaded.document,
        SecurityValidationOptions(allowed_path_roots=(tmp_path,)),
    )
    assert diagnostic_count(result, "AVC-SECURITY-PATH") == 1


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission semantics")
def test_unsafe_source_warns_and_cannot_authorize_shell(tmp_path: Path) -> None:
    config = tmp_path / "app.yaml"
    config.write_text(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers: {job: {type: command, cmd: "printf ok", shell: true}}
""",
        encoding="utf-8",
    )
    config.chmod(0o666)
    loaded = load_app_source(config)
    assert loaded.document is not None
    options = SecurityValidationOptions(
        trust=TrustStance.TRUSTED,
        granted_capabilities=frozenset({"process.execute", "process.shell"}),
    )
    result = validate_app_security(loaded.document, options)
    assert diagnostic_count(result, "AVC-SECURITY-FILE-PERMISSION") == 1
    assert diagnostic_count(result, "AVC-SECURITY-SHELL") == 1


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission semantics")
def test_world_writable_plugin_path_is_rejected(tmp_path: Path) -> None:
    config = tmp_path / "app.yaml"
    config.write_text(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
plugins: [{name: charts, path: ./plugins}]
""",
        encoding="utf-8",
    )
    config.chmod(0o600)
    plugin_path = tmp_path / "plugins"
    plugin_path.mkdir()
    plugin_path.chmod(0o777)
    loaded = load_app_source(config)
    assert loaded.document is not None
    options = SecurityValidationOptions(
        trust=TrustStance.TRUSTED,
        granted_capabilities=frozenset({"plugins.load"}),
        allowed_path_roots=(tmp_path,),
    )
    result = validate_app_security(loaded.document, options)
    assert diagnostic_count(result, "AVC-SECURITY-FILE-PERMISSION") == 1


def test_malformed_nodes_remain_safe_after_earlier_diagnostics() -> None:
    result = security_validate(
        """
schema: avui.app/v1
application: wrong
settings: {capabilities: wrong}
providers: {bad: nope, odd: {type: 4, shell: yes, path: []}}
plugins: nope
control: {mcp: wrong}
"""
    )
    assert result.document is not None


def test_security_diagnostics_are_bounded() -> None:
    result = security_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {capabilities: [not.one, not.two, not.three]}
""",
        SecurityValidationOptions(max_diagnostics=2),
    )
    assert len(result.diagnostics) == 3
    assert result.diagnostics[-1].code == "AVC-DIAGNOSTIC-LIMIT"


def test_file_entry_point_accumulates_stages_one_through_nine(
    tmp_path: Path,
) -> None:
    config = tmp_path / "app.yaml"
    config.write_text(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {job: {type: command, argv: [/bin/true]}}
""",
        encoding="utf-8",
    )
    assert load_security_validated_app(config).ok


def test_file_entry_point_uses_one_profile_override_across_stages(
    tmp_path: Path,
) -> None:
    config = tmp_path / "app.yaml"
    config.write_text(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers: {job: {type: command, argv: [/bin/true]}}
""",
        encoding="utf-8",
    )
    result = load_security_validated_app(
        config,
        registry_options=RegistryValidationOptions(profile_override="restricted"),
    )
    assert diagnostic_count(result, "AVC-REGISTRY-PROFILE-DENIED") == 1
    assert diagnostic_count(result, "AVC-SECURITY-CAPABILITY") == 1
