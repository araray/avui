// Locale contract tests (AVUI-I18N-003/004): tag parsing and
// canonicalization, ASCII degradation under C/non-UTF-8 locales, read-only
// environment inspection, and the no-ambient-locale-mutation guarantee.
#include <gtest/gtest.h>

#include <clocale>
#include <cstdlib>
#include <locale>
#include <map>
#include <string>

#include <avui/i18n/catalog.hpp>
#include <avui/i18n/locale.hpp>

#include "../portable_env.hpp"

using avui_test::set_environment;
using avui_test::unset_environment;

namespace avui::i18n {
namespace {

class LocaleEnvironment : public ::testing::Test {
protected:
  void SetUp() override {
    for (const char *name : {"LC_ALL", "LC_MESSAGES", "LANG"}) {
      const char *value = std::getenv(name);
      if (value != nullptr) {
        saved_[name] = value;
        unset_environment(name);
      }
    }
  }
  void TearDown() override {
    for (const auto &[name, value] : saved_) {
      set_environment(name.c_str(), value.c_str());
    }
  }
  std::map<std::string, std::string> saved_;
};

TEST(I18nLocale, ParsesAndCanonicalizesTags) {
  EXPECT_EQ(Locale::parse("en").to_tag(), "en");
  EXPECT_EQ(Locale::parse("en-US").to_tag(), "en-US");
  EXPECT_EQ(Locale::parse("en_US").to_tag(), "en-US");
  EXPECT_EQ(Locale::parse("en-Latn-US").to_tag(), "en-Latn-US");
  EXPECT_EQ(Locale::parse("EN-us").to_tag(), "en-US");
  EXPECT_EQ(Locale::parse("de").language(), "de");
  EXPECT_EQ(Locale::parse("en-Latn-US").region(), "US");
  EXPECT_EQ(Locale::parse("en-Latn-US").script(), "Latn");
  EXPECT_EQ(Locale().to_tag(), "en");
  EXPECT_FALSE(Locale().is_ascii_degraded());
}

TEST(I18nLocale, CLocaleIsAsciiDegraded) {
  const Locale c = Locale::c();
  EXPECT_EQ(c.to_tag(), "c");
  EXPECT_TRUE(c.is_ascii_degraded());
  EXPECT_TRUE(Locale::parse("C").is_ascii_degraded());
  EXPECT_TRUE(Locale::parse("POSIX").is_ascii_degraded());
}

TEST(I18nLocale, CodesetsDecideDegradation) {
  EXPECT_FALSE(Locale::parse("en_US.UTF-8").is_ascii_degraded());
  EXPECT_FALSE(Locale::parse("en_US.utf-8").is_ascii_degraded());
  EXPECT_TRUE(Locale::parse("en_US.ISO-8859-1").is_ascii_degraded());
  EXPECT_TRUE(Locale::parse("en_US.LATIN1").is_ascii_degraded());
  EXPECT_EQ(Locale::parse("en_US.ISO-8859-1").to_tag(), "en-US");
}

TEST(I18nLocale, RejectsInvalidTags) {
  EXPECT_THROW(Locale::parse(""), I18nError);
  EXPECT_THROW(Locale::parse("not a locale!"), I18nError);
  EXPECT_THROW(Locale::parse("e"), I18nError);
  EXPECT_THROW(Locale::parse("toolonglanguagetag"), I18nError);
  EXPECT_THROW(Locale::parse("en-US-x-y"), I18nError);
  EXPECT_THROW(Locale::parse("en_US.UTF-8@euro"), I18nError);
  EXPECT_THROW(Locale::parse("en_12US"), I18nError);
}

TEST(I18nLocale, EnvironmentIsReadOnlyAndDegrades) {
  set_environment("LC_ALL", "en_US.UTF-8");
  EXPECT_EQ(Locale::from_environment().to_tag(), "en-US");
  set_environment("LC_ALL", "fr_FR");
  EXPECT_EQ(Locale::from_environment().language(), "fr");
  set_environment("LC_ALL", "C");
  EXPECT_TRUE(Locale::from_environment().is_ascii_degraded());
  set_environment("LC_ALL", "en_US.ISO-8859-1");
  EXPECT_TRUE(Locale::from_environment().is_ascii_degraded());
  set_environment("LC_ALL", "@!not-a-locale");
  EXPECT_TRUE(Locale::from_environment().is_ascii_degraded());
  unset_environment("LC_ALL");
  set_environment("LC_MESSAGES", "de_DE.UTF-8");
  EXPECT_EQ(Locale::from_environment().language(), "de");
  unset_environment("LC_MESSAGES");
  set_environment("LANG", "C");
  EXPECT_TRUE(Locale::from_environment().is_ascii_degraded());
  unset_environment("LANG");
  EXPECT_EQ(Locale::from_environment().to_tag(), "en");
}

TEST(I18nLocale, NoAmbientProcessLocaleMutation) {
  // The localization foundation never touches the process locale: capture
  // the current global locale and C locale, run every i18n entry point, and
  // require both to be byte-identical afterwards (AVUI-I18N-003/004).
  const std::string before_c = std::setlocale(LC_ALL, nullptr);
  const std::locale before = std::locale::global(std::locale());

  const Locale locale = Locale::parse("en_US.ISO-8859-1");
  (void)Locale::parse("en-US");
  (void)Locale::c();
  (void)Locale::from_environment();

  const std::string after_c = std::setlocale(LC_ALL, nullptr);
  const std::locale after = std::locale::global(std::locale());
  EXPECT_EQ(before_c, after_c);
  EXPECT_EQ(before, after);
}

} // namespace
} // namespace avui::i18n
