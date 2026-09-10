// User-facing message seam for AVUI domain modules (AVUI-I18N-001/002).
//
// The call-site migration batches (I1A-I1D) replace user-visible
// concatenated strings with stable catalog messages. This seam is the single
// lookup point those call sites use: `translate` formats a simple catalog
// message with typed named arguments through the canonical English catalog
// (resources/i18n/avui.catalog.en.v1.json), the ASCII-safe
// `AsciiLocalization` service, and the English locale.
//
// Catalog loading is lazy, fail-closed (a missing or malformed catalog
// throws `I18nError` instead of degrading silently), and cached; the chain
// and service are immutable and safe to share across threads. No ambient
// process locale is read or mutated (AVUI-I18N-004). Hosts that ship
// catalogs outside a source checkout point `AVUI_CATALOG_PATH` at an
// English catalog document; the default resolves the canonical resource
// relative to the process working directory. Hosts that already own a
// catalog chain format through `translate_with` instead.
#pragma once

#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
#include <string_view>
#include <vector>

#include <avui/i18n/catalog.hpp>

#include <avui/i18n/i18n_artifacts.generated.hpp>
#include <avui/i18n/format.hpp>
#include <avui/i18n/formatting.hpp>
#include <avui/i18n/locale.hpp>

namespace avui::messages {

// The canonical English catalog path; `AVUI_CATALOG_PATH` overrides it.
std::string default_catalog_path();

// The canonical English catalog (the single catalog of `english_chain`).
const i18n::Catalog &english_catalog();

// The lazily loaded English catalog chain. Throws `I18nError` when the
// catalog cannot be read or fails validation (fail-closed).
const i18n::CatalogChain &english_chain();

// The injected localization service: the ASCII-safe default that runs under
// `LC_ALL=C` and non-UTF-8 locales (AVUI-I18N-004).
const i18n::AsciiLocalization &localization_service();

// Formats the user-visible message `message_id` with typed named arguments
// through the English chain. Total and safe: missing messages or arguments
// render as bounded sentinels and surface as `FormatDiagnostic`s, never as
// silent truncation.
i18n::FormatResult translate(std::string_view message_id,
                             const i18n::MessageArguments &args = {});

// Same contract as `translate`, over a host-supplied chain.
i18n::FormatResult translate_with(const i18n::CatalogChain &chain,
                                  std::string_view message_id,
                                  const i18n::MessageArguments &args = {});

inline std::string default_catalog_path() {
  if (const char *override_path = std::getenv("AVUI_CATALOG_PATH")) {
    if (*override_path != '\0') {
      return override_path;
    }
  }
  return "resources/i18n/avui.catalog.en.v1.json";
}

inline const i18n::CatalogChain &english_chain() {
  static const i18n::CatalogChain chain([] {
    // The canonical English catalog is embedded at build time so installed
    // and test-tree builds need no source checkout; AVUI_CATALOG_PATH still
    // overrides it for hosts that supply their own catalog.
    if (const char *override_path = std::getenv("AVUI_CATALOG_PATH")) {
      if (*override_path != '\0') {
        std::ifstream stream(override_path, std::ios::binary);
        std::ostringstream buffer;
        buffer << stream.rdbuf();
        return std::vector<i18n::Catalog>{
            i18n::Catalog::from_json_text(buffer.str())};
      }
    }
    return std::vector<i18n::Catalog>{i18n::Catalog::from_json_text(
        std::string(i18n::generated::kEnglishCatalogJson))};
  }());
  return chain;
}

inline const i18n::Catalog &english_catalog() {
  return english_chain().catalogs().front();
}

inline const i18n::AsciiLocalization &localization_service() {
  static const i18n::AsciiLocalization service;
  return service;
}

inline i18n::FormatResult translate(std::string_view message_id,
                                    const i18n::MessageArguments &args) {
  return translate_with(english_chain(), message_id, args);
}

inline i18n::FormatResult translate_with(const i18n::CatalogChain &chain,
                                         std::string_view message_id,
                                         const i18n::MessageArguments &args) {
  const i18n::Formatter formatter(chain, localization_service(),
                                  i18n::Locale::parse("en"));
  return formatter.format(message_id, args);
}

} // namespace avui::messages
