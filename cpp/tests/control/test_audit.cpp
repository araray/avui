#include <avui/control/audit.hpp>

#include <gtest/gtest.h>

#include <string>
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
       {{"password", "do-not-store"},
        {"text", "prefix exact-secret suffix"}}}};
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
            (std::vector<std::string>{"arguments.password",
                                      "arguments.text"}));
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
}

} // namespace
} // namespace avui::control::test
