// Command/command-stream/system provider implementation — file 06 §7.3,
// Table 7.7 (AVUI-DAT-012…020).
#include <avui/data/command.hpp>

#include <algorithm>
#include <chrono>
#include <csignal>
#include <iterator>
#include <limits>
#include <utility>

#include <avui/text/utf8.hpp>

#include "i18n_messages.hpp"

namespace avui::data {

nlohmann::json OverlapCounters::to_json() const {
    return nlohmann::json{{"skipped", skipped},
                          {"queued", queued},
                          {"collapsed", collapsed},
                          {"killed_overlap", killed_overlap},
                          {"rebinding_cancels", rebinding_cancels},
                          {"parallel_active", parallel_active},
                          {"executor_rejected", executor_rejected},
                          {"queue_rejected", queue_rejected},
                          {"timed_out", timed_out},
                          {"late_discarded", late_discarded}};
}

nlohmann::json CommandStreamCounters::to_json() const {
    return {{"batches", batches},
            {"records", records},
            {"executor_rejected", executor_rejected},
            {"queue_rejected", queue_rejected},
            {"rebinding_cancels", rebinding_cancels},
            {"timed_out", timed_out},
            {"late_discarded", late_discarded},
            {"active", active}};
}

namespace {

// The shared default process executor (AVUI-RUN-040): one bounded pool per
// process, min(32, 2×CPUs) workers, bounded submission queue.
std::shared_ptr<ThreadExecutor> default_process_executor() {
    static std::weak_ptr<ThreadExecutor> weak;
    std::shared_ptr<ThreadExecutor> shared = weak.lock();
    if (!shared) {
        shared = std::make_shared<ThreadExecutor>();
        weak = shared;
    }
    return shared;
}

bool valid_exec_text(std::string_view value) {
    return value.find('\0') == std::string_view::npos &&
           text::is_valid_utf8(value);
}

constexpr std::size_t kMaxCommandParams = 256;
constexpr std::size_t kMaxCommandParameterNameBytes = 256;
constexpr std::size_t kMaxCommandParameterValueBytes = 1024 * 1024;
constexpr std::size_t kMaxCommandParameterTotalBytes = 16 * 1024 * 1024;

std::string command_parameter_update_error(
    const std::map<std::string, std::string>& params, std::string_view name,
    std::string_view value) {
    if (name.empty() || !valid_exec_text(name)) {
        return "parameter name must be non-empty valid UTF-8 without NUL";
    }
    if (name.size() > kMaxCommandParameterNameBytes) {
        return "parameter name exceeds the 256-byte bound";
    }
    if (!valid_exec_text(value)) {
        return "parameter value must be valid UTF-8 without NUL";
    }
    if (value.size() > kMaxCommandParameterValueBytes) {
        return "parameter value exceeds the 1 MiB bound";
    }
    if (params.find(std::string(name)) == params.end() &&
        params.size() >= kMaxCommandParams) {
        return "parameters exceed the 256-entry bound";
    }
    std::size_t total = name.size() + value.size();
    for (const auto& [existing_name, existing_value] : params) {
        if (existing_name == name) {
            continue;
        }
        const std::size_t size = existing_name.size() + existing_value.size();
        if (size > kMaxCommandParameterTotalBytes - total) {
            return "parameters exceed the 16 MiB aggregate bound";
        }
        total += size;
    }
    return {};
}

bool valid_sandbox_hook_name(std::string_view value) {
    if (value.empty() || value.front() < 'a' || value.front() > 'z') {
        return false;
    }
    bool previous_hyphen = false;
    for (const char c : value) {
        const bool lower = c >= 'a' && c <= 'z';
        const bool digit = c >= '0' && c <= '9';
        if (!lower && !digit && c != '-') {
            return false;
        }
        if (c == '-' && previous_hyphen) {
            return false;
        }
        previous_hyphen = c == '-';
    }
    return !previous_hyphen;
}

bool valid_kill_signal(int signal_number) {
    if (signal_number <= 0) {
        return false;
    }
#if !defined(_WIN32) && defined(NSIG)
    return signal_number < NSIG;
#else
    return signal_number <= 255;
#endif
}

std::string command_declaration_error(const CommandSpec& spec) {
    if (spec.shell) {
        if (spec.shell_command.empty() || !spec.argv.empty()) {
            return "shell execution requires shell_command and forbids argv";
        }
        if (!valid_exec_text(spec.shell_command)) {
            return "shell_command must be valid UTF-8 without NUL";
        }
    } else {
        if (spec.argv.empty() || spec.argv.front().empty() ||
            !spec.shell_command.empty()) {
            return "non-shell execution requires non-empty argv and forbids "
                   "shell_command";
        }
        if (std::any_of(spec.argv.begin(), spec.argv.end(),
                        [](const std::string& value) {
                            return !valid_exec_text(value);
                        })) {
            return "argv must contain valid UTF-8 text without NUL";
        }
    }
    if (!valid_exec_text(spec.cwd)) {
        return "cwd must be valid UTF-8 without NUL";
    }
    for (const auto& [name, value] : spec.env) {
        if (name.empty() || name.find('=') != std::string::npos ||
            !valid_exec_text(name)) {
            return "environment names must be non-empty valid UTF-8 without "
                   "'=' or NUL";
        }
        if (!valid_exec_text(value)) {
            return "environment values must be valid UTF-8 without NUL";
        }
    }
    if (spec.max_output == 0 ||
        spec.max_output > static_cast<std::uint64_t>(
                              std::numeric_limits<std::int64_t>::max())) {
        return "max_output must be in range 1..INT64_MAX";
    }
    switch (spec.stderr_mode) {
    case StderrDisposition::Capture:
    case StderrDisposition::Log:
    case StderrDisposition::Merge:
    case StderrDisposition::Ignore: break;
    default: return "stderr disposition is invalid";
    }
    if (spec.ok_exit_codes.empty()) {
        return "ok_exit_codes must not be empty";
    }
    for (auto it = spec.ok_exit_codes.begin(); it != spec.ok_exit_codes.end();
         ++it) {
        if (std::find(std::next(it), spec.ok_exit_codes.end(), *it) !=
            spec.ok_exit_codes.end()) {
            return "ok_exit_codes must be unique";
        }
    }
    if (!valid_kill_signal(spec.kill_signal)) {
        return "kill_signal must be a valid signal number";
    }
    if (spec.kill_grace_ms < 0) {
        return "kill_grace_ms must be non-negative";
    }
    if (spec.max_parallel.has_value() && *spec.max_parallel == 0) {
        return "max_parallel must be positive when declared";
    }
    if (!spec.sandbox_hook.empty() &&
        !valid_sandbox_hook_name(spec.sandbox_hook)) {
        return "sandbox_hook must be a stable lowercase name";
    }
    if (spec.encoding != "utf-8" && spec.encoding != "utf8") {
        return "encoding must be utf-8 in the native core";
    }
    if (spec.errors != "strict" && spec.errors != "replace" &&
        spec.errors != "ignore") {
        return "errors must be strict, replace, or ignore";
    }
    if (spec.tab_width > kMaxParserTabWidth) {
        return "tab_width must be in range 0..255";
    }
    if (spec.max_parse_bytes == 0 ||
        spec.max_parse_bytes > kMaxParseBytes) {
        return "max_parse_bytes must be in range 1.." +
               std::to_string(kMaxParseBytes);
    }
    return {};
}

std::string safe_diagnostic_text(std::string_view bytes,
                                 std::uint16_t tab_width = 8) {
    std::string decoded;
    std::string pending;
    std::string error;
    (void)decode_utf8(bytes, "replace", pending, true, decoded, error);
    return sanitize_for_parsing(
        decoded, ParserSpec{},
        static_cast<std::uint8_t>(tab_width == 0 ? 1 : tab_width));
}

bool append_bounded(std::string_view value, std::size_t limit,
                    std::string& output) {
    if (value.size() > limit || output.size() > limit - value.size()) {
        return false;
    }
    output.append(value.data(), value.size());
    return true;
}

// Resolve only expressions present in the original declaration. Parameter
// and secret values are appended, never rescanned, so interpolation remains
// non-recursive (AVUI-CFG-019). Shell quoting is used only by the explicit
// shell escape hatch.
bool resolve_template_text(
    std::string_view element,
    const std::map<std::string, std::string>& params, bool shell_quote,
    secrets::SecretResolver& secret_resolver, std::string& out,
    std::string& error, secrets::SecretError& secret_error,
    bool& param_error, bool& quoted_substitution) {
    out.clear();
    secret_error = secrets::SecretError::None;
    param_error = false;
    std::size_t pos = 0;
    for (;;) {
        const std::size_t param_open = element.find("{params.", pos);
        const std::size_t secret_open = element.find("${secret:", pos);
        const bool has_param = param_open != std::string_view::npos;
        const bool has_secret = secret_open != std::string_view::npos;
        if (!has_param && !has_secret) {
            if (!append_bounded(element.substr(pos),
                                secret_resolver.limits().max_output_bytes,
                                out)) {
                error = l10n::translate("data.command.template_bound");
                return false;
            }
            return true;
        }
        const bool next_is_param =
            has_param && (!has_secret || param_open < secret_open);
        const std::size_t open = next_is_param ? param_open : secret_open;
        if (!append_bounded(element.substr(pos, open - pos),
                            secret_resolver.limits().max_output_bytes, out)) {
            error = l10n::translate("data.command.template_bound");
            return false;
        }
        const std::size_t close = element.find('}', open);
        if (close == std::string::npos) {
            error = next_is_param
                        ? l10n::translate("data.command.param_slot_unterminated")
                        : l10n::translate("data.command.secret_slot_unterminated");
            if (!next_is_param) {
                secret_error = secrets::SecretError::InvalidReference;
            } else {
                param_error = true;
            }
            return false;
        }
        std::string value;
        if (next_is_param) {
            const std::string name(element.substr(open + 8,
                                                  close - open - 8));
            const auto it = params.find(name);
            if (it == params.end()) {
                param_error = true;
                error = l10n::translate(
                    "data.command.param_missing",
                    {{"name", i18n::Argument::text("'" + name + "'")}});
                return false;
            }
            value = it->second;
        } else {
            const std::string_view payload =
                element.substr(open + 9, close - open - 9);
            const std::size_t slash = payload.find('/');
            secrets::SecretResolutionError resolution_error;
            if (slash == std::string_view::npos || slash == 0 ||
                slash + 1 >= payload.size() ||
                !secret_resolver.resolve_reference(
                    payload.substr(0, slash), payload.substr(slash + 1),
                    value, resolution_error)) {
                if (resolution_error.kind == secrets::SecretError::None) {
                    resolution_error.kind =
                        secrets::SecretError::InvalidReference;
                }
                error = secrets::resolution_error_message(resolution_error);
                secret_error = resolution_error.kind;
                return false;
            }
        }
        if (shell_quote) {
            value = shlex_quote(value);
            quoted_substitution = true;
        }
        if (!append_bounded(value, secret_resolver.limits().max_output_bytes,
                            out)) {
            error = l10n::translate("data.command.template_bound");
            return false;
        }
        pos = close + 1;
    }
}

// Resolve a CommandSpec (with {params.name} slots) into an ExecSpec.
// False + `error` when a declared slot has no value (AVUI-DAT-016: never an
// implicit empty-string substitution).
bool resolve_exec_spec(const CommandSpec& spec,
                       const std::map<std::string, std::string>& params,
                       std::int64_t timeout_ms,
                       const std::shared_ptr<secrets::SecretProvider>&
                           secret_provider,
                       ExecSpec& out, RedactionPolicy& redaction,
                       std::string& error,
                       secrets::SecretError& secret_error,
                       bool& param_error) {
    out = ExecSpec{};
    redaction = spec.redaction;
    secret_error = secrets::SecretError::None;
    param_error = false;
    out.shell = spec.shell;
    out.env_clear = spec.env_clear;
    out.max_output = spec.max_output;
    out.stderr_mode = spec.stderr_mode;
    out.ok_exit_codes = spec.ok_exit_codes;
    out.timeout_ms = timeout_ms;
    out.kill_signal = spec.kill_signal;
    out.kill_grace_ms = spec.kill_grace_ms;

    secrets::SecretResolver resolver(secret_provider);
    bool quoted_substitution = false;
    static const std::map<std::string, std::string> kNoParams;
    if (!resolve_template_text(spec.cwd, kNoParams, false, resolver, out.cwd,
                               error, secret_error, param_error,
                               quoted_substitution)) {
        redaction.secret_values.insert(redaction.secret_values.end(),
                                        resolver.resolved_values().begin(),
                                        resolver.resolved_values().end());
        return false;
    }
    for (const auto& [name, value] : spec.env) {
        std::string resolved;
        if (!resolve_template_text(value, kNoParams, false, resolver, resolved,
                                   error, secret_error,
                                   param_error, quoted_substitution)) {
            redaction.secret_values.insert(
                redaction.secret_values.end(),
                resolver.resolved_values().begin(),
                resolver.resolved_values().end());
            return false;
        }
        out.env.emplace(name, std::move(resolved));
    }

    if (spec.shell) {
        // The trusted escape hatch: bound values are shlex-quoted into the
        // command line and the result is flagged in diagnostics (§7.3.3
        // rule 2).
        if (!resolve_template_text(spec.shell_command, params, true, resolver,
                                   out.shell_command, error, secret_error,
                                   param_error, quoted_substitution)) {
            redaction.secret_values.insert(
                redaction.secret_values.end(),
                resolver.resolved_values().begin(),
                resolver.resolved_values().end());
            return false;
        }
        out.shell_quoted = quoted_substitution;
        redaction.secret_values.insert(redaction.secret_values.end(),
                                        resolver.resolved_values().begin(),
                                        resolver.resolved_values().end());
        return true;
    }
    out.argv.reserve(spec.argv.size());
    for (const std::string& element : spec.argv) {
        std::string resolved;
        if (!resolve_template_text(element, params, false, resolver, resolved,
                                   error, secret_error,
                                   param_error, quoted_substitution)) {
            redaction.secret_values.insert(
                redaction.secret_values.end(),
                resolver.resolved_values().begin(),
                resolver.resolved_values().end());
            return false;
        }
        out.argv.push_back(std::move(resolved));
    }
    redaction.secret_values.insert(redaction.secret_values.end(),
                                    resolver.resolved_values().begin(),
                                    resolver.resolved_values().end());
    return true;
}

} // namespace

// --- CommandProvider ---

CommandProvider::CommandProvider(ProviderConfig config, CommandSpec spec,
                                 std::shared_ptr<ThreadExecutor> executor,
                                 ExecFn fn,
                                 SandboxHookRegistry* sandbox_hooks,
                                 ShellWarningSink shell_warning,
                                 std::shared_ptr<secrets::SecretProvider>
                                     secrets)
    : Provider(std::move(config)),
      spec_(std::move(spec)),
      executor_(std::move(executor)),
      fn_(std::move(fn)),
      sandbox_hooks_(sandbox_hooks),
      secrets_(std::move(secrets)),
      queue_rejected_(std::make_shared<std::atomic<std::uint64_t>>(0)) {
    const auto reject = [this](const std::string& what) {
        throw ProviderError("CREATED", "configure (" + what + ")", id());
    };
    if (const std::string declaration_error =
            command_declaration_error(spec_);
        !declaration_error.empty()) {
        reject(declaration_error);
    }
    if (!spec_.sandbox_hook.empty() &&
        (sandbox_hooks_ == nullptr ||
         !sandbox_hooks_->has(spec_.sandbox_hook))) {
        // Declaration validation (AVUI-DAT-020): the hook must be
        // registered; unknown hook names are rejected at configure time.
        reject("sandbox hook '" + spec_.sandbox_hook + "' is not registered");
    }
    if (this->config().overlap == OverlapPolicy::Parallel &&
        !spec_.max_parallel.has_value()) {
        // Table 7.10: parallel REQUIRES an explicit cap declaration.
        reject("overlap parallel requires an explicit max_parallel cap");
    }
    if (spec_.shell && shell_warning) {
        // AVUI-CFG-002 warning half: a shell: true declaration produces a
        // startup warning naming the provider. (Validation-time rejection
        // under --no-shell / non-owner-writable documents is M4 loader
        // scope.)
        shell_warning(id());
    }
    mutable_config().mode = ProviderMode::Pull;
    mutable_config().coalesce = CoalesceMode::LatestValue;
    mutable_config().default_merge = "replace";
    if (!executor_) {
        executor_ = default_process_executor();
    }
    if (!fn_) {
        fn_ = [](const ExecSpec& s, std::shared_ptr<ProcessCancellation> c,
                 const OutputChunkSink& sink) {
            return run_process(s, std::move(c), sink, {});
        };
    }
    // Declaration-time validation of the parser spec (AVUI-DAT-021).
    (void)RecordParser::create(spec_.parser);
}

OverlapCounters CommandProvider::overlap_counters() const {
    OverlapCounters counters = overlap_;
    counters.queue_rejected = queue_rejected_->load();
    return counters;
}

void CommandProvider::set_param(std::string name, std::string value) {
    if (const std::string error =
            command_parameter_update_error(params_, name, value);
        !error.empty()) {
        throw ProviderError(to_string(state()), "set parameter (" + error + ")",
                            id());
    }
    params_.insert_or_assign(std::move(name), std::move(value));
    if (!ctx()) {
        return; // not started: the next run picks the value up
    }
    // §7.3.3 rule 3: rebinding cancels any in-flight run through the
    // provider scope's cancellation (the §7.3.2 grace sequence) and
    // schedules an immediate rerun with the updated argv.
    if (in_flight_ > 0) {
        ++overlap_.rebinding_cancels;
        for (auto& [run_id, run] : runs_) {
            (void)run_id;
            run.cancel->request();
        }
    }
    Scheduler::TimerId& slot = poll_timer_slot();
    if (slot != 0) {
        scheduler().cancel(slot);
    }
    std::weak_ptr<bool> alive = alive_token();
    slot = scheduler().call_later(
        0,
        [this, alive = std::move(alive)] {
            auto keep = alive.lock();
            if (!keep || !*keep) {
                return;
            }
            // The cancelled runs are doomed; start immediately regardless of
            // the overlap policy (rebind semantics override it, AVUI-DAT-016).
            if (state() == ProviderState::READY ||
                state() == ProviderState::STALE ||
                state() == ProviderState::DEGRADED) {
                (void)start_run();
            }
        },
        lifecycle_scope());
}

void CommandProvider::on_start() {
    // Table 7.9: run_on_start runs immediately at READY, independent of
    // initial_delay; a one-shot provider (no interval) runs at most once.
    const std::int64_t delay =
        config().run_on_start ? 0 : config().initial_delay_ms;
    std::weak_ptr<bool> alive = alive_token();
    poll_timer_slot() = scheduler().call_later(
        delay, [this, alive = std::move(alive)] {
            if (auto keep = alive.lock(); keep && *keep) {
                (void)run_due();
            }
        }, lifecycle_scope());
}

ProviderRefreshResult CommandProvider::request_refresh() {
    if (state() != ProviderState::READY && state() != ProviderState::STALE &&
        state() != ProviderState::DEGRADED && state() != ProviderState::FAILED) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.refresh.invalid_state",
            {{"provider", i18n::Argument::text("'" + id() + "'")},
             {"state", i18n::Argument::text(to_string(state()))}}));
    }
    Scheduler::TimerId& slot = poll_timer_slot();
    if (slot != 0) {
        scheduler().cancel(slot);
        slot = 0;
    }
    return run_due();
}

