// `avui.record/v1` recording codec — implementation of recording.hpp.
// Byte-parity discipline with python/avui/persistence/recording.py:
// canonical JSON (sorted keys, compact separators, UTF-8, finite numbers),
// incremental size accounting identical to the Python recorder (including
// the truncation-marker and redaction-flag byte deltas), and identical
// whole-file decode validation. See the header for the contract.
#include <avui/persistence/recording.hpp>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cmath>
#include <map>
#include <cstring>
#include <fstream>
#include <ios>
#include <limits>
#include <set>
#include <utility>

#if defined(_WIN32)
#include <avui/portable/windows.hpp>
#else
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#include <avui/persistence/snapshot.hpp>

namespace avui::persistence {
namespace {

constexpr std::size_t kMaxJsonDepth = 64;
constexpr std::size_t kMaxJsonNodes = 100'000;
constexpr std::size_t kMaxHeaderTextBytes = 512;
constexpr std::size_t kMaxDiagnosticBytes = 512;

const char *kRecordingStreamNames[5] = {"inputs", "providers", "capabilities",
                                        "clock", "display"};
// Optional semantic snapshot stream (AVUI-A11Y-004). Absent from the
// document until the first snapshot is captured so recordings without
// semantic capture stay byte-identical to the legacy envelope.
constexpr std::string_view kSemanticStreamName = "semantic";
constexpr std::string_view kSemanticTreeSchema = "avui.semantic/v1";

[[noreturn]] void fail(RecordingErrorCode code, std::string message) {
  throw RecordingError(code, std::move(message));
}

std::string bounded(std::string message) {
  if (message.size() > kMaxDiagnosticBytes) {
    message.resize(kMaxDiagnosticBytes);
  }
  std::replace(message.begin(), message.end(), '\n', ' ');
  return message;
}

void validate_json(const nlohmann::json &value, std::size_t depth,
                   std::size_t &nodes) {
  ++nodes;
  if (depth > kMaxJsonDepth || nodes > kMaxJsonNodes) {
    fail(RecordingErrorCode::Malformed,
         "recording JSON exceeds structural bounds");
  }
  if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
      value.is_number_unsigned() || value.is_string()) {
    return;
  }
  if (value.is_number_float()) {
    if (!std::isfinite(value.get<double>())) {
      fail(RecordingErrorCode::Malformed,
           "recording JSON number must be finite");
    }
    return;
  }
  if (value.is_array()) {
    for (const auto &child : value) {
      validate_json(child, depth + 1, nodes);
    }
    return;
  }
  if (value.is_object()) {
    for (const auto &item : value.items()) {
      validate_json(item.value(), depth + 1, nodes);
    }
    return;
  }
  fail(RecordingErrorCode::Malformed,
       "recording contains a value outside the exact JSON domain");
}

std::string canonical_bytes(const nlohmann::json &value) {
  std::size_t nodes = 0;
  validate_json(value, 0, nodes);
  try {
    return value.dump(-1, ' ', false, nlohmann::json::error_handler_t::strict);
  } catch (const std::exception &error) {
    fail(RecordingErrorCode::Malformed,
         "recording cannot be serialized as canonical JSON: " +
             bounded(error.what()));
  }
}

const nlohmann::json &require_object(const nlohmann::json &value,
                                     std::string_view field) {
  if (!value.is_object()) {
    fail(RecordingErrorCode::Malformed,
         "recording " + std::string(field) + " must be an object");
  }
  return value;
}

void require_exact_keys(const nlohmann::json &value,
                        const std::set<std::string> &expected,
                        std::string_view field) {
  require_object(value, field);
  for (const auto &item : value.items()) {
    if (expected.count(item.key()) == 0) {
      fail(RecordingErrorCode::Malformed, "recording " + std::string(field) +
                                              " has unknown or missing fields");
    }
  }
  if (value.size() != expected.size()) {
    fail(RecordingErrorCode::Malformed,
         "recording " + std::string(field) + " has unknown or missing fields");
  }
}

std::string require_text(const nlohmann::json &value, std::string_view field) {
  if (!value.is_string()) {
    fail(RecordingErrorCode::Malformed,
         "recording " + std::string(field) + " must be non-empty bounded text");
  }
  const std::string &text = value.get_ref<const std::string &>();
  if (text.empty() || text.find('\0') != std::string::npos ||
      text.size() > kMaxHeaderTextBytes) {
    fail(RecordingErrorCode::Malformed,
         "recording " + std::string(field) + " must be non-empty bounded text");
  }
  return text;
}

std::uint64_t require_unsigned(const nlohmann::json &value,
                               std::string_view field) {
  if (value.is_number_unsigned()) {
    return value.get<std::uint64_t>();
  }
  if (value.is_number_integer() && value.get<std::int64_t>() >= 0) {
    return static_cast<std::uint64_t>(value.get<std::int64_t>());
  }
  fail(RecordingErrorCode::Malformed,
       "recording " + std::string(field) + " must be an unsigned integer");
}

bool digest_well_formed(const std::string &value) {
  if (value.size() != 71 || value.substr(0, 7) != "sha256:") {
    return false;
  }
  return std::all_of(value.begin() + 7, value.end(), [](char character) {
    return (character >= '0' && character <= '9') ||
           (character >= 'a' && character <= 'f');
  });
}

std::string zeroed_digest() { return "sha256:" + std::string(64, '0'); }

std::string digest_of(const nlohmann::json &document, bool legacy = false) {
  nlohmann::json selected = document;
  if (legacy) {
    // Early v1 recordings excluded this whole member. The decoder checks
    // its exact shape and algorithm before trying this compatibility path.
    selected.erase("integrity");
  } else {
    selected["integrity"]["digest"] = zeroed_digest();
  }
  return sha256_digest(canonical_bytes(selected));
}

nlohmann::json validated_header(nlohmann::json value) {
  require_object(value, "header");
  const std::set<std::string> required{"implementation", "configuration_digest",
                                       "application", "clock"};
  for (const auto &item : value.items()) {
    if (item.key() == "determinism") {
      continue;
    }
    if (required.count(item.key()) == 0) {
      fail(RecordingErrorCode::Malformed,
           "recording header has unknown or missing fields");
    }
  }
  if (value.size() != required.size() && value.size() != required.size() + 1) {
    fail(RecordingErrorCode::Malformed,
         "recording header has unknown or missing fields");
  }
  if (value.contains("determinism")) {
    const nlohmann::json &determinism =
        require_object(value["determinism"], "determinism");
    require_exact_keys(determinism, {"wall_clock_observed"}, "determinism");
    if (!determinism["wall_clock_observed"].is_boolean()) {
      fail(RecordingErrorCode::Malformed,
           "recording determinism flag must be boolean");
    }
  }
  const nlohmann::json &implementation =
      require_object(value["implementation"], "implementation");
  require_exact_keys(implementation, {"name", "version"}, "implementation");
  require_text(implementation["name"], "implementation name");
  require_text(implementation["version"], "implementation version");
  const nlohmann::json &application =
      require_object(value["application"], "application");
  require_exact_keys(application, {"id", "version"}, "application");
  require_text(application["id"], "application id");
  require_text(application["version"], "application version");
  const nlohmann::json &clock = require_object(value["clock"], "clock");
  require_exact_keys(clock, {"kind", "unit"}, "clock");
  if (clock["kind"] != "monotonic" || clock["unit"] != "ms") {
    fail(RecordingErrorCode::UnsupportedVersion,
         "recording clock header is unsupported");
  }
  if (!value["configuration_digest"].is_string() ||
      !digest_well_formed(
          value["configuration_digest"].get_ref<const std::string &>())) {
    fail(RecordingErrorCode::Malformed,
         "recording configuration digest is invalid");
  }
  return value;
}

nlohmann::json validated_reconstruction(nlohmann::json value) {
  require_object(value, "reconstruction");
  const auto kind = value.find("kind");
  if (kind == value.end() || !kind->is_string()) {
    fail(RecordingErrorCode::Malformed,
         "recording reconstruction must declare its kind");
  }
  if (*kind == "none") {
    require_exact_keys(value, {"kind"}, "reconstruction");
    return value;
  }
  if (*kind != "declarative") {
    fail(RecordingErrorCode::Malformed,
         "recording reconstruction kind is unsupported");
  }
  require_exact_keys(
      value,
      {"kind", "schema", "redacted", "persistence_seed_applied", "document"},
      "reconstruction");
  require_text(value["schema"], "reconstruction schema");
  if (!value["redacted"].is_boolean() ||
      !value["persistence_seed_applied"].is_boolean()) {
    fail(RecordingErrorCode::Malformed,
         "recording reconstruction flags must be boolean");
  }
  return value;
}

void require_ordered_sequences(const std::vector<std::uint64_t> &values,
                               std::string_view name) {
  for (std::size_t index = 1; index < values.size(); ++index) {
    if (values[index] <= values[index - 1]) {
      fail(RecordingErrorCode::Malformed,
           "recording " + std::string(name) +
               " sequence is not strictly increasing");
    }
  }
}

std::vector<std::uint64_t>
sequences(const std::vector<std::pair<std::uint64_t, std::uint64_t>> &entries) {
  std::vector<std::uint64_t> selected;
  selected.reserve(entries.size());
  for (const auto &entry : entries) {
    selected.push_back(entry.first);
  }
  return selected;
}

ReconstructionSection
reconstruction_section(const nlohmann::json &reconstruction,
                       const std::string &header_digest) {
  ReconstructionSection section;
  if (reconstruction["kind"] == "none") {
    section.kind = ReconstructionSection::Kind::None;
    return section;
  }
  section.kind = ReconstructionSection::Kind::Declarative;
  section.schema = reconstruction["schema"].get<std::string>();
  section.redacted = reconstruction["redacted"].get<bool>();
  section.persistence_seed_applied =
      reconstruction["persistence_seed_applied"].get<bool>();
  section.document = reconstruction["document"];
  // Digest binding (AVUI-SER-029 / ADR-0003 §2): a declarative
  // reconstruction commits to its document through the header digest.
  const std::string bound = recording_configuration_digest(section.document);
  if (bound != header_digest) {
    fail(RecordingErrorCode::IntegrityMismatch,
         "recording reconstruction document does not match its "
         "configuration digest");
  }
  return section;
}

} // namespace

