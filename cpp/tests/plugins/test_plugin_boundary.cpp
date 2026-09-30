// Focused conformance tests for the native plugin-boundary structured error
// adapters (AVUI-PLG-023/024; spec file 13 §14.3.6, spec file 14 §15.1.2).
//
// This file is NOT CMake-registered (integrator-owned central list); it is
// built and run with the manual focused-test link (see the P6 worklog
// report): compile this file together with cpp/src/plugins/plugin_boundary.cpp
// against the prebuilt base libavui_core.a with gtest and pthread.
#include <avui/plugins/plugin_boundary.hpp>

#include <typeinfo>

#include <gtest/gtest.h>

#include <cstddef>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {

using namespace avui;
using avui::plugins::FatalCondition;
using avui::plugins::PluginExceptionKind;
using avui::plugins::PluginHookSite;

PluginHookSite demo_site(ErrorScope scope = ErrorScope::Widget) {
  return avui::plugins::make_hook_site("widget:com.acme.sparkline",
                                       "on_app_start", "com.acme/pkg", scope);
}

class TestFatalCondition : public FatalCondition {};

class HostileError : public std::runtime_error {
public:
  HostileError()
      : std::runtime_error(
            "secret token \x1b]0;escape\x07 and \xff\xfe raw bytes") {}
};

TEST(PluginBoundaryTest, WrapsStdExceptionWithStableCodeAndProvenance) {
  PluginHookSite site = demo_site();
  try {
    avui::plugins::invoke_plugin_hook(
        site, []() -> int { throw std::runtime_error("hostile plugin text"); });
    FAIL() << "expected the wrapped plugin error";
  } catch (const Error &wrapped) {
    EXPECT_EQ(std::string(wrapped.code()), "capability.plugin_error");
    EXPECT_EQ(wrapped.category(), ErrorCategory::Capability);
    EXPECT_EQ(wrapped.scope(), ErrorScope::Widget);
    EXPECT_FALSE(wrapped.retry_safe());
    EXPECT_EQ(std::string(wrapped.remediation()),
              "Disable or correct the plugin package before retrying.");
    EXPECT_EQ(wrapped.context().at("plugin"), "widget:com.acme.sparkline");
    EXPECT_EQ(wrapped.context().at("hook"), "on_app_start");
    EXPECT_EQ(wrapped.context().at("origin"), "com.acme/pkg");
    EXPECT_EQ(wrapped.context().at("original").at("classification"),
              "std-exception");
    // The stable message never echoes the original exception text.
    EXPECT_EQ(wrapped.summary(),
              "plugin 'widget:com.acme.sparkline' hook 'on_app_start' "
              "failed");
    ASSERT_EQ(wrapped.causes().size(), 1u);
    EXPECT_EQ(wrapped.causes()[0].message, "hostile plugin text");
  }
}

TEST(PluginBoundaryTest, HookReturnsValueOrRunsVoidWhenSuccessful) {
  PluginHookSite site = demo_site();
  const int value =
      avui::plugins::invoke_plugin_hook(site, []() { return 41 + 1; });
  EXPECT_EQ(value, 42);

  bool ran = false;
  avui::plugins::invoke_plugin_hook(site, [&ran]() { ran = true; });
  EXPECT_TRUE(ran);
}

TEST(PluginBoundaryTest, SanitizesHostileCauseText) {
  PluginHookSite site = demo_site();
  try {
    avui::plugins::invoke_plugin_hook(site, []() { throw HostileError(); });
    FAIL() << "expected the wrapped plugin error";
  } catch (const Error &wrapped) {
    ASSERT_FALSE(wrapped.causes().empty());
    const std::string &cause = wrapped.causes()[0].message;
    // OSC payload and escape sequences are stripped; ill-formed UTF-8 is
    // replaced; the sanitized remainder stays attributable.
    EXPECT_EQ(cause.find("\x1b"), std::string::npos);
    EXPECT_EQ(cause.find("escape"), std::string::npos);
    EXPECT_NE(cause.find("\xEF\xBF\xBD"), std::string::npos);
    EXPECT_NE(cause.find("secret token"), std::string::npos);
    EXPECT_NE(cause.find("raw bytes"), std::string::npos);
  }
}

TEST(PluginBoundaryTest, BoundsHugeCauseText) {
  PluginHookSite site = demo_site();
  const std::string huge(1024 * 1024, 'x');
  try {
    avui::plugins::invoke_plugin_hook(
        site, [&huge]() { throw std::runtime_error(huge); });
    FAIL() << "expected the wrapped plugin error";
  } catch (const Error &wrapped) {
    ASSERT_EQ(wrapped.causes().size(), 1u);
    EXPECT_EQ(wrapped.causes()[0].message.size(), Error::kMaxCauseMessageBytes);
  }
}