void CommandProvider::on_stop() {
    // Cancellation, not failure (AVUI-RUN-036): in-flight trees get the
    // §7.3.2 grace sequence via the cancellation token.
    for (auto& [run_id, run] : runs_) {
        (void)run_id;
        run.cancel->request();
        if (run.timeout_timer != 0) {
            scheduler().cancel(run.timeout_timer);
        }
    }
    overlap_.late_discarded += runs_.size();
    runs_.clear();
    in_flight_ = 0;
    queued_run_ = false;
    overlap_.parallel_active = 0;
}

ProviderRefreshResult CommandProvider::run_due() {
    poll_timer_slot() = 0;
    if (state() == ProviderState::FAILED) {
        // A firing under FAILED IS the slow-probe attempt (Table 7.3).
        note_probe_entered();
    }
    if (state() != ProviderState::READY && state() != ProviderState::STALE &&
        state() != ProviderState::DEGRADED) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.refresh.not_refreshable",
            {{"provider", i18n::Argument::text("'" + id() + "'")}}));
    }
    arm_periodic_from_start();
    if (in_flight_ > 0) {
        // The overlap policy of Table 7.10 (AVUI-DAT-019); every decision
        // is counted.
        switch (config().overlap) {
        case OverlapPolicy::Skip:
            ++overlap_.skipped;
            return ProviderRefreshResult::skipped(l10n::translate(
                "data.provider.refresh.skipped_overlap",
                {{"provider", i18n::Argument::text("'" + id() + "'")}}));
        case OverlapPolicy::Queue:
            if (queued_run_) {
                ++overlap_.collapsed; // depth at most one
            } else {
                queued_run_ = true;
                ++overlap_.queued;
            }
            return ProviderRefreshResult::accepted(l10n::translate(
                "data.provider.refresh.queued_overlap",
                {{"provider", i18n::Argument::text("'" + id() + "'")}}));
        case OverlapPolicy::Parallel:
            if (in_flight_ >= *spec_.max_parallel) {
                ++overlap_.skipped; // over-cap arrivals are treated as skip
                return ProviderRefreshResult::skipped(l10n::translate(
                    "data.provider.refresh.skipped_parallel_cap",
                    {{"provider", i18n::Argument::text("'" + id() + "'")}}));
            }
            break;
        case OverlapPolicy::Kill:
            for (auto& [run_id, run] : runs_) {
                (void)run_id;
                run.cancel->request();
                ++overlap_.killed_overlap;
            }
            break;
        }
    }
    return start_run()
               ? ProviderRefreshResult::accepted(l10n::translate(
                     "data.provider.refresh.accepted",
                     {{"provider", i18n::Argument::text("'" + id() + "'")}}))
               : ProviderRefreshResult::failed(l10n::translate(
                     "data.provider.refresh.rejected_executor",
                     {{"provider", i18n::Argument::text("'" + id() + "'")}}));
}

