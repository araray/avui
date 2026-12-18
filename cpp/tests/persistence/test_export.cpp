#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <map>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>

#include <avui/persistence/export.hpp>

using namespace avui;
using namespace avui::persistence;

namespace {

std::filesystem::path temporary_directory() {
  const std::filesystem::path directory =
      std::filesystem::temp_directory_path() /
      ("avui-export-test-" + std::to_string(
                                std::chrono::steady_clock::now()
                                    .time_since_epoch()
                                    .count()));
  std::filesystem::create_directories(directory);
  return directory;
}

std::string read_file(const std::filesystem::path &path) {
  std::ifstream input(path, std::ios::binary);
  return {std::istreambuf_iterator<char>(input),
          std::istreambuf_iterator<char>()};
}

ExportOperationResult run_export(ExportRequest request, ExportDataset dataset,
                                 data::RedactionPolicy redaction = {}) {
  ExportService service(nullptr, std::move(redaction));
  std::mutex mutex;
  std::condition_variable ready;
  std::optional<ExportOperationResult> terminal;
  const ExportStart start = service.start(
      std::move(request), std::move(dataset), "exp-1",
      [&](ExportOperationResult result) {
        {
          std::lock_guard<std::mutex> lock(mutex);
          terminal = std::move(result);
        }
        ready.notify_one();
      });
  if (start.terminal) {
    return *start.terminal;
  }
  std::unique_lock<std::mutex> lock(mutex);
  if (!ready.wait_for(lock, std::chrono::seconds(5),
                      [&] { return terminal.has_value(); })) {
    throw std::runtime_error("export test timed out");
  }
  return std::move(*terminal);
}

} // namespace

// Covers AVUI-SER-015: all six safe formats (CSV, TSV, JSON,
// JSONL, Markdown, text) stream their expected projection rows.
TEST(PersistenceExport, StreamsAllSixSafeFormats) {
  const std::filesystem::path directory = temporary_directory();
  ExportDataset dataset;
  dataset.columns = {"name", "amount", "note"};
  dataset.records = {{{"name", "alpha"},
                      {"amount", "=2+2"},
                      {"note", "a|b\nnext"}},
                     {{"name", "beta"}, {"amount", -7}, {"note", nullptr}}};
  const std::map<ExportFormat, std::string> expected = {
      {ExportFormat::Csv,
       "name,amount,note\r\nalpha,'=2+2,\"a|b\nnext\"\r\nbeta,'-7,\r\n"},
      {ExportFormat::Tsv,
       "name\tamount\tnote\r\nalpha\t'=2+2\t\"a|b\nnext\"\r\nbeta\t'-7\t\r\n"},
      {ExportFormat::Json,
       "[{\"amount\":\"=2+2\",\"name\":\"alpha\",\"note\":\"a|b\\nnext\"},{\"amount\":-7,\"name\":\"beta\",\"note\":null}]\n"},
      {ExportFormat::Jsonl,
       "{\"amount\":\"=2+2\",\"name\":\"alpha\",\"note\":\"a|b\\nnext\"}\n{\"amount\":-7,\"name\":\"beta\",\"note\":null}\n"},
      {ExportFormat::Markdown,
       "| name | amount | note |\n| --- | --- | --- |\n| alpha | =2+2 | a\\|b<br>next |\n| beta | -7 |  |\n"},
      {ExportFormat::Text,
       "name\tamount\tnote\nalpha\t=2+2\ta|b next\nbeta\t-7\t\n"},
  };
  for (const auto &[format, payload] : expected) {
    const std::filesystem::path destination =
        directory / (std::string(to_string(format)) + ".out");
    ExportOperationResult terminal = run_export(
        ExportRequest{format, destination, ExportScope::All, false,
                      std::nullopt},
        dataset);
    ASSERT_TRUE(terminal.status == "completed");
    ASSERT_TRUE(terminal.result.has_value());
    EXPECT_TRUE(terminal.result->row_count == 2);
    EXPECT_TRUE(terminal.result->size_bytes == payload.size());
    EXPECT_TRUE(read_file(destination) == payload);
  }
  std::filesystem::remove_all(directory);
}

// Covers AVUI-SER-017 and AVUI-SER-018: the export redacts
// secret fields and values before anything reaches the file, and
// overwriting an existing destination requires the explicit
// force flag.
TEST(PersistenceExport, RedactsBeforeWriteAndNeverSilentlyOverwrites) {
  const std::filesystem::path directory = temporary_directory();
  const std::filesystem::path destination = directory / "data.json";
  ExportDataset dataset;
  dataset.records = {{{"name", "operator"},
                      {"api_token", "swordfish"},
                      {"nested",
                       {{"password", "plain"},
                        {"note", "prefix-swordfish"}}}}};
  data::RedactionPolicy redaction;
  redaction.secret_values = {"swordfish"};
  ExportOperationResult first = run_export(
      ExportRequest{ExportFormat::Json, destination, ExportScope::All, false,
                    std::nullopt},
      dataset,
      redaction);
  ASSERT_TRUE(first.status == "completed");
  ASSERT_TRUE(first.result.has_value());
  EXPECT_TRUE(first.result->redaction.fields_excluded >= 2);
  EXPECT_TRUE(first.result->redaction.values_redacted == 1);
  const std::string payload = read_file(destination);
  EXPECT_TRUE(payload.find("swordfish") == std::string::npos);
  EXPECT_TRUE(payload.find("api_token") == std::string::npos);
  EXPECT_TRUE(payload.find("password") == std::string::npos);

  ExportOperationResult denied = run_export(
      ExportRequest{ExportFormat::Json, destination, ExportScope::All, false,
                    std::nullopt},
      ExportDataset{nlohmann::json::array({{{"replacement", true}}}), {}});
  EXPECT_TRUE(denied.status == "failed");
  EXPECT_TRUE(read_file(destination) == payload);

  ExportOperationResult forced = run_export(
      ExportRequest{ExportFormat::Json, destination, ExportScope::All, true,
                    std::nullopt},
      ExportDataset{nlohmann::json::array({{{"replacement", true}}}), {}});
  EXPECT_TRUE(forced.status == "completed");
  EXPECT_TRUE(read_file(destination).find("replacement") != std::string::npos);
  std::filesystem::remove_all(directory);
}
