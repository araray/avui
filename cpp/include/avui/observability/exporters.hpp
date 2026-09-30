// Shipped observability exporter artifacts (AVUI-OBS-018 seam realization).
//
// The only extension path for audit exporters is the unified registry's
// `serializers` kind; these are the artifacts AVUI itself ships through
// that seam, so a host can attach a working exporter without writing one.
// Parity contract with python/avui/observability/exporters.py: identical
// shipped name, destination validation, canonical line serialization, and
// seam refusal semantics.
//
// The JSONL exporter is delivery, not storage: it appends the canonical
// serialization of every delivered record as one line per record, flushes
// per batch, and throws the module's structured `ObservabilityError` on
// I/O failure — the producer boundary contains such failures. The
// destination is host-chosen and never created implicitly (no-path-creation
// posture); retention of the exported file is host policy, exactly like the
// CSV/TSV export destinations of the AVUI-SER export family. Records
// reaching a sink are already redacted and digest-committed by the audit
// log (AVUI-OBS-020); the exporter adds no transformation beyond
// canonical serialization.

#pragma once

#include <filesystem>
#include <string_view>

#include <avui/control/audit.hpp>
#include <avui/plugins/registry.hpp>

namespace avui::observability {

inline constexpr std::string_view kJsonlAuditExporterName =
    "serializer:avui.export.audit-jsonl";
inline constexpr std::size_t kMaxExportPathBytes = 4096;

// The shipped JSONL audit exporter sink. Fails fast — before any record is
// accepted — when the destination is empty, over-long, has no existing
// parent directory, or is itself a directory.
control::AuditRecordSink
make_jsonl_audit_sink(const std::filesystem::path &destination);

// Register the shipped exporter set through the serializers registry view
// (origin package `avui-core`, the framework-builtin origin). The factory is bound to `destination` and first
// validates it when the entry is resolved, not at registration —
// registration never runs factories (AVUI-PLG-003/004).
plugins::RegistrationResult register_builtin_audit_exporters(
    plugins::PluginRegistrySet &registries,
    const std::filesystem::path &destination);

// Resolve a registered sink entry into an attached record sink. Refuses
// entries that are not registered under the serializers kind, that are
// disabled or quarantined, or whose factory does not produce the sink
// callable — the registry is the single extension seam and its lifecycle
// states are honored at the action point.
control::AuditRecordSink
attach_audit_sink(const plugins::PluginRegistrySet &registries,
                  std::string_view name);

} // namespace avui::observability