const char *to_string(RecordingErrorCode code) noexcept {
  switch (code) {
  case RecordingErrorCode::Malformed:
    return "Malformed";
  case RecordingErrorCode::UnsupportedVersion:
    return "UnsupportedVersion";
  case RecordingErrorCode::IntegrityMismatch:
    return "IntegrityMismatch";
  case RecordingErrorCode::Oversize:
    return "Oversize";
  case RecordingErrorCode::IO:
    return "IO";
  case RecordingErrorCode::CaptureState:
    return "CaptureState";
  }
  return "Malformed";
}

RecordingError::RecordingError(RecordingErrorCode code, std::string message)
    : Error(std::move(message), [&] {
        Error::Options options;
        options.code = "io.persistence_error";
        options.category = ErrorCategory::Io;
        options.scope = ErrorScope::Provider;
        options.remediation = "Correct the snapshot or storage operation and retry safely.";
        return options;
    }()), code_(code) {}

std::string
recording_configuration_digest(const nlohmann::json &configuration) {
  return sha256_digest(canonical_bytes(configuration));
}

nlohmann::json RecordingMetadata::to_json() const {
  nlohmann::json streams = {
      {"inputs", input_events},
      {"providers", provider_samples},
      {"capabilities", capability_profiles},
      {"clock", clock_ticks},
      {"display", frames},
  };
  if (semantic_snapshots != 0) {
    // Mirrors the optional envelope stream: the count appears only once a
    // semantic snapshot exists, so a recording without semantic capture
    // keeps the pre-A11Y-004 metadata document.
    streams["semantic"] = semantic_snapshots;
  }
  return {
      {"$schema", kRecordingMetadataSchema},
      {"path", path.has_value() ? nlohmann::json(path->string())
                                : nlohmann::json(nullptr)},
      {"recording_schema", kRecordingSchema},
      {"application",
       {{"id", application_id}, {"version", application_version}}},
      {"implementation",
       {{"name", implementation_name}, {"version", implementation_version}}},
      {"configuration_digest", configuration_digest},
      {"streams", std::move(streams)},
      {"truncated", truncated},
      {"redaction_applied", redaction_applied},
      {"size_bytes", size_bytes},
  };
}