bool CommandProvider::start_run() {
    const std::uint64_t run_id = next_run_id_++;
    RunState run{std::make_shared<ProcessCancellation>(), 0};
    auto cancel = run.cancel;
    runs_.emplace(run_id, std::move(run));
    ++in_flight_;
    overlap_.parallel_active = in_flight_;

    // Secret lookup, sandbox wrapping, process supervision, parsing, and
    // redaction all run on the bounded worker. No provider integration can
    // block the UI-writer context (AVUI-RUN-040).
    const CommandSpec declaration = spec_;
    const auto params = params_;
    const std::int64_t timeout_ms = config().timeout_ms;
    const auto secret_provider = secrets_;
    const std::string sandbox_hook = spec_.sandbox_hook;
    SandboxHookRegistry::WrapFn sandbox;
    if (!sandbox_hook.empty() && sandbox_hooks_ != nullptr) {
        sandbox = sandbox_hooks_->lookup(sandbox_hook);
    }
    std::weak_ptr<bool> alive = alive_token();
    Queue* queue = ctx()->queue;
    ExecFn fn = fn_;
    const std::shared_ptr<std::atomic<std::uint64_t>> queue_rejected =
        queue_rejected_;

    const bool submitted = executor_->try_submit(
        [declaration, params, timeout_ms, secret_provider, sandbox,
         sandbox_hook, cancel, fn = std::move(fn), queue, queue_rejected,
         alive = std::move(alive), this, run_id]() mutable {
            auto complete = [queue, queue_rejected, alive, this,
                             run_id](PollResult out, bool cancelled) {
                const PostResult posted = queue->post(Message{
                    [alive, this, run_id, out = std::move(out),
                     cancelled]() mutable {
                        auto keep = alive.lock();
                        if (!keep || !*keep) {
                            return;
                        }
                        on_run_complete(run_id, std::move(out), cancelled);
                    },
                    Lane::Provider, "", false, 0});
                if (posted == PostResult::Rejected) {
                    ++*queue_rejected;
                }
            };
            if (cancel->requested()) {
                complete({}, true);
                return;
            }

            ExecSpec exec;
            RedactionPolicy redaction;
            std::string error;
            secrets::SecretError secret_error = secrets::SecretError::None;
            bool param_error = false;
            if (!resolve_exec_spec(declaration, params, timeout_ms,
                                   secret_provider, exec, redaction, error,
                                   secret_error, param_error)) {
                const Redactor redactor(redaction);
                PollResult failure =
                    PollResult::failure(redactor.redact_text(error));
                if (secret_error != secrets::SecretError::None) {
                    failure.metadata["secret_error"] =
                        secrets::to_string(secret_error);
                } else if (param_error) {
                    failure.metadata["param_error"] = true;
                } else {
                    failure.metadata["template_error"] = true;
                }
                complete(std::move(failure), false);
                return;
            }
            Redactor redactor(redaction);
            if (cancel->requested()) {
                complete({}, true);
                return;
            }
            if (sandbox) {
                std::string hook_error;
                bool wrapped = false;
                try {
                    wrapped = sandbox(exec, hook_error);
                } catch (...) {
                    hook_error = "sandbox hook failed: internal";
                }
                if (!wrapped) {
                    PollResult failure = PollResult::failure(
                        "spawn-failed (sandbox hook '" + sandbox_hook +
                        "'): " + redactor.redact_text(hook_error));
                    failure.metadata["sandbox_hook"] = sandbox_hook;
                    complete(std::move(failure), false);
                    return;
                }
            }

            ExecResult result;
            try {
                result = fn(exec, cancel, {});
            } catch (...) {
                result.outcome = ExecOutcome::SpawnFailed;
                result.error = "process execution callback failed: internal";
            }
            result.stderr_head = safe_diagnostic_text(
                redactor.redact_text(result.stderr_head),
                declaration.tab_width);
            result.error = safe_diagnostic_text(
                redactor.redact_text(result.error), declaration.tab_width);
            // §7.4.1: declared decode policy → sanitize → parse
            // (AVUI-DAT-021/023). Invalid UTF-8 under strict policy is a
            // run-level data failure; replacement/ignore remain total.
            const std::string redacted_bytes =
                redactor.redact_explicit_values(result.stdout_bytes);
            result.stdout_bytes.clear();
            ParserPipeline pipeline(
                declaration.parser, declaration.encoding,
                declaration.errors, declaration.tab_width,
                declaration.max_parse_bytes);
            pipeline.feed_bytes(redacted_bytes);
            ParseOutcome parsed = pipeline.finish();

            PollResult out;
            out.duration_ms = result.duration_ms;
            out.malformed = parsed.malformed;
            out.metadata["records"] = parsed.records.size();
            if (parsed.skipped > 0) {
                out.metadata["skipped"] = parsed.skipped;
            }
            if (exec.shell) {
                out.metadata["shell"] = true; // the escape hatch is flagged
                if (exec.shell_quoted) {
                    out.metadata["shell_quoted"] = true; // §7.3.3 rule 2
                }
            }
            if (!sandbox_hook.empty()) {
                out.metadata["sandbox_hook"] = sandbox_hook; // AVUI-DAT-020
            }
            if (result.outcome == ExecOutcome::Exited) {
                out.exit_code = result.exit_code;
            }
            const bool exited_ok =
                result.outcome == ExecOutcome::Exited &&
                std::find(exec.ok_exit_codes.begin(), exec.ok_exit_codes.end(),
                          result.exit_code) != exec.ok_exit_codes.end();
            if (exited_ok && !parsed.run_error) {
                out.ok = true;
                for (auto& record : parsed.records) {
                    redactor.redact_explicit_values(record);
                }
                out.value = std::move(parsed.records);
            } else {
                // Structured error record (DS:DATA-016): exit code/signal,
                // first 2 KiB of stderr (REDACTED before recording,
                // AVUI-DAT-040), duration; the provider address is attached
                // by the manager envelope.
                out.ok = false;
                out.metadata["outcome"] = to_string(result.outcome);
                if (result.term_signal != 0) {
                    out.metadata["signal"] = result.term_signal;
                }
                if (result.outcome == ExecOutcome::Truncated) {
                    out.metadata["truncated"] = true;
                }
                if (!result.stderr_head.empty()) {
                    out.metadata["stderr_head"] =
                        redactor.redact_text(result.stderr_head);
                }
                out.error = parsed.run_error
                                ? redactor.redact_text(parsed.error)
                                : redactor.redact_text(
                                      result.error.empty()
                                          ? std::string("exit ") +
                                                std::to_string(result.exit_code)
                                          : result.error);
            }
            complete(std::move(out),
                     result.outcome == ExecOutcome::Cancelled);
        });
    if (!submitted) {
        // Bounded-executor overflow (AVUI-RUN-040): skip + count, surface
        // as a run failure.
        ++overlap_.executor_rejected;
        runs_.erase(run_id);
        --in_flight_;
        overlap_.parallel_active = in_flight_;
        PollResult failure =
            PollResult::failure("executor submission queue full "
                                "(AVUI-RUN-040 bounded skip)");
        deliver(std::move(failure));
        schedule_after_run(false);
        return false;
    }
    std::weak_ptr<bool> timeout_alive = alive_token();
    runs_.at(run_id).timeout_timer = scheduler().call_later(
        config().timeout_ms,
        [this, timeout_alive = std::move(timeout_alive), run_id] {
            if (auto keep = timeout_alive.lock(); keep && *keep) {
                on_run_timeout(run_id);
            }
        }, lifecycle_scope());
    return true;
}

