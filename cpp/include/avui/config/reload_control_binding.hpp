// Binding of the reload transaction engine (`avui/config/reload.hpp`) to
// the control-plane `config.reload` operation adapter
// (`avui/control/reload_operation.hpp`) — ADR-0002 D3/D7.
//
// Header-only on purpose: the control layer must not depend on the config
// library, so this adapter lives on the config side and is instantiated by
// the runtime host that owns the live `ReloadTarget`. No source file and no
// build-list change is required for the shim itself.
//
// The binding performs the server-authoritative revalidation of ADR-0002
// D3 / spec file 10 §11.3.4: the received canonical document is run through
// the ordinary inert validation pipeline under the instance's trust stance
// before anything is classified or applied. Includes and interpolation were
// already applied before transmission (the wire document is the canonical
// `avui config normalize` form), so the composition stages of Table 8.8
// have no remaining work here; the binding re-runs parse (stages 1-2),
// structure (5), registry (6), references (7), semantics (8), security
// (9), and the inert construction plan (10) in memory. The engine diffs
// against the plan-canonical form, exactly as the focused engine tests do.
// The revalidated document is returned through `normalize_app_document`,
// so widget configs and generated-schema defaults materialize exactly as
// the published `avui config normalize` form emits them (and exactly as
// Python's `reload_candidate_from_result` does — cross-runtime parity).
#pragma once

#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <avui/config/migration.hpp>
#include <avui/config/reload.hpp>
#include <avui/config/schema.hpp>
#include <avui/config/source.hpp>
#include <avui/config/validation.hpp>
#include <avui/control/reload_operation.hpp>

namespace avui::config {

// Revalidate one received canonical candidate document through the inert
// pipeline and return the plan-canonical form the engine diffs against.
// Throws `avui::Error` with the stable `config.reload.validation_failed`
// code and bounded diagnostics on the first failing stage; never executes
// anything (inert-tooling posture, AVUI-CFG-028).
inline nlohmann::json
revalidate_reload_document(const nlohmann::json &document,
                           SecurityValidationOptions security = {}) {
  const std::string failure_code = "config.reload.validation_failed";
  const auto failure = [&failure_code](
                           const std::vector<Diagnostic> &diagnostics) {
    nlohmann::json context = nlohmann::json::array();
    for (const Diagnostic &diagnostic : diagnostics) {
      context.push_back(diagnostic.to_json());
    }
    throw avui::Error("reload candidate failed the validation pipeline", [&] {
      avui::Error::Options options;
      options.code = failure_code;
      options.category = avui::ErrorCategory::Config;
      options.retry_safe = true;
      options.remediation = "Correct the candidate document and retry the "
                            "reload.";
      options.context = nlohmann::json{{"diagnostics", std::move(context)}};
      return options;
    }());
  };

  SourceResult parsed = parse_app_source(document.dump(), "<reload-candidate>");
  if (!parsed.ok() || !parsed.document.has_value()) {
    failure(parsed.diagnostics);
  }
  SourceResult structured = validate_app_structure(std::move(*parsed.document));
  if (!structured.ok() || !structured.document.has_value()) {
    failure(structured.diagnostics);
  }
  SourceDocument canonical_document = std::move(*structured.document);
  SourceResult registered = validate_app_registry(canonical_document);
  if (!registered.ok() || !registered.document.has_value()) {
    failure(registered.diagnostics);
  }
  SourceResult referenced =
      validate_app_references(std::move(*registered.document));
  if (!referenced.ok() || !referenced.document.has_value()) {
    failure(referenced.diagnostics);
  }
  SourceResult semantic =
      validate_app_semantics(std::move(*referenced.document));
  if (!semantic.ok() || !semantic.document.has_value()) {
    failure(semantic.diagnostics);
  }
  SourceResult secure =
      validate_app_security(std::move(*semantic.document), security);
  if (!secure.ok() || !secure.document.has_value()) {
    failure(secure.diagnostics);
  }
  const ConstructionResult planned =
      build_app_construction_plan(std::move(*secure.document));
  if (!planned.ok() || !planned.source.document.has_value() ||
      !planned.plan.has_value()) {
    failure(planned.source.diagnostics);
  }
  return normalize_app_document(planned);
}

// Execute one reload end to end for the live target: revalidate (D3),
// then classify and apply through the L1 engine. A rejected delta is a
// completed evaluation returning the ConfigReloadResult; failures carry the
// stable `avui::Error` codes the control adapter maps onto the closed
// response vocabulary. `security` must carry the running instance's trust
// stance and profile posture.
inline control::ConfigReloadExecutor
make_control_reload_executor(ReloadTarget &target,
                             std::vector<std::string> secret_paths = {},
                             SecurityValidationOptions security = {}) {
  return [&target, secret_paths = std::move(secret_paths),
          security](const nlohmann::json &document,
                    const control::ConfigReloadAllowance &allowance,
                    const control::ConfigReloadHooks &hooks) -> nlohmann::json {
    const nlohmann::json canonical =
        revalidate_reload_document(document, security);
    ReloadCandidate candidate;
    candidate.document = canonical;
    candidate.secret_paths = secret_paths;
    ReloadAllowance engine_allowance;
    engine_allowance.provider_restart = allowance.provider_restart;
    engine_allowance.view_rebuild = allowance.view_rebuild;
    ReloadHooks engine_hooks;
    engine_hooks.authorize = hooks.authorize;
    engine_hooks.cancelled = hooks.cancelled;
    return reload_from_candidate(candidate, target, engine_allowance,
                                 engine_hooks);
  };
}

// Redacted consent delta summary: changed paths and classifications only,
// never values derived from secrets (ADR-0002 D7). Pure evaluation; no
// mutation, no writer activity.
inline control::ConfigReloadPreviewer
make_control_reload_previewer(ReloadTarget &target,
                              SecurityValidationOptions security = {}) {
  return [&target, security](const nlohmann::json &document,
                             const control::ConfigReloadAllowance &allowance) {
    ReloadCandidate candidate;
    candidate.document = revalidate_reload_document(document, security);
    ReloadAllowance engine_allowance;
    engine_allowance.provider_restart = allowance.provider_restart;
    engine_allowance.view_rebuild = allowance.view_rebuild;
    const ReloadPlan plan =
        evaluate_reload_plan(candidate, target, engine_allowance);
    nlohmann::json summary = nlohmann::json::array();
    for (const ReloadChange &change : plan.changes) {
      summary.push_back({{"path", change.path},
                         {"classification",
                          reload_classification_name(change.classification)}});
    }
    return summary;
  };
}

} // namespace avui::config
