// CLI/doctor message localization marker over the I0 i18n foundation
// (AVUI-I18N-001/002; I1D domain seam). Human-facing CLI report labels,
// summaries, and fault sentences resolve through stable language-neutral
// message IDs in the canonical English catalog
// (`resources/i18n/avui.catalog.en.v1.json`, shared with the Python
// realization); machine channels — JSON reports, exit codes, error codes,
// schema IDs, paths, flag spellings — never pass through here.
//
// The catalog is loaded lazily and once; the formatter is immutable after
// load and this seam is thread-safe. Catalog resolution order: the
// `AVUI_I18N_CATALOG` override, then the repository resources directory
// discovered upward from the executable location, then the working
// directory. If the catalog cannot be loaded, formatting degrades to the
// visible `{message_id}` sentinel exactly like a missing catalog message —
// never a silent empty string.
#ifndef AVUI_APPS_CLI_CLI_L10N_HPP
#define AVUI_APPS_CLI_CLI_L10N_HPP

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <optional>
#include <sstream>
#include <string>
#include <system_error>
#include <vector>

#include <avui/i18n/catalog.hpp>
#include <avui/i18n/format.hpp>
#include <avui/i18n/formatting.hpp>
#include <avui/i18n/locale.hpp>

#ifdef _WIN32
#include <avui/portable/windows.hpp>
#endif

namespace avui::cli::l10n {
namespace detail {

inline std::filesystem::path executable_path() {
#ifdef _WIN32
  std::vector<char> buffer(MAX_PATH + 1, '\0');
  const DWORD size = ::GetModuleFileNameA(
      nullptr, buffer.data(), static_cast<DWORD>(buffer.size()));
  if (size != 0) {
    return std::filesystem::path(std::string(buffer.data(), size));
  }
  return {};
#elif defined(__linux__)
  std::error_code error;
  const std::filesystem::path path =
      std::filesystem::read_symlink("/proc/self/exe", error);
  if (error) {
    return {};
  }
  return path;
#else
  return {};
#endif
}

inline std::filesystem::path discover_catalog_path() {
  if (const char *override_path = std::getenv("AVUI_I18N_CATALOG");
      override_path != nullptr && *override_path != '\0') {
    return std::filesystem::path(override_path);
  }
  std::filesystem::path directory = executable_path().parent_path();
  for (int depth = 0; depth < 6 && !directory.empty(); ++depth) {
    const std::filesystem::path candidate =
        directory / "resources" / "i18n" / "avui.catalog.en.v1.json";
    if (std::filesystem::exists(candidate)) {
      return candidate;
    }
    const std::filesystem::path parent = directory.parent_path();
    if (parent == directory) {
      break;
    }
    directory = parent;
  }
#ifdef AVUI_SOURCE_DIR
  // Out-of-tree builds (the Windows artifacts tree lives beside, not
  // inside, the checkout): the build defines the source root, and the
  // repository catalog is authoritative for it.
  {
    const std::filesystem::path candidate =
        std::filesystem::path(AVUI_SOURCE_DIR) / "resources" / "i18n" /
        "avui.catalog.en.v1.json";
    if (std::filesystem::exists(candidate)) {
      return candidate;
    }
  }
#endif
  return std::filesystem::path("resources") / "i18n" / "avui.catalog.en.v1.json";
}

inline std::string read_file(const std::filesystem::path &path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    return {};
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return buffer.str();
}

// Load-once formatter state. `formatter_` holds references into
// `chain_`/`service_`, so the optionals are declared in that order and
// destroyed in the reverse order.
struct SharedFormatter {
  bool loaded = false;
  bool ok = false;
  std::optional<i18n::CatalogChain> chain;
  std::optional<i18n::AsciiLocalization> service;
  std::optional<i18n::Formatter> formatter;

  void load() {
    static std::once_flag once;
    std::call_once(once, [this] {
      loaded = true;
      try {
        const std::string text = read_file(discover_catalog_path());
        if (text.empty()) {
          return;
        }
        chain.emplace(std::vector<i18n::Catalog>{
            i18n::Catalog::from_json_text(text)});
        service.emplace();
        formatter.emplace(*chain, *service, i18n::Locale::c());
        ok = true;
      } catch (const i18n::I18nError &) {
        ok = false;
      }
    });
  }
};

inline SharedFormatter &shared_formatter() {
  static SharedFormatter shared;
  return shared;
}

} // namespace detail

// Render one catalog message with typed named arguments. Degrades to the
// visible `{message_id}` sentinel when the catalog is unavailable, matching
// the Python `avui.cli_l10n` realization.
inline std::string translate(std::string_view message_id,
                             const i18n::MessageArguments &args = {}) {
  detail::SharedFormatter &shared = detail::shared_formatter();
  shared.load();
  if (!shared.ok) {
    return "{" + std::string(message_id) + "}";
  }
  return shared.formatter->format(message_id, args).text;
}

} // namespace avui::cli::l10n

#endif // AVUI_APPS_CLI_CLI_L10N_HPP
