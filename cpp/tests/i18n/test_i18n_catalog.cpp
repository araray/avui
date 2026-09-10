// Catalog contract tests (AVUI-I18N-001): canonical English catalog, message
// metadata, placeholder grammar, fallback chains, fail-closed validation, and
// thread-safe immutability.
#include <gtest/gtest.h>

#include <algorithm>
#include <fstream>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/i18n/catalog.hpp>
#include <avui/i18n/locale.hpp>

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

Catalog load_catalog(const std::string &path) {
  return Catalog::from_json_text(read_file(path));
}

Catalog canonical_english() {
  return load_catalog(std::string(AVUI_I18N_RESOURCES_DIR) +
                      "/avui.catalog.en.v1.json");
}

std::string invalid_path(const char *name) {
  return std::string(AVUI_I18N_DATA_DIR) + "/catalogs/invalid/" + name;
}

TEST(I18nCatalog, CanonicalEnglishCatalogLoads) {
  const Catalog catalog = canonical_english();
  EXPECT_EQ(catalog.catalog_id(), "avui.framework");
  EXPECT_EQ(catalog.language(), "en");
  EXPECT_EQ(catalog.version(), "1.0.0");
  EXPECT_TRUE(catalog.fallback().empty());
  // 14 foundation entries; wave-1 batches add domain entries (the migrated
  // semantic IDs are recorded in python/tests/test_domain_messages.py).
  EXPECT_GE(catalog.size(), std::size_t{14});
}

TEST(I18nCatalog, MessageLookupAndMetadata) {
  const Catalog catalog = canonical_english();
  const Message *message = catalog.find("core.task.completed");
  ASSERT_NE(message, nullptr);
  EXPECT_FALSE(message->plural);
  EXPECT_EQ(message->text, "Completed {count:number} of {total:number} tasks.");
  EXPECT_TRUE(message->comment.empty());

  const std::vector<Placeholder> placeholders = message->placeholders();
  ASSERT_EQ(placeholders.size(), std::size_t{2});
  EXPECT_EQ(placeholders[0].name, "count");
  EXPECT_EQ(placeholders[0].type, PlaceholderType::number);
  EXPECT_EQ(placeholders[1].name, "total");
  EXPECT_EQ(placeholders[1].type, PlaceholderType::number);

  const Message *with_comment = catalog.find("cli.command.failed");
  ASSERT_NE(with_comment, nullptr);
  EXPECT_EQ(with_comment->comment,
            "Exit codes are machine keys and stay untranslated; only the "
            "sentence around them is a catalog entry.");

  EXPECT_EQ(catalog.find("no.such.message"), nullptr);
}

TEST(I18nCatalog, PluralFamiliesCarryOther) {
  const Catalog catalog = canonical_english();
  const Message *message = catalog.find("cli.items.selected");
  ASSERT_NE(message, nullptr);
  EXPECT_TRUE(message->plural);
  EXPECT_EQ(message->plural_forms.size(), std::size_t{3});
  EXPECT_EQ(message->plural_forms.at("zero"), "No items selected.");
  EXPECT_EQ(message->plural_forms.at("one"), "{count:number} item selected.");
  EXPECT_EQ(message->plural_forms.at("other"),
            "{count:number} items selected.");
}

TEST(I18nCatalog, PlaceholderGrammar) {
  const std::vector<Placeholder> placeholders =
      parse_placeholders("Hi {who:text}, {{literal}} and }} no; {n:number}.");
  EXPECT_EQ(placeholders.size(), std::size_t{2});
  EXPECT_EQ(placeholders[0].name, "who");
  EXPECT_EQ(placeholders[0].type, PlaceholderType::text);
  EXPECT_EQ(placeholders[1].name, "n");
  EXPECT_EQ(placeholders[1].type, PlaceholderType::number);

  EXPECT_THROW(parse_placeholders("Hello {name}."), I18nError);
  EXPECT_THROW(parse_placeholders("Hello {name:text"), I18nError);
  EXPECT_THROW(parse_placeholders("Hello {name:colour}."), I18nError);
  EXPECT_THROW(parse_placeholders("Hello {Name:text}."), I18nError);
  EXPECT_THROW(parse_placeholders("{a:text} {a:text}"), I18nError);
  EXPECT_THROW(parse_placeholders("stray } brace"), I18nError);
  EXPECT_THROW(parse_placeholders(std::string("nul\0inside", 10)), I18nError);

  std::string many;
  for (int i = 0; i < 33; ++i) {
    many += "{" + std::to_string(i) + ":number}";
  }
  EXPECT_THROW(parse_placeholders(many), I18nError);
}

TEST(I18nCatalog, FallbackChainResolvesFirstMatch) {
  std::vector<Catalog> catalogs;
  catalogs.push_back(
      load_catalog(std::string(AVUI_I18N_DATA_DIR) + "/catalogs/fr.json"));
  catalogs.push_back(canonical_english());
  const CatalogChain chain(std::move(catalogs));

  std::string origin;
  const Message *french = chain.find("core.task.completed", &origin);
  ASSERT_NE(french, nullptr);
  EXPECT_EQ(origin, "fr");
  EXPECT_EQ(french->text,
            "Tâches terminées : {total:number} sur {count:number}.");

  const Message *english = chain.find("cli.command.failed", &origin);
  ASSERT_NE(english, nullptr);
  EXPECT_EQ(origin, "en");
  EXPECT_EQ(chain.find("test.absent"), nullptr);
}

TEST(I18nCatalog, ValidationRejectsInvalidCatalogs) {
  struct Case {
    const char *file;
  };
  const Case cases[] = {
      {"bad_schema.json"},
      {"bad_catalog_id.json"},
      {"bad_language.json"},
      {"bad_version.json"},
      {"missing_messages.json"},
      {"empty_messages.json"},
      {"bad_message_id.json"},
      {"unbalanced_brace.json"},
      {"untyped_placeholder.json"},
      {"unknown_type.json"},
      {"duplicate_placeholder.json"},
      {"plural_missing_other.json"},
      {"unknown_plural_category.json"},
      {"duplicate_fallback.json"},
      {"both_text_and_plural.json"},
      {"unknown_member.json"},
      {"oversized_text.json"},
      {"not_json.json"},
      {"invalid_utf8.json"},
  };
  for (const Case &item : cases) {
    EXPECT_THROW(load_catalog(invalid_path(item.file)), I18nError)
        << "expected rejection of " << item.file;
  }
}

TEST(I18nCatalog, CatalogsAreImmutableAndThreadSafe) {
  const Catalog catalog = canonical_english();
  const CatalogChain chain(std::vector<Catalog>{catalog, canonical_english()});
  std::vector<std::string> results;
  std::mutex mutex;
  std::vector<std::thread> threads;
  for (int worker = 0; worker < 4; ++worker) {
    threads.emplace_back([&chain, &results, &mutex] {
      for (int iteration = 0; iteration < 50; ++iteration) {
        const Message *message = chain.find("core.task.completed");
        const std::lock_guard<std::mutex> lock(mutex);
        results.push_back(message == nullptr ? std::string() : message->text);
      }
    });
  }
  for (std::thread &thread : threads) {
    thread.join();
  }
  EXPECT_EQ(results.size(), std::size_t{200});
  EXPECT_TRUE(
      std::all_of(results.begin(), results.end(), [](const std::string &text) {
        return text == "Completed {count:number} of "
                       "{total:number} tasks.";
      }));
}

} // namespace
} // namespace avui::i18n
