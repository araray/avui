// Shared run-flag override semantics (AVUI-CLI-008/010, Table 8.10) — the
// minimum factored out of the `avui run` entry (apps/avui_run.cpp) so the
// standalone record adapter, defined as exactly `run CONFIG --record PATH`,
// applies byte-identical posture: the allowlisted trusted-capability
// grant, the profile-requires-trust rewrite, inline theme selection, and
// the persistence/state derivation.
//
// The fault sentences here are the canonical English catalog texts
// (cli.run.theme_styles_not_object, cli.run.theme_invalid); the English
// catalog is the only published one, so a caller that localizes through
// avui::cli::l10n and a caller that emits what() directly produce the
// same bytes.
#pragma once

#include <filesystem>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>

#include <nlohmann/json.hpp>

#include <avui/config/runtime_host.hpp>
#include <avui/config/schema.hpp>
#include <avui/config/source.hpp>
#include <avui/render/style.hpp>
#include <avui/style/theme.hpp>

namespace avui::cli {

// The allowlisted capabilities of the trusted profiles in the profile
// matrix — the exact set `run --trust trusted` grants.
inline std::set<std::string> trusted_capabilities() {
  std::set<std::string> grants;
  const nlohmann::json &profiles =
      avui::config::profile_matrix_document().at("profiles");
  for (const auto &profile : profiles) {
    const auto capabilities = profile.find("capabilities");
    if (capabilities == profile.end() || !capabilities->is_object()) {
      continue;
    }
    for (auto capability = capabilities->begin();
         capability != capabilities->end(); ++capability) {
      if (capability.value().is_string() &&
          capability.value().get<std::string>() == "allowlisted") {
        grants.insert(capability.key());
      }
    }
  }
  return grants;
}

// The posture rewrite behind `run`'s trust banner: a profile override
// without an explicit --trust grant never elevates — the effective
// profile falls back to "restricted".
inline std::optional<std::string> effective_run_profile(
    bool explicit_trust, const std::optional<std::string> &profile) {
  return explicit_trust ? profile
                        : std::optional<std::string>("restricted");
}

// The --colors override of the run surface: the closed vocabulary maps to
// its color level, with "auto" meaning no override. Returns false when the
// spelling is unrecognized — each caller raises its own canonical
// colors-invalid fault (the run entry through the catalog; the record
// adapter emits the same canonical English sentence).
inline bool parse_run_colors(std::string_view spelling,
                            std::optional<avui::ColorLevel> &out) {
  if (spelling == "auto") {
    out = std::nullopt;
    return true;
  }
  if (spelling == "truecolor") {
    out = avui::ColorLevel::TrueColor;
    return true;
  }
  if (spelling == "256") {
    out = avui::ColorLevel::Colors256;
    return true;
  }
  if (spelling == "16") {
    out = avui::ColorLevel::Colors16;
    return true;
  }
  if (spelling == "8") {
    out = avui::ColorLevel::Colors8;
    return true;
  }
  if (spelling == "mono") {
    out = avui::ColorLevel::Mono;
    return true;
  }
  return false;
}

// Theme-selection fault of the run surface. The composed sentence is the
// catalog text, so each caller reports the same diagnostic it did before
// this factor-out (`run` wraps it in cli.run.theme_select_failed; the
// record runner prefixes the same wrapper).
class ThemeOverrideError : public std::runtime_error {
public:
  enum class Kind { StylesNotObject, Invalid };

  ThemeOverrideError(Kind kind, std::string theme, std::string reason)
      : std::runtime_error(compose(kind, theme, reason)),
        kind_(kind),
        theme_(std::move(theme)),
        reason_(std::move(reason)) {}

  Kind kind() const { return kind_; }
  const std::string &theme() const { return theme_; }
  const std::string &reason() const { return reason_; }

private:
  static std::string compose(Kind kind, const std::string &theme,
                             const std::string &reason) {
    if (kind == Kind::StylesNotObject) {
      return "inline theme styles must be an object";
    }
    return "inline theme '" + theme + "' is invalid: " + reason;
  }

