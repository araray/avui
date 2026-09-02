// Command and process providers — file 06 §7.3 + Table 7.7 rows
// command / command-stream / system (AVUI-DAT-012…020).
//
// `command` (pull, merge replace): each run executes the declared argv on a
// bounded executor (never the UI-writer context, AVUI-DAT-013/RUN-040),
// output passes §7.4.1 sanitization + the declared Table 7.12 parser, and
// the record batch is delivered as one replace envelope. Overlap between
// scheduled runs follows Table 7.10 (skip default; queue depth ≤ 1;
// parallel requires an explicit max_parallel cap; kill terminates via the
// §7.3.2 grace sequence) with every policy decision counted.
//
// `command-stream` (push, merge append): a long-running process whose
// stdout streams through read batching (stage 1: 512 lines / 50 ms,
// Table 7.16) → §7.4.1 sanitize + parse → §7.5.1 bounded buffer → lane 2
// append envelopes.
//
// `system` (pull, merge replace): bounded snapshots for the Table 7.7 CPU,
// memory, process, filesystem, and network categories. The legacy Linux
// `loadavg`/`meminfo` views remain available for compatibility.
//
// Parameter slots (§7.3.3): argv elements may carry `{params.name}`
// placeholders; a bound value substitutes as EXACTLY ONE argv element and
// is never re-tokenized (AVUI-DAT-016); rebinding cancels the in-flight run
// through the §7.3.2 grace sequence and schedules an immediate rerun.
// Shell quoting is applied ONLY under an explicit `shell: true` declaration
// and flagged in diagnostics (§7.3.3 rule 2).
//
// ${secret:provider/path} references in argv/shell/cwd/env remain opaque in
// CommandSpec and resolve once per run through the injected SecretProvider on
// the bounded worker. Resolved values are added to that run's exact-value
// redaction set before stdout/stderr/parser data can cross back to lane 2
// (AVUI-CFG-019/020).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <string_view>
#include <vector>

#include <avui/data/buffers.hpp>
#include <avui/data/exec.hpp>
#include <avui/data/parsers.hpp>
#include <avui/data/provider.hpp>
#include <avui/data/redaction.hpp>
#include <avui/runtime/executor.hpp>
#include <avui/secrets/provider.hpp>

namespace avui::data {

// The execution declaration of §7.3.1/§7.3.2 plus the §7.4.1 parser
// declaration and the §7.3.6 sandbox-hook declaration.
struct CommandSpec {
    std::vector<std::string> argv;   // may contain {params.name} slots
    bool shell = false;              // trusted escape hatch (AVUI-CFG-001)
    std::string shell_command;

    std::string cwd;
    std::map<std::string, std::string> env;
    bool env_clear = false;

    std::uint64_t max_output = ExecSpec::kDefaultMaxOutput;
    StderrDisposition stderr_mode = StderrDisposition::Capture;
    std::vector<int> ok_exit_codes{0};
    int kill_signal = 15;             // SIGTERM
    std::int64_t kill_grace_ms = 2000; // TERM → grace → KILL (AVUI-DAT-014)

    ParserSpec parser;               // default: raw
    std::string encoding = "utf-8";  // native core currently supports UTF-8
    std::string errors = "replace";  // strict | replace | ignore
    std::uint16_t tab_width = 8;      // 0 aliases one cell; maximum 255
    std::uint64_t max_parse_bytes = kDefaultMaxParseBytes;
    std::string sandbox_hook;        // optional (§7.3.6); must be registered
    RedactionPolicy redaction;       // AVUI-DAT-040