void CommandProvider::on_run_timeout(std::uint64_t run_id) {
    const auto found = runs_.find(run_id);
    if (found == runs_.end()) {
        return;
    }
    const bool already_cancelled = found->second.cancel->requested();
    found->second.cancel->request();
    found->second.timeout_timer = 0;
    runs_.erase(found);
    in_flight_ = static_cast<std::uint32_t>(runs_.size());
    overlap_.parallel_active = in_flight_;
    ++overlap_.late_discarded;

    if (already_cancelled) {
        return;
    }

    ++overlap_.timed_out;
    PollResult failure = PollResult::failure(
        "command timed out after " + std::to_string(config().timeout_ms) +
        " ms");
    failure.metadata["timeout"] = true;
    deliver(std::move(failure));
    schedule_after_run(false);
}

void CommandProvider::on_run_complete(std::uint64_t run_id, PollResult result,
                                      bool cancelled) {
    const auto found = runs_.find(run_id);
    if (found == runs_.end()) {
        return;
    }
    if (found->second.timeout_timer != 0) {
        scheduler().cancel(found->second.timeout_timer);
    }
    cancelled = cancelled || found->second.cancel->requested();
    runs_.erase(found);
    in_flight_ = static_cast<std::uint32_t>(runs_.size());
    overlap_.parallel_active = in_flight_;
    if (state() == ProviderState::STOPPING ||
        state() == ProviderState::STOPPED) {
        ++overlap_.late_discarded;
        return; // Table 7.3 cleanup: post-stop deliveries dropped
    }
    if (cancelled) {
        // Cancellation, not failure (AVUI-RUN-036 / Table 7.10 kill): no
        // failure accounting, last-good stays frozen; the successor run is
        // already scheduled by the policy path that cancelled this one.
        ++overlap_.late_discarded;
        return;
    }
    const bool ok = result.ok;
    deliver(std::move(result));
    schedule_after_run(ok);
}

