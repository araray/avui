// Deterministic seeded-loop fuzz harness for the AVUI C++ parsing/codec
// surface (B06 Q2, AVUI-TEST-006 + security/parser robustness clauses).
//
// The system g++ has no libFuzzer runtime (-fsanitize=fuzzer is a clang
// feature), so this is a deterministic seeded-loop harness: it replays a
// seed corpus and then applies a reproducible mutation schedule derived from
// --seed. The same seed always produces the same sequence of inputs.
//
// Design constraints (B06 Q2 card):
//   - no network, terminal, or command side effects; every target is a
//     pure in-memory parse/decode round trip (the C ABI target uses the
//     documented side-effect-free embedding entry points only);
//   - input-size, iteration-count, wall-clock, and per-input watchdog
//     limits are enforced;
//   - artifacts land only under the caller-provided --out directory;
//   - the process exits deterministically on the first finding and names
//     the exact seed + iteration that reproduced it.

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cxxabi.h>
#include <filesystem>
#include <fstream>
#include <map>
#include <mutex>
#include <random>
#include <set>
#include <string>
#include <string_view>
#include <thread>
#include <typeinfo>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/ahp/channel.hpp>
#include <avui/c/avui_c.h>
#include <avui/config/source.hpp>
#include <avui/control/capability_profile.hpp>
#include <avui/control/envelope.hpp>
#include <avui/data/parsers.hpp>
#include <avui/data/regex_lite.hpp>
#include <avui/data/transforms.hpp>
#include <avui/mcp/protocol.hpp>
#include <avui/persistence/recording.hpp>
#include <avui/persistence/snapshot.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>