    // parallel overlap cap (Table 7.10): declaration required.
    std::optional<std::uint32_t> max_parallel;
};

// The execution seam: production runs run_process on a bounded
// ThreadExecutor; tests inject a synchronous fake to stay under
// VirtualClock. Invoked on the executor worker thread.
using ExecFn = std::function<ExecResult(const ExecSpec&,
                                        std::shared_ptr<ProcessCancellation>,
                                        const OutputChunkSink&)>;

// Startup-warning sink for `shell: true` declarations (AVUI-CFG-002's
// warning half; the validation-time rejection is the M4 loader's).
using ShellWarningSink = std::function<void(std::string provider_id)>;

// Overlap accounting of Table 7.10 (AVUI-DAT-019: every policy decision
// MUST be counted).
struct OverlapCounters {
    std::uint64_t skipped = 0;        // skip policy / over-cap parallel
    std::uint64_t queued = 0;         // queue policy: run queued
    std::uint64_t collapsed = 0;      // queue policy: second arrival collapsed
    std::uint64_t killed_overlap = 0; // kill policy terminations
    std::uint64_t rebinding_cancels = 0; // §7.3.3 rebind cancellations
    std::uint32_t parallel_active = 0;   // gauge
    std::uint64_t executor_rejected = 0; // bounded-executor submission skips
    std::uint64_t queue_rejected = 0; // completion rejected by lane 2
    std::uint64_t timed_out = 0;      // provider deadline recovery
    std::uint64_t late_discarded = 0; // cancelled/timed-out completions

    nlohmann::json to_json() const;
};

// --- command (pull) ---

class CommandProvider final : public Provider {
  public:
    // `executor` nullptr → the shared default process executor
    // (min(32, 2×CPUs) pool, AVUI-RUN-040). `fn` empty → run_process.
    CommandProvider(ProviderConfig config, CommandSpec spec,
                    std::shared_ptr<ThreadExecutor> executor = nullptr,
                    ExecFn fn = {},
                    SandboxHookRegistry* sandbox_hooks = nullptr,
                    ShellWarningSink shell_warning = {},
                    std::shared_ptr<secrets::SecretProvider> secrets = nullptr);

    const CommandSpec& command_spec() const { return spec_; }
    OverlapCounters overlap_counters() const;

    bool supports_manual_refresh() const override { return true; }
    ProviderRefreshResult request_refresh() override;

    // Parameter slots (§7.3.3). set_param declares/updates a slot; when a
    // run is in flight it is cancelled (grace sequence) and an immediate
    // rerun is scheduled with the updated argv (AVUI-DAT-016 rule 3).
    void set_param(std::string name, std::string value);
    const std::map<std::string, std::string>& params() const { return params_; }

  protected:
    void on_start() override;
    void on_stop() override;
    // Execution is async on the bounded executor; the provider drives its
    // own scheduler timers (the base poll engine is synchronous).
    bool self_scheduled() const override { return true; }

  private:
    struct RunState {
        std::shared_ptr<ProcessCancellation> cancel;
        Scheduler::TimerId timeout_timer = 0;
    };

    ProviderRefreshResult run_due();
    bool start_run();
    void on_run_timeout(std::uint64_t run_id);
    void schedule_after_run(bool ok);
    // interval_from: start (Table 7.9): the next due time is measured from
    // THIS run's start, so the periodic timer is re-armed at each firing and
    // the §7.3.5 overlap policies govern a firing that arrives while a run
    // is still in flight. No-op for from-completion scheduling.
    void arm_periodic_from_start();
    void on_run_complete(std::uint64_t run_id, PollResult result,
                         bool cancelled);
    CommandSpec spec_;
    std::shared_ptr<ThreadExecutor> executor_;
    ExecFn fn_;
    SandboxHookRegistry* sandbox_hooks_; // non-owning
    std::shared_ptr<secrets::SecretProvider> secrets_;
    std::map<std::string, std::string> params_;

    OverlapCounters overlap_;
    std::shared_ptr<std::atomic<std::uint64_t>> queue_rejected_;
    std::uint32_t in_flight_ = 0;
    bool queued_run_ = false;
    std::uint64_t next_run_id_ = 1;
    std::map<std::uint64_t, RunState> runs_;
};

// --- command-stream (push) ---

// Staging state shared by the provider (UI thread) and executor workers.
// A generation-scoped run state owns cancellation and accounting; old workers
// therefore cannot cancel or complete a restarted stream.
struct StreamShared {
    explicit StreamShared(std::size_t capacity, EvictionPolicy eviction)
        : buffer(capacity, eviction) {}

    RecordBuffer buffer; // §7.5.1 stage 2 (mutex-guarded)
    std::mutex mutex;
    std::condition_variable cv; // block-policy backpressure wait
    std::atomic<bool> streaming{false};
};

struct CommandStreamCounters {
    std::uint64_t batches = 0;
    std::uint64_t records = 0;
    std::uint64_t executor_rejected = 0;
    std::uint64_t queue_rejected = 0;
    std::uint64_t rebinding_cancels = 0;
    std::uint64_t timed_out = 0;
    std::uint64_t late_discarded = 0;
    std::uint32_t active = 0;

