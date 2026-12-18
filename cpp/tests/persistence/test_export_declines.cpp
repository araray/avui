// Export/pager decline conformance (OBS-036/037/038) — the C++ mirror
// of python/tests/test_export_declines.py. The cross-tree absence scans
// (SVG/HTML writer code, pager code) are asserted by the Python leg;
// this file pins the C++ enum surface, the crash-chain traceback wiring,
// and the suspend_for seam presence.
#include <gtest/gtest.h>

#include <atomic>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iterator>
#include <memory>
#include <stdexcept>
#include <string>
#include <system_error>
#include <type_traits>

#include <nlohmann/json.hpp>

#include <avui/data/transforms.hpp>
#include <avui/persistence/crash_report.hpp>
#include <avui/persistence/export.hpp>
#include <avui/runtime/session.hpp>
#include <avui/runtime/terminal_session.hpp>

namespace avui::persistence::test {
namespace {

class TempDir final {
  public:
    TempDir() {
        static std::atomic<std::uint64_t> counter{0};
        while (true) {
            const auto candidate = std::filesystem::temp_directory_path() /
                                   ("avui-export-declines-" +
                                    std::to_string(++counter));
            std::error_code error;
            if (std::filesystem::create_directory(candidate, error)) {
                root_ = candidate;
                return;
            }
            if (error && error != std::make_error_code(std::errc::file_exists)) {
                throw std::filesystem::filesystem_error(
                    "cannot create export decline test directory", candidate,
                    error);
            }
        }
    }

    ~TempDir() {
        std::error_code ignored;
        std::filesystem::remove_all(root_, ignored);
    }

    TempDir(const TempDir&) = delete;
    TempDir& operator=(const TempDir&) = delete;

    const std::filesystem::path& root() const noexcept { return root_; }