ApplicationRecorder::ApplicationRecorder(RecordingOptions options) {
  if (options.max_bytes < kMinimumMaxRecordingBytes ||
      options.max_bytes > kDefaultMaxRecordingBytes) {
    throw std::invalid_argument(
        "recording max_bytes must be between 16 KiB and 256 MiB");
  }
  max_bytes_ = options.max_bytes;
  redactor_ = data::Redactor(options.redaction_policy);

  std::size_t nodes = 0;
  validate_json(options.configuration, 0, nodes);
  nlohmann::json redacted_configuration = options.configuration;
  redactor_.redact(redacted_configuration);
  redaction_applied_ = redacted_configuration != options.configuration;

  auto header_text = [](const std::string &value,
                        const char *field) -> nlohmann::json {
    if (value.empty() || value.find('\0') != std::string::npos ||
        value.size() > kMaxHeaderTextBytes) {
      fail(RecordingErrorCode::Malformed,
           std::string("recording ") + field +
               " must be non-empty bounded text");
    }
    return value;
  };
  header_ = {
      {"implementation",
       {{"name",
         header_text(options.implementation_name, "implementation name")},
        {"version", header_text(options.implementation_version,
                                "implementation version")}}},
      {"configuration_digest",
       recording_configuration_digest(redacted_configuration)},
      {"application",
       {{"id", header_text(options.application_id, "application id")},
        {"version",
         header_text(options.application_version, "application version")}}},
      {"clock", {{"kind", "monotonic"}, {"unit", "ms"}}},
  };
  for (const char *name : kRecordingStreamNames) {
    streams_[name] = std::vector<nlohmann::json>{};
  }
  if (options.reconstruction.kind == ReconstructionSpec::Kind::None) {
    reconstruction_ = {{"kind", "none"}};
  } else if (options.reconstruction.kind ==
             ReconstructionSpec::Kind::Declarative) {
    reconstruction_ = {
        {"kind", "declarative"},
        {"schema", "avui.app/v1"},
        {"redacted", redaction_applied_},
        {"persistence_seed_applied",
         options.reconstruction.persistence_seed_applied},
        {"document", std::move(redacted_configuration)},
    };
  }
  size_bytes_ = canonical_bytes(document_(nullptr)).size() + 1;
  if (size_bytes_ > max_bytes_) {
    fail(RecordingErrorCode::Oversize,
         "recording size bound cannot hold its metadata");
  }
}

nlohmann::json ApplicationRecorder::document_(const std::string *digest) const {
  nlohmann::json streams = nlohmann::json::object();
  for (const char *name : kRecordingStreamNames) {
    streams[name] = streams_.at(name);
  }
  const auto semantic = streams_.find(std::string(kSemanticStreamName));
  if (semantic != streams_.end() && !semantic->second.empty()) {
    streams[std::string(kSemanticStreamName)] = semantic->second;
  }
  nlohmann::json selected = {
      {"$schema", kRecordingSchema},
      {"header", header_},
      {"streams", std::move(streams)},
      {"redaction",
       {{"applied", redaction_applied_}, {"policy", "default-redact"}}},
      {"truncation",
       {{"truncated", truncated_},
        {"reason",
         truncated_ ? nlohmann::json("size-limit") : nlohmann::json(nullptr)},
        {"size_limit", max_bytes_}}},
      {"integrity",
       {{"algorithm", "sha256"},
        {"digest", digest != nullptr ? *digest : zeroed_digest()}}},
  };
  if (!reconstruction_.is_null()) {
    selected["reconstruction"] = reconstruction_;
  }
  if (!protocol_.empty()) {
    selected["protocol"] = protocol_;
  }
  return selected;
}

