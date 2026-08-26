// confy integration smoke test: defaults + overrides, dot-path access.
#include <gtest/gtest.h>

#include <confy/Config.hpp>

namespace {

TEST(ConfySmoke, DefaultsOverridesAndDotPath) {
    confy::LoadOptions opts;
    opts.load_dotenv_file = false;
    opts.prefix = std::nullopt; // hermetic: no environment loading
    opts.defaults = confy::Value::object();
    opts.defaults["ui"] = confy::Value::object();
    opts.defaults["ui"]["resize_debounce_ms"] = 120;
    opts.defaults["ui"]["theme"] = "default-dark";
    opts.overrides = {{"ui.theme", confy::Value("solarized")}};

    confy::Config cfg = confy::Config::load(opts);
    EXPECT_EQ(cfg.get<int>("ui.resize_debounce_ms", -1), 120);
    EXPECT_EQ(cfg.get<std::string>("ui.theme", ""), "solarized");
    EXPECT_TRUE(cfg.contains("ui.theme"));
    EXPECT_FALSE(cfg.contains("ui.missing"));
    EXPECT_EQ(cfg.get<int>("ui.missing", 7), 7);
}

} // namespace