void CommandProvider::arm_periodic_from_start() {
    if (!config().interval_from_start || !config().interval_ms.has_value()) {
        return; // from-completion: the next run is scheduled after this one
    }
    Scheduler::TimerId& slot = poll_timer_slot();
    if (slot != 0) {
        scheduler().cancel(slot);
    }
    std::weak_ptr<bool> alive = alive_token();
    slot = scheduler().call_later(
        jittered_interval_ms(), [this, alive = std::move(alive)] {
            if (auto keep = alive.lock(); keep && *keep) {
                (void)run_due();
            }
        }, lifecycle_scope());
}

void CommandProvider::schedule_after_run(bool ok) {
    // The queued-drain and backoff paths replace any armed periodic timer.
    const auto cancel_armed = [this] {
        Scheduler::TimerId& slot = poll_timer_slot();
        if (slot != 0) {
            scheduler().cancel(slot);
            slot = 0;
        }
    };
    if (queued_run_) {
        queued_run_ = false;
        cancel_armed();
        std::weak_ptr<bool> alive = alive_token();
        poll_timer_slot() = scheduler().call_later(
            0, [this, alive = std::move(alive)] {
                if (auto keep = alive.lock(); keep && *keep) {
                    (void)run_due();
                }
            }, lifecycle_scope());
        return;
    }
    if (!config().interval_ms.has_value() && state() != ProviderState::FAILED &&
        state() != ProviderState::DEGRADED) {
        return; // one-shot provider (§7.1.1)
    }
    std::int64_t delay;
    if (state() == ProviderState::FAILED) {
        delay = config().retry.cap_ms; // slow probe (AVUI-DAT-008)
        cancel_armed();
    } else if (!ok) {
        delay = backoff_delay_ms();
        cancel_armed();
    } else {
        if (config().interval_from_start) {
            return; // the periodic timer was armed at run start (Table 7.9)
        }
        // From-completion by default (Table 7.9, DS:DATA-014).
        delay = jittered_interval_ms();
    }
    std::weak_ptr<bool> alive = alive_token();
    poll_timer_slot() = scheduler().call_later(
        delay, [this, alive = std::move(alive)] {
            if (auto keep = alive.lock(); keep && *keep) {
                (void)run_due();
            }
        }, lifecycle_scope());
}

// --- CommandStreamProvider ---

namespace {

std::int64_t steady_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

} // namespace

CommandStreamProvider::CommandStreamProvider(
    ProviderConfig config, CommandSpec spec,
    std::shared_ptr<ThreadExecutor> executor, ExecFn fn,
    std::size_t buffer_capacity, EvictionPolicy eviction,
    SandboxHookRegistry* sandbox_hooks, ShellWarningSink shell_warning,
    std::shared_ptr<secrets::SecretProvider> secrets)
    : Provider(std::move(config)),
      spec_(std::move(spec)),
      executor_(std::move(executor)),
      fn_(std::move(fn)),
      sandbox_hooks_(sandbox_hooks),
      secrets_(std::move(secrets)),
      stream_(std::make_shared<StreamShared>(buffer_capacity, eviction)),
      redactor_(spec_.redaction),
      stream_queue_rejected_(
          std::make_shared<std::atomic<std::uint64_t>>(0)) {
    const auto reject = [this](const std::string& what) {
        throw ProviderError("CREATED", "configure (" + what + ")", id());
    };
    if (const std::string declaration_error =
            command_declaration_error(spec_);
        !declaration_error.empty()) {
        reject(declaration_error);
    }
    if (!spec_.sandbox_hook.empty() &&
        (sandbox_hooks_ == nullptr ||
         !sandbox_hooks_->has(spec_.sandbox_hook))) {
        reject("sandbox hook '" + spec_.sandbox_hook + "' is not registered");
    }
    if (spec_.shell && shell_warning) {
        shell_warning(id());
    }
    mutable_config().mode = ProviderMode::Push;
    // Record batches concatenate in the provider lane before saturation.
    // Explicit `none` remains available for embeddings that need envelope-
    // exact delivery; latest-value is unsafe for append batches.
    if (mutable_config().coalesce == CoalesceMode::LatestValue) {
        mutable_config().coalesce = CoalesceMode::AppendConcat;
    }
    mutable_config().default_merge = "append";
    if (!executor_) {
        executor_ = default_process_executor();
    }
    if (!fn_) {
        fn_ = [](const ExecSpec& s, std::shared_ptr<ProcessCancellation> c,
                 const OutputChunkSink& sink) {
            return run_process(s, std::move(c), sink, {});
        };
    }
    (void)RecordParser::create(spec_.parser); // declaration-time validation
}