bool ApplicationRecorder::capture_protocol(const control::ProtocolRecorder &session) {
  if (!append_({})) return false;
  const auto verified = control::decode_protocol_recording(session.to_bytes());
  const auto &key = verified.header.session_id;
  if (verified.header.application !=
      "avui://app/" + header_.at("application").at("id").get<std::string>()) {
    fail(RecordingErrorCode::Malformed, "protocol session belongs to another application");
  }
  if (protocol_.contains(key)) {
    fail(RecordingErrorCode::CaptureState, "duplicate protocol session");
  }
  auto doc = session.document();
  auto safe = doc.at("streams");
  redactor_.redact(safe);
  if (safe != doc.at("streams")) {
    fail(RecordingErrorCode::Malformed,
         "protocol session requires the application redaction policy");
  }
  const bool previous = redaction_applied_;
  redaction_applied_ = previous || verified.redaction_applied;
  protocol_[key] = std::move(doc);
  const auto size = canonical_bytes(document_(nullptr)).size() + 1;
  if (size > max_bytes_) {
    protocol_.erase(key);
    redaction_applied_ = previous;
    return truncate_();
  }
  size_bytes_ = size;
  return true;
}

bool ApplicationRecorder::append_(
    const std::vector<std::pair<std::string, nlohmann::json>> &additions) {
  if (finalized_) {
    fail(RecordingErrorCode::CaptureState,
         "cannot capture after recording finalization");
  }
  if (cancelled_) {
    fail(RecordingErrorCode::CaptureState,
         "cannot capture after recording cancellation");
  }
  if (truncated_) {
    return false;
  }
  std::uint64_t delta = 0;
  std::map<std::string, std::uint64_t> pending_counts;
  for (const auto &addition : additions) {
    delta += canonical_bytes(addition.second).size();
    const std::uint64_t pending = pending_counts.count(addition.first) != 0
                                      ? pending_counts[addition.first]
                                      : 0;
    if (addition.first == kSemanticStreamName &&
        streams_[addition.first].empty() && pending == 0) {
      // First semantic entry also materializes the stream key and its array
      // (sorted last in the canonical streams object): one comma, the quoted
      // key and colon, and both brackets. Mirrors the Python accounting.
      delta += kSemanticStreamName.size() + 6;
    }
    if (!streams_[addition.first].empty() || pending != 0) {
      delta += 1;
    }
    pending_counts[addition.first] = pending + 1;
  }
  if (size_bytes_ + delta <= max_bytes_) {
    for (const auto &addition : additions) {
      streams_[addition.first].push_back(addition.second);
    }
    size_bytes_ += delta;
    return true;
  }
  return truncate_();
}

bool ApplicationRecorder::truncate_() {
  truncated_ = true;
  size_bytes_ += 7;
  if (size_bytes_ > max_bytes_) {
    fail(RecordingErrorCode::Oversize,
         "recording size bound cannot hold its metadata and truncation "
         "marker");
  }
  return false;
}

nlohmann::json ApplicationRecorder::redact_(const nlohmann::json &value) {
  std::size_t nodes = 0;
  validate_json(value, 0, nodes);
  nlohmann::json selected = value;
  redactor_.redact(selected);
  if (!redaction_applied_ && selected != value) {
    redaction_applied_ = true;
    size_bytes_ -= 1;
  }
  return selected;
}

bool ApplicationRecorder::capture_input(const Event &event) {
  nlohmann::json selected = redact_(event.to_json());
  try {
    Event::from_json(selected);
  } catch (const std::exception &error) {
    fail(RecordingErrorCode::Malformed,
         "recording input capture rejected: " + bounded(error.what()));
  }
  return append_({{"inputs", std::move(selected)}});
}

bool ApplicationRecorder::capture_provider(const data::Sample &sample) {
  nlohmann::json selected = redact_(sample.to_json());
  try {
    data::Sample::from_json(selected);
  } catch (const std::exception &error) {
    fail(RecordingErrorCode::Malformed,
         "recording provider capture rejected: " + bounded(error.what()));
  }
  return append_({{"providers", std::move(selected)}});
}

bool ApplicationRecorder::capture_capabilities(
    std::uint64_t sequence, const backend::CapabilityProfile &profile) {
  nlohmann::json selected = redact_(profile.to_json());
  try {
    backend::CapabilityProfile::from_json(selected);
  } catch (const std::exception &error) {
    fail(RecordingErrorCode::Malformed,
         "recording capability capture rejected: " + bounded(error.what()));
  }
  if (last_capabilities_ == selected) {
    return true;
  }
  nlohmann::json profile_json = std::move(selected);
  const bool appended = append_(
      {{"capabilities", {{"sequence", sequence}, {"profile", profile_json}}}});
  if (appended) {
    last_capabilities_ = std::move(profile_json);
  }
  return appended;
}

bool ApplicationRecorder::capture_frame(std::uint64_t tick_ms,
                                        const DisplayList &frame) {
  nlohmann::json selected = redact_(frame.to_json());
  try {
    DisplayList::from_json(selected);
  } catch (const std::exception &error) {
    fail(RecordingErrorCode::Malformed,
         "recording frame capture rejected: " + bounded(error.what()));
  }
  const bool appended =
      append_({{"clock", {{"sequence", frame.seq}, {"tick_ms", tick_ms}}},
               {"display", std::move(selected)}});
  if (appended) {
    ++frame_count_;
  }
  return appended;
}

