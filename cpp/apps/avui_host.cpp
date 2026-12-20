// POSIX host-client binding endpoint. IPC and terminal bytes never share a
// descriptor. Launchers supply the channel through the Schema 4.1 bootstrap.
#include <avui/backend/ansi_vt.hpp>
#include <avui/backend/headless.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/validation.hpp>
#include <avui/host/process.hpp>
#include <avui/host/server.hpp>
#include "posix_terminal.hpp"

#include <chrono>
#include <cstdlib>
#include <fcntl.h>
#include <iostream>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>
#include <thread>
#include <unistd.h>
#ifdef __linux__
#include <sys/prctl.h>
#endif

namespace {
using namespace avui;

struct Terminal {
    int fd = -1;
    ~Terminal() {
        if (fd >= 0) ::close(fd);
    }
};

int serve(const std::string& path, bool headless) {
    config::SecurityValidationOptions security;
    security.trust = config::TrustStance::Restricted;
    security.no_shell = true;
    auto loaded = config::load_fully_validated_app(path, {}, {}, {}, {}, security);
    if (!loaded.ok()) {
        for (const auto& diagnostic : loaded.source.diagnostics) {
            std::cerr << "avui-host: " << diagnostic.code << ": "
                      << diagnostic.message << '\n';
        }
        return loaded.source.environment_error ? 2 : 1;
    }

    host::HostServerConfig server_config;
    server_config.app_address = "avui://app/" +
        loaded.plan->value.at("application").at("id").get<std::string>();
    server_config.run_id = "avui-host-" + std::to_string(::getpid());
    // A restricted file and a local handshake do not confer mutation rights.
    server_config.allowed_methods = std::set<std::string>{"inspect", "get"};
    server_config.offered_capabilities = {"grant:tree.read", "grant:state.read"};

    Terminal terminal;
    SystemClock clock;
    std::uint64_t sequence = 0;
    std::unique_ptr<backend::Backend> backend;
    if (headless) {
        backend = std::make_unique<avui::backend::HeadlessBackend>();
    } else {
        terminal.fd = ::open("/dev/tty", O_RDWR | O_CLOEXEC | O_NOCTTY);
        if (terminal.fd < 0) {
            throw std::runtime_error("cannot open controlling terminal");
        }
        namespace vt = avui::backend::ansi_vt;
        backend = std::make_unique<vt::AnsiVtBackend>(
            vt::make_posix_terminal_transport_for_fds(terminal.fd, terminal.fd),
            clock, [&sequence] { return ++sequence; }, vt::AnsiVtBackend::Config{});
    }

    config::RuntimeHostConfig options;
    options.persistence_enabled = false;
    config::DeclarativeRuntimeHost runtime(
        std::move(*loaded.plan), *backend, clock, std::move(options));
    auto& app = runtime.application();
    const auto parent = ::getppid();
    auto channel = host::host_server_channel_from_environment(app.queue());
#ifdef __linux__
    // An immediate SIGKILL is safe for the transport-only helper but leaves
    // a tty raw. Once the bootstrap has verified the peer, monitor the parent
    // on the writer instead, before acquiring the terminal and at every tick.
    if (::prctl(PR_SET_PDEATHSIG, 0) != 0 || ::getppid() != parent) {
        throw std::runtime_error("cannot monitor host parent");
    }
#endif
    bool stop = false;
    host::HostServerCallbacks callbacks;
    callbacks.on_shutdown = [&stop](const std::string&) { stop = true; };
    host::HostServer server(app.queue(), app.scheduler(), clock, runtime.control(),
                            std::move(server_config), std::move(callbacks),
                            &runtime.control_sessions());
    runtime.start();
    server.attach(std::move(channel));
    while (app.state() == AppState::RUNNING && !stop && ::getppid() == parent) {
        (void)runtime.run_cycle();
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
    }
    server.close("host shutdown");
    if (app.state() == AppState::RUNNING) {
        if (runtime.request_shutdown("host disconnected") == PostResult::Rejected) {
            throw std::runtime_error("host shutdown request rejected");
        }
        while (app.state() == AppState::RUNNING) (void)runtime.run_cycle();
    }
    return 0;
}
} // namespace

int main(int argc, char** argv) {
    const bool help = argc == 2 && std::string(argv[1]) == "--help";
    const bool headless = argc == 3 && std::string(argv[2]) == "--headless";
    if (help || (argc != 2 && !headless)) {
        (help ? std::cout : std::cerr)
            << "Usage: avui-host CONFIG [--headless]\n"
               "Requires a local AVUI host-client channel. The terminal defaults to /dev/tty.\n";
        return help ? 0 : 2;
    }
    try {
        return serve(argv[1], headless);
    } catch (const std::exception& error) {
        std::cerr << "avui-host: " << error.what() << '\n';
        return 2;
    }
}