void CommandStreamProvider::on_start() {
    spawn();
}

void CommandStreamProvider::on_stop() {
    // Cancellation, not failure (AVUI-RUN-036): grace sequence via the
    // cancellation token; wake a worker paused by block-policy backpressure.
    if (active_run_) {
        active_run_->cancel->request();
        if (active_run_->timeout_timer != 0) {
            scheduler().cancel(active_run_->timeout_timer);
        }
        retire_stream_run(active_run_);
        ++stream_counters_.late_discarded;
        active_run_.reset();
    }
    stream_counters_.active = 0;
    rebind_pending_ = false;
    clear_staging_buffer();
    stream_->cv.notify_all();
    stream_->streaming = false;
}

CommandStreamCounters CommandStreamProvider::stream_counters() const {
    CommandStreamCounters counters = stream_counters_;
    if (active_run_) {
        counters.batches += active_run_->batches.load();
        counters.records += active_run_->records.load();
    }
    counters.queue_rejected = stream_queue_rejected_->load();
    return counters;
}

std::uint64_t CommandStreamProvider::batches() const {
    return stream_counters().batches;
}

void CommandStreamProvider::set_param(std::string name, std::string value) {
    if (const std::string error =
            command_parameter_update_error(params_, name, value);
        !error.empty()) {
        throw ProviderError(to_string(state()), "set parameter (" + error + ")",
                            id());
    }
    params_.insert_or_assign(std::move(name), std::move(value));
    if (!ctx()) {
        return;
    }
    if (active_run_) {
        ++stream_counters_.rebinding_cancels;
        rebind_pending_ = true;
        active_run_->cancel->request();
        return;
    }
    schedule_spawn(0);
}

void CommandStreamProvider::retire_stream_run(
    const std::shared_ptr<RunState>& run) {
    stream_counters_.batches += run->batches.load();
    stream_counters_.records += run->records.load();
}

void CommandStreamProvider::clear_staging_buffer() {
    {
        std::lock_guard<std::mutex> lock(stream_->mutex);
        stream_->buffer.consume_oldest(stream_->buffer.size());
    }
    stream_->cv.notify_all();
}

