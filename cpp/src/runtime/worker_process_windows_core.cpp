// Platform-neutral Win32 isolated-View transport core — AVUI-RUN-017/023.
#include <avui/runtime/worker_process.hpp>

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <thread>
#include <utility>

namespace avui {
#ifdef _WIN32
WindowsViewWorkerLauncher make_native_windows_view_worker_launcher();
#endif

namespace {

constexpr std::size_t kMaxReadChunk = IpcFrameDecoder::kDefaultMaxFrame;

void validate_windows_options(const ViewWorkerProcessOptions& options) {
    (void)IpcFrameDecoder(options.max_frame);
    (void)IpcDeliveryQueue(options.outbound_capacity, options.max_frame);
    if (options.read_chunk_bytes == 0 ||
        options.read_chunk_bytes > std::min(kMaxReadChunk, options.max_frame)) {
        throw ViewWorkerProcessError("invalid worker read chunk bound");
    }
}

class WindowsViewWorkerTransport final : public ViewWorkerTransport {
public:
    WindowsViewWorkerTransport(
        Queue& queue, std::unique_ptr<WindowsViewWorkerOwnedProcess> process,
        ViewWorkerTransportCallbacks callbacks,
        ViewWorkerProcessOptions options)
        : queue_(queue), process_(std::move(process)),
          callbacks_(std::move(callbacks)), decoder_(options.max_frame),
          outbound_(options.outbound_capacity, options.max_frame),
          max_frame_(options.max_frame),
          read_chunk_bytes_(options.read_chunk_bytes) {
        if (!process_ || process_->pid() <= 0) {
            throw ViewWorkerProcessError("invalid Windows worker process");
        }
        try {
            reader_ = std::thread([this] { read_loop(); });
            writer_ = std::thread([this] { write_loop(); });
            waiter_ = std::thread([this] { wait_loop(); });
        } catch (...) {
            force_kill();
            join_threads();
            throw;
        }
    }

    ~WindowsViewWorkerTransport() override {
        force_kill();
        join_threads();
    }

    std::int64_t pid() const noexcept override { return process_->pid(); }

    IpcEnqueueResult send(IpcFrame frame) override {
        std::lock_guard<std::mutex> lock(mutex_);
        if (closing_ || process_done_) {
            return IpcEnqueueResult::Backpressure;
        }
        IpcEnqueueResult result =
            outbound_.enqueue({std::move(frame), IpcCoalescing::None, {}});
        if (result != IpcEnqueueResult::Backpressure) {
            condition_.notify_one();
        }
        return result;
    }

    void request_terminate() noexcept override {
        process_->terminate_process();
    }

    void force_kill() noexcept override {
        bool terminate = false;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            terminate = !process_done_ && !job_terminated_;
            job_terminated_ = job_terminated_ || terminate;
            if (!closing_) {
                closing_ = true;
                condition_.notify_all();
            }
        }
        if (terminate) {
            process_->terminate_job();
        }
    }

private:
    void begin_close() noexcept {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!closing_) {
            closing_ = true;
            condition_.notify_all();
        }
    }

    bool post(Message message) {
        const PostResult result = queue_.post(std::move(message));
        if (result == PostResult::Accepted || result == PostResult::Coalesced) {
            return true;
        }
        force_kill();
        return false;
    }

    bool post_batch(IpcDecodeBatch batch) {
        for (const IpcDecodeError& error : batch.errors) {
            Message message;
            const auto callback = callbacks_.on_decode_error;
            message.fn = [callback, error] { callback(error); };
            message.lane = Lane::Provider;
            if (!post(std::move(message))) {
                return false;
            }
        }
        for (IpcFrame& frame : batch.frames) {
            Message message;
            const auto callback = callbacks_.on_frame;
            message.fn = [callback, selected = std::move(frame)]() mutable {
                callback(std::move(selected));
            };
            message.lane = Lane::Provider;
            if (!post(std::move(message))) {
                return false;
            }
        }
        return true;
    }