  Kind kind_;
  std::string theme_;
  std::string reason_;
};

// The --theme override of the run surface: a document theme selected by
// name (inline styles or a `path` member resolved against the document
// source location, falling back to the configuration's parent), or a
// bare filesystem path when no theme matches. Sets exactly one of
// host_config.theme / host_config.theme_path.
inline void apply_theme_override(
    const std::optional<std::string> &theme,
    const std::filesystem::path &config_path,
    const avui::config::SourceDocument &document,
    avui::config::RuntimeHostConfig &host_config) {
  // Only an inline theme explicitly named default can opt into automatic
  // selection. Never open a theme file without an explicit selection.
  const std::string requested = theme.value_or("default");

  const nlohmann::json *selected = nullptr;
  std::size_t selected_index = 0;
  const auto themes = document.value.find("themes");
  if (themes != document.value.end() && themes->is_array()) {
    for (std::size_t index = 0; index < themes->size(); ++index) {
      const nlohmann::json &candidate = (*themes)[index];
      if (!candidate.is_object()) {
        continue;
      }
      const auto name = candidate.find("name");
      if (name != candidate.end() && name->is_string() &&
          name->get_ref<const std::string &>() == requested &&
          (theme || (candidate.contains("styles") && !candidate.contains("path")))) {
        selected = &candidate;
        selected_index = index;
        break;
      }
    }
  }

  if (selected == nullptr) {
    if (theme) {
      host_config.theme_path = std::filesystem::path(requested);
    }
    return;
  }

  const auto path = selected->find("path");
  if (path != selected->end() && path->is_string()) {
    std::filesystem::path resolved(path->get<std::string>());
    if (resolved.is_relative()) {
      const std::string source =
          document
              .location_for("/themes/" + std::to_string(selected_index) +
                            "/path")
              .file;
      const std::filesystem::path base =
          !source.empty() && source.front() != '<'
              ? std::filesystem::path(source).parent_path()
              : config_path.parent_path();
      resolved = base / resolved;
    }
    host_config.theme_path = resolved.lexically_normal();
    return;
  }

  nlohmann::json theme_document = nlohmann::json::object();
  const auto styles = selected->find("styles");
  if (styles != selected->end()) {
    if (!styles->is_object()) {
      throw ThemeOverrideError(ThemeOverrideError::Kind::StylesNotObject,
                               requested, std::string());
    }
    theme_document = *styles;
  }
  theme_document["schema"] = std::string(avui::style::Theme::kSchema);
  theme_document["name"] = requested;
  theme_document["version"] = selected->value("version", "1.0.0");
  const auto tokens = selected->find("tokens");
  if (tokens != selected->end()) {
    theme_document["tokens"] = *tokens;
  }
  try {
    host_config.theme = avui::style::Theme::from_json(theme_document);
  } catch (const std::exception &error) {
    throw ThemeOverrideError(ThemeOverrideError::Kind::Invalid, requested,
                             error.what());
  }
}

// The --state/--no-persistence overrides of the run surface: --no-persist
// disables snapshot persistence, an explicit --state path wins over the
// document's persistence.path, and without either the document path is
// resolved against the source location (falling back to the
// configuration's parent). A null persistence_enabled is left for the
// host to derive from effective_settings.persist.
inline void apply_persistence(
    bool no_persist, const std::optional<std::filesystem::path> &state,
    const std::filesystem::path &config_path,
    const avui::config::SourceDocument &document,
    avui::config::RuntimeHostConfig &host_config) {
  if (no_persist) {
    host_config.persistence_enabled = false;
  }
  if (state.has_value()) {
    host_config.state_path = state;
    return;
  }

  const auto persistence = document.value.find("persistence");
  if (persistence == document.value.end() || !persistence->is_object()) {
    return;
  }
  const auto path = persistence->find("path");
  if (path == persistence->end() || !path->is_string()) {
    return;
  }
  std::filesystem::path resolved(path->get<std::string>());
  if (resolved.is_relative()) {
    const std::string source =
        document.location_for("/persistence/path").file;
    const std::filesystem::path base =
        !source.empty() && source.front() != '<'
            ? std::filesystem::path(source).parent_path()
            : config_path.parent_path();
    resolved = base / resolved;
  }
  host_config.state_path = resolved.lexically_normal();
}

} // namespace avui::cli
