// Bounded formatting contract tests (AVUI-I18N-001/002/003/004): the
// cross-runtime parity matrix, the plural-category matrix, safe
// missing/wrong/extra-field diagnostics, bounds, ASCII degradation, and
// writer/thread safety.
#include <gtest/gtest.h>

#include <cmath>
#include <fstream>
#include <map>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/i18n/format.hpp>
#include <avui/i18n/formatting.hpp>
#include <avui/text/utf8.hpp>

#ifndef AVUI_I18N_DATA_DIR
#define AVUI_I18N_DATA_DIR "../../tests/i18n"
#endif
#ifndef AVUI_I18N_RESOURCES_DIR
#define AVUI_I18N_RESOURCES_DIR "../../resources/i18n"
#endif

namespace avui::i18n {
namespace {

std::string read_file(const std::string &path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    return {};
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return buffer.str();
}

Catalog catalog_from(const std::string &path) {
  return Catalog::from_json_text(read_file(path));
}

// Maps the repo-relative paths recorded in parity_cases.json onto the
// compile-time-provided data roots.
std::string resolve_repo_path(const std::string &path) {
  const std::string resources_prefix = "resources/i18n/";
  const std::string tests_prefix = "tests/i18n/";
  if (path.rfind(resources_prefix, 0) == 0) {
    return std::string(AVUI_I18N_RESOURCES_DIR) + "/" +
           path.substr(resources_prefix.size());
  }
  if (path.rfind(tests_prefix, 0) == 0) {
    return std::string(AVUI_I18N_DATA_DIR) + "/" +
           path.substr(tests_prefix.size());
  }
  return path;
}

const nlohmann::json &case_field(const nlohmann::json &object,
                                 const char *key) {
  const auto it = object.find(key);
  if (it == object.end()) {
    ADD_FAILURE() << "parity case is missing '" << key << "'";
    static const nlohmann::json empty;
    return empty;
  }
  return *it;
}

Argument argument_from(const nlohmann::json &spec) {
  const std::string type = case_field(spec, "type").get<std::string>();
  const nlohmann::json &value = case_field(spec, "value");
  if (type == "text") {
    return Argument::text(value.get<std::string>());
  }
  if (type == "number") {
    return Argument::number(value.get<double>());
  }
  if (type == "date") {
    return Argument::date(value.get<std::int64_t>());
  }
  if (type == "time") {
    return Argument::time(value.get<std::int64_t>());
  }
  return Argument::duration(value.get<double>());
}

bool has_suffix(const std::string &text, const std::string &suffix) {
  return text.size() >= suffix.size() &&
         text.compare(text.size() - suffix.size(), suffix.size(), suffix) == 0;
}

bool is_ascii(const std::string &text) {
  for (const char c : text) {
    if (static_cast<unsigned char>(c) > 0x7F) {
      return false;
    }
  }
  return true;
}

// Synthetic plural service driving the whole category matrix; delegates all
// rendering to the ASCII default.
class MatrixPluralService final : public LocalizationService {
public:
  explicit MatrixPluralService(const AsciiLocalization &base) : base_(base) {}
  std::string format_number(double value, const Locale &locale) const override {
    return base_.format_number(value, locale);
  }
  std::string format_date(std::int64_t epoch_seconds,
                          const Locale &locale) const override {
    return base_.format_date(epoch_seconds, locale);
  }
  std::string format_time(std::int64_t epoch_seconds,
                          const Locale &locale) const override {
    return base_.format_time(epoch_seconds, locale);
  }
  std::string format_duration(double seconds,
                              const Locale &locale) const override {
    return base_.format_duration(seconds, locale);
  }
  PluralCategory select_plural(double value,
                               const Locale &locale) const override {
    if (!std::isfinite(value) || value < 0.5) {
      return PluralCategory::zero;
    }
    if (value == 1.0) {
      return PluralCategory::one;
    }
    if (value == 2.0) {
      return PluralCategory::two;
    }
    if (value < 10.0) {
      return PluralCategory::few;
    }
    if (value < 100.0) {
      return PluralCategory::many;
    }
    return PluralCategory::other;
  }

private:
  const AsciiLocalization &base_;
};

Catalog english_catalog() {
  return catalog_from(std::string(AVUI_I18N_RESOURCES_DIR) +
                      "/avui.catalog.en.v1.json");
}

TEST(I18nFormat, ParityMatrix) {
  const nlohmann::json document = nlohmann::json::parse(
      read_file(std::string(AVUI_I18N_DATA_DIR) + "/parity_cases.json"));
  ASSERT_EQ(document.at("schema").get<std::string>(),
            "avui.i18n.parity-cases/v1");
  ASSERT_GE(document.at("cases").size(), std::size_t{20});

  std::map<std::string, Catalog> catalogs;
  for (auto it = document.at("catalogs").begin();
       it != document.at("catalogs").end(); ++it) {
    catalogs.emplace(it.key(), catalog_from(resolve_repo_path(
                                   it.value().get<std::string>())));
  }
  const AsciiLocalization service;
  for (const auto &item : document.at("cases")) {
    const std::string id = item.at("id").get<std::string>();
    SCOPED_TRACE("parity case: " + id);
    std::vector<Catalog> chain_catalogs;
    for (const auto &name : item.at("catalogs")) {
      chain_catalogs.push_back(catalogs.at(name.get<std::string>()));
    }
    const CatalogChain chain(std::move(chain_catalogs));
    FormatOptions options;
    if (item.contains("max_output_bytes")) {
      options.max_output_bytes = item.at("max_output_bytes").get<std::size_t>();
    }
    const Formatter formatter(
        chain, service, Locale::parse(item.at("locale").get<std::string>()),
        options);

    MessageArguments args;
    if (item.contains("args")) {
      for (auto arg = item.at("args").begin(); arg != item.at("args").end();
           ++arg) {
        args.emplace(arg.key(), argument_from(arg.value()));
      }
    }
    FormatResult result;
    if (item.at("kind").get<std::string>() == "plural") {
      result = formatter.format_plural(item.at("message").get<std::string>(),
                                       item.at("count").get<double>(), args);
    } else {
      result = formatter.format(item.at("message").get<std::string>(), args);
    }
    EXPECT_EQ(result.text, item.at("expected_text").get<std::string>());

    std::vector<std::pair<std::string, std::string>> actual_pairs;
    for (const FormatDiagnostic &diagnostic : result.diagnostics) {
      actual_pairs.emplace_back(
          std::string(format_diagnostic_kind_name(diagnostic.kind)),
          diagnostic.placeholder);
    }
    std::vector<std::pair<std::string, std::string>> expected_pairs;
    for (const auto &diagnostic : item.at("expected_diagnostics")) {
      expected_pairs.emplace_back(
          diagnostic.at("kind").get<std::string>(),
          diagnostic.value("placeholder", std::string()));
    }
    EXPECT_EQ(actual_pairs, expected_pairs);
  }
}

TEST(I18nFormat, AsciiNumberFormatting) {
  const AsciiLocalization service;
  const Locale en = Locale::parse("en-US");
  EXPECT_EQ(service.format_number(0.0, en), "0");
  EXPECT_EQ(service.format_number(-0.0, en), "0");
  EXPECT_EQ(service.format_number(42.0, en), "42");
  EXPECT_EQ(service.format_number(-3.0, en), "-3");
  EXPECT_EQ(service.format_number(3.5, en), "3.5");
  EXPECT_EQ(service.format_number(0.25, en), "0.25");
  EXPECT_EQ(service.format_number(1234567.891, en), "1234567.891");
  EXPECT_EQ(service.format_number(999999999999999.0, en), "999999999999999");
  EXPECT_EQ(service.format_number(std::nan(""), en), "nan");
  EXPECT_EQ(service.format_number(HUGE_VAL, en), "inf");
  EXPECT_EQ(service.format_number(-HUGE_VAL, en), "-inf");
  // Fixed six-decimal rendering above the integral bound stays deterministic.
  EXPECT_EQ(service.format_number(1e15 + 0.5, en), "1000000000000000.5");
}

TEST(I18nFormat, AsciiDateAndDurationFormatting) {
  const AsciiLocalization service;
  const Locale en = Locale::parse("en-US");
  EXPECT_EQ(service.format_date(0, en), "1970-01-01");
  EXPECT_EQ(service.format_date(1700000000, en), "2023-11-14");
  EXPECT_EQ(service.format_date(-86400, en), "1969-12-31");
  EXPECT_EQ(service.format_date(-1, en), "1969-12-31");
  EXPECT_EQ(service.format_time(0, en), "00:00:00");
  EXPECT_EQ(service.format_time(86399, en), "23:59:59");
  EXPECT_EQ(service.format_time(1700000000, en), "22:13:20");

  EXPECT_EQ(service.format_duration(0, en), "0s");
  EXPECT_EQ(service.format_duration(0.999, en), "0.999s");
  EXPECT_EQ(service.format_duration(59.9995, en), "1m 0s");
  EXPECT_EQ(service.format_duration(60, en), "1m 0s");
  EXPECT_EQ(service.format_duration(3661.5, en), "1h 1m 1.5s");
  EXPECT_EQ(service.format_duration(7200, en), "2h 0m 0s");
  EXPECT_EQ(service.format_duration(-1, en), "0s");
  EXPECT_EQ(service.format_duration(std::nan(""), en), "0s");
}

TEST(I18nFormat, PluralCategoryMatrix) {
  const Catalog catalog = catalog_from(std::string(AVUI_I18N_DATA_DIR) +
                                       "/catalogs/plural_categories.json");
  const AsciiLocalization base;
  const MatrixPluralService matrix(base);
  const CatalogChain chain({catalog});
  const Formatter formatter(chain, matrix, Locale::parse("en-US"));

  struct Case {
    double count;
    const char *expected;
  };
  const Case cases[] = {
      {0.0, "No items (0 requested)."},
      {1.0, "1 one item."},
      {2.0, "2 two items."},
      {3.0, "3 few items."},
      {42.0, "42 many items."},
      {100.0, "100 other items."},
  };
  for (const Case &item : cases) {
    SCOPED_TRACE(testing::Message() << "count=" << item.count);
    const FormatResult result =
        formatter.format_plural("test.categories.selected", item.count,
                                {{"count", Argument::number(item.count)}});
    EXPECT_TRUE(result.ok());
    EXPECT_EQ(result.text, item.expected);
  }
  // The default English service selects other (never zero) for 0.
  const Formatter english_formatter(chain, base, Locale::parse("en-US"));
  EXPECT_EQ(english_formatter
                .format_plural("test.categories.selected", 0.0,
                               {{"count", Argument::number(0.0)}})
                .text,
            "0 other items.");
}

TEST(I18nFormat, MissingMessageAndWrongEntryKind) {
  const Catalog catalog =
      catalog_from(std::string(AVUI_I18N_DATA_DIR) + "/catalogs/fr.json");
  const AsciiLocalization service;
  const CatalogChain chain({catalog});
  const Formatter formatter(chain, service, Locale::parse("fr-FR"));

  const FormatResult missing = formatter.format("test.absent.message");
  EXPECT_EQ(missing.text, "{test.absent.message}");
  ASSERT_EQ(missing.diagnostics.size(), std::size_t{1});
  EXPECT_EQ(missing.diagnostics[0].kind,
            FormatDiagnostic::Kind::missing_message);

  const FormatResult wrong_kind =
      formatter.format("core.files.found", {{"count", Argument::number(1)}});
  EXPECT_EQ(wrong_kind.text, "{core.files.found}");
  ASSERT_EQ(wrong_kind.diagnostics.size(), std::size_t{2});
  EXPECT_EQ(wrong_kind.diagnostics[0].kind,
            FormatDiagnostic::Kind::missing_category);
  EXPECT_NE(wrong_kind.diagnostics[0].detail.find("is plural"),
            std::string::npos);
  // The unused count argument is still reported as unreferenced.
  EXPECT_EQ(wrong_kind.diagnostics[1].kind,
            FormatDiagnostic::Kind::extra_argument);

  const FormatResult not_plural =
      formatter.format_plural("cli.help.usage", 1.0);
  ASSERT_EQ(not_plural.diagnostics.size(), std::size_t{1});
  EXPECT_EQ(not_plural.diagnostics[0].kind,
            FormatDiagnostic::Kind::type_mismatch);
  EXPECT_NE(not_plural.diagnostics[0].detail.find("is not plural"),
            std::string::npos);
}

TEST(I18nFormat, PlaceholderDiagnostics) {
  const Catalog catalog = english_catalog();
  const CatalogChain chain({catalog});
  const AsciiLocalization service;
  const Formatter formatter(chain, service, Locale::parse("en-US"));

  // Missing fields render as visible bounded sentinels.
  const FormatResult missing = formatter.format("cli.help.usage");
  EXPECT_EQ(missing.text, "Usage: {program} {subcommand}.");
  ASSERT_EQ(missing.diagnostics.size(), std::size_t{2});
  EXPECT_EQ(missing.diagnostics[0].kind,
            FormatDiagnostic::Kind::missing_argument);
  EXPECT_EQ(missing.diagnostics[0].placeholder, "program");
  EXPECT_EQ(missing.diagnostics[1].placeholder, "subcommand");

  // Wrong field type: the value renders under the declared placeholder type
  // and the mismatch is diagnosed, never thrown.
  const FormatResult mismatch = formatter.format(
      "core.task.completed",
      {{"count", Argument::text("oops")}, {"total", Argument::number(10)}});
  EXPECT_EQ(mismatch.text, "Completed 0 of 10 tasks.");
  ASSERT_EQ(mismatch.diagnostics.size(), std::size_t{1});
  EXPECT_EQ(mismatch.diagnostics[0].kind,
            FormatDiagnostic::Kind::type_mismatch);
  EXPECT_EQ(mismatch.diagnostics[0].placeholder, "count");
  EXPECT_EQ(mismatch.diagnostics[0].detail,
            "placeholder \"count\" expects a number");

  // Extra fields never leak into the output.
  const FormatResult extra =
      formatter.format("core.escape.braces", {{"unused", Argument::number(1)}});
  EXPECT_EQ(extra.text, "Type {name:number} syntax, not {name}.");
  ASSERT_EQ(extra.diagnostics.size(), std::size_t{1});
  EXPECT_EQ(extra.diagnostics[0].kind, FormatDiagnostic::Kind::extra_argument);
  EXPECT_EQ(extra.diagnostics[0].placeholder, "unused");

  // Invalid values: NUL, ill-formed UTF-8, non-finite numbers, negative
  // durations — each degrades visibly with a diagnostic.
  const FormatResult nul =
      formatter.format("core.session.started",
                       {{"session", Argument::text(std::string("a\0b", 3))},
                        {"date", Argument::date(0)},
                        {"time", Argument::time(0)}});
  ASSERT_EQ(nul.diagnostics.size(), std::size_t{1});
  EXPECT_EQ(nul.diagnostics[0].kind, FormatDiagnostic::Kind::invalid_argument);
  EXPECT_EQ(nul.diagnostics[0].placeholder, "session");
  EXPECT_EQ(nul.text, "Session ab started on 1970-01-01 at 00:00:00.");

  const FormatResult bad_utf8 = formatter.format(
      "core.session.started",
      {{"session", Argument::text(std::string("bad \xff\xfe", 6))},
       {"date", Argument::date(0)},
       {"time", Argument::time(0)}});
  ASSERT_EQ(bad_utf8.diagnostics.size(), std::size_t{1});
  EXPECT_EQ(bad_utf8.diagnostics[0].kind,
            FormatDiagnostic::Kind::invalid_argument);
  EXPECT_NE(bad_utf8.text.find("bad \xEF\xBF\xBD\xEF\xBF\xBD"),
            std::string::npos);

  const FormatResult nan_number = formatter.format(
      "data.row.out_of_range", {{"row", Argument::number(std::nan(""))}});
  ASSERT_EQ(nan_number.diagnostics.size(), std::size_t{1});
  EXPECT_EQ(nan_number.diagnostics[0].kind,
            FormatDiagnostic::Kind::invalid_argument);
  EXPECT_EQ(nan_number.text, "Row nan is outside the table bounds.");

  const FormatResult negative_duration = formatter.format(
      "core.operation.duration", {{"elapsed", Argument::duration(-2)}});
  ASSERT_EQ(negative_duration.diagnostics.size(), std::size_t{1});
  EXPECT_EQ(negative_duration.text, "Operation finished in 0s.");
}

TEST(I18nFormat, BoundedOutput) {
  const Catalog catalog =
      catalog_from(std::string(AVUI_I18N_DATA_DIR) + "/catalogs/bounds.json");
  const AsciiLocalization service;
  const CatalogChain chain({catalog});

  FormatOptions options;
  options.max_output_bytes = 64;
  const Formatter formatter(chain, service, Locale::parse("en-US"), options);

  const FormatResult result = formatter.format("test.long.literal");
  EXPECT_EQ(result.text, "...");
  EXPECT_TRUE(is_ascii(result.text));
  ASSERT_EQ(result.diagnostics.size(), std::size_t{1});
  EXPECT_EQ(result.diagnostics[0].kind, FormatDiagnostic::Kind::overflow);

  const FormatResult dropped =
      formatter.format("test.long.repeat", {{"count", Argument::number(5)}});
  EXPECT_TRUE(has_suffix(dropped.text, "..."));
  EXPECT_LE(dropped.text.size(), std::size_t{64});

  FormatOptions tiny;
  tiny.max_output_bytes = 8;
  const auto make_small = [&chain, &service, &tiny]() {
    return Formatter(chain, service, Locale::parse("en-US"), tiny);
  };
  EXPECT_THROW(make_small(), I18nError);
}

TEST(I18nFormat, AsciiDegradationUnderCLocale) {
  // English fallback messages under LC_ALL=C must be pure ASCII
  // (AVUI-I18N-004).
  const Catalog english = english_catalog();
  const CatalogChain chain({english});
  const AsciiLocalization service;
  const Formatter formatter(chain, service, Locale::c());
  for (const auto &entry : english.messages()) {
    const FormatResult result = formatter.format(entry.first);
    EXPECT_TRUE(is_ascii(result.text)) << entry.first << " -> " << result.text;
  }
}

TEST(I18nFormat, AsciiFoldBoundedPlainAscii) {
  // The bounded plain-ASCII fold (AVUI-I18N-002 ASCII degradation):
  // Latin letters lose their accents, symbols gain named spellings,
  // typographic punctuation maps to its ASCII lookalike, and unmapped
  // clusters collapse to one '?' per cluster.
  EXPECT_EQ(ascii_fold("Ol\xC3\xA1, AVUI."), "Ola, AVUI.");
  EXPECT_EQ(ascii_fold("caf\xC3\xA9 \xE2\x80\x94 na\xC3\xAFve "
                      "\xE2\x80\x9Cquotes\xE2\x80\x9D\xE2\x80\xA6"),
            "cafe - naive \"quotes\"...");
  EXPECT_EQ(ascii_fold("e\xCC\x81tude"), "etude");
  EXPECT_EQ(ascii_fold("\xE3\x81\x93\xE3\x82\x93\xE3\x81\xAB"
                      "\xE3\x81\xA1\xE3\x81\xAF\xE3\x80\x81"
                      "AVUI\xE3\x80\x82"),
            "?????,AVUI.");
  EXPECT_EQ(ascii_fold("50\xC2\xB0" "C \xC2\xB1" "1"), "50degC +/-1");
  EXPECT_EQ(ascii_fold("\xC2\xA3\xC2\xA5 \xC2\xA9\xC2\xAE"),
            "GBPYEN (c)(R)");
  EXPECT_EQ(ascii_fold("\xC2\xBC \xC2\xBD \xC2\xBE"), "1/4 1/2 3/4");
  EXPECT_EQ(ascii_fold("\xC3\x9F \xC3\xA6 \xC3\x98 \xC3\xBE"),
            "ss ae O th");
  EXPECT_EQ(ascii_fold("\xC2\xA1\xC2\xBF!"), "!?!");
  EXPECT_EQ(ascii_fold("AVUI"), "AVUI"); // pure ASCII passes through
  // Fold is not a sanitizer: C0 controls inside ASCII clusters pass.
  EXPECT_EQ(ascii_fold(std::string("a\x01b", 3)), std::string("a\x01b", 3));
}

TEST(I18nFormat, AsciiFoldClusterRules) {
  // Zero-width attachments fold away; a cluster whose code points all
  // fold away vanishes (the renderer skips width-0 clusters too).
  EXPECT_EQ(ascii_fold("\xC2\xAD"), "");            // soft hyphen (Cf)
  EXPECT_EQ(ascii_fold("\xCC\x81"), "");              // lone mark (Mn)
  EXPECT_EQ(ascii_fold("\xE2\x80\x8D"), "");          // ZWJ (Cf)
  // An unmapped code point collapses its whole cluster to one '?'.
  EXPECT_EQ(ascii_fold("a\xCE\xB1" "b"), "a?b");       // Greek alpha
  EXPECT_EQ(ascii_fold("e\xCE\xB1\xCC\x81"), "e?"); // cluster folds as one
  EXPECT_EQ(ascii_fold("\xF0\x9F\x98\x80"), "?");    // emoji
  EXPECT_EQ(ascii_fold("\xE3\x81\x82"), "?");         // hiragana
  // U+FFFD — including ones decoded from ill-formed input — folds to '?'.
  // A surrogate lead stops at the lead alone (the second byte fails the
  // range check), so "a\xED\xA0\x80b" carries three U+FFFD clusters.
  EXPECT_EQ(ascii_fold("\xEF\xBF\xBD"), "?");
  EXPECT_EQ(ascii_fold("a\xEF\xBF\xBD" "b"), "a?b"); // one U+FFFD cluster
  EXPECT_EQ(ascii_fold("a\xED\xA0\x80" "b"), "a???b"); // three of them
}

TEST(I18nFormat, AsciiFoldCoversLatin1Supplement) {
  // Every Latin-1 Supplement code point except the soft hyphen (U+00AD,
  // a zero-width format control that folds away) maps to non-empty plain
  // ASCII.
  for (char32_t cp = 0x00A0; cp <= 0x00FF; ++cp) {
    std::string utf8;
    avui::text::encode_one(cp, utf8);
    const std::string folded = ascii_fold(utf8);
    EXPECT_TRUE(is_ascii(folded)) << std::hex << cp;
    if (cp == 0x00AD) {
      EXPECT_EQ(folded, "");
    } else {
      EXPECT_FALSE(folded.empty()) << std::hex << cp;
    }
  }
}

TEST(I18nFormat, AsciiNumberPublicHelper) {
  // Public parity mirror of Python's avui.i18n.ascii_number.
  EXPECT_EQ(ascii_number(0.0), "0");
  EXPECT_EQ(ascii_number(-0.0), "0");
  EXPECT_EQ(ascii_number(42.0), "42");
  EXPECT_EQ(ascii_number(3.5), "3.5");
  EXPECT_EQ(ascii_number(1234567.891), "1234567.891");
  EXPECT_EQ(ascii_number(std::nan("")), "nan");
  EXPECT_EQ(ascii_number(HUGE_VAL), "inf");
  EXPECT_EQ(ascii_number(-HUGE_VAL), "-inf");
}

TEST(I18nFormat, FormatterIsThreadSafe) {
  const Catalog english = english_catalog();
  const CatalogChain chain({english});
  const AsciiLocalization service;
  const Formatter formatter(chain, service, Locale::parse("en-US"));

  std::mutex mutex;
  std::vector<std::string> texts;
  std::vector<std::thread> threads;
  for (int worker = 0; worker < 4; ++worker) {
    threads.emplace_back([&formatter, &mutex, &texts] {
      for (int iteration = 0; iteration < 25; ++iteration) {
        const FormatResult result = formatter.format(
            "core.task.completed",
            {{"count", Argument::number(3)}, {"total", Argument::number(10)}});
        const std::lock_guard<std::mutex> lock(mutex);
        texts.push_back(result.text);
      }
    });
  }
  for (std::thread &thread : threads) {
    thread.join();
  }
  ASSERT_EQ(texts.size(), std::size_t{100});
  for (const std::string &text : texts) {
    EXPECT_EQ(text, "Completed 3 of 10 tasks.");
  }
}

} // namespace
} // namespace avui::i18n