TEST(PluginBoundaryTest, WrapsAvuiErrorPreservingCodeTraceAndChain) {
  PluginHookSite site = demo_site(ErrorScope::Provider);
  try {
    avui::plugins::invoke_plugin_hook(site, []() {
      Error::Options inner_options;
      inner_options.code = "runtime.lifecycle_error";
      inner_options.trace_id = "trc_77aa01";
      ErrorCause deep;
      deep.type = "std-exception";
      deep.message = "deadline exceeded";
      inner_options.causes.push_back(deep);
      throw Error("provider poll failed", inner_options);
    });
    FAIL() << "expected the wrapped plugin error";
  } catch (const Error &wrapped) {
    EXPECT_EQ(wrapped.scope(), ErrorScope::Provider);
    EXPECT_EQ(wrapped.context().at("original").at("classification"),
              "avui-error");
    EXPECT_EQ(wrapped.context().at("original").at("code"),
              "runtime.lifecycle_error");
    EXPECT_EQ(wrapped.trace_id(), "trc_77aa01");
    // The original chain is extended, never replaced (AVUI-PLG-024).
    ASSERT_EQ(wrapped.causes().size(), 2u);
    EXPECT_EQ(wrapped.causes()[0].message, "deadline exceeded");
    EXPECT_NE(wrapped.causes()[1].message.find("provider poll failed"),
              std::string::npos);
  }
}

TEST(PluginBoundaryTest, ChainDepthStaysWithinTheClosedBound) {
  PluginHookSite site = demo_site();
  try {
    avui::plugins::invoke_plugin_hook(site, []() {
      Error::Options deep_options;
      for (std::size_t index = 0; index < Error::kMaxCauseDepth; ++index) {
        ErrorCause cause;
        cause.type = "chain";
        cause.message = "level " + std::to_string(index);
        deep_options.causes.push_back(cause);
      }
      throw Error("deep failure", deep_options);
    });
    FAIL() << "expected the wrapped plugin error";
  } catch (const Error &wrapped) {
    // The closed depth bound keeps the most recent entries, so the
    // immediate original is always retained.
    EXPECT_EQ(wrapped.causes().size(), Error::kMaxCauseDepth);
    // Original-classification spelling is the compiler's typeid name of
    // the boundary-crossing type; it is not portable text (GCC mangles,
    // MSVC spells "class avui::Error"), so pin it to this build's own
    // typeid of the known wrapped type instead of a literal.
    EXPECT_EQ(wrapped.causes().back().type, typeid(avui::Error).name());
    EXPECT_EQ(wrapped.causes()[0].message, "level 1");
  }
}

TEST(PluginBoundaryTest, UnknownThrowableRetainsNoText) {
  PluginHookSite site = demo_site();
  try {
    avui::plugins::invoke_plugin_hook(site, []() -> void {
      throw 42; // non-standard throwable
    });
    FAIL() << "expected the wrapped plugin error";
  } catch (const Error &wrapped) {
    EXPECT_EQ(wrapped.context().at("original").at("classification"),
              "unknown-throwable");
    ASSERT_EQ(wrapped.causes().size(), 1u);
    EXPECT_EQ(wrapped.causes()[0].type, "unknown-throwable");
    EXPECT_TRUE(wrapped.causes()[0].message.empty());
  }
}

TEST(PluginBoundaryTest, FatalConditionPropagatesUnwrappedWithDiagnostic) {
  PluginHookSite site = demo_site();
  std::vector<Error> diagnostics;
  try {
    avui::plugins::invoke_plugin_hook(
        site, []() -> void { throw TestFatalCondition(); },
        [&diagnostics](const Error &diagnostic) {
          diagnostics.push_back(diagnostic);
        });
    FAIL() << "expected the fatal condition to propagate";
  } catch (const TestFatalCondition &) {
    // The original fatal condition is re-thrown unwrapped (AVUI-REL-006).
    SUCCEED();
  } catch (const std::exception &) {
    FAIL() << "fatal condition must not be replaced";
  }
  ASSERT_EQ(diagnostics.size(), 1u);
  EXPECT_EQ(std::string(diagnostics[0].code()), "runtime.fatal_condition");
  EXPECT_TRUE(diagnostics[0].is_fatal());
  EXPECT_EQ(diagnostics[0].scope(), ErrorScope::Application);
  EXPECT_EQ(diagnostics[0].context().at("plugin"), "widget:com.acme.sparkline");
  EXPECT_EQ(diagnostics[0].context().at("hook"), "on_app_start");
}

TEST(PluginBoundaryTest, ThrowingDiagnosticSinkDoesNotAbortFatalPropagation) {
  PluginHookSite site = demo_site();
  try {
    avui::plugins::invoke_plugin_hook(
        site, []() -> void { throw TestFatalCondition(); },
        [](const Error &) { throw std::runtime_error("sink down"); });
    FAIL() << "expected the fatal condition to propagate";
  } catch (const TestFatalCondition &) {
    SUCCEED();
  }
}

