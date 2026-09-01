#include <avui/control/snapshot_service.hpp>

#include <algorithm>
#include <map>
#include <mutex>
#include <stdexcept>
#include <utility>

#include <avui/core/address.hpp>
#include <avui/persistence/storage.hpp>
#include <avui/runtime/executor.hpp>
#include <avui/runtime/queue.hpp>

namespace avui::control {
namespace {

void require_text(std::string_view value, std::string_view label,
                  std::size_t maximum = 4096) {
  if (value.empty() || value.size() > maximum ||
      value.find('\0') != std::string_view::npos) {
    throw std::invalid_argument(std::string(label) +
                                " must be bounded non-empty text");
  }
}

std::string safe_diagnostic(std::string value, std::string fallback) {
  std::replace(value.begin(), value.end(), '\0', ' ');
  std::replace(value.begin(), value.end(), '\r', ' ');
  std::replace(value.begin(), value.end(), '\n', ' ');
  if (value.empty()) {
    value = std::move(fallback);
  }
  if (value.size() > 1024) {
    value.resize(1024);
  }
  return value;
}

SnapshotOperationResult failed(std::string correlation_id,
                               std::string diagnostic) {
  SnapshotOperationResult result;
  result.status = "failed";
  result.correlation_id = std::move(correlation_id);
  result.diagnostic =
      safe_diagnostic(std::move(diagnostic), "snapshot operation failed");
  result.validate();
  return result;
}

SnapshotOperationResult cancelled(std::string correlation_id,
                                  std::string diagnostic) {
  SnapshotOperationResult result;
  result.status = "cancelled";
  result.correlation_id = std::move(correlation_id);
  result.diagnostic =
      safe_diagnostic(std::move(diagnostic), "snapshot operation cancelled");
  result.validate();
  return result;
}

} // namespace

void SnapshotReference::validate() const {
  require_text(snapshot_address, "snapshot address");
  const Address parsed = parse(snapshot_address);
  if (canonicalize(snapshot_address) != snapshot_address ||
      parsed.object_class() != "snapshot") {
    throw std::invalid_argument("snapshot address must be canonical");
  }
}

nlohmann::json SnapshotReference::to_json() const {
  validate();
  return {{"snapshot", snapshot_address}};
}

void SnapshotRestoreResult::validate() const {
  SnapshotReference{snapshot_address}.validate();
  if (generation == 0) {
    throw std::invalid_argument("snapshot restore generation must be positive");
  }
}

nlohmann::json SnapshotRestoreResult::to_json() const {
  validate();
  return {{"snapshot", snapshot_address}, {"generation", generation}};
}

void SnapshotOperationResult::validate() const {
  if (status != "completed" && status != "failed" && status != "cancelled") {
    throw std::invalid_argument("snapshot operation status is invalid");
  }
  require_text(correlation_id, "snapshot correlation id", 256);
  if (status == "completed") {
    if (!result || diagnostic || !result->is_object()) {
      throw std::invalid_argument(
          "completed snapshot operation requires only an object result");
    }
    return;
  }
  if (result || !diagnostic) {
    throw std::invalid_argument(
        "failed snapshot operation requires only a diagnostic");
  }
  require_text(*diagnostic, "snapshot diagnostic", 1024);
}

void SnapshotStart::validate() const {
  require_text(correlation_id, "snapshot correlation id", 256);
  if (terminal) {
    terminal->validate();
    if (terminal->correlation_id != correlation_id) {
      throw std::invalid_argument(
          "snapshot start terminal correlation does not match");
    }
  }
}

struct SnapshotControlService::SharedState final {
  struct Token {
    std::atomic_bool cancelled{false};
    std::atomic_bool committed{false};
    std::string reason;
  };

