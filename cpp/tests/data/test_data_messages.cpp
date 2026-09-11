// Domain message migration tests (AVUI-I18N-001/002, batch I1B).
//
// Covers the avui::data::l10n seam used by the data/provider/command and
// secret-provider call-site migration: fragment parity with the canonical
// English catalog, English rendering with typed named placeholders, the
// escaped-brace grammar, a synthetic reordered-placeholder catalog, the
// bounded missing-message sentinel, ASCII-safe fallback, and the redaction
// invariant (a secret resolution message carries the closed error kind and
// never a resolved value).
#include <gtest/gtest.h>

#include <fstream>
#include <sstream>
#include <string>

#include <avui/i18n/catalog.hpp>
#include <avui/i18n/format.hpp>
#include <avui/i18n/formatting.hpp>
#include <avui/i18n/locale.hpp>
#include <avui/secrets/provider.hpp>

#include "../../src/data/i18n_messages.hpp"

#ifndef AVUI_I18N_RESOURCES_DIR
#define AVUI_I18N_RESOURCES_DIR "../../resources/i18n"
#endif

namespace avui::data::l10n {
namespace {

using i18n::Argument;
using i18n::Catalog;
using i18n::CatalogChain;
using i18n::Formatter;
using i18n::Locale;

std::string read_file(const std::string &path) {
    std::ifstream stream(path, std::ios::binary);
    if (!stream) {
        return {};
    }
    std::ostringstream buffer;
    buffer << stream.rdbuf();
    return buffer.str();
}

const Catalog &canonical_english() {
    static const Catalog catalog = Catalog::from_json_text(
        read_file(std::string(AVUI_I18N_RESOURCES_DIR) +
                  "/avui.catalog.en.v1.json"));
    return catalog;
}

i18n::MessageArguments provider_args(const std::string &provider) {
    return {{"provider", Argument::text("'" + provider + "'")}};
}

// Same placeholder names and types in a different word order must still
// format by name (AVUI-I18N-002).
const char *kReorderedCatalog = R"JSON({
  "catalog_id": "avui.data.reordered",
  "fallback": ["en"],
  "language": "xx",
  "messages": {
    "data.provider.refresh.invalid_state": {
      "text": "from state {state:text}, provider {provider:text} cannot refresh"
    }
  },
  "schema": "avui.catalog/v1",
  "version": "1.0.0"
})JSON";

TEST(DataMessages, FragmentMatchesCanonicalCatalog) {
    const Catalog &canonical = canonical_english();
    const Catalog &fragment = detail::domain_chain().catalogs().front();
    ASSERT_GE(fragment.size(), std::size_t{1});
    for (const auto &[message_id, message] : fragment.messages()) {
        const i18n::Message *reference = canonical.find(message_id);
        ASSERT_NE(reference, nullptr) << message_id;
        EXPECT_FALSE(message.plural) << message_id;
        EXPECT_EQ(message.text, reference->text) << message_id;
        EXPECT_EQ(message.comment, reference->comment) << message_id;
    }
}

TEST(DataMessages, EnglishRenderingUsesTypedPlaceholders) {
    EXPECT_EQ(translate("data.provider.refresh.accepted",
                        provider_args("feed")),
              "provider 'feed' refresh accepted");
    EXPECT_EQ(translate("data.command.output_exceeded",
                        {{"max_output", Argument::number(1024)}}),
              "output exceeded max_output (1024 bytes)");
    // Doubled-brace escapes survive the catalog grammar.
    EXPECT_EQ(translate("data.command.param_slot_unterminated"),
              "unterminated '{params.' slot in command string");
    EXPECT_EQ(translate("data.command.template_bound"),
              "resolved command string exceeds the runtime bound");
    EXPECT_EQ(translate("data.provider.manager_shutdown"),
              "provider manager or application scope is shut down");
}

TEST(DataMessages, MissingMessageDegradesToBoundedSentinel) {
    // The seam is total: an unknown ID renders the bounded sentinel, never a
    // throw, so call sites stay on the structured error path.
    EXPECT_EQ(translate("data.provider.absent.message"),
              "{data.provider.absent.message}");
}

TEST(DataMessages, ReorderedPlaceholderCatalogFormatsByName) {
    const Catalog reordered = Catalog::from_json_text(kReorderedCatalog);
    const CatalogChain chain(
        {reordered, detail::domain_chain().catalogs().front()});
    const i18n::AsciiLocalization service;
    const Formatter formatter(chain, service, Locale::parse("en"));
    const i18n::FormatResult result = formatter.format(
        "data.provider.refresh.invalid_state",
        {{"provider", Argument::text("'p'")}, {"state", Argument::text("STOPPED")}});
    EXPECT_TRUE(result.diagnostics.empty());
    EXPECT_EQ(result.text, "from state STOPPED, provider 'p' cannot refresh");
}

TEST(DataMessages, AsciiLocaleKeepsNumbersMachineSafe) {
    const i18n::AsciiLocalization service;
    const Formatter formatter(detail::domain_chain(), service, Locale::parse("C"));
    const i18n::FormatResult result = formatter.format(
        "data.command.timeout", {{"timeout_ms", Argument::number(1500)}});
    EXPECT_TRUE(result.diagnostics.empty());
    EXPECT_EQ(result.text, "timeout after 1500 ms");
    EXPECT_EQ(result.text.find_first_not_of(
                  "\t\n\v\f\r !\"#$%&'()*+,-./0123456789:;<=>?@ABCDEF"
                  "GHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~"),
              std::string::npos);
}

TEST(DataMessages, SecretResolutionMessageCarriesKindNeverValue) {
    secrets::SecretResolutionError error;
    error.kind = secrets::SecretError::ProviderUnavailable;
    error.provider = "env";
    error.path = "API_KEY";
    const std::string message = secrets::resolution_error_message(error);
    EXPECT_EQ(message,
              "secret reference resolution failed: provider-unavailable");
    EXPECT_EQ(message.find("API_KEY"), std::string::npos);
    EXPECT_EQ(message.find("env"), std::string::npos);
}

} // namespace
} // namespace avui::data::l10n