namespace {

using Bytes = std::vector<std::uint8_t>;
using avui::data::ParserSpec;

// ---------------------------------------------------------------------------
// Harness options
// ---------------------------------------------------------------------------

struct Options {
    std::string target;
    std::string corpus_dir;
    std::string out_dir = "tests/fuzz/artifacts";
    std::uint64_t iterations = 2000;
    std::uint64_t seed = 20260909;
    std::size_t max_input_bytes = 64u * 1024u;
    double wall_budget_seconds = 300.0;
    double per_input_timeout_seconds = 15.0;
    bool keep_going = false;
    bool check = false; // reproducer mode: strict classification, no learning
};

// Exception type names (demangled) that must never escape a target even if
// a seed provokes one; anything else becomes baseline-allowed only if a
// seed shows it during the baseline pass.
const std::set<std::string>& hard_banned_exceptions() {
    static const std::set<std::string> names = {
        "std::bad_alloc",
        "std::bad_array_new_length",
        "std::bad_cast",
        "std::bad_function_call",
        "std::bad_optional_access",
        "std::bad_variant_access",
        "std::filesystem::filesystem_error",
        "std::format_error",
        "std::length_error",
        "std::regex_error",
        "std::system_error",
    };
    return names;
}

// ---------------------------------------------------------------------------
// Small utilities
// ---------------------------------------------------------------------------

std::string demangle(const char* name) {
    int status = 0;
    char* demangled =
        abi::__cxa_demangle(name != nullptr ? name : "", nullptr, nullptr,
                            &status);
    std::string result =
        (status == 0 && demangled != nullptr) ? demangled : (name ? name : "");
    std::free(demangled);
    return result;
}

std::string hex_encode(const Bytes& bytes) {
    static const char* kHex = "0123456789abcdef";
    std::string out;
    out.reserve(bytes.size() * 2);
    for (std::uint8_t b : bytes) {
        out.push_back(kHex[b >> 4]);
        out.push_back(kHex[b & 0xF]);
    }
    return out;
}

std::string_view as_text(const Bytes& bytes) {
    return std::string_view(reinterpret_cast<const char*>(bytes.data()),
                            bytes.size());
}

nlohmann::json parse_json_lenient(const Bytes& bytes) {
    // Intentionally bare: JSON syntax errors are baseline-allowed domain
    // behavior; everything else is a finding.
    return nlohmann::json::parse(as_text(bytes));
}

// Exception messages may echo hostile bytes; nlohmann must never reject
// the artifact document itself, so dump with a replacing error handler.
void write_text_file(const std::filesystem::path& path,
                     std::string_view content) {
    std::error_code ec;
    std::filesystem::create_directories(path.parent_path(), ec);
    std::ofstream out(path, std::ios::binary | std::ios::trunc);
    if (out.is_open()) {
        out.write(content.data(),
                  static_cast<std::streamsize>(content.size()));
    }
}

// ---------------------------------------------------------------------------
// Watchdog: bounds each individual input execution. On expiry the watchdog
// writes the offending input under --out and hard-exits the process.
// ---------------------------------------------------------------------------

struct WatchdogState {
    std::mutex mutex;
    std::string target;
    std::uint64_t iteration = 0;
    Bytes input;
    std::chrono::steady_clock::time_point start{};
};

WatchdogState g_watchdog;
std::atomic<bool> g_shutdown{false};

void watchdog_arm(std::string target, std::uint64_t iteration, Bytes input) {
    std::lock_guard<std::mutex> lock(g_watchdog.mutex);
    g_watchdog.target = std::move(target);
    g_watchdog.iteration = iteration;
    g_watchdog.input = std::move(input);
    g_watchdog.start = std::chrono::steady_clock::now();
}

void watchdog_disarm() {
    std::lock_guard<std::mutex> lock(g_watchdog.mutex);
    g_watchdog.input.clear();
    g_watchdog.input.shrink_to_fit();
}

void watchdog_thread(double timeout_seconds, const std::filesystem::path& out_dir) {
    const auto tick = std::chrono::milliseconds(20);
    while (!g_shutdown.load()) {
        std::this_thread::sleep_for(tick);
        std::string target;
        std::uint64_t iteration = 0;
        Bytes input;
        bool armed = false;
        std::chrono::steady_clock::time_point start;
        {
            std::lock_guard<std::mutex> lock(g_watchdog.mutex);
            armed = !g_watchdog.input.empty();
            if (!armed) {
                continue;
            }
            target = g_watchdog.target;
            iteration = g_watchdog.iteration;
            input = g_watchdog.input;
            start = g_watchdog.start;
        }
        const double elapsed =
            std::chrono::duration<double>(std::chrono::steady_clock::now() -
                                          start)
                .count();
        if (elapsed <= timeout_seconds) {
            continue;
        }
        const std::filesystem::path dir = out_dir / "timeout";
        std::error_code ec;
        std::filesystem::create_directories(dir, ec);
        write_text_file(dir / "input.bin",
                        std::string_view(
                            reinterpret_cast<const char*>(input.data()),
                            input.size()));
        nlohmann::json info = {
            {"kind", "watchdog-timeout"},
            {"timeout_seconds", timeout_seconds},
            {"observed_seconds", elapsed},
            {"target", target},
            {"iteration", iteration},
        };
        write_text_file(dir / "finding.json",
                        info.dump(2, ' ', false,
                                  nlohmann::json::error_handler_t::replace) +
                            "\n");
        std::fprintf(stderr,
                     "[timeout] input exceeded %.1fs at iteration %" PRIu64
                     "\n  artifact: %s\n",
                     timeout_seconds, iteration, dir.c_str());
        std::_Exit(70);
    }
}

// ---------------------------------------------------------------------------
// Deterministic mutation schedule
// ---------------------------------------------------------------------------

const std::uint8_t kInterestingBytes[] = {
    0x00, 0x01, 0x09, 0x0A, 0x0D, 0x1B, 0x20, 0x22, 0x27, 0x5C, 0x5B, 0x5D,
    0x7B, 0x7D, 0x3A, 0x2C, 0x7F, 0x80, 0x9B, 0xC0, 0xC2, 0xE2, 0xED, 0xEF,
    0xF0, 0xF4, 0xFF,
};

std::uint8_t interesting_byte(std::mt19937_64& rng) {
    return kInterestingBytes[rng() % (sizeof(kInterestingBytes) /
                                      sizeof(kInterestingBytes[0]))];
}

Bytes mutate(const Bytes& base, const Bytes& other, std::mt19937_64& rng,
             std::size_t max_bytes) {
    Bytes out = base;
    if (out.empty()) {
        const std::size_t n = 1 + rng() % 16;
        for (std::size_t i = 0; i < n && out.size() < max_bytes; ++i) {
            out.push_back(interesting_byte(rng));
        }
        return out;
    }
    const int rounds = 1 + static_cast<int>(rng() % 4);
    for (int r = 0; r < rounds && !out.empty(); ++r) {
        switch (rng() % 8) {
            case 0: { // flip one bit
                const std::size_t i = rng() % out.size();
                out[i] ^= static_cast<std::uint8_t>(1u << (rng() % 8));
                break;
            }
            case 1: { // replace one byte with an interesting byte
                const std::size_t i = rng() % out.size();
                out[i] = interesting_byte(rng);
                break;
            }
            case 2: { // insert interesting bytes
                if (out.size() >= max_bytes) {
                    break;
                }
                const std::size_t i = rng() % (out.size() + 1);
                const std::size_t n = std::min(
                    1 + rng() % 8, max_bytes - out.size());
                out.insert(out.begin() + static_cast<long>(i), n,
                           interesting_byte(rng));
                break;
            }
            case 3: { // erase a slice
                const std::size_t i = rng() % out.size();
                const std::size_t n = 1 + rng() % 16;
                out.erase(out.begin() + static_cast<long>(i),
                          out.begin() +
                              static_cast<long>(std::min(out.size(), i + n)));
                break;
            }
            case 4: { // duplicate a slice (repetition amplifiers)
                const std::size_t i = rng() % out.size();
                const std::size_t n =
                    std::min<std::size_t>(1 + rng() % 64, 512);
                const std::size_t end = std::min(out.size(), i + n);
                const Bytes slice(out.begin() + static_cast<long>(i),
                                  out.begin() + static_cast<long>(end));
                const std::size_t repeats = 1 + rng() % 4;
                for (std::size_t k = 0;
                     k < repeats && out.size() + slice.size() <= max_bytes;
                     ++k) {
                    out.insert(out.begin() + static_cast<long>(i),
                               slice.begin(), slice.end());
                }
                break;
            }
            case 5: { // splice a slice from another seed
                if (!other.empty() && out.size() < max_bytes) {
                    const std::size_t i = rng() % (out.size() + 1);
                    const std::size_t j = rng() % other.size();
                    std::size_t n =
                        std::min<std::size_t>(1 + rng() % 64, other.size() - j);
                    n = std::min(n, max_bytes - out.size());
                    out.insert(out.begin() + static_cast<long>(i),
                               other.begin() + static_cast<long>(j),
                               other.begin() + static_cast<long>(j + n));
                }
                break;
            }
            case 6: { // truncate
                out.resize(rng() % out.size());
                break;
            }
            default: { // overwrite a run with one repeated byte
                const std::size_t i = rng() % out.size();
                const std::size_t n = std::min(1 + rng() % 32, out.size() - i);
                std::memset(out.data() + i, interesting_byte(rng), n);
                break;
            }
        }
    }
    if (out.size() > max_bytes) {
        out.resize(max_bytes);
    }
    return out;
}

// ---------------------------------------------------------------------------
// Targets
// ---------------------------------------------------------------------------

// Every target receives the fuzzed bytes plus the iteration rng (used only
// to pick among a target's fixed configuration axes, deterministically).
using TargetFn = void (*)(const Bytes& bytes, std::mt19937_64& rng);

// YAML 1.2/JSON data and application sources, with and without the
// structural schema pass.
void target_config_source(const Bytes& bytes, std::mt19937_64& rng) {
    std::string text(as_text(bytes));
    if (rng() % 2 == 0) {
        (void)avui::config::parse_app_source(text, "<fuzz>");
    } else {
        (void)avui::config::parse_data_source(text, "<fuzz>");
    }
}

// The eleven Table 7.12 record parsers through the untrusted-bytes pipeline.
void target_data_parsers(const Bytes& bytes, std::mt19937_64& rng) {
    static const char* kKinds[] = {"raw",   "lines",   "columns", "csv",
                                   "tsv",   "json",    "jsonl",   "regex",
                                   "kv",    "proc",    "passthrough"};
    ParserSpec spec;
    spec.kind = kKinds[rng() % (sizeof(kKinds) / sizeof(kKinds[0]))];
    if (spec.kind == "csv") {
        spec.options =
            nlohmann::json{{"delimiter", ","}, {"header", false}};
    } else if (spec.kind == "regex") {
        spec.options = nlohmann::json{
            {"pattern", "^\\[(?<level>\\w+)\\] (?<msg>.*)$"},
            {"multiline", false}};
    } else if (spec.kind == "kv") {
        spec.options =
            nlohmann::json{{"sep", "="}, {"names", {"a", "b"}}};
    } else if (spec.kind == "jsonl") {
        spec.options = nlohmann::json{{"strict", false}};
    } else if (spec.kind == "proc") {
        spec.options = nlohmann::json{{"format", "stat"}};
    }
    (void)avui::data::parse_bytes(as_text(bytes), spec);
}

// Budgeted regex compile + search. First line = pattern, rest = subject.
void target_regex(const Bytes& bytes, std::mt19937_64& rng) {
    std::string text(as_text(bytes));
    const std::size_t split = text.find('\n');
    const std::string pattern =
        text.substr(0, split == std::string::npos ? text.size() : split);
    const std::string subject =
        split == std::string::npos ? std::string() : text.substr(split + 1);
    avui::data::BudgetRegex regex;
    avui::data::BudgetRegex::CompileError error;
    if (!avui::data::BudgetRegex::compile(pattern, regex, error,
                                          rng() % 2 == 0)) {
        return;
    }
    (void)regex.search(subject);
}

// Restricted value-transform grammar: first line = source, rest = JSON input.
void target_transforms(const Bytes& bytes, std::mt19937_64& rng) {
    std::string text(as_text(bytes));
    const std::size_t split = text.find('\n');
    const std::string source =
        text.substr(0, split == std::string::npos ? text.size() : split);
    nlohmann::json input = nlohmann::json::object();
    if (split != std::string::npos) {
        input = parse_json_lenient(
            Bytes(bytes.begin() + static_cast<long>(split) + 1, bytes.end()));
    }
    avui::data::TransformGrammarLimits limits;
    limits.max_source_chars = 512;
    if (rng() % 2 == 0) {
        avui::data::TransformExpression expression;
        avui::data::TransformCompileError error;
        (void)avui::data::compile_transform(source, expression, error,
                                            limits);
    } else {
        (void)avui::data::eval_transform(source, input, limits);
    }
}

// Unicode decoding / sanitization state machines, whole-buffer and chunked
// at adversarial boundaries.
void target_text_unicode(const Bytes& bytes, std::mt19937_64& rng) {
    (void)avui::text::is_valid_utf8(as_text(bytes));
    (void)avui::text::decode_to_utf32(as_text(bytes));
    (void)avui::text::sanitize(as_text(bytes));

    const std::size_t phase = rng() % 5 + 1;
    avui::text::Utf8Decoder decoder;
    std::string assembled;
    for (std::size_t i = 0; i < bytes.size(); i += phase) {
        const std::size_t n = std::min(phase, bytes.size() - i);
        assembled += decoder.feed(as_text(
            Bytes(bytes.begin() + static_cast<long>(i),
                  bytes.begin() + static_cast<long>(i + n))));
    }
    assembled += decoder.finish();
    (void)avui::text::is_valid_utf8(assembled);

    avui::data::IncrementalParserSanitizer sanitizer;
    std::string sanitized;
    for (std::size_t i = 0; i < bytes.size(); i += phase) {
        const std::size_t n = std::min(phase, bytes.size() - i);
        sanitized += sanitizer.feed(as_text(
            Bytes(bytes.begin() + static_cast<long>(i),
                  bytes.begin() + static_cast<long>(i + n))));
    }
    sanitized += sanitizer.finish();
    (void)avui::text::is_valid_utf8(sanitized);
}

// Control v1 operation envelopes (strict bounded codec).
void target_control_envelope(const Bytes& bytes, std::mt19937_64&) {
    (void)avui::control::decode_control_envelope(as_text(bytes));
}

// Capability profile deserialization (byte form and JSON form).
void target_capability_profile(const Bytes& bytes, std::mt19937_64& rng) {
    if (rng() % 2 == 0) {
        (void)avui::control::ImplementationCapabilityProfile::deserialize(
            as_text(bytes));
    } else {
        (void)avui::control::ImplementationCapabilityProfile::from_json(
            parse_json_lenient(bytes));
    }
}

// Snapshot envelopes (digest-verified decode).
void target_snapshot(const Bytes& bytes, std::mt19937_64&) {
    (void)avui::persistence::decode_snapshot(as_text(bytes), "avui-fuzz");
}

// Recording payloads (whole-file validated decode).
void target_recording(const Bytes& bytes, std::mt19937_64&) {
    (void)avui::persistence::decode_recording(as_text(bytes), std::nullopt);
}

// MCP JSON-RPC frames (byte-level bounded decode).
void target_mcp_frame(const Bytes& bytes, std::mt19937_64&) {
    avui::mcp::McpLimits limits;
    (void)avui::mcp::decode_message_bytes(as_text(bytes), limits);
}

// AHP peer message documents.
void target_ahp_frame(const Bytes& bytes, std::mt19937_64& rng) {
    const nlohmann::json document = parse_json_lenient(bytes);
    const std::uint64_t pick = rng() % 3;
    if (pick == 0) {
        (void)avui::ahp::ChannelSnapshot::from_json(document);
    } else if (pick == 1) {
        (void)avui::ahp::AcceptedAction::from_json(document);
    } else {
        (void)avui::ahp::PeerMessage::from_json(document);
    }
}

void abi_noop_log(void*, int, const char*, std::size_t) {}
void abi_noop_event(void*, const char*, std::size_t) {}

// C ABI input structs: size-versioned options, subscriptions, and
// length-bearing UTF-8 strings through the documented side-effect-free
// embedding entry points (no terminal acquisition, no run loop).
void target_c_abi(const Bytes& bytes, std::mt19937_64& rng) {
    const std::string text(as_text(bytes));

    avui_runtime_options_t runtime_options;
    std::memset(&runtime_options, 0, sizeof(runtime_options));
    runtime_options.size = sizeof(runtime_options);
    // Deterministically corrupt the declared struct size for some runs; the
    // callee must tolerate absent tails and reject inverted sizes.
    if (rng() % 4 == 0) {
        runtime_options.size = static_cast<std::uint32_t>(rng() % 128);
    }
    runtime_options.app_id = text.data();
    runtime_options.app_id_len = std::min<std::size_t>(text.size(), 64);
    runtime_options.worker_threads = static_cast<std::uint32_t>(rng() % 5);
    runtime_options.worker_queue_capacity =
        static_cast<std::uint32_t>(rng() % 4096);
    runtime_options.max_backend_events_per_cycle =
        static_cast<std::uint32_t>(rng() % 1024);
    runtime_options.max_idle_wait_ms =
        (rng() % 2 == 0) ? -1 : static_cast<std::int64_t>(rng() % 1000000);
    runtime_options.log_sink = abi_noop_log;
    runtime_options.log_user_data = nullptr;

    avui_runtime_h runtime = nullptr;
    avui_error_t error;
    std::memset(&error, 0, sizeof(error));
    const avui_status status =
        avui_runtime_create(&runtime_options, &runtime, &error);
    if (status != AVUI_STATUS_OK || runtime == nullptr) {
        return;
    }

    avui_app_h app = nullptr;
    if (avui_runtime_app(runtime, &app, &error) == AVUI_STATUS_OK &&
        app != nullptr) {
        avui_event_subscription_t subscription;
        std::memset(&subscription, 0, sizeof(subscription));
        subscription.size = sizeof(subscription);
        if (rng() % 4 == 0) {
            subscription.size = static_cast<std::uint32_t>(rng() % 96);
        }
        subscription.pattern = text.data();
        subscription.pattern_len = text.size();
        subscription.fn = abi_noop_event;
        subscription.user_data = nullptr;
        subscription.thread = static_cast<std::int32_t>(rng() % 2);
        (void)avui_on_event_ex(app, &subscription, nullptr, &error);

        // Host-originated event with fuzzed UTF-8 (embedded NULs included).
        std::string event_bytes = text;
        if (event_bytes.empty()) {
            event_bytes.push_back('f');
        }
        (void)avui_app_emit_event(app, event_bytes.data(), event_bytes.size(),
                                  &error);
        (void)avui_off_event(app, abi_noop_event, nullptr, &error);
        avui_app_destroy(app);
    }

    std::uint32_t drained = 0;
    (void)avui_runtime_drain(runtime, static_cast<std::uint32_t>(rng() % 64),
                             &drained, &error);
    (void)avui_runtime_request_shutdown(
        runtime, text.data(), std::min<std::size_t>(text.size(), 128), &error);
    avui_runtime_destroy(runtime);
}

struct TargetInfo {
    const char* name;
    TargetFn fn;
};

const std::vector<TargetInfo>& targets() {
    static const std::vector<TargetInfo> table = {
        {"config-source", target_config_source},
        {"data-parsers", target_data_parsers},
        {"regex", target_regex},
        {"transforms", target_transforms},
        {"text-unicode", target_text_unicode},
        {"control-envelope", target_control_envelope},
        {"capability-profile", target_capability_profile},
        {"snapshot", target_snapshot},
        {"recording", target_recording},
        {"mcp-frame", target_mcp_frame},
        {"ahp-frame", target_ahp_frame},
        {"c-abi", target_c_abi},
    };
    return table;
}

// ---------------------------------------------------------------------------
// Harness core
// ---------------------------------------------------------------------------

struct Finding {
    std::uint64_t iteration;
    std::string kind; // "exception" | "non-std-exception" | "watchdog-timeout"
    std::string type_name;
    std::string message;
    Bytes input;
};

int run(const Options& options) {
    const auto& table = targets();
    const auto it = std::find_if(
        table.begin(), table.end(),
        [&](const TargetInfo& t) { return options.target == t.name; });
    if (it == table.end()) {
        std::fprintf(stderr, "unknown target '%s'; available:",
                     options.target.c_str());
        for (const TargetInfo& t : table) {
            std::fprintf(stderr, " %s", t.name);
        }
        std::fputc('\n', stderr);
        return 1;
    }
    const TargetFn run_target = it->fn;

    // Corpus: every file under --corpus-dir, sorted by content, size-capped.
    std::vector<Bytes> corpus;
    std::error_code ec;
    std::filesystem::directory_iterator dir(options.corpus_dir, ec);
    if (ec) {
        std::fprintf(stderr, "cannot read corpus dir '%s'\n",
                     options.corpus_dir.c_str());
        return 1;
    }
    for (const auto& entry : dir) {
        std::error_code file_ec;
        if (!entry.is_regular_file(file_ec) || file_ec) {
            continue;
        }
        std::ifstream in(entry.path(), std::ios::binary);
        Bytes bytes;
        char buffer[4096];
        while (in.read(buffer, sizeof(buffer)) || in.gcount() > 0) {
            bytes.insert(bytes.end(), buffer, buffer + in.gcount());
            if (bytes.size() > options.max_input_bytes) {
                break;
            }
        }
        if (bytes.size() > options.max_input_bytes) {
            bytes.resize(options.max_input_bytes);
            std::fprintf(stderr,
                         "warning: seed '%s' truncated to %zu bytes\n",
                         entry.path().filename().string().c_str(),
                         options.max_input_bytes);
        }
        corpus.push_back(std::move(bytes));
    }
    std::sort(corpus.begin(), corpus.end());
    if (corpus.empty()) {
        std::fprintf(stderr, "corpus dir '%s' has no files\n",
                     options.corpus_dir.c_str());
        return 1;
    }

    const std::filesystem::path out_dir =
        std::filesystem::path(options.out_dir) / options.target;
    std::filesystem::create_directories(out_dir, ec);

    const auto write_artifact = [&](const Finding& finding,
                                    const char* label) {
        const std::filesystem::path dir =
            out_dir / (std::string(label) + "-" +
                       std::to_string(finding.iteration));
        std::error_code mk;
        std::filesystem::create_directories(dir, mk);
        write_text_file(
            dir / "input.bin",
            std::string_view(
                reinterpret_cast<const char*>(finding.input.data()),
                finding.input.size()));
        std::string hex = hex_encode(finding.input);
        if (hex.size() > 8192) {
            hex.resize(8192);
        }
        nlohmann::json info = {
            {"target", options.target},
            {"iteration", finding.iteration},
            {"seed", options.seed},
            {"kind", finding.kind},
            {"exception_type", finding.type_name},
            {"message", finding.message},
            {"input_bytes", finding.input.size()},
            {"input_hex", hex},
        };
        write_text_file(dir / "finding.json",
                        info.dump(2, ' ', false,
                                  nlohmann::json::error_handler_t::replace) +
                            "\n");
        std::fprintf(stderr,
                     "[crash] %s at iteration %" PRIu64 " (%s): %s\n"
                     "  artifact: %s\n",
                     finding.kind.c_str(), finding.iteration,
                     finding.type_name.c_str(), finding.message.c_str(),
                     dir.c_str());
    };

    // Expected-exception policy. Domain behavior under hostile input is:
    // avui:: / nlohmann:: exception types that derive from
    // std::invalid_argument or std::runtime_error (every AVUI domain error
    // class derives one of those two), plus anything a seed already
    // demonstrated (baseline), plus nlohmann parse errors for malformed
    // fuzzed JSON. Anything else — non-std exceptions, logic_error,
    // length_error, bad_alloc, system_error, or a brand-new avui type not
    // derived from those two — is a finding.
    const auto prebaseline = [](const std::string& type_name) {
        return type_name.find("nlohmann::") != std::string::npos &&
               type_name.find("::parse_error") != std::string::npos;
    };
    std::set<std::string> baseline;
    bool baseline_locked = options.check;

    const auto classify_and_maybe_report =
        [&](const std::exception& error, std::uint64_t iteration,
            const Bytes& input) -> bool {
        const std::string type_name = demangle(typeid(error).name());
        const bool hard_banned =
            hard_banned_exceptions().count(type_name) != 0;
        const bool domain_shape =
            (dynamic_cast<const std::invalid_argument*>(&error) != nullptr ||
             dynamic_cast<const std::runtime_error*>(&error) != nullptr) &&
            (type_name.rfind("avui::", 0) == 0 ||
             type_name.rfind("nlohmann::", 0) == 0);
        if (!hard_banned &&
            (baseline.count(type_name) != 0 || prebaseline(type_name) ||
             (baseline_locked && domain_shape))) {
            return false;
        }
        Finding finding{iteration, "exception", type_name, error.what(),
                        input};
        if (!baseline_locked && !hard_banned) {
            baseline.insert(type_name);
            return false;
        }
        write_artifact(finding, "crash");
        return true;
    };

    const auto run_input = [&](const Bytes& input, std::uint64_t iteration,
                               std::mt19937_64& rng) -> bool {
        watchdog_arm(options.target, iteration, input);
        try {
            run_target(input, rng);
        } catch (const std::exception& error) {
            watchdog_disarm();
            return classify_and_maybe_report(error, iteration, input);
        } catch (...) {
            watchdog_disarm();
            Finding finding{iteration, "non-std-exception", "<unknown>", "",
                            input};
            write_artifact(finding, "crash");
            return true;
        }
        watchdog_disarm();
        return false;
    };

    for (std::size_t i = 0; i < corpus.size(); ++i) {
        std::mt19937_64 seed_rng(options.seed);
        if (run_input(corpus[i], 0, seed_rng)) {
            return 2;
        }
    }
    baseline_locked = true;

    std::thread watchdog(watchdog_thread, options.per_input_timeout_seconds,
                         out_dir);

    // Mutation loop: seed + iteration fully determine every input.
    const auto start = std::chrono::steady_clock::now();
    int exit_code = 0;
    for (std::uint64_t iteration = 1; iteration <= options.iterations;
         ++iteration) {
        const double elapsed =
            std::chrono::duration<double>(std::chrono::steady_clock::now() -
                                          start)
                .count();
        if (elapsed > options.wall_budget_seconds) {
            std::fprintf(stderr,
                         "wall-clock budget reached at iteration %" PRIu64
                         "\n",
                         iteration);
            break;
        }
        std::mt19937_64 rng(options.seed * 6364136223846793005ULL +
                            iteration);
        const Bytes& base = corpus[rng() % corpus.size()];
        const Bytes& other = corpus[rng() % corpus.size()];
        const Bytes input = mutate(base, other, rng, options.max_input_bytes);

        if (run_input(input, iteration, rng)) {
            if (options.keep_going) {
                exit_code = 2;
                continue;
            }
            exit_code = 2;
            break;
        }
    }

    g_shutdown.store(true);
    watchdog.join();
    if (exit_code == 0) {
        std::printf("%s: ok (%zu seeds, %" PRIu64 " iterations, %zu baseline "
                    "domain-exception types)\n",
                    options.target.c_str(), corpus.size(), options.iterations,
                    baseline.size());
    }
    return exit_code;
}

} // namespace

