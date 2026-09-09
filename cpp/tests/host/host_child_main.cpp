// Test child binary standing in for `avui-host` in process-level tests.
// Modes (argv[1]):
//   serve        full HostServer over the launch-environment channel
//   serve-audit  serve + report the inherited descriptor table once Ready
//   hang         handshake, then never answer heartbeats
//   violate      handshake, then emit an oversize frame (fatal framing)
//   crash-now    abort before any byte
//   crash-on-op  handshake, await the first HOST_OP, then abort
#ifndef _WIN32

#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <string>
#include <thread>
#include <unistd.h>
#include <vector>

#include <sys/socket.h>

#include <avui/commands/commands.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/host/process.hpp>
#include <avui/host/server.hpp>
#include <avui/runtime/application.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>

namespace {

using namespace avui; // NOLINT
namespace host = avui::host;
namespace control = avui::control;

int channel_fd() {
  const char *mode = ::getenv(host::kHostChannelModeEnv);
  if (mode != nullptr && std::string(mode) == "stdio") {
    return STDIN_FILENO;
  }
  const char *value = ::getenv(host::kHostIpcFdEnv);
  if (value == nullptr) {
    std::fprintf(stderr, "host-child: missing channel environment\n");
    std::exit(2);
  }
  return std::atoi(value);
}

void write_all(int fd, const std::vector<std::uint8_t> &bytes) {
  std::size_t offset = 0;
  while (offset < bytes.size()) {
    const ssize_t written =
        ::send(fd, bytes.data() + offset, bytes.size() - offset, 0);
    if (written <= 0) {
      std::exit(3);
    }
    offset += static_cast<std::size_t>(written);
  }
}

IpcFrame read_frame(int fd) {
  IpcFrameDecoder decoder;
  while (true) {
    char buffer[4096];
    const ssize_t received = ::recv(fd, buffer, sizeof(buffer), 0);
    if (received <= 0) {
      std::exit(4); // parent closed the channel: exit silently
    }
    IpcDecodeBatch batch = decoder.feed(
        std::string_view(buffer, static_cast<std::size_t>(received)));
    if (!batch.frames.empty()) {
      return std::move(batch.frames.front());
    }
  }
}

void manual_handshake(int fd) {
  const IpcFrame hello_frame = read_frame(fd);
  const IpcHello hello =
      ipc_hello_from_json(decode_ipc_json(hello_frame.payload));
  IpcHandshakeConfig config;
  config.run_id = "child-run";
  config.theme_digest = "none";
  config.capabilities = hello.capabilities;
  const IpcWelcome welcome = negotiate_ipc_hello(hello, config);
  IpcFrame response;
  response.type = IpcMessageType::Welcome;
  response.payload = encode_ipc_json(ipc_welcome_to_json(welcome));
  write_all(fd, encode_ipc_frame(response));
}

[[noreturn]] void sleep_forever() {
  while (true) {
    std::this_thread::sleep_for(std::chrono::seconds(60));
  }
}

std::vector<int> inherited_fds() {
  std::vector<int> fds;
  for (int fd = 0; fd < 64; ++fd) {
    if (::fcntl(fd, F_GETFD) >= 0) {
      fds.push_back(fd);
    }
  }
  return fds;
}

int serve(bool audit) {
  SystemClock clock;
  Application application("demo", clock);
  application.views().add("main");
  WidgetTree::Config tree_config;
  tree_config.queue = &application.queue();
  tree_config.address_prefix = "avui://app/demo/view/main/widget/";
  WidgetConfig root_config;
  root_config.id = "root";
  root_config.type_name = "Stack";
  auto tree = std::make_unique<WidgetTree>(tree_config);
  tree->mount_root(std::make_unique<Widget>(std::move(root_config)));
  application.queue().drain(4096);
  auto resolver = std::make_shared<control::RuntimeControlObjectResolver>(
      application, *tree, "main", control::RuntimeControlObjectSources{});
  control::ControlDispatcher dispatcher(application.queue(),
                                        application.scheduler(), resolver);

  host::HostServerConfig config;
  config.app_address = "avui://app/demo";
  config.run_id = "child-run";
  config.heartbeat_period_ms = 250;
  std::atomic<bool> stop{false};
  host::HostServerCallbacks callbacks;
  callbacks.on_shutdown = [&stop](const std::string &) { stop = true; };
  host::HostServer server(application.queue(), application.scheduler(), clock,
                          dispatcher, std::move(config), std::move(callbacks));
  server.attach(
      host::host_server_channel_from_environment(application.queue()));

  bool audited = false;
  while (!stop.load()) {
    application.scheduler().run_due();
    application.queue().drain(4096);
    if (audit && !audited && server.state() == host::HostServerState::Ready) {
      audited = true;
      nlohmann::json fds = nlohmann::json::array();
      for (const int fd : inherited_fds()) {
        fds.push_back(fd);
      }
      server.send_event({{"$schema", "avui.ipc.event/v1"},
                         {"channel", "host.audit"},
                         {"record",
                          {{"fds", std::move(fds)},
                           {"channel_is_tty", ::isatty(channel_fd()) != 0}}}});
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
  }
  server.close("shutdown");
  return 0;
}

} // namespace

int main(int argc, char **argv) {
  if (argc < 2) {
    return 2;
  }
  const std::string mode = argv[1];
  if (mode == "serve") {
    return serve(false);
  }
  if (mode == "serve-audit") {
    return serve(true);
  }
  if (mode == "hang") {
    manual_handshake(channel_fd());
    sleep_forever();
  }
  if (mode == "violate") {
    manual_handshake(channel_fd());
    // Declared length beyond ipc.max_frame: an unrecoverable framing
    // error for the peer.
    write_all(channel_fd(), {0x7f, 0xff, 0xff, 0xff});
    sleep_forever();
  }
  if (mode == "crash-now") {
    std::abort();
  }
  if (mode == "crash-on-op") {
    manual_handshake(channel_fd());
    const IpcFrame op = read_frame(channel_fd());
    if (op.type != IpcMessageType::HostOp) {
      return 5;
    }
    std::abort();
  }
  return 2;
}

#else
int main() { return 2; }
#endif