bool ApplicationRecorder::capture_semantic(std::uint64_t sequence,
                                           std::uint64_t tick_ms,
                                           const nlohmann::json &document) {
  const nlohmann::json &tree = require_object(document, "semantic tree");
  const auto schema = tree.find("$schema");
  if (schema == tree.end() || !schema->is_string() ||
      schema->get<std::string>() != kSemanticTreeSchema) {
    fail(RecordingErrorCode::Malformed,
         "recording semantic tree schema is unsupported");
  }
  nlohmann::json selected = redact_(tree);
  const bool appended = append_({{std::string(kSemanticStreamName),
                                  {{"sequence", sequence},
                                   {"tick_ms", tick_ms},
                                   {"tree", std::move(selected)}}}});
  if (appended) {
    ++semantic_count_;
  }
  return appended;
}

void ApplicationRecorder::cancel() noexcept { cancelled_ = true; }

std::string ApplicationRecorder::encoded_bytes() const {
  const nlohmann::json unsigned_document = document_(nullptr);
  const std::string digest = digest_of(unsigned_document);
  const std::string encoded = canonical_bytes(document_(&digest)) + "\n";
  if (encoded.size() != size_bytes_) {
    throw std::logic_error("incremental recording size accounting diverged");
  }
  if (encoded.size() > max_bytes_) {
    fail(RecordingErrorCode::Oversize,
         "final recording exceeds its declared size bound");
  }
  return encoded;
}

RecordingMetadata
ApplicationRecorder::finalize(const std::filesystem::path &path,
                              RecordingWriter &writer) {
  if (cancelled_) {
    fail(RecordingErrorCode::CaptureState,
         "cannot finalize a cancelled recording");
  }
  if (written_metadata_.has_value()) {
    if (written_metadata_->path != path) {
      fail(RecordingErrorCode::CaptureState,
           "recording was already finalized to another path");
    }
    return *written_metadata_;
  }
  const std::string encoded = encoded_bytes();
  // Validate before publication. A bad capture must never replace a
  // previously valid file, including when a custom writer is injected.
  const LoadedRecording loaded = decode_recording(encoded, path);
  try {
    writer.write(path, encoded);
  } catch (const RecordingError &) {
    throw;
  } catch (const std::exception &error) {
    throw RecordingIOError("cannot write recording: " + bounded(error.what()));
  }
  finalized_ = true;
  written_metadata_ = loaded.metadata();
  return *written_metadata_;
}

RecordingMetadata
ApplicationRecorder::finalize(const std::filesystem::path &path) {
  if (cancelled_) {
    fail(RecordingErrorCode::CaptureState,
         "cannot finalize a cancelled recording");
  }
  if (written_metadata_.has_value()) {
    if (written_metadata_->path != path) {
      fail(RecordingErrorCode::CaptureState,
           "recording was already finalized to another path");
    }
    return *written_metadata_;
  }
  FileRecordingWriter writer;
  const std::string encoded = encoded_bytes();
  writer.write(path, encoded);
  finalized_ = true;
  // Python parity: the default filesystem publication self-verifies by
  // re-reading the published file through the bounded loader.
  const LoadedRecording loaded = load_recording(path, max_bytes_);
  written_metadata_ = loaded.metadata();
  return *written_metadata_;
}

RecordingMetadata ApplicationRecorder::metadata() const {
  RecordingMetadata selected;
  selected.application_id = header_["application"]["id"].get<std::string>();
  selected.application_version =
      header_["application"]["version"].get<std::string>();
  selected.implementation_name =
      header_["implementation"]["name"].get<std::string>();
  selected.implementation_version =
      header_["implementation"]["version"].get<std::string>();
  selected.configuration_digest =
      header_["configuration_digest"].get<std::string>();
  selected.input_events = streams_.at("inputs").size();
  selected.provider_samples = streams_.at("providers").size();
  selected.capability_profiles = streams_.at("capabilities").size();
  selected.clock_ticks = streams_.at("clock").size();
  selected.frames = frame_count_;
  selected.semantic_snapshots = semantic_count_;
  selected.truncated = truncated_;
  selected.redaction_applied = redaction_applied_;
  selected.size_bytes = size_bytes_;
  return selected;
}

