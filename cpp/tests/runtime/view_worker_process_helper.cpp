// Real isolated-View child used by worker-process integration tests.
#include <avui/runtime/worker_process.hpp>

#include <cstdlib>
#include <fstream>
#include <string>
#include <unistd.h>

int main(int argc, char** argv) {
    const std::string mode = argc > 1 ? argv[1] : "healthy";
    try {
        auto connection = avui::ViewWorkerChildConnection::from_environment();
        avui::IpcHello hello;
        hello.role = avui::IpcPeerRole::ViewWorker;
        hello.peer_id = connection.peer_id();
        hello.pid = ::getpid();
        hello.protocol = {1, 0};
        hello.capabilities = {"codec:json", "heartbeat"};
        connection.send(
            {0, avui::IpcMessageType::Hello,
             avui::encode_ipc_json(avui::ipc_hello_to_json(hello))});
        if (argc > 2) {
            std::ofstream ready(argv[2]);
            ready << ::getpid();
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
                               {::isatty(STDIN_FILENO) != 0,
                                ::isatty(STDOUT_FILENO) != 0,
                                ::isatty(STDERR_FILENO) != 0}},
                              {"view", connection.view_id()}})});
                    if (mode == "exit-after-welcome") {
                        return 7;
                    }
                } else if (frame.type == avui::IpcMessageType::Ping) {
                    const auto payload = avui::decode_ipc_json(frame.payload);
                    connection.send(
                        {0, avui::IpcMessageType::Pong,
                         avui::encode_ipc_json(
                             {{"$schema", "avui.ipc.pong/v1"},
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
