// Transform tests — §7.6.3 (AVUI-DAT-035/036, D-15): the transform
// registry, the restricted value-transform grammar, the parse-time node
// ceiling, the run-time evaluation budget, and the committed accept/reject
// corpus (cross-language parity artifact).
#include <gtest/gtest.h>

#include <fstream>
#include <limits>
#include <sstream>
#include <string>

#include <avui/data/transforms.hpp>

#ifndef AVUI_TRANSFORM_DATA_DIR
#define AVUI_TRANSFORM_DATA_DIR "tests/data/transforms"
#endif

namespace avui::data::test {
namespace {

using nlohmann::json;

// --- registry ---

TEST(TransformRegistry, RegisterLookupApply) {
    auto reg = TransformRegistry::with_builtins();
    EXPECT_TRUE(reg->contains("clamp"));
    EXPECT_NE(reg->lookup("round"), nullptr);
    EXPECT_EQ(reg->lookup("nonexistent"), nullptr);
    EXPECT_EQ(reg->placement("clamp"), TransformPlacement::Inline);
    EXPECT_FALSE(reg->placement("nonexistent").has_value());
    // Unknown names are error values, never throws (total function).
    const TransformResult unknown = reg->apply("nonexistent", json(1));
    EXPECT_FALSE(unknown.ok);
    EXPECT_NE(unknown.error.find("transform.unknown"), std::string::npos);
    // Duplicate registration rejected; overwrite allowed explicitly.
    EXPECT_THROW(reg->add("clamp", {}, ""), TransformError);
    EXPECT_THROW(reg->add("", [](const json&, const json&) {
        return TransformResult::success(json());
    }), TransformError);
    reg->add("double_it",
             [](const json& in, const json&) {
                 return TransformResult::success(
                     json(in.get<double>() * 2.0));
             },
             "", true);
    EXPECT_TRUE(reg->apply("double_it", json(21)).ok);
    // Deterministic enumeration.
    const auto names = reg->names();
    EXPECT_TRUE(std::is_sorted(names.begin(), names.end()));

    reg->add(
        "heavy", [](const json& in, const json&) {
            return TransformResult::success(in);
        },
        "", false, TransformPlacement::ManagedWorker);
    EXPECT_EQ(reg->placement("heavy"), TransformPlacement::ManagedWorker);
}

TEST(TransformRegistry, ApplyRetainsItsActiveCallbackAcrossOverride) {
    auto registry = std::make_shared<TransformRegistry>();
    auto lifetime = std::make_shared<int>(1);
    std::weak_ptr<int> weak = lifetime;
    registry->add(
        "app.self-replacing",
        [registry, held = lifetime, &weak](const json& value, const json&) {
            registry->add(
                "app.self-replacing",
                [](const json&, const json&) {
                    return TransformResult::success("replacement");
                },
                "", true);
            EXPECT_FALSE(weak.expired());
            return TransformResult::success(value);
        });
    lifetime.reset();
    const TransformResult first = registry->apply("app.self-replacing", 7);
    EXPECT_TRUE(first.ok);
    EXPECT_EQ(first.value, 7);
    EXPECT_TRUE(weak.expired());
    EXPECT_EQ(registry->apply("app.self-replacing", 8).value, "replacement");
}

TEST(TransformRegistry, BuiltinCoverage) {
    auto reg = TransformRegistry::with_builtins();
    // Numeric conversion / rounding / scaling / clamping.
    EXPECT_EQ(reg->apply("to_number", json("3.5")).value, 3.5);
    EXPECT_FALSE(reg->apply("to_number", json("3.5x")).ok);
    EXPECT_EQ(reg->apply("round", json(2.5)).value, 3.0);
    EXPECT_EQ(reg->apply("scale", json(2), json({{"factor", 3}, {"offset", 1}}))
                  .value,
              7.0);
    EXPECT_EQ(reg->apply("clamp", json(150), json({{"min", 0}, {"max", 100}}))
                  .value,
              100.0);
    // Formatting / units / percentages.
    EXPECT_EQ(reg->apply("format_fixed", json(3.14159), json({{"precision", 2}}))
                  .value,
              "3.14");
    EXPECT_EQ(reg->apply("percent", json(25), json({{"total", 200}})).value,
              "13%"); // 12.5 rounds at precision 0
    EXPECT_EQ(reg->apply("format_bytes", json(2048)).value, "2.0 KiB");
    EXPECT_EQ(reg->apply("format_time", json(3661000 * 1)).value, "01:01:01");
    // Safe path selection / default-coalesce.
    EXPECT_EQ(reg->apply("path", json({{"a", {{"b", 7}}}}),
                         json({{"path", "a.b"}}))
                  .value,
              7);
    EXPECT_EQ(reg->apply("path", json({{"a/b", json::array({{{"~name", 9}}})}}),
                         json({{"path", "/a~1b/0/~0name"}}))
                  .value,
              9);
    EXPECT_TRUE(reg->apply("path", json::object(), json({{"path", "missing"}}))
                    .value.is_null());
    EXPECT_FALSE(reg->apply("path", json::object(),
                            json({{"path", std::string(513, 'a')}}))
                     .ok);
    std::string unicode_path;
    for (std::size_t index = 0; index < 512; ++index) {
        unicode_path += "é";
    }
    EXPECT_TRUE(reg->apply("path", json::object(), json({{"path", unicode_path}}))
                    .ok);
    unicode_path += "é";
    EXPECT_FALSE(
        reg->apply("path", json::object(), json({{"path", unicode_path}})).ok);
    std::string too_many_segments = "a";
    for (std::size_t index = 1; index < 129; ++index) {
        too_many_segments += ".a";
    }
    EXPECT_FALSE(reg->apply("path", json::object(),
                            json({{"path", too_many_segments}}))
                     .ok);
    EXPECT_EQ(reg->apply("coalesce", json(), json({{"default", "n/a"}})).value,
              "n/a");
    EXPECT_EQ(reg->apply("coalesce", json("x")).value, "x");
    // Row projection.
    EXPECT_EQ(reg->apply("project",
                         json({{"a", 1}, {"b", 2}, {"c", 3}}),
                         json({{"columns", json::array({"a", "c"})}}))
                  .value,
              json({{"a", 1}, {"c", 3}}));
    // Boolean composition.
    EXPECT_EQ(reg->apply("not", json(true)).value, false);
    EXPECT_EQ(reg->apply("not", json()).value, true);
    // Type errors are values (AVUI-DAT-035).
    EXPECT_FALSE(reg->apply("clamp", json("nope")).ok);
}

TEST(TransformRegistry, MapFilterOverRegisteredNames) {
    auto reg = TransformRegistry::with_builtins();
    // map: apply a registered transform per element.
    const TransformResult mapped = reg->apply(
        "map", json::array({"1", "2", "3"}),
        json({{"transform", "to_number"}}));
    ASSERT_TRUE(mapped.ok);
    EXPECT_EQ(mapped.value, json::array({1.0, 2.0, 3.0}));
    // filter: keep elements the registered predicate judges truthy.
    reg->add("is_even", [](const json& in, const json&) {
        return TransformResult::success(json(in.get<int>() % 2 == 0));
    });
    const TransformResult evens =
        reg->apply("filter", json::array({1, 2, 3, 4}),
                   json({{"predicate", "is_even"}}));
    ASSERT_TRUE(evens.ok);
    EXPECT_EQ(evens.value, json::array({2, 4}));
    // Non-registered predicates are rejected (closed composition).
    EXPECT_FALSE(reg->apply("map", json::array({1}),
                            json({{"transform", "eval"}}))
                     .ok);
    EXPECT_FALSE(reg->apply("map", json(5), json({{"transform", "to_number"}}))
                     .ok);
}

TEST(TransformRegistry, ExactJsonBoundaryMakesApplicationTotal) {
    auto reg = TransformRegistry::with_builtins();
    reg->add("nonfinite", [](const json&, const json&) {
        return TransformResult::success(
            json(std::numeric_limits<double>::infinity()));
    });

    const TransformResult output = reg->apply("nonfinite", json(1));
    EXPECT_FALSE(output.ok);
    EXPECT_NE(output.error.find("transform.value"), std::string::npos);
    EXPECT_FALSE(reg->apply("not", json::array(), json::array()).ok);
    EXPECT_FALSE(reg->apply("not",
                            json(std::numeric_limits<double>::quiet_NaN()))
                     .ok);
    EXPECT_FALSE(reg->apply("to_number", json("nan")).ok);
    EXPECT_FALSE(reg->apply("scale", json(1e308), json{{"factor", 1e308}})
                     .ok);

    json deep = nullptr;
    for (std::size_t depth = 0; depth < 65; ++depth) {
        deep = json::array({std::move(deep)});
    }
    const TransformResult bounded = reg->apply("not", deep);
    EXPECT_FALSE(bounded.ok);
    EXPECT_NE(bounded.error.find("structural bounds"), std::string::npos);

    const std::string invalid_utf8(1, static_cast<char>(0xFF));
    EXPECT_FALSE(reg->apply("not", json(invalid_utf8)).ok);
}

// --- grammar bounds (AVUI-DAT-036) ---

TEST(TransformGrammar, NodeCeilingAtParseTime) {
    // 65 `not` operators exceed the 64-node ceiling (each node counts).
    std::string expr;
    for (int i = 0; i < 65; ++i) {
        expr += "not ";
    }
    expr += "value";
    TransformExpression out;
    TransformCompileError error;
    EXPECT_FALSE(compile_transform(expr, out, error));
    EXPECT_NE(error.message.find("node ceiling"), std::string::npos);

    // At the ceiling it still compiles.
    std::string at_ceiling;
    for (int i = 0; i < 63; ++i) {
        at_ceiling += "not ";
    }
    at_ceiling += "value";
    EXPECT_TRUE(compile_transform(at_ceiling, out, error)) << error.message;
}

TEST(TransformGrammar, RunTimeBudgetCutoff) {
    // The evaluation budget bounds node visits per invocation; a tiny
    // budget cuts off mid-expression and reports an error VALUE routed to
    // the binding error policy — never a crash (AVUI-DAT-036).
    TransformExpression expr;
    TransformCompileError error;
    ASSERT_TRUE(compile_transform("value.a > 1 and value.b > 2", expr, error));
    TransformGrammarLimits limits;
    limits.max_eval_steps = 3;
    const TransformResult r = expr.eval(json({{"a", 5}, {"b", 5}}), limits);
    EXPECT_FALSE(r.ok);
    EXPECT_NE(r.error.find("transform.budget"), std::string::npos);
    // A sufficient budget evaluates the same expression fine.
    limits.max_eval_steps = 256;
    const TransformResult ok = expr.eval(json({{"a", 5}, {"b", 5}}), limits);
    ASSERT_TRUE(ok.ok);
    EXPECT_EQ(ok.value, true);
}

TEST(TransformGrammar, MatchBudgetIsBounded) {
    // match() runs on the BudgetRegex step budget: a slow pattern is an
    // error value, never a hang (AVUI-DAT-022/036).
    TransformExpression expr;
    TransformCompileError error;
    ASSERT_TRUE(compile_transform("match(value, '(a+)+$')", expr, error));
    TransformGrammarLimits limits;
    limits.match_regex_budget = 64; // tiny: forces the over-budget path
    const TransformResult r = expr.eval(json("aaaaaaaaaaaaaaaaaaaaaaaaab"),
                                        limits);
    EXPECT_FALSE(r.ok);
    EXPECT_NE(r.error.find("transform.budget"), std::string::npos);
}

TEST(TransformGrammar, NoEscapeHatches) {
    // AVUI-DAT-035: no eval/imports/attribute access/comprehensions/dunder
    // names — everything outside the closed surface fails at parse time.
    for (const char* hostile :
         {"eval('1')", "exec(value)", "__import__('os')", "value.__class__",
          "value[x for x in value]", "globals()", "value.a.b()", "open('f')",
          "lambda: 1", "value if value else 0"}) {
        TransformExpression out;
        TransformCompileError error;
        EXPECT_FALSE(compile_transform(hostile, out, error))
            << "hostile expression accepted: " << hostile;
    }
}

TEST(TransformGrammar, SourceLengthBound) {
    TransformExpression out;
    TransformCompileError error;
    const std::string huge(600, ' '); // beyond the 512-char bound
    EXPECT_FALSE(compile_transform("value" + huge, out, error));
    EXPECT_NE(error.message.find("length bound"), std::string::npos);

    TransformGrammarLimits unicode_limits;
    unicode_limits.max_source_chars = 3;
    EXPECT_TRUE(compile_transform("'é'", out, error, unicode_limits))
        << error.message;
    unicode_limits.max_source_chars = 2;
    EXPECT_FALSE(compile_transform("'é'", out, error, unicode_limits));

    const std::string invalid_utf8(1, static_cast<char>(0xFF));
    EXPECT_FALSE(compile_transform(invalid_utf8, out, error));
    EXPECT_NE(error.message.find("UTF-8"), std::string::npos);
}

TEST(TransformGrammar, NonFiniteValuesAreErrors) {
    TransformExpression identity;
    TransformCompileError error;
    ASSERT_TRUE(compile_transform("value", identity, error));
    const TransformResult invalid_input = identity.eval(
        json(std::numeric_limits<double>::quiet_NaN()));
    EXPECT_FALSE(invalid_input.ok);
    EXPECT_NE(invalid_input.error.find("transform.value"), std::string::npos);

    TransformExpression overflow;
    ASSERT_TRUE(compile_transform("round(1e308, 308)", overflow, error));
    const TransformResult invalid_output = overflow.eval(nullptr);
    EXPECT_FALSE(invalid_output.ok);
    EXPECT_NE(invalid_output.error.find("transform.value"), std::string::npos);
}

// --- the committed corpus (cross-language parity, §7.6.3) ---

TEST(TransformCorpus, AcceptRejectAndEvaluation) {
    std::ifstream in(std::string(AVUI_TRANSFORM_DATA_DIR) +
                     "/transform_corpus.jsonl");
    ASSERT_TRUE(in.good()) << "missing transform corpus at "
                           << AVUI_TRANSFORM_DATA_DIR;
    std::string line;
    std::size_t cases = 0, accepts = 0, rejects = 0;
    while (std::getline(in, line)) {
        if (line.empty()) {
            continue;
        }
        ++cases;
        const json c = json::parse(line);
        const std::string name = c.at("name").get<std::string>();
        const std::string expr = c.at("expr").get<std::string>();
        TransformExpression parsed;
        TransformCompileError error;
        const bool accepted = compile_transform(expr, parsed, error);
        EXPECT_EQ(accepted, c.at("accept").get<bool>())
            << name << " (expr: " << expr << ", error: " << error.message
            << ")";
        if (!accepted) {
            ++rejects;
            continue;
        }
        ++accepts;
        if (c.contains("expect_error")) {
            const TransformResult r = parsed.eval(c.at("input"));
            ASSERT_FALSE(r.ok) << name;
            EXPECT_NE(r.error.find(c.at("expect_error").get<std::string>()),
                      std::string::npos)
                << name << ": " << r.error;
        } else if (c.contains("expect")) {
            const TransformResult r = parsed.eval(c.at("input"));
            ASSERT_TRUE(r.ok) << name << ": " << r.error;
            EXPECT_EQ(r.value, c.at("expect")) << name;
        }
    }
    EXPECT_GE(cases, 40u);
    EXPECT_GE(accepts, 20u);
    EXPECT_GE(rejects, 10u);
}

} // namespace
} // namespace avui::data::test