int main(int argc, char** argv) {
    Options options;
    if (argc < 3) {
        std::fprintf(
            stderr,
            "usage: %s <target> <seed-corpus-dir> [options]\n"
            "targets: config-source data-parsers regex transforms "
            "text-unicode control-envelope capability-profile snapshot "
            "recording mcp-frame ahp-frame c-abi\n"
            "options:\n"
            "  --out DIR               artifact directory (default: %s)\n"
            "  --iterations N          mutation-loop iterations (default: %"
            PRIu64 ")\n"
            "  --seed N                deterministic mutation seed\n"
            "  --max-input-bytes N     per-input byte ceiling\n"
            "  --time-budget SEC       wall-clock budget for the run\n"
            "  --per-input-timeout SEC input watchdog\n"
            "  --keep-going            continue after the first finding\n",
            argv[0], options.out_dir.c_str(), options.iterations);
        return 1;
    }
    options.target = argv[1];
    options.corpus_dir = argv[2];
    for (int i = 3; i < argc; ++i) {
        const std::string arg = argv[i];
        const auto value = [&]() -> const char* {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "missing value for %s\n", arg.c_str());
                std::exit(1);
            }
            return argv[++i];
        };
        if (arg == "--out") {
            options.out_dir = value();
        } else if (arg == "--iterations") {
            options.iterations = std::strtoull(value(), nullptr, 10);
        } else if (arg == "--seed") {
            options.seed = std::strtoull(value(), nullptr, 10);
        } else if (arg == "--max-input-bytes") {
            options.max_input_bytes = std::strtoull(value(), nullptr, 10);
        } else if (arg == "--time-budget") {
            options.wall_budget_seconds = std::strtod(value(), nullptr);
        } else if (arg == "--per-input-timeout") {
            options.per_input_timeout_seconds = std::strtod(value(), nullptr);
        } else if (arg == "--keep-going") {
            options.keep_going = true;
        } else if (arg == "--check") {
            // Reproducer mode for tests/fuzz/normalize_artifact.py: run the
            // corpus once with strict classification (no baseline learning).
            // Exit 2 = finding reproduces; exit 0 = does not.
            options.check = true;
            options.iterations = 0;
        } else {
            std::fprintf(stderr, "unknown option '%s'\n", arg.c_str());
            return 1;
        }
    }
    return run(options);
}