  Queue *queue = nullptr;
  persistence::SnapshotStore *store = nullptr;
  SnapshotControlHooks hooks;
  std::mutex mutex;
  std::map<std::string, std::shared_ptr<Token>> active;
  bool closed = false;
};

namespace {

std::optional<SnapshotOperationResult>
reserve(const std::shared_ptr<SnapshotControlService::SharedState> &state,
        const std::string &correlation_id,
        std::shared_ptr<SnapshotControlService::SharedState::Token> token) {
  std::lock_guard<std::mutex> lock(state->mutex);
  if (state->closed) {
    return failed(correlation_id, "snapshot service is closed");
  }
  if (state->active.count(correlation_id) != 0) {
    throw std::invalid_argument("snapshot correlation id is already active");
  }
  state->active.emplace(correlation_id, std::move(token));
  return std::nullopt;
}

bool retire(
    const std::shared_ptr<SnapshotControlService::SharedState> &state,
    const std::string &correlation_id,
    const std::shared_ptr<SnapshotControlService::SharedState::Token> &token) {
  std::lock_guard<std::mutex> lock(state->mutex);
  const auto found = state->active.find(correlation_id);
  if (found == state->active.end() || found->second != token) {
    return false;
  }
  state->active.erase(found);
  return true;
}

std::string cancellation_reason(
    const std::shared_ptr<SnapshotControlService::SharedState> &state,
    const std::shared_ptr<SnapshotControlService::SharedState::Token> &token) {
  std::lock_guard<std::mutex> lock(state->mutex);
  return token->reason.empty() ? "snapshot operation cancelled" : token->reason;
}

void complete_direct(
    const std::shared_ptr<SnapshotControlService::SharedState> &state,
    const std::string &correlation_id,
    const std::shared_ptr<SnapshotControlService::SharedState::Token> &token,
    const std::shared_ptr<SnapshotControlService::Completion> &completion,
    SnapshotOperationResult terminal) {
  if (retire(state, correlation_id, token)) {
    (*completion)(std::move(terminal));
  }
}

} // namespace

SnapshotControlService::SnapshotControlService(
    Queue &queue, persistence::SnapshotStore *store, SnapshotControlHooks hooks,
    std::shared_ptr<ThreadExecutor> executor)
    : state_(std::make_shared<SharedState>()), executor_(std::move(executor)) {
  if (!hooks.capture || !hooks.address || !hooks.remember || !hooks.resolve ||
      !hooks.restore) {
    throw std::invalid_argument("snapshot control hooks must be complete");
  }
  if (!executor_) {
    executor_ = std::make_shared<ThreadExecutor>(1, 32);
    owns_executor_ = true;
  }
  state_->queue = &queue;
  state_->store = store;
  state_->hooks = std::move(hooks);
}

SnapshotControlService::~SnapshotControlService() { close(); }

SnapshotStart SnapshotControlService::capture(std::string target,
                                              std::string correlation_id,
                                              Completion completion) {
  require_text(target, "snapshot target");
  require_text(correlation_id, "snapshot correlation id", 256);
  if (!completion) {
    throw std::invalid_argument("snapshot completion must be callable");
  }
  SnapshotStart start{correlation_id, std::nullopt};
  const auto token = std::make_shared<SharedState::Token>();
  if (const auto terminal = reserve(state_, correlation_id, token)) {
    start.terminal = *terminal;
    start.validate();
    return start;
  }

  persistence::SnapshotEnvelope snapshot;
  std::string snapshot_address;
  try {
    if (state_->store == nullptr || !state_->store->active()) {
      throw std::runtime_error("snapshot persistence is unavailable");
    }
    snapshot = state_->hooks.capture(target);
    snapshot_address = state_->hooks.address(snapshot);
    SnapshotReference{snapshot_address}.validate();
  } catch (const std::exception &error) {
    (void)retire(state_, correlation_id, token);
    start.terminal = failed(correlation_id, error.what());
    start.validate();
    return start;
  }

  const auto state = state_;
  const auto selected_completion =
      std::make_shared<Completion>(std::move(completion));
  const bool accepted =
      executor_->try_submit([state, token, target = std::move(target),
                             correlation_id = std::move(correlation_id),
                             snapshot = std::move(snapshot),
                             snapshot_address = std::move(snapshot_address),
                             completion = selected_completion]() mutable {
        if (token->cancelled.load()) {
          complete_direct(
              state, correlation_id, token, completion,
              cancelled(correlation_id, cancellation_reason(state, token)));
          return;
        }
        persistence::WriteResult write;
        try {
          write = state->store->write(snapshot);
        } catch (const std::exception &error) {
          complete_direct(state, correlation_id, token, completion,
                          failed(correlation_id, error.what()));
          return;
        }
        if (!write.written()) {
          std::string diagnostic = "snapshot write failed";
          if (!write.diagnostics.empty()) {
            diagnostic = write.diagnostics.back().message;
          }
          complete_direct(state, correlation_id, token, completion,
                          failed(correlation_id, std::move(diagnostic)));
          return;
        }
        token->committed.store(true);
        SnapshotOperationResult terminal;
        terminal.status = "completed";
        terminal.correlation_id = correlation_id;
        terminal.result = SnapshotReference{snapshot_address}.to_json();
        terminal.validate();
        const PostResult posted = state->queue->post(
            {[state, token, target = std::move(target), correlation_id,
              snapshot = std::move(snapshot), completion,
              terminal = std::move(terminal)]() mutable {
               if (!retire(state, correlation_id, token)) {
                 return;
               }
               bool closed = false;
               {
                 std::lock_guard<std::mutex> lock(state->mutex);
                 closed = state->closed;
               }
               if (closed) {
                 (*completion)(cancelled(
                     correlation_id, "snapshot service closed after commit"));
                 return;
               }
               try {
                 state->hooks.remember(snapshot, target);
                 (*completion)(std::move(terminal));
               } catch (const std::exception &error) {
                 (*completion)(failed(correlation_id, error.what()));
               }
             },
             Lane::Provider, "", false, 0, false});
        if (posted == PostResult::Rejected) {
          complete_direct(
              state, correlation_id, token, completion,
              failed(correlation_id, "snapshot completion queue is full"));
        }
      });
  if (!accepted) {
    (void)retire(state_, start.correlation_id, token);
    start.terminal =
        failed(start.correlation_id, "snapshot worker queue is full");
  }
  start.validate();
  return start;
}

SnapshotStart SnapshotControlService::restore(std::string target,
                                              std::string snapshot_address,
                                              std::string correlation_id,
                                              Completion completion) {
  require_text(target, "snapshot target");
  SnapshotReference{snapshot_address}.validate();
  require_text(correlation_id, "snapshot correlation id", 256);
  if (!completion) {
    throw std::invalid_argument("snapshot completion must be callable");
  }
  SnapshotStart start{correlation_id, std::nullopt};
  const auto token = std::make_shared<SharedState::Token>();
  if (const auto terminal = reserve(state_, correlation_id, token)) {
    start.terminal = *terminal;
    start.validate();
    return start;
  }
  std::optional<persistence::SnapshotEnvelope> snapshot;
  try {
    snapshot = state_->hooks.resolve(target, snapshot_address);
  } catch (const std::exception &error) {
    (void)retire(state_, correlation_id, token);
    start.terminal = failed(correlation_id, error.what());
    start.validate();
    return start;
  }
  if (!snapshot) {
    (void)retire(state_, correlation_id, token);
    start.terminal = failed(correlation_id,
                            "snapshot address is not retained for this target");
    start.validate();
    return start;
  }

  const auto state = state_;
  const auto selected_completion =
      std::make_shared<Completion>(std::move(completion));
  const bool accepted =
      executor_->try_submit([state, token, target = std::move(target),
                             snapshot_address = std::move(snapshot_address),
                             correlation_id = std::move(correlation_id),
                             snapshot = std::move(*snapshot),
                             completion = selected_completion]() mutable {
        try {
          if (token->cancelled.load()) {
            complete_direct(
                state, correlation_id, token, completion,
                cancelled(correlation_id, cancellation_reason(state, token)));
            return;
          }
          snapshot = persistence::decode_snapshot(
              persistence::encode_snapshot(snapshot), snapshot.app);
        } catch (const std::exception &error) {
          complete_direct(state, correlation_id, token, completion,
                          failed(correlation_id, error.what()));
          return;
        }
        const PostResult posted = state->queue->post(
            {[state, token, target = std::move(target),
              snapshot_address = std::move(snapshot_address), correlation_id,
              snapshot = std::move(snapshot), completion]() mutable {
               if (token->cancelled.load()) {
                 complete_direct(state, correlation_id, token, completion,
                                 cancelled(correlation_id,
                                           cancellation_reason(state, token)));
                 return;
               }
               bool closed = false;
               {
                 std::lock_guard<std::mutex> lock(state->mutex);
                 closed = state->closed;
               }
               if (closed) {
                 complete_direct(
                     state, correlation_id, token, completion,
                     cancelled(correlation_id, "snapshot service is closed"));
                 return;
               }
               token->committed.store(true);
               SnapshotOperationResult terminal;
               try {
                 const SnapshotRestoreResult restored =
                     state->hooks.restore(target, snapshot_address, snapshot);
                 terminal.status = "completed";
                 terminal.correlation_id = correlation_id;
                 terminal.result = restored.to_json();
                 terminal.validate();
               } catch (const std::exception &error) {
                 terminal = failed(correlation_id, error.what());
               }
               complete_direct(state, correlation_id, token, completion,
                               std::move(terminal));
             },
             Lane::Provider, "", false, 0, false});
        if (posted == PostResult::Rejected) {
          complete_direct(
              state, correlation_id, token, completion,
              failed(correlation_id, "snapshot restore queue is full"));
        }
      });
  if (!accepted) {
    (void)retire(state_, start.correlation_id, token);
    start.terminal =
        failed(start.correlation_id, "snapshot worker queue is full");
  }
  start.validate();
  return start;
}

bool SnapshotControlService::cancel(std::string_view correlation_id,
                                    std::string reason) {
  std::lock_guard<std::mutex> lock(state_->mutex);
  const auto found = state_->active.find(std::string(correlation_id));
  if (found == state_->active.end() || found->second->committed.load()) {
    return false;
  }
  found->second->reason =
      safe_diagnostic(std::move(reason), "snapshot operation cancelled");
  found->second->cancelled.store(true);
  return true;
}

void SnapshotControlService::close() noexcept {
  if (!state_) {
    return;
  }
  {
    std::lock_guard<std::mutex> lock(state_->mutex);
    if (state_->closed) {
      return;
    }
    state_->closed = true;
    for (auto &[correlation, token] : state_->active) {
      (void)correlation;
      if (!token->committed.load()) {
        token->reason = "snapshot service closed";
        token->cancelled.store(true);
      }
    }
  }
  if (owns_executor_ && executor_) {
    executor_->shutdown();
  }
}

} // namespace avui::control
