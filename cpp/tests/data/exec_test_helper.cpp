// Cross-platform child process used by the AVUI-DAT-012…015 conformance
// tests. It deliberately has no AVUI dependency so process supervision is
// tested against a separate executable rather than a test-only callback.
#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <string>
#include <thread>

#ifdef _WIN32
#if !defined(_WIN32_WINNT) || _WIN32_WINNT < 0x0601
#undef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <fcntl.h>
#include <io.h>
#include <avui/portable/windows.hpp>
#else
#include <sys/types.h>
#include <unistd.h>
#endif

namespace {

int number(const char* spelling) {
    try {
        return std::stoi(spelling);
    } catch (...) {
        return -1;
    }
}

int write_sentinel(const char* path, int delay_ms) {
    std::this_thread::sleep_for(std::chrono::milliseconds(delay_ms));
    std::ofstream stream(path, std::ios::binary);
    stream << "survived";
    return stream ? 0 : 3;
}

#ifdef _WIN32

std::wstring wide(const char* input) {
    const int required = ::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS,
                                               input, -1, nullptr, 0);
    if (required <= 1) {
        return {};
    }
    std::wstring output(static_cast<std::size_t>(required), L'\0');
    (void)::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, input, -1,
                                output.data(), required);
    output.resize(static_cast<std::size_t>(required - 1));
    return output;
}

int spawn_sentinel(const char* self, const char* path, int delay_ms) {
    const std::wstring executable = wide(self);
    const std::wstring sentinel = wide(path);
    std::wstring command = L"\"" + executable + L"\" write-sentinel \"" +
                           sentinel + L"\" " + std::to_wstring(delay_ms);
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION process{};
    if (!::CreateProcessW(executable.c_str(), command.data(), nullptr, nullptr,
                          FALSE, CREATE_NO_WINDOW, nullptr, nullptr, &startup,
                          &process)) {
        return 4;
    }
    ::CloseHandle(process.hThread);
    ::CloseHandle(process.hProcess);
    std::cout << "spawned\n" << std::flush;
    std::this_thread::sleep_for(std::chrono::seconds(30));
    return 0;
}

int print_console_size(const char* prefix) {
    CONSOLE_SCREEN_BUFFER_INFO info{};
    if (!::GetConsoleScreenBufferInfo(::GetStdHandle(STD_OUTPUT_HANDLE),
                                      &info)) {
        return 5;
    }
    const int width = info.srWindow.Right - info.srWindow.Left + 1;
    const int height = info.srWindow.Bottom - info.srWindow.Top + 1;
    std::cout << prefix << ':' << width << 'x' << height << '\n' << std::flush;
    return 0;
}

int conpty_dialog() {
    if (print_console_size("ready") != 0) {
        return 5;
    }
    std::string line;
    while (std::getline(std::cin, line)) {
        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        if (line == "exit") {
            std::cout << "bye\n" << std::flush;
            return 0;
        }
        if (line == "size") {
            if (print_console_size("size") != 0) {
                return 5;
            }
            continue;
        }
        std::cout << "echo:" << line << '\n' << std::flush;
    }
    return 0;
}

#else

int spawn_sentinel(const char* self, const char* path, int delay_ms) {
    const pid_t child = ::fork();
    if (child < 0) {
        return 4;
    }
    if (child == 0) {
        const std::string delay = std::to_string(delay_ms);
        ::execl(self, self, "write-sentinel", path, delay.c_str(), nullptr);
        ::_exit(127);
    }
    std::cout << "spawned\n" << std::flush;
    std::this_thread::sleep_for(std::chrono::seconds(30));
    return 0;
}

#endif

} // namespace

int main(int argc, char** argv) {
#ifdef _WIN32
    (void)::_setmode(::_fileno(stdout), _O_BINARY);
    (void)::_setmode(::_fileno(stderr), _O_BINARY);
#endif
    if (argc < 2) {
        return 2;
    }
    const std::string mode = argv[1];
    if (mode == "echo-args") {
        for (int index = 2; index < argc; ++index) {
            std::cout << argv[index] << '\n';
        }
        return 0;
    }
    if (mode == "echo-args-framed") {
        for (int index = 2; index < argc; ++index) {
            const std::string value = argv[index];
            std::cout << value.size() << ':' << value << '\n';
        }
        return 0;
    }
    if (mode == "exit" && argc == 3) {
        return number(argv[2]);
    }
    if (mode == "both" && argc == 3) {
        std::cout << "stdout-marker\n";
        std::cerr << "stderr-marker\n";
        return number(argv[2]);
    }
    if (mode == "stderr" && argc == 4) {
        const int bytes = number(argv[2]);
        for (int index = 0; index < bytes; ++index) {
            std::cerr.put('x');
        }
        return number(argv[3]);
    }
    if (mode == "output" && argc == 3) {
        const int bytes = number(argv[2]);
        const std::string chunk(4096, 'x');
        for (int written = 0; written < bytes;) {
            const int count = std::min<int>(bytes - written, chunk.size());
            std::cout.write(chunk.data(), count);
            written += count;
        }
        return 0;
    }
    if (mode == "sleep" && argc == 3) {
        std::this_thread::sleep_for(std::chrono::milliseconds(number(argv[2])));
        return 0;
    }
    if (mode == "env" && argc == 3) {
        const char* value = std::getenv(argv[2]);
        if (value != nullptr) {
            std::cout << value << '\n';
        }
        return value != nullptr ? 0 : 1;
    }
    if (mode == "write-sentinel" && argc == 4) {
        return write_sentinel(argv[2], number(argv[3]));
    }
    if (mode == "spawn-sentinel" && argc == 4) {
        return spawn_sentinel(argv[0], argv[2], number(argv[3]));
    }
#ifdef _WIN32
    if (mode == "conpty-dialog" && argc == 2) {
        return conpty_dialog();
    }
#endif
    return 2;
}