    void read_loop() noexcept {
        struct Completion {
            WindowsViewWorkerTransport* owner;
            ~Completion() { owner->mark_reader_done(); }
        } completion{this};
        try {
            for (;;) {
                {
                    std::lock_guard<std::mutex> lock(mutex_);
                    if (closing_) {
                        return;
                    }
                }
                WindowsWorkerRead selected = process_->read(read_chunk_bytes_);
                if (selected.status == WindowsWorkerReadStatus::WouldBlock) {
                    if (!selected.data.empty()) {
                        throw ViewWorkerProcessError(
                            "invalid Windows worker read state");
                    }
                    std::this_thread::sleep_for(std::chrono::milliseconds(1));
                    continue;
                }
                if (selected.status == WindowsWorkerReadStatus::EndOfStream) {
                    if (!selected.data.empty()) {
                        throw ViewWorkerProcessError(
                            "invalid Windows worker read state");
                    }
                    force_kill();
                    return;
                }
                if (selected.status != WindowsWorkerReadStatus::Data ||
                    selected.data.empty()) {
                    throw ViewWorkerProcessError(
                        "invalid Windows worker read state");
                }
                IpcDecodeBatch batch = decoder_.feed(selected.data);
                if (!post_batch(std::move(batch)) || decoder_.fatal()) {
                    return;
                }
            }
        } catch (...) {
            force_kill();
        }
    }

    void mark_reader_done() noexcept {
        std::lock_guard<std::mutex> lock(mutex_);
        reader_done_ = true;
        condition_.notify_all();
    }

    void write_loop() noexcept {
        try {
            for (;;) {
                std::optional<IpcQueuedFrame> queued;
                {
                    std::unique_lock<std::mutex> lock(mutex_);
                    condition_.wait(lock, [this] {
                        return closing_ || process_done_ ||
                               outbound_.size() != 0;
                    });
                    if (closing_ || process_done_) {
                        return;
                    }
                    queued = outbound_.take();
                }
                if (queued.has_value()) {
                    process_->write(
                        encode_ipc_frame(queued->frame, max_frame_));
                }
            }
        } catch (...) {
            force_kill();
        }
    }

    void wait_loop() noexcept {
        int exit_code = -1;
        try {
            while (!process_->wait(100)) {
            }
            exit_code = process_->exit_code();
            // Terminate descendants still holding a pipe end, then let the
            // reader drain every frame the leader committed before exit.
            terminate_job_once();
        } catch (...) {
            force_kill();
        }
        {
            std::unique_lock<std::mutex> lock(mutex_);
            process_done_ = true;
            condition_.notify_all();
            condition_.wait(lock, [this] { return reader_done_; });
        }
        begin_close();
        Message message;
        const auto callback = callbacks_.on_exit;
        message.fn = [callback, exit_code] {
            callback(ViewWorkerExit{exit_code, 0});
        };
        message.lane = Lane::Provider;
        (void)post(std::move(message));
    }

    void join_threads() noexcept {
        const std::thread::id current = std::this_thread::get_id();
        for (std::thread* thread : {&reader_, &writer_, &waiter_}) {
            if (thread->joinable() && thread->get_id() != current) {
                thread->join();
            }
        }
    }

    void terminate_job_once() noexcept {
        bool terminate = false;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (!job_terminated_) {
                job_terminated_ = true;
                terminate = true;
            }
        }
        if (terminate) {
            process_->terminate_job();
        }
    }

    Queue& queue_;
    std::unique_ptr<WindowsViewWorkerOwnedProcess> process_;
    ViewWorkerTransportCallbacks callbacks_;
    IpcFrameDecoder decoder_;
    IpcDeliveryQueue outbound_;
    std::size_t max_frame_;
    std::size_t read_chunk_bytes_;
    std::mutex mutex_;
    std::condition_variable condition_;
    bool closing_ = false;
    bool process_done_ = false;
    bool reader_done_ = false;
    bool job_terminated_ = false;
    std::thread reader_;
    std::thread writer_;
    std::thread waiter_;
};

} // namespace

ViewWorkerSupervisor::Spawner
make_windows_view_worker_spawner(Queue& queue, ViewWorkerProcessOptions options,
                                 WindowsViewWorkerLauncher launcher) {
    validate_windows_options(options);
    if (!launcher) {
#ifdef _WIN32
        launcher = make_native_windows_view_worker_launcher();
#else
        throw ViewWorkerProcessError(
            "native Windows View worker transport is unavailable");
#endif
    }
    return [&queue, options, launcher = std::move(launcher)](
               const ViewWorkerConfig& config,
               ViewWorkerTransportCallbacks callbacks) {
        std::unique_ptr<WindowsViewWorkerOwnedProcess> process =
            launcher(config);
        return std::make_unique<WindowsViewWorkerTransport>(
            queue, std::move(process), std::move(callbacks), options);
    };
}

} // namespace avui
