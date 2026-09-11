// Implementation of the user-facing message seam (AVUI-I18N-001/002).
//
// The canonical English catalog is embedded at build time from
// resources/i18n/avui.catalog.en.v1.json, so installed and test-tree builds
// need no source checkout; AVUI_CATALOG_PATH still overrides it for hosts
// that supply their own catalog. Loading is lazy, fail-closed, and cached,
// and the chain/service are immutable and thread-safe.

#include <avui/messages.hpp>

#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include <avui/i18n/i18n_artifacts.generated.hpp>

namespace avui::messages {

std::string default_catalog_path() {
  if (const char *override_path = std::getenv("AVUI_CATALOG_PATH")) {
    if (*override_path != '\0') {
      return override_path;
    }
  }
  return "resources/i18n/avui.catalog.en.v1.json";
}

const i18n::CatalogChain &english_chain() {
  static const i18n::CatalogChain chain([] {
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

const i18n::Catalog &english_catalog() {
  return english_chain().catalogs().front();
}

const i18n::AsciiLocalization &localization_service() {
  static const i18n::AsciiLocalization service;
  return service;
}

i18n::FormatResult translate(std::string_view message_id,
                             const i18n::MessageArguments &args) {
  return translate_with(english_chain(), message_id, args);
}

i18n::FormatResult translate_with(const i18n::CatalogChain &chain,
                                  std::string_view message_id,
                                  const i18n::MessageArguments &args) {
  const i18n::Formatter formatter(chain, localization_service(),
                                  i18n::Locale::parse("en"));
  return formatter.format(message_id, args);
}

} // namespace avui::messages
