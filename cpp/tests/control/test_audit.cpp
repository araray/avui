#include <avui/control/audit.hpp>

#include <gtest/gtest.h>

#include <algorithm>
#include <string>
#include <thread>
#include <vector>

#include <avui/persistence/snapshot.hpp>

namespace avui::control::test {
namespace {

std::string timestamp() { return "2026-09-01T10:14:03.512Z"; }

AuditClientIdentity identity(std::string name = "orchestrator-cli") {
  return {std::move(name), "0.4", "stdio", "same-user"};
}

AuditEntry entry(std::uint64_t index, std::string session_id = "ses-1") {
  AuditEntry selected;
  selected.session_id = std::move(session_id);
  selected.adapter = "mcp";
  selected.client_identity = identity();
  selected.trace_id = "trace-" + std::to_string(index);
  selected.event = "operation.invoke";
  selected.status = "pending";
  selected.payload = {{"arguments", {{"value", index}}}};
  selected.operation = "get";
  selected.target = "avui://app/demo/model/items";
  selected.correlation.tool_call_id = "tool-" + std::to_string(index);
  return selected;
}

TEST(ControlAudit, RecordRedactionDigestAndPerSessionSequenceAreExact) {
  AuditLogOptions options;
  options.timestamp_factory = timestamp;
  options.redaction_policy.secret_values = {"exact-secret"};
  AuditLog log(std::move(options));

  const nlohmann::json payload = {
      {"arguments",
       {{"password", "do-not-store"}, {"text", "prefix exact-secret suffix"}}}};
  AuditEntry first_entry;
  first_entry.session_id = "ses-1";
  first_entry.adapter = "mcp";
  first_entry.client_identity = identity();
  first_entry.trace_id = "trace-1";
  first_entry.event = "capability.check";
  first_entry.status = "granted";
  first_entry.payload = payload;
  first_entry.operation = "command.invoke";
  first_entry.target = "avui://app/demo/model/items";
  first_entry.capability_check = {"provider.exec", "granted"};
  first_entry.correlation = {"block-1", "tool-1"};
  const AuditRecord first = log.append(std::move(first_entry));
  const AuditRecord second = log.append(entry(2));
  const AuditRecord other = log.append(entry(3, "ses-2"));

  EXPECT_EQ(first.sequence, 1u);
  EXPECT_EQ(second.sequence, 2u);
  EXPECT_EQ(other.sequence, 1u);
  EXPECT_EQ(first.redaction_fields,
            (std::vector<std::string>{"arguments.password", "arguments.text"}));
  const nlohmann::json document = first.to_json();
  const std::string encoded = document.dump();
  EXPECT_EQ(encoded.find("do-not-store"), std::string::npos);
  EXPECT_EQ(encoded.find("exact-secret"), std::string::npos);
  EXPECT_EQ(document.at("payloadDigest"),
            persistence::sha256_digest(payload.dump()));
  EXPECT_EQ(document.at("correlation"),
            (nlohmann::json{{"transcriptBlockId", "block-1"},
                            {"toolCallId", "tool-1"}}));
}

TEST(ControlAudit, RetentionIsBoundedAndNeverSilent) {
  AuditLogOptions options;
  options.timestamp_factory = timestamp;
  options.max_records = 3;
  options.max_bytes = 16'384;
  AuditLog log(std::move(options));
  for (std::uint64_t index = 1; index <= 4; ++index) {
    log.append(entry(index));
  }
  EXPECT_EQ(log.count(), 3u);
  EXPECT_LE(log.retained_bytes(), 16'384u);
  const std::vector<AuditRecord> records = log.records();
  ASSERT_EQ(records.size(), 3u);
  EXPECT_EQ(records.back().event, "replay.marker");
  EXPECT_EQ(records.back().status, "retention-evicted");
  std::vector<std::uint64_t> sequences;
  for (const AuditRecord &record : records) {
    if (record.session_id == "ses-1") {
      sequences.push_back(record.sequence);
    }
  }
  EXPECT_EQ(sequences, (std::vector<std::uint64_t>{3, 4}));
  EXPECT_EQ(log.tail(1).front().event, "replay.marker");

  log.close();
  EXPECT_THROW(log.append(entry(5)), AuditError);
}

TEST(ControlAudit, ContractRejectsUnknownEventsAndUnboundedOptions) {
  AuditEntry invalid = entry(1);
  invalid.event = "audit.unknown";
  EXPECT_THROW(invalid.validate(), AuditError);

  AuditLogOptions records;
  records.max_records = 1;
  EXPECT_THROW(AuditLog(std::move(records)), AuditError);
  AuditLogOptions bytes;
  bytes.max_bytes = 1'024;
  EXPECT_THROW(AuditLog(std::move(bytes)), AuditError);
  AuditLogOptions too_many_records;
  too_many_records.max_records = kDefaultMaximumAuditRecords + 1;
  EXPECT_THROW(AuditLog(std::move(too_many_records)), AuditError);
  AuditLogOptions too_many_bytes;
  too_many_bytes.max_bytes = kDefaultMaximumAuditBytes + 1;
  EXPECT_THROW(AuditLog(std::move(too_many_bytes)), AuditError);
}

TEST(ControlAudit, JsonRoundTripAndRecoveredStateContinueIdentityAndSequence) {
  AuditLogOptions first_options;
  first_options.timestamp_factory = timestamp;
  AuditLog first(std::move(first_options));
  const AuditRecord original = first.append(entry(1));
  const AuditRecord decoded = audit_record_from_json(original.to_json());
  EXPECT_EQ(decoded.to_json(), original.to_json());

  std::vector<std::vector<AuditRecord>> batches;
  AuditLogOptions recovered_options;
  recovered_options.timestamp_factory = timestamp;
  recovered_options.initial_records = {decoded};
  recovered_options.record_sink =
      [&batches](const std::vector<AuditRecord> &batch) {
        batches.push_back(batch);
      };
  AuditLog recovered(std::move(recovered_options));
  const AuditRecord next = recovered.append(entry(2));
  EXPECT_EQ(next.record_id, "aud_2");
  EXPECT_EQ(next.sequence, 2u);
  ASSERT_EQ(batches.size(), 1u);
  ASSERT_EQ(batches.front().size(), 1u);
  EXPECT_EQ(batches.front().front().to_json(), next.to_json());
}

TEST(ControlAudit, SinkReceivesRetentionRecordAndMarkerAsOneBatch) {
  std::vector<std::vector<AuditRecord>> batches;
  AuditLogOptions options;
  options.timestamp_factory = timestamp;
  options.max_records = 3;
  options.max_bytes = 16'384;
  options.record_sink = [&batches](const std::vector<AuditRecord> &batch) {
    batches.push_back(batch);
  };
  AuditLog log(std::move(options));
  for (std::uint64_t index = 1; index <= 4; ++index) {
    log.append(entry(index));
  }
  ASSERT_EQ(batches.size(), 4u);
  ASSERT_EQ(batches.back().size(), 2u);
  EXPECT_EQ(batches.back()[0].event, "operation.invoke");
  EXPECT_EQ(batches.back()[1].event, "replay.marker");
}

TEST(ControlAudit, FailedSinkDoesNotEvictRetainedRecords) {
  bool fail_sink = false;
  AuditLogOptions options;
  options.timestamp_factory = timestamp;
  options.max_records = 3;
  options.max_bytes = 16'384;
  options.record_sink = [&fail_sink](const std::vector<AuditRecord> &) {
    if (fail_sink) {
      throw std::runtime_error("durable sink failed");
    }
  };
  AuditLog log(std::move(options));
  for (std::uint64_t index = 1; index <= 3; ++index) {
    log.append(entry(index));
  }
  const auto retained = log.records();
  fail_sink = true;
  EXPECT_THROW(log.append(entry(4)), std::runtime_error);
  ASSERT_EQ(log.records().size(), retained.size());
  for (std::size_t index = 0; index < retained.size(); ++index) {
    EXPECT_EQ(log.records()[index].to_json(), retained[index].to_json());
  }
}

TEST(ControlAudit, ConcurrentProducersReceiveOneOrderedSequence) {
  AuditLogOptions options;
  options.timestamp_factory = timestamp;
  AuditLog log(std::move(options));
  constexpr std::size_t thread_count = 8;
  constexpr std::size_t records_per_thread = 32;
  std::vector<std::thread> threads;
  threads.reserve(thread_count);
  for (std::size_t thread = 0; thread < thread_count; ++thread) {
    threads.emplace_back([&log, thread, records_per_thread] {
      for (std::size_t record = 0; record < records_per_thread; ++record) {
        log.append(entry(thread * records_per_thread + record, "parallel"));
      }
    });
  }
  for (std::thread &thread : threads) {
    thread.join();
  }

  const std::vector<AuditRecord> records = log.records();
  ASSERT_EQ(records.size(), thread_count * records_per_thread);
  std::vector<std::uint64_t> sequences;
  sequences.reserve(records.size());
  for (const AuditRecord &record : records) {
    sequences.push_back(record.sequence);
  }
  std::sort(sequences.begin(), sequences.end());
  for (std::size_t index = 0; index < sequences.size(); ++index) {
    EXPECT_EQ(sequences[index], index + 1);
  }
}

} // namespace
} // namespace avui::control::test