LoadedRecording decode_recording(std::string_view payload,
                                 std::optional<std::filesystem::path> path) {
  nlohmann::json document_value;
  try {
    document_value = nlohmann::json::parse(payload);
  } catch (const std::exception &error) {
    fail(RecordingErrorCode::Malformed,
         "recording is not valid JSON: " + bounded(error.what()));
  }
  nlohmann::json document = require_object(document_value, "envelope");
  std::set<std::string> envelope_keys;
  for (const auto &item : document.items()) {
    envelope_keys.insert(item.key());
  }
  const std::set<std::string> required_envelope_keys{
      "$schema", "header", "streams", "redaction", "truncation", "integrity"};
  for (const auto &key : envelope_keys) {
    if (key != "reconstruction" && key != "protocol" &&
        required_envelope_keys.count(key) == 0) {
      fail(RecordingErrorCode::Malformed,
           "recording envelope has unknown or missing fields");
    }
  }
  if (!std::all_of(required_envelope_keys.begin(), required_envelope_keys.end(),
                   [&envelope_keys](const std::string &key) {
                     return envelope_keys.count(key) != 0;
                   })) {
    fail(RecordingErrorCode::Malformed,
         "recording envelope has unknown or missing fields");
  }
  if (document["$schema"] != std::string(kRecordingSchema)) {
    fail(RecordingErrorCode::UnsupportedVersion,
         "recording schema must be 'avui.record/v1'");
  }

  const nlohmann::json &integrity =
      require_object(document["integrity"], "integrity");
  require_exact_keys(integrity, {"algorithm", "digest"}, "integrity");
  if (integrity["algorithm"] != "sha256") {
    fail(RecordingErrorCode::UnsupportedVersion,
         "recording integrity algorithm is unsupported");
  }
  if (!integrity["digest"].is_string() ||
      !digest_well_formed(integrity["digest"].get_ref<const std::string &>())) {
    fail(RecordingErrorCode::Malformed,
         "recording integrity digest is invalid");
  }
  const std::string declared_digest =
      integrity["digest"].get_ref<const std::string &>();
  if (declared_digest != digest_of(document) &&
      declared_digest != digest_of(document, /*legacy=*/true)) {
    fail(RecordingErrorCode::IntegrityMismatch,
         "recording integrity digest does not match its content");
  }

  const nlohmann::json header = validated_header(document["header"]);
  std::optional<ReconstructionSection> reconstruction;
  if (document.contains("reconstruction")) {
    const nlohmann::json validated =
        validated_reconstruction(document["reconstruction"]);
    reconstruction = reconstruction_section(
        validated, header["configuration_digest"].get<std::string>());
  }

  const nlohmann::json &redaction =
      require_object(document["redaction"], "redaction");
  require_exact_keys(redaction, {"applied", "policy"}, "redaction");
  if (!redaction["applied"].is_boolean()) {
    fail(RecordingErrorCode::Malformed,
         "recording redaction applied flag must be boolean");
  }
  if (redaction["policy"] != "default-redact") {
    fail(RecordingErrorCode::UnsupportedVersion,
         "recording redaction policy is unsupported");
  }

  const nlohmann::json &truncation =
      require_object(document["truncation"], "truncation");
  require_exact_keys(truncation, {"truncated", "reason", "size_limit"},
                     "truncation");
  if (!truncation["truncated"].is_boolean()) {
    fail(RecordingErrorCode::Malformed,
         "recording truncated flag must be boolean");
  }
  const bool truncated = truncation["truncated"].get<bool>();
  const nlohmann::json expected_reason =
      truncated ? nlohmann::json("size-limit") : nlohmann::json(nullptr);
  if (truncation["reason"] != expected_reason) {
    fail(RecordingErrorCode::Malformed,
         "recording truncation reason is inconsistent");
  }
  const std::uint64_t size_limit =
      require_unsigned(truncation["size_limit"], "size limit");
  if (size_limit < kMinimumMaxRecordingBytes ||
      size_limit > kDefaultMaxRecordingBytes) {
    fail(RecordingErrorCode::Malformed,
         "recording size limit is outside supported bounds");
  }
  if (payload.size() > size_limit) {
    fail(RecordingErrorCode::Oversize,
         "recording exceeds its declared size limit");
  }

  const nlohmann::json &streams =
      require_object(document["streams"], "streams");
  std::set<std::string> stream_names(std::begin(kRecordingStreamNames),
                                     std::end(kRecordingStreamNames));
  const bool has_semantic_stream = streams.contains(kSemanticStreamName);
  if (has_semantic_stream) {
    stream_names.insert(std::string(kSemanticStreamName));
  }
  require_exact_keys(streams, stream_names, "streams");

  LoadedRecording loaded;
  loaded.header = header;
  loaded.reconstruction = std::move(reconstruction);
  loaded.truncated = truncated;
  loaded.redaction_applied = redaction["applied"].get<bool>();
  loaded.size_limit = size_limit;
  loaded.size_bytes = payload.size();
  loaded.integrity_digest = declared_digest;
  loaded.path = std::move(path);

  if (document.contains("protocol")) {
    const auto &sessions = require_object(document.at("protocol"), "protocol");
    for (const auto &item : sessions.items()) {
      try {
        auto session = control::decode_protocol_recording(
            canonical_bytes(item.value()) + "\n");
        if (session.header.session_id != item.key() ||
            session.header.application !=
                "avui://app/" + header.at("application").at("id").get<std::string>() ||
            (session.redaction_applied && !loaded.redaction_applied)) {
          fail(RecordingErrorCode::Malformed, "protocol identity or redaction mismatch");
        }
        loaded.protocol.emplace(item.key(), std::move(session));
      } catch (const control::ProtocolRecordingError &) {
        fail(RecordingErrorCode::Malformed, "invalid embedded protocol recording");
      }
    }
  }
  for (const auto &item : streams["inputs"]) {
    try {
      loaded.inputs.push_back(Event::from_json(item));
    } catch (const std::exception &error) {
      fail(RecordingErrorCode::Malformed,
           "recording input stream item is invalid: " + bounded(error.what()));
    }
  }
  for (const auto &item : streams["providers"]) {
    try {
      loaded.providers.push_back(data::Sample::from_json(item));
    } catch (const std::exception &error) {
      fail(RecordingErrorCode::Malformed,
           "recording provider stream item is invalid: " +
               bounded(error.what()));
    }
  }
  for (const auto &item : streams["capabilities"]) {
    const nlohmann::json &entry = require_object(item, "capability entry");
    require_exact_keys(entry, {"sequence", "profile"}, "capability entry");
    const std::uint64_t sequence =
        require_unsigned(entry["sequence"], "capability sequence");
    try {
      loaded.capabilities.emplace_back(
          sequence, backend::CapabilityProfile::from_json(entry["profile"]));
    } catch (const std::exception &error) {
      fail(RecordingErrorCode::Malformed,
           "recording capability stream item is invalid: " +
               bounded(error.what()));
    }
  }
  for (const auto &item : streams["clock"]) {
    const nlohmann::json &entry = require_object(item, "clock entry");
    require_exact_keys(entry, {"sequence", "tick_ms"}, "clock entry");
    loaded.clock.emplace_back(
        require_unsigned(entry["sequence"], "clock sequence"),
        require_unsigned(entry["tick_ms"], "clock tick"));
  }
  for (const auto &item : streams["display"]) {
    try {
      loaded.display.push_back(DisplayList::from_json(item));
    } catch (const std::exception &error) {
      fail(RecordingErrorCode::Malformed,
           "recording display stream item is invalid: " +
               bounded(error.what()));
    }
  }
  if (has_semantic_stream) {
    for (const auto &item : streams[kSemanticStreamName]) {
      const nlohmann::json &entry = require_object(item, "semantic entry");
      require_exact_keys(entry, {"sequence", "tick_ms", "tree"},
                         "semantic entry");
      const nlohmann::json &tree =
          require_object(entry["tree"], "semantic tree");
      const auto schema = tree.find("$schema");
      if (schema == tree.end() || !schema->is_string() ||
          schema->get<std::string>() != kSemanticTreeSchema) {
        fail(RecordingErrorCode::Malformed,
             "recording semantic tree schema is unsupported");
      }
      loaded.semantic.push_back(SemanticSnapshot{
          require_unsigned(entry["sequence"], "semantic sequence"),
          require_unsigned(entry["tick_ms"], "semantic tick"), tree});
    }
  }

  std::vector<std::uint64_t> input_sequences;
  input_sequences.reserve(loaded.inputs.size());
  for (const auto &event : loaded.inputs) {
    input_sequences.push_back(event.seq);
  }
  require_ordered_sequences(input_sequences, "input");
  // Each provider owns its counter. Preserve delivery order across
  // providers and require strictly increasing sequences within each one.
  std::map<std::string, std::uint64_t> last_sample;
  for (const auto &sample : loaded.providers) {
    const auto previous = last_sample.find(sample.source_id);
    if (previous != last_sample.end() && sample.sequence <= previous->second) {
      fail(RecordingErrorCode::Malformed,
           "recording provider sequence is not strictly increasing");
    }
    last_sample[sample.source_id] = sample.sequence;
  }
  std::vector<std::uint64_t> capability_sequences;
  capability_sequences.reserve(loaded.capabilities.size());
  for (const auto &entry : loaded.capabilities) {
    capability_sequences.push_back(entry.first);
  }
  require_ordered_sequences(capability_sequences, "capability");
  const std::vector<std::uint64_t> clock_sequences = sequences(loaded.clock);
  require_ordered_sequences(clock_sequences, "clock");
  std::vector<std::uint64_t> display_sequences;
  display_sequences.reserve(loaded.display.size());
  for (const auto &frame : loaded.display) {
    display_sequences.push_back(frame.seq);
  }
  require_ordered_sequences(display_sequences, "display");
  if (clock_sequences != display_sequences) {
    fail(RecordingErrorCode::Malformed,
         "recording clock and display streams are not aligned");
  }
  if (!loaded.semantic.empty()) {
    std::vector<std::uint64_t> semantic_sequences;
    semantic_sequences.reserve(loaded.semantic.size());
    for (const auto &snapshot : loaded.semantic) {
      semantic_sequences.push_back(snapshot.sequence);
    }
    require_ordered_sequences(semantic_sequences, "semantic");
    // Frame-boundary alignment (AVUI-A11Y-004): every semantic snapshot must
    // belong to a recorded display frame and carry that frame's clock tick.
    std::set<std::pair<std::uint64_t, std::uint64_t>> clock_boundaries;
    for (const auto &[sequence, tick] : loaded.clock) {
      clock_boundaries.emplace(sequence, tick);
    }
    for (const auto &snapshot : loaded.semantic) {
      if (clock_boundaries.find({snapshot.sequence, snapshot.tick_ms}) ==
          clock_boundaries.end()) {
        fail(RecordingErrorCode::Malformed,
             "recording semantic stream is not aligned with the display "
             "stream");
      }
    }
  }
  return loaded;
}

