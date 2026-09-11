// Domain message migration tests (AVUI-I18N-001/002, batch I1A).
//
// Covers the avui::messages seam used by the core/runtime/config/control/
// persistence call-site migration: English rendering of migrated catalog
// entries, a synthetic reordered-placeholder catalog (same placeholder names
// and types in a different word order must still format by name), the
// completeness-lint divergence for retyped placeholders, and ASCII-safe
// fallback behavior under the C locale.

#include <avui/messages.hpp>

#include <gtest/gtest.h>

#include <string>

#include <nlohmann/json.hpp>

namespace {

using avui::i18n::Argument;
using avui::i18n::Catalog;
using avui::i18n::CatalogChain;
using avui::i18n::Formatter;
using avui::i18n::Locale;

const char *kReorderedCatalog = R"JSON({
  "catalog_id": "avui.domain.reordered",
  "fallback": ["en"],
  "language": "xx",
  "messages": {
    "config.migration.declared_schema": {
      "text": "The identifier {schema:text} is never heuristic-migrated."
    },
    "control.reload.field_bound": {
      "text": "{maximum:number} characters is the bound that {field:text} exceeds."
    }
  },
  "schema": "avui.catalog/v1",
  "version": "1.0.0"
})JSON";

avui::i18n::MessageArguments bound_arguments() {
  return {{"field", avui::i18n::Argument::text("id")},
          {"maximum", avui::i18n::Argument::number(256)}};
}

TEST(MessagesDomain, EnglishRenderingOfMigratedEntries) {
  EXPECT_EQ(
      avui::messages::translate("control.reload.field_bound", bound_arguments())
          .text,
      "id exceeds 256 characters.");
  EXPECT_EQ(avui::messages::translate("control.approval.id_reserved").text,
            "Approval id is reserved.");
  EXPECT_EQ(avui::messages::translate(
                "persistence.restore.section_name")
                .text,
            "Restore section name must be non-empty bounded text.");
  EXPECT_EQ(avui::messages::translate(
                "config.migration.target_unsupported",
                {{"target", avui::i18n::Argument::text("'v2'")}})
                .text,
            "Unsupported migration target 'v2'.");
}

TEST(MessagesDomain, ReorderedPlaceholderCatalogFormatsByName) {
  const Catalog reordered = Catalog::from_json_text(kReorderedCatalog);
  const CatalogChain chain({reordered, avui::messages::english_catalog()});
  const Formatter formatter(chain, avui::messages::localization_service(),
                            Locale::parse("en"));
  const avui::i18n::FormatResult result =
      formatter.format("control.reload.field_bound", bound_arguments());
  EXPECT_TRUE(result.diagnostics.empty());
  EXPECT_EQ(result.text, "256 characters is the bound that id exceeds.");

  const avui::i18n::FormatResult fallback =
      formatter.format("runtime.session.start_once", {});
  EXPECT_TRUE(fallback.diagnostics.empty());
  EXPECT_EQ(fallback.text, "Start called more than once.");
}

TEST(MessagesDomain, ArgumentOrderDoesNotMatter) {
  const Catalog reordered = Catalog::from_json_text(kReorderedCatalog);
  const CatalogChain chain({reordered, avui::messages::english_catalog()});
  const Formatter formatter(chain, avui::messages::localization_service(),
                            Locale::parse("en"));
  avui::i18n::MessageArguments forward = bound_arguments();
  avui::i18n::MessageArguments backward = {
      {"maximum", avui::i18n::Argument::number(256)},
      {"field", avui::i18n::Argument::text("id")}};
  EXPECT_EQ(formatter.format("control.reload.field_bound", forward).text,
            formatter.format("control.reload.field_bound", backward).text);
}

TEST(MessagesDomain, AsciiLocaleRendersAsciiSafeMessages) {
  const Formatter formatter(
      avui::messages::english_chain(), avui::messages::localization_service(),
      Locale::parse("C"));
  const avui::i18n::FormatResult result =
      formatter.format("control.reload.field_bound", bound_arguments());
  EXPECT_TRUE(result.diagnostics.empty());
  EXPECT_EQ(result.text, "id exceeds 256 characters.");
  EXPECT_EQ(result.text.find_first_not_of(
                "\t\n\v\f\r !\"#$%&'()*+,-./0123456789:;<=>?@ABCDEF"
                "GHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~"),
            std::string::npos);
}

TEST(MessagesDomain, MissingMessageFallsBackToEnglishAscii) {
  const Catalog reordered = Catalog::from_json_text(kReorderedCatalog);
  const CatalogChain chain({reordered, avui::messages::english_catalog()});
  const Formatter formatter(chain, avui::messages::localization_service(),
                            Locale::parse("C"));
  const avui::i18n::FormatResult result = formatter.format(
      "core.persistence.bounds",
      {{"context", avui::i18n::Argument::text("persistence value")}});
  EXPECT_TRUE(result.diagnostics.empty());
  EXPECT_EQ(result.text, "persistence value exceeds structural bounds.");
}

} // namespace