TEST(PluginBoundaryTest, BadAllocPropagatesUnwrapped) {
  PluginHookSite site = demo_site();
  try {
    avui::plugins::invoke_plugin_hook(site,
                                      []() -> void { throw std::bad_alloc(); });
    FAIL() << "expected bad_alloc to propagate";
  } catch (const Error &) {
    FAIL() << "bad_alloc must not be wrapped (containment allocates)";
  } catch (const std::bad_alloc &) {
    SUCCEED();
  }
}

TEST(PluginBoundaryTest, HookSiteValidationAndSanitization) {
  const PluginHookSite site = avui::plugins::make_hook_site(
      "provider:org.example.http-json", "factory");
  EXPECT_EQ(site.plugin, "provider:org.example.http-json");
  EXPECT_EQ(site.hook, "factory");
  EXPECT_TRUE(site.origin.empty());
  EXPECT_EQ(site.scope, ErrorScope::Widget);

  // Control characters and escapes are sanitized out of the identity: the
  // OSC sequence (including its payload) is stripped entirely and a bare
  // C0 control is replaced with U+FFFD.
  const PluginHookSite hostile =
      avui::plugins::make_hook_site("widget:\x1b]0;evil\x07"
                                    "com.acme",
                                    "on_\x07"
                                    "register");
  EXPECT_EQ(hostile.plugin, "widget:com.acme");
  EXPECT_EQ(hostile.plugin.find("\x1b"), std::string::npos);
  EXPECT_EQ(hostile.hook.find("\x07"), std::string::npos);
  EXPECT_NE(hostile.hook.find("\xEF\xBF\xBD"), std::string::npos);

  EXPECT_THROW(avui::plugins::make_hook_site("", "hook"),
               std::invalid_argument);
  EXPECT_THROW(avui::plugins::make_hook_site("widget:ok", ""),
               std::invalid_argument);
  EXPECT_THROW(
      avui::plugins::make_hook_site(
          std::string(avui::plugins::kMaxPluginNameBytes + 1, 'a'), "hook"),
      std::invalid_argument);
  // Hostile input is never echoed by the data-boundary failure.
  try {
    avui::plugins::make_hook_site(
        std::string(avui::plugins::kMaxPluginNameBytes + 8, 'x'), "hook");
  } catch (const std::invalid_argument &error) {
    EXPECT_EQ(std::string(error.what()).find("xxxx"), std::string::npos);
  }
}

TEST(PluginBoundaryTest, ClassificationRoundTrip) {
  const std::pair<PluginExceptionKind, const char *> cases[] = {
      {PluginExceptionKind::AvuiError, "avui-error"},
      {PluginExceptionKind::StdException, "std-exception"},
      {PluginExceptionKind::UnknownThrowable, "unknown-throwable"},
  };
  for (const auto &entry : cases) {
    EXPECT_STREQ(avui::plugins::plugin_exception_kind_name(entry.first),
                 entry.second);
    PluginExceptionKind parsed = PluginExceptionKind::UnknownThrowable;
    ASSERT_TRUE(
        avui::plugins::plugin_exception_kind_from_string(entry.second, parsed));
    EXPECT_EQ(parsed, entry.first);
  }
  PluginExceptionKind parsed = PluginExceptionKind::UnknownThrowable;
  EXPECT_FALSE(avui::plugins::plugin_exception_kind_from_string(
      "something-else", parsed));
}

TEST(PluginBoundaryTest, NormativeHookSpellingsAreFixed) {
  EXPECT_EQ(std::string(avui::plugins::kHookOnRegister), "on_register");
  EXPECT_EQ(std::string(avui::plugins::kHookOnValidate), "on_validate");
  EXPECT_EQ(std::string(avui::plugins::kHookOnCompatCheck), "on_compat_check");
  EXPECT_EQ(std::string(avui::plugins::kHookOnAppStart), "on_app_start");
  EXPECT_EQ(std::string(avui::plugins::kHookOnReload), "on_reload");
  EXPECT_EQ(std::string(avui::plugins::kHookOnAppStop), "on_app_stop");
  EXPECT_EQ(std::string(avui::plugins::kHookFactory), "factory");
  EXPECT_EQ(std::string(avui::plugins::kHookCallback), "callback");
}

TEST(PluginBoundaryTest, WrappedErrorSerializesCanonically) {
  PluginHookSite site = demo_site();
  Error wrapped = avui::plugins::wrap_plugin_exception(
      site, PluginExceptionKind::StdException, "StdRuntimeError",
      "bounded cause", nullptr);
  const std::string first = wrapped.serialize();
  const std::string second =
      Error::from_record(static_cast<std::string_view>(first)).serialize();
  EXPECT_EQ(first, second); // canonical record round trip is byte-stable
}

} // namespace