    nlohmann::json to_json() const;
};

class CommandStreamProvider final : public Provider {
  public:
    CommandStreamProvider(ProviderConfig config, CommandSpec spec,
                          std::shared_ptr<ThreadExecutor> executor = nullptr,
                          ExecFn fn = {},
                          std::size_t buffer_capacity =
                              RecordBuffer::kDefaultCapacity,
                          EvictionPolicy eviction = EvictionPolicy::DropOldest,
                          SandboxHookRegistry* sandbox_hooks = nullptr,
                          ShellWarningSink shell_warning = {},
                          std::shared_ptr<secrets::SecretProvider> secrets =
                              nullptr);

    const CommandSpec& command_spec() const { return spec_; }
    const RecordBuffer& buffer() const { return stream_->buffer; }
    RecordBuffer& buffer() { return stream_->buffer; }
    std::uint64_t batches() const;
    bool alive_and_streaming() const { return stream_->streaming.load(); }
    CommandStreamCounters stream_counters() const;

    // Long-lived command streams follow the same bounded, exact argv-slot
    // and immediate rebind semantics as snapshot command providers.
    void set_param(std::string name, std::string value);
    const std::map<std::string, std::string>& params() const { return params_; }

  protected:
    void on_start() override;
    void on_stop() override;
    bool self_scheduled() const override { return true; }

  private:
    struct RunState {
        std::uint64_t id = 0;
        std::shared_ptr<ProcessCancellation> cancel;
        Scheduler::TimerId timeout_timer = 0;
        std::atomic<bool> flush_posted{false};
        std::atomic<std::uint64_t> malformed_pending{0};
        std::atomic<std::uint64_t> skipped_pending{0};
        std::atomic<std::uint64_t> short_rows_pending{0};
        std::atomic<std::uint64_t> batches{0};
        std::atomic<std::uint64_t> records{0};
        std::atomic<bool> parser_failed{false};
    };

    void spawn();
    void on_records_batch(std::uint64_t run_id,
                          const std::shared_ptr<RunState>& run);
    void on_stream_failure(std::uint64_t run_id, PollResult failure);
    void on_stream_end(std::uint64_t run_id, ExecResult result);
    void on_stream_timeout(std::uint64_t run_id);
    void clear_staging_buffer();
    void retire_stream_run(const std::shared_ptr<RunState>& run);
    void schedule_spawn(std::int64_t delay_ms);
    void schedule_restart();

    CommandSpec spec_;
    std::shared_ptr<ThreadExecutor> executor_;
    ExecFn fn_;
    SandboxHookRegistry* sandbox_hooks_; // non-owning
    std::shared_ptr<secrets::SecretProvider> secrets_;
    std::map<std::string, std::string> params_;
    std::shared_ptr<StreamShared> stream_;
    Redactor redactor_;
    CommandStreamCounters stream_counters_;
    std::shared_ptr<std::atomic<std::uint64_t>> stream_queue_rejected_;
    std::shared_ptr<RunState> active_run_;
    bool rebind_pending_ = false;
    std::uint64_t next_stream_run_id_ = 1;
};

// --- system (pull; bounded native snapshots) ---

enum class SystemMetric : std::uint8_t {
    LoadAverage,
    MemoryInfo,
    Cpu,
    Memory,
    Process,
    Filesystem,
    Network,
};

const char* to_string(SystemMetric metric);
bool system_metric_from_string(std::string_view value, SystemMetric& out);

struct SystemSpec {
    SystemMetric metric = SystemMetric::Cpu;
    // Valid only for Filesystem. Empty selects the current platform root.
    std::string path;
};

class SystemProvider final : public Provider {
  public:
    SystemProvider(ProviderConfig config, SystemSpec spec = {});
    // Compatibility/config bridge for stable serialized metric names.
    SystemProvider(ProviderConfig config, std::string metric);
    PollResult poll() override;
    const SystemSpec& system_spec() const { return spec_; }
    const std::string& metric() const { return metric_name_; }

  private:
    SystemSpec spec_;
    std::string metric_name_;
};

} // namespace avui::data