void CommandStreamProvider::spawn() {
    if (active_run_) {
        return;
    }
    auto run = std::make_shared<RunState>();
    run->id = next_stream_run_id_++;
    run->cancel = std::make_shared<ProcessCancellation>();
    active_run_ = run;
    stream_counters_.active = 1;
    stream_->streaming = true;

    const CommandSpec declaration = spec_;
    const std::map<std::string, std::string> params = params_;
    const std::int64_t timeout_ms = config().timeout_ms;
    const auto secret_provider = secrets_;
    const std::string sandbox_hook = spec_.sandbox_hook;
    SandboxHookRegistry::WrapFn sandbox;
    if (!sandbox_hook.empty() && sandbox_hooks_ != nullptr) {
        sandbox = sandbox_hooks_->lookup(sandbox_hook);
    }
    const std::shared_ptr<StreamShared> shared = stream_;
    std::weak_ptr<bool> alive = alive_token();
    Queue* queue = ctx()->queue;
    ExecFn fn = fn_;
    const auto queue_rejected = stream_queue_rejected_;

    const bool submitted = executor_->try_submit(
        [declaration, params, timeout_ms, secret_provider, sandbox, sandbox_hook,
         shared, run, queue, queue_rejected, alive = std::move(alive), this,
         fn = std::move(fn)]() mutable {
            auto post_failure = [queue, queue_rejected, alive, this,
                                 run](PollResult failure) {
                const PostResult posted = queue->post(Message{
                    [alive, this, run,
                     failure = std::move(failure)]() mutable {
                        auto keep = alive.lock();
                        if (!keep || !*keep) {
                            return;
                        }
                        on_stream_failure(run->id, std::move(failure));
                    },
                    Lane::Provider, "", false, 0});
                if (posted == PostResult::Rejected) {
                    ++*queue_rejected;
                }
            };
            auto post_end = [queue, queue_rejected, alive, this,
                             run](ExecResult result) {
                const PostResult posted = queue->post(Message{
                    [alive, this, run,
                     result = std::move(result)]() mutable {
                        auto keep = alive.lock();
                        if (!keep || !*keep) {
                            return;
                        }
                        on_stream_end(run->id, std::move(result));
                    },
                    Lane::Provider, "", false, 0});
                if (posted == PostResult::Rejected) {
                    ++*queue_rejected;
                }
            };
            if (run->cancel->requested()) {
                ExecResult cancelled;
                cancelled.outcome = ExecOutcome::Cancelled;
                post_end(std::move(cancelled));
                return;
            }

            ExecSpec exec;
            RedactionPolicy redaction;
            std::string error;
            secrets::SecretError secret_error = secrets::SecretError::None;
            bool param_error = false;
            if (!resolve_exec_spec(declaration, params, timeout_ms,
                                   secret_provider, exec, redaction, error,
                                   secret_error, param_error)) {
                const Redactor redactor(redaction);
                PollResult failure =
                    PollResult::failure(redactor.redact_text(error));
                if (secret_error != secrets::SecretError::None) {
                    failure.metadata["secret_error"] =
                        secrets::to_string(secret_error);
                } else if (param_error) {
                    failure.metadata["param_error"] = true;
                } else {
                    failure.metadata["template_error"] = true;
                }
                post_failure(std::move(failure));
                return;
            }
            Redactor redactor(redaction);
            ExplicitValueStreamRedactor stream_redactor(redaction);
            if (run->cancel->requested()) {
                ExecResult cancelled;
                cancelled.outcome = ExecOutcome::Cancelled;
                post_end(std::move(cancelled));
                return;
            }
            if (sandbox) {
                std::string hook_error;
                bool wrapped = false;
                try {
                    wrapped = sandbox(exec, hook_error);
                } catch (...) {
                    hook_error = "sandbox hook failed: internal";
                }
                if (!wrapped) {
                    PollResult failure = PollResult::failure(
                        "spawn-failed (sandbox hook '" + sandbox_hook +
                        "'): " + redactor.redact_text(hook_error));
                    failure.metadata["sandbox_hook"] = sandbox_hook;
                    post_failure(std::move(failure));
                    return;
                }
            }
            ParserPipeline pipeline(
                declaration.parser, declaration.encoding,
                declaration.errors, declaration.tab_width,
                declaration.max_parse_bytes);
            // Stage-1 batching state (Table 7.16: 512 lines / 50 ms).
            std::uint64_t batch_lines = 0;
            std::int64_t batch_start = steady_ms();
            std::uint64_t counted_malformed = 0;
            std::uint64_t counted_skipped = 0;
            std::uint64_t counted_short_rows = 0;
            bool parse_failed = false;

            const auto ingest = [&](nlohmann::json& rec) {
                // The §7.5.1 bounded buffer; the block policy applies
                // backpressure to the SOURCE: the reader pauses (the pipe
                // fills and the child blocks in write) until the UI side
                // consumes or cancellation lands.
                std::unique_lock<std::mutex> lock(shared->mutex);
                while (!run->cancel->requested()) {
                    if (shared->buffer.ingest(rec) !=
                        IngestResult::WouldBlock) {
                        ++run->records;
                        return;
                    }
                    shared->cv.wait_for(lock, std::chrono::milliseconds(5));
                }
            };

            const auto post_flush = [&]() {
                bool expected = false;
                if (!run->flush_posted.compare_exchange_strong(expected,
                                                               true)) {
                    return; // one flush message outstanding at a time
                }
                const PostResult posted = queue->post(Message{
                    [alive, this, run]() mutable {
                        auto keep = alive.lock();
                        if (!keep || !*keep) {
                            run->flush_posted = false;
                            return;
                        }
                        run->flush_posted = false;
                        on_records_batch(run->id, run);
                    },
                    Lane::Provider, "", false, 0});
                if (posted == PostResult::Rejected) {
                    run->flush_posted = false;
                    ++*queue_rejected;
                }
            };

            OutputChunkSink sink =
                [&](std::string_view chunk) {
                    // §7.4.1 declared incremental decode → sanitize → parse,
                    // worker-side (AVUI-DAT-023).
                    if (parse_failed || run->cancel->requested()) {
                        return;
                    }
                    const std::string safe = stream_redactor.push(chunk);
                    pipeline.feed_bytes(safe);
                    std::vector<nlohmann::json> recs =
                        pipeline.take_records();
                    batch_lines += recs.size();
                    for (auto& rec : recs) {
                        redactor.redact_explicit_values(rec);
                        ingest(rec);
                    }
                    // Malformed counts are first-class (AVUI-DAT-022).
                    run->malformed_pending +=
                        pipeline.parser().malformed() - counted_malformed;
                    counted_malformed = pipeline.parser().malformed();
                    run->skipped_pending +=
                        pipeline.parser().skipped() - counted_skipped;
                    counted_skipped = pipeline.parser().skipped();
                    run->short_rows_pending +=
                        pipeline.parser().short_rows() - counted_short_rows;
                    counted_short_rows = pipeline.parser().short_rows();
                    if (pipeline.parser().has_run_error()) {
                        parse_failed = true;
                        run->parser_failed = true;
                        run->cancel->request();
                    }
                    const std::int64_t now = steady_ms();
                    if (batch_lines >= 512 || now - batch_start >= 50) {
                        batch_lines = 0;
                        batch_start = now;
                        ++run->batches;
                        post_flush();
                    }
                };

            ExecResult result;
            try {
                result = fn(exec, run->cancel, sink);
            } catch (...) {
                result.outcome = ExecOutcome::SpawnFailed;
                result.error = "process execution callback failed: internal";
            }
            if (!run->cancel->requested() || run->parser_failed.load()) {
                const std::string redacted_tail = stream_redactor.finish();
                if (!parse_failed && !redacted_tail.empty()) {
                    pipeline.feed_bytes(redacted_tail);
                }
                // Final flush of the parser tail.
                ParseOutcome tail = pipeline.finish();
                run->malformed_pending += tail.malformed - counted_malformed;
                run->skipped_pending += tail.skipped - counted_skipped;
                run->short_rows_pending +=
                    tail.short_rows - counted_short_rows;
                for (auto& rec : tail.records) {
                    redactor.redact_explicit_values(rec);
                    ingest(rec);
                }
                if (tail.run_error) {
                    run->parser_failed = true;
                    // Run-level parse failure (jsonl strict, budget):
                    // surfaced as the stream's error (redacted at the
                    // recording boundary in on_stream_end, AVUI-DAT-040).
                    result.error = tail.error;
                }
            }
            result.stdout_bytes.clear();
            result.stderr_head = safe_diagnostic_text(
                redactor.redact_text(result.stderr_head),
                declaration.tab_width);
            result.error = safe_diagnostic_text(
                redactor.redact_text(result.error), declaration.tab_width);
            ++run->batches;
            post_flush();
            post_end(std::move(result));
        });
    if (!submitted) {
        active_run_.reset();
        stream_counters_.active = 0;
        ++stream_counters_.executor_rejected;
        stream_->streaming = false;
        deliver(PollResult::failure(
            "executor submission queue full (AVUI-RUN-040 bounded skip)"));
        schedule_restart();
        return;
    }
    std::weak_ptr<bool> timeout_alive = alive_token();
    run->timeout_timer = scheduler().call_later(
        config().timeout_ms,
        [this, timeout_alive = std::move(timeout_alive), run_id = run->id] {
            if (auto keep = timeout_alive.lock(); keep && *keep) {
                on_stream_timeout(run_id);
            }
        }, lifecycle_scope());
}

void CommandStreamProvider::on_records_batch(
    std::uint64_t run_id, const std::shared_ptr<RunState>& run) {
    if (!active_run_ || active_run_->id != run_id) {
        return;
    }
    if (state() == ProviderState::STOPPING || state() == ProviderState::STOPPED) {
        return;
    }
    std::vector<nlohmann::json> records;
    std::uint64_t buffer_dropped = 0;
    std::uint64_t buffer_ingested = 0;
    {
        std::lock_guard<std::mutex> lock(stream_->mutex);
        records.reserve(stream_->buffer.size());
        for (std::size_t i = 0; i < stream_->buffer.size(); ++i) {
            records.push_back(stream_->buffer.at(i).record);
        }
        stream_->buffer.consume_oldest(stream_->buffer.size());
        buffer_dropped = stream_->buffer.dropped();
        buffer_ingested = stream_->buffer.ingested();
    }
    stream_->cv.notify_all(); // block-policy producers may resume
    // A run-level parser failure owns its accounting on the typed failure
    // sample below. Do not emit an empty success immediately before it.
    if (records.empty() && run->parser_failed.load()) {
        return;
    }
    const std::uint64_t malformed = run->malformed_pending.exchange(0);
    const std::uint64_t skipped = run->skipped_pending.exchange(0);
    const std::uint64_t short_rows =
        run->short_rows_pending.exchange(0);
    if (records.empty() && malformed == 0 && skipped == 0 && short_rows == 0) {
        return;
    }
    PollResult out;
    out.ok = true;
    out.replace = false; // append merge (Table 7.13)
    out.value = std::move(records);
    out.malformed = malformed;
    out.metadata["records"] = out.value.size();
    out.metadata["buffer_dropped"] = buffer_dropped;
    out.metadata["buffer_ingested"] = buffer_ingested;
    out.metadata["batches"] = stream_counters().batches;
    if (skipped > 0) {
        out.metadata["skipped"] = skipped;
    }
    if (short_rows > 0) {
        out.metadata["short_rows"] = short_rows;
    }
    deliver(std::move(out));
}

