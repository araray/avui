// Real isolated-View child used by worker-process integration tests.
#include <avui/runtime/worker_process.hpp>

#include <cstdlib>
#include <fstream>
#include <string>
#ifdef _WIN32
#include <io.h>
#include <process.h>

#include <avui/portable/windows.hpp>
#else
#include <unistd.h>
#endif

namespace {

#ifdef _WIN32
using WorkerConnection = avui::WindowsViewWorkerChildConnection;
int process_id() { return ::_getpid(); }
bool descriptor_is_terminal(int descriptor) {
    // _isatty() is true for ANY character device — including the NUL
    // device this worker's redirected stdio points at. A real console is
    // identified by GetConsoleMode succeeding.
    DWORD mode = 0;
    return ::GetConsoleMode(reinterpret_cast<HANDLE>(::_get_osfhandle(descriptor)),
                            &mode) != 0;
}
#else
using WorkerConnection = avui::ViewWorkerChildConnection;
int process_id() { return ::getpid(); }
bool descriptor_is_terminal(int descriptor) {
    return ::isatty(descriptor) != 0;
}
#endif

} // namespace

int main(int argc, char** argv) {
    const std::string mode = argc > 1 ? argv[1] : "healthy";
    try {
        auto connection = WorkerConnection::from_environment();
        avui::IpcHello hello;
        hello.role = avui::IpcPeerRole::ViewWorker;
        hello.peer_id = connection.peer_id();
        hello.pid = process_id();
        hello.protocol = {1, 0};
        hello.capabilities = {"codec:json", "heartbeat"};
        connection.send(
            {0, avui::IpcMessageType::Hello,
             avui::encode_ipc_json(avui::ipc_hello_to_json(hello))});
        if (argc > 2) {
            std::ofstream ready(argv[2]);
            ready << process_id();
        }
        while (true) {
            auto batch = connection.receive();
            if (!batch.has_value()) {
                return 0;
            }
            if (!batch->errors.empty()) {
                return 9;
            }
            for (const avui::IpcFrame& frame : batch->frames) {
                if (frame.type == avui::IpcMessageType::Welcome) {
                    connection.send(
                        {0, avui::IpcMessageType::Metric,
                         avui::encode_ipc_json(
                             {{"$schema", "avui.test.worker-metric/v1"},
                              {"stdio_isatty",
                               {descriptor_is_terminal(0),
                                descriptor_is_terminal(1),
                                descriptor_is_terminal(2)}},
                              {"view", connection.view_id()}})});
                    if (mode == "exit-after-welcome") {
                        return 7;
                    }
                } else if (frame.type == avui::IpcMessageType::Ping) {
                    const auto payload = avui::decode_ipc_json(frame.payload);
                    connection.send(
                        {0, avui::IpcMessageType::Pong,
                         avui::encode_ipc_json({{"$schema", "avui.ipc.pong/v1"},
                                                {"nonce", payload["nonce"]},
                                                {"ts_ms", payload["ts_ms"]}})});
                } else if (frame.type == avui::IpcMessageType::Control) {
                    const auto payload = avui::decode_ipc_json(frame.payload);
                    if (payload.value("operation", "") == "shutdown") {
                        return 0;
                    }
                }
            }
        }
    } catch (...) {
        return 126;
    }
}
