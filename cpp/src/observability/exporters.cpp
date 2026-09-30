// Shipped observability exporter artifacts — see exporters.hpp.
#include <avui/observability/exporters.hpp>

#include <any>
#include <fstream>
#include <functional>
#include <system_error>
#include <utility>
#include <vector>

#include <avui/observability/fields.hpp>

namespace avui::observability {

namespace {

using SinkFactory = std::function<control::AuditRecordSink()>;

} // namespace

control::AuditRecordSink
make_jsonl_audit_sink(const std::filesystem::path &destination) {
  const std::string text = destination.generic_string();
  if (text.empty() || text.size() > kMaxExportPathBytes) {
    throw ObservabilityError(
        "audit export destination is empty or exceeds the path bound");
  }
  std::error_code ec;
  if (!std::filesystem::exists(destination.parent_path(), ec)) {
    throw ObservabilityError(
        "audit export destination parent directory does not exist");
  }
  if (std::filesystem::is_directory(destination, ec)) {
    throw ObservabilityError("audit export destination is a directory");
  }
  return [destination](const std::vector<control::AuditRecord> &records) {
    if (records.empty()) {
      return;
    }
    std::ofstream stream(destination, std::ios::app | std::ios::binary);
    if (!stream) {
      throw ObservabilityError(
          "audit export destination could not be opened for append");
    }
    for (const control::AuditRecord &record : records) {
      stream << record.to_json().dump() << '\n';
    }
    stream.flush();
    if (!stream) {
      throw ObservabilityError("audit export write failed");
    }
  };
}

plugins::RegistrationResult
register_builtin_audit_exporters(plugins::PluginRegistrySet &registries,
                                 const std::filesystem::path &destination) {
  plugins::RegistryEntry entry;
  entry.kind = plugins::RegistryKind::Serializers;
  entry.name = std::string(kJsonlAuditExporterName);
  entry.version = "0.0.0";
  entry.framework = ">=0.0.0";
  entry.config_schema = "avui:empty";
  entry.summary = "shipped JSONL audit exporter (canonical avui.audit/v1 lines)";
  entry.origin.package = "avui-core";
  entry.origin.path = "cpp/src/observability/exporters.cpp";

  plugins::PluginContribution contribution;
  contribution.factory = SinkFactory(
      [destination] { return make_jsonl_audit_sink(destination); });
  return registries.serializers().add(std::move(entry),
                                       std::move(contribution));
}

control::AuditRecordSink
attach_audit_sink(const plugins::PluginRegistrySet &registries,
                  std::string_view name) {
  const plugins::RegisteredEntry *slot =
      registries.registry(plugins::RegistryKind::Serializers).lookup(name);
  if (slot == nullptr) {
    throw ObservabilityError(
        "audit sink is not registered under the serializers kind");
  }
  if (slot->state != plugins::EntryRuntimeState::Active) {
    throw ObservabilityError("audit sink is disabled or quarantined");
  }
  const SinkFactory *factory =
      std::any_cast<SinkFactory>(&slot->contribution.factory);
  if (factory == nullptr || !*factory) {
    throw ObservabilityError("audit sink entry has no invocable factory");
  }
  return (*factory)();
}

} // namespace avui::observability