void CommandStreamProvider::on_stream_failure(std::uint64_t run_id,
                                              PollResult failure) {
    if (!active_run_ || active_run_->id != run_id) {
        return;
    }
    const auto run = active_run_;
    if (run->timeout_timer != 0) {
        scheduler().cancel(run->timeout_timer);
    }
    on_records_batch(run_id, run);
    clear_staging_buffer();
    retire_stream_run(run);
    active_run_.reset();
    stream_counters_.active = 0;
    stream_->streaming = false;
    if (state() == ProviderState::STOPPING || state() == ProviderState::STOPPED) {
        return;
    }
    if (rebind_pending_) {
        rebind_pending_ = false;
        ++stream_counters_.late_discarded;
        schedule_spawn(0);
        return;
    }
    deliver(std::move(failure));
    schedule_restart();
}

void CommandStreamProvider::on_stream_end(std::uint64_t run_id,
                                          ExecResult result) {
    if (!active_run_ || active_run_->id != run_id) {
        return;
    }
    const auto run = active_run_;
    if (run->timeout_timer != 0) {
        scheduler().cancel(run->timeout_timer);
    }
    on_records_batch(run_id, run);
    retire_stream_run(run);
    active_run_.reset();
    stream_counters_.active = 0;
    stream_->streaming = false;
    if (state() == ProviderState::STOPPING || state() == ProviderState::STOPPED) {
        ++stream_counters_.late_discarded;
        return;
    }
    if (rebind_pending_) {
        rebind_pending_ = false;
        ++stream_counters_.late_discarded;
        schedule_spawn(0);
        return;
    }
    if (result.outcome == ExecOutcome::Cancelled && result.error.empty()) {
        ++stream_counters_.late_discarded;
        return; // cancellation, not failure (AVUI-RUN-036)
    }
    const bool ok = result.outcome == ExecOutcome::Exited &&
                    std::find(spec_.ok_exit_codes.begin(),
                              spec_.ok_exit_codes.end(),
                              result.exit_code) != spec_.ok_exit_codes.end() &&
                    result.error.empty();
    if (ok) {
        const std::uint64_t malformed =
            run->malformed_pending.exchange(0);
        const std::uint64_t skipped = run->skipped_pending.exchange(0);
        const std::uint64_t short_rows =
            run->short_rows_pending.exchange(0);
        if (malformed > 0 || skipped > 0 || short_rows > 0) {
            PollResult accounting;
            accounting.ok = true;
            accounting.replace = false;
            accounting.value = nlohmann::json::array();
            accounting.malformed = malformed;
            if (skipped > 0) {
                accounting.metadata["skipped"] = skipped;
            }
            if (short_rows > 0) {
                accounting.metadata["short_rows"] = short_rows;
            }
            deliver(std::move(accounting));
        }
        // A stream that ended cleanly restarts at the declared interval
        // (from completion); without an interval it is complete.
        if (config().interval_ms.has_value()) {
            std::weak_ptr<bool> alive = alive_token();
            poll_timer_slot() = scheduler().call_later(
                jittered_interval_ms(), [this, alive = std::move(alive)] {
                    if (auto keep = alive.lock(); keep && *keep) {
                        spawn();
                    }
                }, lifecycle_scope());
        }
        return;
    }
    // Stream failure (non-OK exit, timeout, truncation, spawn failure):
    // structured error record (DS:DATA-016), redacted (AVUI-DAT-040).
    PollResult failure;
    failure.ok = false;
    failure.duration_ms = result.duration_ms;
    failure.malformed = run->malformed_pending.exchange(0);
    const std::uint64_t skipped = run->skipped_pending.exchange(0);
    const std::uint64_t short_rows =
        run->short_rows_pending.exchange(0);
    if (skipped > 0) {
        failure.metadata["skipped"] = skipped;
    }
    if (short_rows > 0) {
        failure.metadata["short_rows"] = short_rows;
    }
    if (result.outcome == ExecOutcome::Exited) {
        failure.exit_code = result.exit_code;
    }
    failure.metadata["outcome"] = to_string(result.outcome);
    if (result.outcome == ExecOutcome::Truncated) {
        failure.metadata["truncated"] = true;
    }
    if (!result.stderr_head.empty()) {
        failure.metadata["stderr_head"] =
            redactor_.redact_text(result.stderr_head);
    }
    failure.error = redactor_.redact_text(
        result.error.empty()
            ? "exit " + std::to_string(result.exit_code)
            : result.error);
    deliver(std::move(failure));
    schedule_restart();
}

void CommandStreamProvider::on_stream_timeout(std::uint64_t run_id) {
    if (!active_run_ || active_run_->id != run_id) {
        return;
    }
    const auto run = active_run_;
    run->cancel->request();
    run->timeout_timer = 0;
    on_records_batch(run_id, run);
    clear_staging_buffer();
    retire_stream_run(run);
    active_run_.reset();
    stream_counters_.active = 0;
    stream_->streaming = false;
    ++stream_counters_.late_discarded;

    if (rebind_pending_) {
        rebind_pending_ = false;
        schedule_spawn(0);
        return;
    }
    ++stream_counters_.timed_out;

    PollResult failure = PollResult::failure(
        "command stream timed out after " +
        std::to_string(config().timeout_ms) + " ms");
    failure.metadata["timeout"] = true;
    failure.metadata["outcome"] = to_string(ExecOutcome::Timeout);
    failure.malformed = run->malformed_pending.exchange(0);
    const std::uint64_t skipped = run->skipped_pending.exchange(0);
    const std::uint64_t short_rows = run->short_rows_pending.exchange(0);
    if (skipped > 0) {
        failure.metadata["skipped"] = skipped;
    }
    if (short_rows > 0) {
        failure.metadata["short_rows"] = short_rows;
    }
    deliver(std::move(failure));
    schedule_restart();
}

void CommandStreamProvider::schedule_spawn(std::int64_t delay) {
    Scheduler::TimerId& slot = poll_timer_slot();
    if (slot != 0) {
        scheduler().cancel(slot);
    }
    std::weak_ptr<bool> alive = alive_token();
    slot = scheduler().call_later(
        delay, [this, alive = std::move(alive)] {
            auto keep = alive.lock();
            if (!keep || !*keep) {
                return;
            }
            poll_timer_slot() = 0;
            if (state() == ProviderState::FAILED) {
                note_probe_entered(); // Table 7.3: FAILED → DEGRADED probe
            }
            if (state() == ProviderState::READY || state() == ProviderState::STALE ||
                state() == ProviderState::DEGRADED) {
                spawn();
            }
        }, lifecycle_scope());
}

void CommandStreamProvider::schedule_restart() {
    // Retry/backoff per Table 7.9: exponential/fixed while DEGRADED, the
    // slow probe at retry.cap under FAILED (AVUI-DAT-008).
    schedule_spawn(state() == ProviderState::FAILED ? config().retry.cap_ms
                                                    : backoff_delay_ms());
}

} // namespace avui::data