LoadedRecording load_recording(const std::filesystem::path &path,
                               std::size_t max_bytes) {
  if (max_bytes < kMinimumMaxRecordingBytes ||
      max_bytes > kDefaultMaxRecordingBytes) {
    throw std::invalid_argument("recording read bound is invalid");
  }
  std::error_code error;
  const auto size = std::filesystem::file_size(path, error);
  if (error) {
    throw RecordingIOError("cannot read recording: " +
                           bounded(error.message()));
  }
  if (size > max_bytes) {
    fail(RecordingErrorCode::Oversize,
         "recording exceeds the configured read bound");
  }
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw RecordingIOError("cannot read recording: path is unreadable");
  }
  std::string payload(static_cast<std::size_t>(size), '\0');
  if (!payload.empty()) {
    stream.read(payload.data(), static_cast<std::streamsize>(size));
    if (stream.gcount() != static_cast<std::streamsize>(size)) {
      throw RecordingIOError("cannot read recording: short read");
    }
  }
  return decode_recording(payload, path);
}

void FileRecordingWriter::write(const std::filesystem::path &target,
                                std::string_view bytes) {
  std::error_code error;
  const std::filesystem::path parent = target.parent_path();
  if (parent.empty()) {
    fail(RecordingErrorCode::IO,
         "cannot write recording: destination has no parent directory");
  }
  if (!std::filesystem::create_directories(parent, error) && error) {
    throw RecordingIOError("cannot write recording: " +
                           bounded(error.message()));
  }
#if defined(_WIN32)
  static std::atomic<std::uint64_t> counter{0};
  std::filesystem::path temporary;
  HANDLE handle = INVALID_HANDLE_VALUE;
  for (std::size_t attempt = 0; attempt < 128 && handle == INVALID_HANDLE_VALUE;
       ++attempt) {
    temporary = parent / (L"." + target.filename().wstring() + L".tmp-" +
                          std::to_wstring(GetCurrentProcessId()) + L"-" +
                          std::to_wstring(++counter));
    handle = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, nullptr,
                         CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (handle == INVALID_HANDLE_VALUE && GetLastError() != ERROR_FILE_EXISTS) {
      throw RecordingIOError("cannot create recording temporary file");
    }
  }
  if (handle == INVALID_HANDLE_VALUE) {
    throw RecordingIOError("cannot allocate recording temporary file");
  }
  auto cleanup = [&]() {
    CloseHandle(handle);
    handle = INVALID_HANDLE_VALUE;
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
  };
  std::size_t offset = 0;
  while (offset < bytes.size()) {
    const DWORD chunk = static_cast<DWORD>(std::min<std::size_t>(
        bytes.size() - offset, std::numeric_limits<DWORD>::max()));
    DWORD written = 0;
    if (!WriteFile(handle, bytes.data() + offset, chunk, &written, nullptr) ||
        written == 0) {
      cleanup();
      throw RecordingIOError("cannot write recording temporary file");
    }
    offset += written;
  }
  if (!FlushFileBuffers(handle)) {
    cleanup();
    throw RecordingIOError("cannot sync recording temporary file");
  }
  if (!CloseHandle(handle)) {
    handle = INVALID_HANDLE_VALUE;
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
    throw RecordingIOError("cannot close recording temporary file");
  }
  handle = INVALID_HANDLE_VALUE;
  if (!MoveFileExW(temporary.c_str(), target.c_str(),
                   MOVEFILE_WRITE_THROUGH | MOVEFILE_REPLACE_EXISTING)) {
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
    throw RecordingIOError("cannot commit recording destination");
  }
#else
  std::string pattern =
      (parent / ("." + target.filename().string() + ".tmp-XXXXXX")).string();
  std::vector<char> writable(pattern.begin(), pattern.end());
  writable.push_back('\0');
  const int descriptor = ::mkstemp(writable.data());
  if (descriptor < 0) {
    throw RecordingIOError("cannot create recording temporary file: " +
                           bounded(std::strerror(errno)));
  }
  const std::filesystem::path temporary(writable.data());
  auto cleanup = [&]() noexcept {
    ::close(descriptor);
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
  };
  std::size_t offset = 0;
  while (offset < bytes.size()) {
    const ssize_t count =
        ::write(descriptor, bytes.data() + offset, bytes.size() - offset);
    if (count < 0 && errno == EINTR) {
      continue;
    }
    if (count <= 0) {
      cleanup();
      throw RecordingIOError("cannot write recording temporary file: " +
                             bounded(std::strerror(count < 0 ? errno : EIO)));
    }
    offset += static_cast<std::size_t>(count);
  }
  if (::fchmod(descriptor, static_cast<mode_t>(0600)) != 0) {
    cleanup();
    throw RecordingIOError("cannot secure recording temporary file: " +
                           bounded(std::strerror(errno)));
  }
  if (::fsync(descriptor) != 0) {
    cleanup();
    throw RecordingIOError("cannot sync recording temporary file: " +
                           bounded(std::strerror(errno)));
  }
  if (::close(descriptor) != 0) {
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
    throw RecordingIOError("cannot close recording temporary file: " +
                           bounded(std::strerror(errno)));
  }
  if (::rename(temporary.c_str(), target.c_str()) != 0) {
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
    throw RecordingIOError("cannot commit recording destination: " +
                           bounded(std::strerror(errno)));
  }
  (void)::chmod(target.c_str(), static_cast<mode_t>(0600));
#endif
}

RecordingMetadata LoadedRecording::metadata() const {
  RecordingMetadata selected;
  selected.path = path;
  selected.application_id = header["application"]["id"].get<std::string>();
  selected.application_version =
      header["application"]["version"].get<std::string>();
  selected.implementation_name =
      header["implementation"]["name"].get<std::string>();
  selected.implementation_version =
      header["implementation"]["version"].get<std::string>();
  selected.configuration_digest =
      header["configuration_digest"].get<std::string>();
  selected.input_events = inputs.size();
  selected.provider_samples = providers.size();
  selected.capability_profiles = capabilities.size();
  selected.clock_ticks = clock.size();
  selected.frames = display.size();
  selected.semantic_snapshots = semantic.size();
  selected.truncated = truncated;
  selected.redaction_applied = redaction_applied;
  selected.size_bytes = size_bytes;
  return selected;
}

} // namespace avui::persistence