  private:
    std::filesystem::path root_;
};

std::string read_bytes(const std::filesystem::path& path) {
    std::ifstream stream(path, std::ios::in | std::ios::binary);
    if (!stream) {
        throw std::runtime_error("cannot read " + path.string());
    }
    return std::string((std::istreambuf_iterator<char>(stream)),
                        std::istreambuf_iterator<char>());
}

// --- AVUI-OBS-036: the six text-safe formats, and nothing else ---

TEST(ExportDeclines, ExportFormatEnumIsExactlyTheSixTextSafeFormats) {
    EXPECT_STREQ(to_string(ExportFormat::Csv), "csv");
    EXPECT_STREQ(to_string(ExportFormat::Tsv), "tsv");
    EXPECT_STREQ(to_string(ExportFormat::Json), "json");
    EXPECT_STREQ(to_string(ExportFormat::Jsonl), "jsonl");
    EXPECT_STREQ(to_string(ExportFormat::Markdown), "markdown");
    EXPECT_STREQ(to_string(ExportFormat::Text), "text");

    // SVG and HTML are declined formats, not members.
    ExportFormat parsed{};
    EXPECT_FALSE(export_format_from_string("svg", parsed));
    EXPECT_FALSE(export_format_from_string("html", parsed));
}

// --- AVUI-OBS-038: suspend_for remains the sanctioned runtime seam ---

TEST(ExportDeclines, SuspendForRemainsTheRuntimeSeam) {
    // Compile-time presence of the RUN-006 seam on both session shapes:
    // release terminal ownership around one blocking external activity
    // (the host pager), non-nestable, caller-cancelling.
    static_assert(std::is_member_function_pointer_v<
                  decltype(&avui::RuntimeSession::suspend_for)>);
    static_assert(std::is_member_function_pointer_v<
                  decltype(&avui::TerminalSession::suspend_for)>);
    SUCCEED();
}

// --- AVUI-OBS-037: one traceback renderer for artifact and surface ---

nlohmann::json decline_report() {
    avui::persistence::CrashReportContext context;
    context.application_id = "avui-declines";
    context.application_version = "1.0.0";
    context.lifecycle_state = "crashed";
    context.terminal_profile = "headless";
    context.created_at = "2026-12-14T00:00:00.000Z";
    context.platform = {{"system", "Linux"},
                       {"release", "6.1.0"},
                       {"machine", "x86_64"}};
    const std::runtime_error boom("decline-suite boom");
    return avui::persistence::build_crash_report(context, boom);
}

data::TransformResult stub_traceback(const nlohmann::json& input,
                                    const nlohmann::json& /*args*/) {
    std::string out;
    int index = 0;
    for (const auto& record : input) {
        out += "traceback[" + std::to_string(index++) + "] " +
               record.at("type").get<std::string>() + ": " +
               record.at("summary").get<std::string>() + "\n";
    }
    return data::TransformResult::success(out);
}

TEST(CrashTextExport, EqualsTheRegisteredTracebackRendering) {
    const nlohmann::json report = decline_report();
    ASSERT_TRUE(report.at("exceptionChain").is_array());
    EXPECT_EQ(report.at("exceptionChain").size(), 1U);
    EXPECT_EQ(report.at("exceptionChain")[0].at("type"),
             "std::runtime_error");

    // The injected stub registry: equality holds for any conforming
    // traceback transform, so the writer never grows a private renderer.
    data::TransformRegistry registry;
    registry.add(avui::persistence::kCrashTracebackTransform,
                  stub_traceback, "test stub");
    const std::string rendered =
        avui::persistence::render_crash_chain(report, registry);
    EXPECT_NE(rendered.find("std::runtime_error: decline-suite boom"),
              std::string::npos);
    EXPECT_EQ(avui::persistence::render_crash_chain(report, registry),
              rendered);

    TempDir dir;
    for (const ExportFormat format :
         {ExportFormat::Text, ExportFormat::Markdown}) {
        const std::filesystem::path path =
            dir.root() / ("crash-declines." +
                           std::string(to_string(format)));
        const auto artifact = avui::persistence::write_crash_text_export(
            path, report, registry, format);
        EXPECT_EQ(read_bytes(artifact), rendered);
    }

    // The builtin registry carries the shipped traceback transform; the
    // default path renders through it with the same byte-for-byte
    // contract.
    const std::string builtin_rendered =
        avui::persistence::render_crash_chain(report);
    EXPECT_EQ(avui::persistence::render_crash_chain(report),
              builtin_rendered);
    for (const ExportFormat format :
         {ExportFormat::Text, ExportFormat::Markdown}) {
        const std::filesystem::path builtin_path =
            dir.root() / ("crash-builtin." +
                           std::string(to_string(format)));
        const auto builtin_artifact =
            avui::persistence::write_crash_text_export(
                builtin_path, report, format);
        EXPECT_EQ(read_bytes(builtin_artifact), builtin_rendered);
    }
}

TEST(CrashTextExport, WithoutTheTransformFailsTyped) {
    const nlohmann::json report = decline_report();
    data::TransformRegistry empty; // no traceback registered
    try {
        (void)avui::persistence::render_crash_chain(report, empty);
        FAIL() << "empty registry must fail typed";
    } catch (const std::runtime_error& error) {
        EXPECT_NE(std::string(error.what()).find("transform.unknown"),
                  std::string::npos);
    }
    TempDir dir;
    const auto path = dir.root() / "never-written.txt";
    EXPECT_THROW(avui::persistence::write_crash_text_export(
                     path, report, empty),
                 std::runtime_error);
    EXPECT_FALSE(std::filesystem::exists(path));
}

TEST(CrashTextExport, ValidatesFormatAndCeiling) {
    const nlohmann::json report = decline_report();
    data::TransformRegistry registry;
    registry.add(avui::persistence::kCrashTracebackTransform,
                  stub_traceback, "test stub");
    TempDir dir;
    EXPECT_THROW(avui::persistence::write_crash_text_export(
                     dir.root() / "crash.json", report, registry,
                     ExportFormat::Json),
                 std::invalid_argument);
    EXPECT_THROW(avui::persistence::write_crash_text_export(
                     dir.root() / "crash.capped", report, registry,
                     ExportFormat::Text, 8),
                 std::runtime_error);
}

} // namespace
} // namespace avui::persistence::test
