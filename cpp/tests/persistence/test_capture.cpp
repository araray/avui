// Declared persistence capture and sensitivity policy — AVUI-SER-002…004.
#include <gtest/gtest.h>

#include <functional>
#include <string>
#include <vector>

#include <avui/persistence/capture.hpp>

namespace {

using avui::PersistenceField;
using avui::Sensitivity;
using avui::persistence::CaptureError;
using avui::persistence::CaptureErrorCode;
using avui::persistence::PersistenceObject;
using avui::persistence::RedactionResult;

PersistenceObject sample() {
    return {
        "editor",
        {{"width", "integer", 80, Sensitivity::Public, {}},
         {"mode", "string", "normal", Sensitivity::Internal, {}},
         {"draft", "string", "", Sensitivity::Sensitive, {}},
         {"token", "string", "", Sensitivity::Secret, {}}},
        {},
    };
}

void expect_code(const std::function<void()>& action,
                 CaptureErrorCode expected) {
    try {
        action();
        FAIL() << "expected CaptureError";
    } catch (const CaptureError& error) {
        EXPECT_EQ(error.code(), expected);
    }
}

TEST(PersistenceCapture, CapturesOnlyDeclaredAndRedactsSensitiveValues) {
    PersistenceObject object = sample();
    object.values = {{"width", 120},
                     {"draft", "password=hunter2"},
                     {"ignored", "not declared"}};
    std::vector<std::string> calls;
    const nlohmann::json captured = avui::persistence::capture_declared_fields(
        object,
        [&](const avui::persistence::CaptureContext& context,
            const nlohmann::json& value) {
            calls.push_back(std::string(context.stable_id) + ":" +
                            context.field.key + ":" +
                            value.get<std::string>());
            return RedactionResult::keep("[safe]");
        });
    EXPECT_EQ(captured,
              (nlohmann::json{{"width", 120},
                              {"mode", "normal"},
                              {"draft", "[safe]"}}));
    EXPECT_EQ(calls,
              (std::vector<std::string>{"editor:draft:password=hunter2"}));
}

TEST(PersistenceCapture, SensitiveValuesMayBeExcludedButRequireRedaction) {
    PersistenceObject object = sample();
    object.values["draft"] = "confidential";
    EXPECT_EQ(avui::persistence::capture_declared_fields(
                  object, [](const auto&, const auto&) {
                      return RedactionResult::exclude();
                  }),
              (nlohmann::json{{"width", 80}, {"mode", "normal"}}));
    expect_code(
        [&] { (void)avui::persistence::capture_declared_fields(object); },
        CaptureErrorCode::RedactorRequired);
}

TEST(PersistenceCapture, SecretValueReachingCaptureIsFatal) {
    PersistenceObject object = sample();
    object.values["token"] = "resolved-secret";
    expect_code(
        [&] {
            (void)avui::persistence::capture_declared_fields(
                object, [](const auto&, const auto& value) {
                    return RedactionResult::keep(value);
                });
        },
        CaptureErrorCode::SecretValue);
}

TEST(PersistenceCapture, RejectsDuplicateDeclarationsAndTypeMismatch) {
    PersistenceObject duplicate = {
        "editor",
        {{"width", "integer", 80, Sensitivity::Public, {}},
         {"width", "integer", 90, Sensitivity::Public, {}}},
        {},
    };
    expect_code(
        [&] {
            (void)avui::persistence::capture_declared_fields(duplicate);
        },
        CaptureErrorCode::InvalidDeclaration);

    PersistenceObject object = sample();
    object.values["width"] = true;
    expect_code(
        [&] {
            (void)avui::persistence::capture_declared_fields(
                object, [](const auto&, const auto&) {
                    return RedactionResult::exclude();
                });
        },
        CaptureErrorCode::InvalidValue);
}

TEST(PersistenceCapture, SectionUsesStableIdsAndRejectsDuplicates) {
    PersistenceObject editor = sample();
    editor.values = {{"width", 100}, {"draft", "a"}};
    PersistenceObject table = {
        "table",
        {{"sort", "array", nlohmann::json::array(), Sensitivity::Public, {}}},
        {{"sort", nlohmann::json::array({"name", "asc"})},
         {"structural_path", "/0/2"}},
    };
    const auto section = avui::persistence::capture_snapshot_section(
        "avui.widgets/v1", 1, {editor, table},
        [](const auto&, const auto&) { return RedactionResult::exclude(); });
    EXPECT_EQ(section.fields,
              (nlohmann::json{
                  {"editor", {{"width", 100}, {"mode", "normal"}}},
                  {"table", {{"sort", {"name", "asc"}}}}}));

    expect_code(
        [&] {
            (void)avui::persistence::capture_snapshot_section(
                "avui.widgets/v1", 1, {editor, editor},
                [](const auto&, const auto&) {
                    return RedactionResult::exclude();
                });
        },
        CaptureErrorCode::DuplicateStableId);
}

TEST(PersistenceCapture, SupportsRecoveredNullableAndDomainFieldTypes) {
    PersistenceObject object = {
        "session",
        {{"session.id", "session-id", nullptr, Sensitivity::Internal, {}},
         {"composer.history", "string-ring", nlohmann::json::array(),
          Sensitivity::Sensitive, {}},
         {"layout.state", "layout-state", nullptr, Sensitivity::Internal, {}},
         {"table.columns", "column-widths", "auto", Sensitivity::Public, {}}},
        {{"composer.history", nlohmann::json::array({"hello", "world"})}},
    };
    EXPECT_EQ(
        avui::persistence::capture_declared_fields(
            object, [](const auto&, const auto& value) {
                return RedactionResult::keep(value);
            }),
        (nlohmann::json{{"session.id", nullptr},
                        {"composer.history",
                         nlohmann::json::array({"hello", "world"})},
                        {"layout.state", nullptr},
                        {"table.columns", "auto"}}));

    PersistenceObject unknown = {
        "custom",
        {{"value", "acme-value", nullptr, Sensitivity::Public, {}}},
        {},
    };
    expect_code(
        [&] { (void)avui::persistence::capture_declared_fields(unknown); },
        CaptureErrorCode::InvalidDeclaration);
}

} // namespace
