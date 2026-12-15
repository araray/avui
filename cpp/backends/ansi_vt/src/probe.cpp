#include "probe.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <cstdlib>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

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
#include <windows.h>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#include <nlohmann/json.hpp>

namespace avui::backend::ansi_vt {
namespace {

constexpr std::size_t kMaxProbeBytes = 64 * 1024;
constexpr std::size_t kMaxCacheBytes = 64 * 1024;
constexpr std::size_t kMaxCacheEntries = 64;
constexpr std::size_t kMaxTerminalKeyBytes = 256;
constexpr std::size_t kMaxTerminalProgramBytes = 256;

bool digits_and_semicolons(std::string_view value) {
    return !value.empty() &&
           std::all_of(value.begin(), value.end(), [](char c) {
               return (c >= '0' && c <= '9') || c == ';';
           });
}

bool parse_positive_int(std::string_view value, int& out) {
    if (value.empty()) {
        return false;
    }
    const auto result =
        std::from_chars(value.data(), value.data() + value.size(), out);
    return result.ec == std::errc() &&
           result.ptr == value.data() + value.size() && out > 0;
}

bool parse_position(std::string_view body, std::pair<int, int>& position) {
    const std::size_t separator = body.find(';');
    if (separator == std::string_view::npos ||
        body.find(';', separator + 1) != std::string_view::npos) {
        return false;
    }
    return parse_positive_int(body.substr(0, separator), position.first) &&
           parse_positive_int(body.substr(separator + 1), position.second);
}

// BCK-017: parse an exact DECRQM ``?<mode>;<setting>$`` reply body.
bool parse_mode_reply(std::string_view body, int& mode, int& setting) {
    if (body.empty() || body.front() != '?') {
        return false;
    }
    const std::string_view rest = body.substr(1);
    if (rest.empty() || rest.back() != '$') {
        return false;
    }
    const std::string_view fields = rest.substr(0, rest.size() - 1);
    const std::size_t separator = fields.find(';');
    if (separator == std::string_view::npos ||
        fields.find(';', separator + 1) != std::string_view::npos) {
        return false;
    }
    const std::string_view setting_field = fields.substr(separator + 1);
    if (setting_field.size() != 1 || setting_field[0] < '0' ||
        setting_field[0] > '9') {
        return false;
    }
    setting = setting_field[0] - '0';
    return parse_positive_int(fields.substr(0, separator), mode);
}

// BCK-018: parse an exact in-band ``48;<rows>;<cols>;<ph>;<pw>`` report.
bool parse_window_report(std::string_view body, PixelSize& size) {
    std::array<std::string_view, 6> fields{};
    std::size_t count = 0;
    std::size_t start = 0;
    while (count < fields.size()) {
        const std::size_t separator = body.find(';', start);
        if (separator == std::string_view::npos) {
            fields[count++] = body.substr(start);
            break;
        }
        fields[count++] = body.substr(start, separator - start);
        start = separator + 1;
    }
    if (count != 5) {
        return false;
    }
    int report = 0;
    int rows = 0;
    int columns = 0;
    int pixel_height = 0;
    int pixel_width = 0;
    if (!parse_positive_int(fields[0], report) || report != 48 ||
        !parse_positive_int(fields[1], rows) ||
        !parse_positive_int(fields[2], columns) ||
        !parse_positive_int(fields[3], pixel_height) ||
        !parse_positive_int(fields[4], pixel_width)) {
        return false;
    }
    size.width = pixel_width;
    size.height = pixel_height;
    return true;
}

bool safe_program_name(std::string_view value) {
    if (value.empty() || value.size() > kMaxTerminalProgramBytes) {
        return false;
    }
    return std::all_of(value.begin(), value.end(), [](unsigned char byte) {
        return byte >= 0x20 && byte <= 0x7E;
    });
}

std::string ascii_lower(std::string value) {
    for (char& c : value) {
        if (c >= 'A' && c <= 'Z') {
            c = static_cast<char>(c - 'A' + 'a');
        }
    }
    return value;
}

ProbeRun parse_probe_responses(std::string_view input, bool width_requested,
                             bool modes_requested) {
    ProbeRun run;
    run.results.enabled = true;
    bool da1 = false;
    bool xtversion = false;
    bool kitty = false;
    bool modes_replied = false;
    std::vector<std::pair<int, int>> positions;

    std::size_t offset = 0;
    while (offset < input.size()) {
        if (input[offset] != '\x1b' || offset + 1 >= input.size()) {
            run.preserved_input.push_back(input[offset++]);
            continue;
        }

        if (input[offset + 1] == '[') {
            std::size_t final = offset + 2;
            while (final < input.size()) {
                const unsigned char byte =
                    static_cast<unsigned char>(input[final]);
                if (byte >= 0x40 && byte <= 0x7E) {
                    break;
                }
                ++final;
            }
            if (final >= input.size()) {
                run.preserved_input.append(input.substr(offset));
                break;
            }
            const char final_byte = input[final];
            const std::string_view body =
                input.substr(offset + 2, final - offset - 2);
            bool consumed = false;
            if (final_byte == 'c' && !body.empty() && body.front() == '?' &&
                digits_and_semicolons(body.substr(1))) {
                da1 = true;
                run.results.cursor_control = true;
                consumed = true;
            } else if (final_byte == 'u' && !body.empty() &&
                       body.front() == '?' &&
                       digits_and_semicolons(body.substr(1))) {
                kitty = true;
                run.results.keyboard_protocol = KeyboardProtocol::Kitty;
                consumed = true;
            } else if (final_byte == 'R' && width_requested) {
                std::pair<int, int> position;
                if (parse_position(body, position)) {
                    positions.push_back(position);
                    consumed = true;
                }
            } else if (final_byte == 'y' && modes_requested) {
                int mode = 0;
                int setting = 0;
                if (parse_mode_reply(body, mode, setting) &&
                    (mode == 2026 || mode == 2048)) {
                    const bool affirmed =
                        setting == 1 || setting == 2 || setting == 3;
                    modes_replied = true;
                    if (mode == 2026) {
                        run.results.synchronized_output = affirmed;
                    } else {
                        run.results.in_band_resize = affirmed;
                    }
                    consumed = true;
                }
            } else if (final_byte == 't' && modes_requested) {
                PixelSize size;
                if (parse_window_report(body, size)) {
                    run.results.pixel_size = size;
                    modes_replied = true;
                    consumed = true;
                }
            }
            if (!consumed) {
                run.preserved_input.append(input.substr(offset,
                                                        final - offset + 1));
            }
            offset = final + 1;
            continue;
        }

        if (input[offset + 1] == 'P') {
            const std::size_t end = input.find("\x1b\\", offset + 2);
            if (end == std::string_view::npos) {
                run.preserved_input.append(input.substr(offset));
                break;
            }
            const std::string_view body =
                input.substr(offset + 2, end - offset - 2);
            if (body.rfind(">|", 0) == 0 &&
                safe_program_name(body.substr(2))) {
                xtversion = true;
                run.results.terminal_program = std::string(body.substr(2));
                const std::string lowered =
                    ascii_lower(*run.results.terminal_program);
                const bool modern =
                    lowered.find("kitty") != std::string::npos ||
                    lowered.find("wezterm") != std::string::npos ||
                    lowered.find("foot") != std::string::npos ||
                    lowered.find("iterm") != std::string::npos;
                const bool hyperlinks =
                    modern || lowered.find("vte") != std::string::npos;
                // BCK-017: a DECRQM reply outranks name inference; the
                // marker only fills the gap when no query answered.
                if (modern && !run.results.synchronized_output.has_value()) {
                    run.results.synchronized_output = true;
                }
                if (hyperlinks) {
                    run.results.hyperlinks = true;
                }
                if (modern) {
                    // BCK-020: only modern OSC52-capable programs affirm
                    // the clipboard; vte keeps the hyperlinks-only answer.
                    run.results.clipboard = true;
                }
            } else {
                run.preserved_input.append(
                    input.substr(offset, end - offset + 2));
            }
            offset = end + 2;
            continue;
        }

        run.preserved_input.push_back(input[offset++]);
    }

    bool width = false;
    if (width_requested && positions.size() >= 2 &&
        positions[0].first == positions[1].first) {
        const int emoji_columns = positions[0].second - 1;
        const int ambiguous_columns =
            positions[1].second - positions[0].second;
        if ((emoji_columns == 1 || emoji_columns == 2) &&
            (ambiguous_columns == 1 || ambiguous_columns == 2)) {
            run.results.emoji_wide = emoji_columns == 2;
            run.results.ambiguous_width = ambiguous_columns == 2
                                              ? AmbiguousWidth::Wide
                                              : AmbiguousWidth::Narrow;
            width = true;
        }
    }

    if (da1)
        run.results.completed.emplace_back("da1");
    if (xtversion)
        run.results.completed.emplace_back("xtversion");
    if (width)
        run.results.completed.emplace_back("width");
    if (kitty)
        run.results.completed.emplace_back("kitty-keyboard");
    if (modes_replied)
        run.results.completed.emplace_back("modes");
    return run;
}

std::string probe_query(bool width, bool modes) {
    // The live path enters the alternate screen before displaying width-test
    // glyphs. AnsiVtBackend keeps it active after discovery and its normal
    // startup sequence reasserts the same known state.
    std::string query =
        "\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m\x1b[c\x1b[>q";
    if (width) {
        query += "\x1b" "7\x1b[1;1H😀\x1b[6n¡\x1b[6n\x1b" "8";
    }
    if (modes) {
        // BCK-017/018: bounded DECRQSS mode queries. Apple_Terminal is
        // suppressed by the caller, which never sets modes=true for it.
        query += "\x1b[?2026$p\x1b[?2048$p";
    }
    query += "\x1b[?u";
    return query;
}

std::optional<std::string>
read_cache_bytes(const std::filesystem::path& path) {
#ifdef _WIN32
    HANDLE file = ::CreateFileW(
        path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (file == INVALID_HANDLE_VALUE) {
        return std::nullopt;
    }
    FILE_ATTRIBUTE_TAG_INFO attributes{};
    LARGE_INTEGER size{};
    if (!::GetFileInformationByHandleEx(file, FileAttributeTagInfo,
                                        &attributes, sizeof(attributes)) ||
        (attributes.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 ||
        (attributes.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0 ||
        !::GetFileSizeEx(file, &size) || size.QuadPart < 0 ||
        static_cast<std::uint64_t>(size.QuadPart) > kMaxCacheBytes) {
        ::CloseHandle(file);
        return std::nullopt;
    }
    std::string bytes(static_cast<std::size_t>(size.QuadPart), '\0');
    std::size_t offset = 0;
    while (offset < bytes.size()) {
        const DWORD wanted = static_cast<DWORD>(std::min<std::size_t>(
            bytes.size() - offset, static_cast<std::size_t>(MAXDWORD)));
        DWORD received = 0;
        if (!::ReadFile(file, bytes.data() + offset, wanted, &received,
                        nullptr) || received == 0) {
            ::CloseHandle(file);
            return std::nullopt;
        }
        offset += received;
    }
    ::CloseHandle(file);
    return bytes;
#else
    int flags = O_RDONLY | O_CLOEXEC;
#ifdef O_NOFOLLOW
    flags |= O_NOFOLLOW;
#endif
    const int fd = ::open(path.c_str(), flags);
    if (fd < 0) {
        return std::nullopt;
    }
    struct stat info {};
    if (::fstat(fd, &info) < 0 || !S_ISREG(info.st_mode) ||
        info.st_uid != ::geteuid() || (info.st_mode & 0022) != 0 ||
        info.st_size < 0 ||
        static_cast<std::uint64_t>(info.st_size) > kMaxCacheBytes) {
        ::close(fd);
        return std::nullopt;
    }
    std::string bytes(static_cast<std::size_t>(info.st_size), '\0');
    std::size_t offset = 0;
    while (offset < bytes.size()) {
        const ssize_t count =
            ::read(fd, bytes.data() + offset, bytes.size() - offset);
        if (count > 0) {
            offset += static_cast<std::size_t>(count);
        } else if (count < 0 && errno == EINTR) {
            continue;
        } else {
            ::close(fd);
            return std::nullopt;
        }
    }
    ::close(fd);
    return bytes;
#endif
}

std::optional<nlohmann::json>
read_cache_document(const std::filesystem::path& path) {
    const std::optional<std::string> bytes = read_cache_bytes(path);
    if (!bytes.has_value()) {
        return std::nullopt;
    }
    try {
        nlohmann::json document = nlohmann::json::parse(*bytes);
        if (!document.is_object() || document.value("version", 0) != 1 ||
            !document.contains("entries") ||
            !document.at("entries").is_object()) {
            return std::nullopt;
        }
        return document;
    } catch (const nlohmann::json::exception&) {
        return std::nullopt;
    }
}

std::optional<bool> optional_bool(const nlohmann::json& value,
                                  const char* key) {
    if (!value.contains(key)) {
        return std::nullopt;
    }
    if (!value.at(key).is_boolean()) {
        throw std::invalid_argument("invalid cached boolean");
    }
    return value.at(key).get<bool>();
}

nlohmann::json probe_to_json(const ActiveProbeResults& results) {
    nlohmann::json value{{"completed", results.completed}};
    const auto put = [&value](const char* key, const auto& optional) {
        if (optional.has_value()) {
            value[key] = *optional;
        }
    };
    put("cursor_control", results.cursor_control);
    put("emoji_wide", results.emoji_wide);
    put("synchronized_output", results.synchronized_output);
    put("hyperlinks", results.hyperlinks);
    put("clipboard", results.clipboard);
    put("terminal_program", results.terminal_program);
    put("in_band_resize", results.in_band_resize);
    if (results.ambiguous_width.has_value()) {
        value["ambiguous_width"] =
            *results.ambiguous_width == AmbiguousWidth::Wide ? "wide"
                                                              : "narrow";
    }
    if (results.keyboard_protocol.has_value()) {
        value["keyboard_protocol"] =
            *results.keyboard_protocol == KeyboardProtocol::Kitty ? "kitty"
                                                                   : "legacy";
    }
    if (results.pixel_size.has_value()) {
        value["pixel_size"] = {{"width", results.pixel_size->width},
                               {"height", results.pixel_size->height}};
    }
    return value;
}

std::optional<ActiveProbeResults> probe_from_json(const nlohmann::json& value) {
    try {
        if (!value.is_object() || !value.contains("completed") ||
            !value.at("completed").is_array() ||
            value.at("completed").size() > 5) {
            return std::nullopt;
        }
        static const std::array<std::string_view, 5> allowed = {
            "da1", "xtversion", "width", "kitty-keyboard", "modes"};
        ActiveProbeResults results;
        results.cached = true;
        std::size_t last_index = 0;
        bool first_name = true;
        for (const auto& item : value.at("completed")) {
            if (!item.is_string()) {
                return std::nullopt;
            }
            const std::string name = item.get<std::string>();
            const auto found = std::find(allowed.begin(), allowed.end(), name);
            if (found == allowed.end()) {
                return std::nullopt;
            }
            const std::size_t index =
                static_cast<std::size_t>(std::distance(allowed.begin(), found));
            if (!first_name && index <= last_index) {
                return std::nullopt;
            }
            first_name = false;
            last_index = index;
            results.completed.push_back(name);
        }
        if (results.completed.empty()) {
            return std::nullopt;
        }
        results.cursor_control = optional_bool(value, "cursor_control");
        results.emoji_wide = optional_bool(value, "emoji_wide");
        results.synchronized_output =
            optional_bool(value, "synchronized_output");
        results.hyperlinks = optional_bool(value, "hyperlinks");
        results.clipboard = optional_bool(value, "clipboard");
        results.in_band_resize = optional_bool(value, "in_band_resize");
        if (value.contains("ambiguous_width")) {
            const std::string width = value.at("ambiguous_width").get<std::string>();
            if (width != "narrow" && width != "wide") {
                return std::nullopt;
            }
            results.ambiguous_width = width == "wide" ? AmbiguousWidth::Wide
                                                        : AmbiguousWidth::Narrow;
        }
        if (value.contains("keyboard_protocol")) {
            const std::string protocol =
                value.at("keyboard_protocol").get<std::string>();
            if (protocol != "legacy" && protocol != "kitty") {
                return std::nullopt;
            }
            results.keyboard_protocol =
                protocol == "kitty" ? KeyboardProtocol::Kitty
                                     : KeyboardProtocol::Legacy;
        }
        if (value.contains("terminal_program")) {
            const std::string program =
                value.at("terminal_program").get<std::string>();
            if (!safe_program_name(program)) {
                return std::nullopt;
            }
            results.terminal_program = program;
        }
        if (value.contains("pixel_size")) {
            const nlohmann::json& pixel = value.at("pixel_size");
            if (!pixel.is_object() || !pixel.contains("width") ||
                !pixel.contains("height") ||
                !pixel.at("width").is_number_integer() ||
                !pixel.at("height").is_number_integer()) {
                return std::nullopt;
            }
            results.pixel_size =
                PixelSize{pixel.at("width").get<std::int64_t>(),
                          pixel.at("height").get<std::int64_t>()};
        }
        return results;
    } catch (const nlohmann::json::exception&) {
        return std::nullopt;
    } catch (const std::invalid_argument&) {
        return std::nullopt;
    }
}

bool secure_parent(const std::filesystem::path& parent) {
#ifdef _WIN32
    const DWORD attributes = ::GetFileAttributesW(parent.c_str());
    return attributes != INVALID_FILE_ATTRIBUTES &&
           (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0 &&
           (attributes & FILE_ATTRIBUTE_REPARSE_POINT) == 0;
#else
    struct stat info {};
    return ::lstat(parent.c_str(), &info) == 0 && S_ISDIR(info.st_mode) &&
           info.st_uid == ::geteuid() && (info.st_mode & 0022) == 0;
#endif
}

#ifdef _WIN32
bool write_all_handle(HANDLE file, std::string_view bytes) {
    std::size_t offset = 0;
    while (offset < bytes.size()) {
        const DWORD wanted = static_cast<DWORD>(std::min<std::size_t>(
            bytes.size() - offset, static_cast<std::size_t>(MAXDWORD)));
        DWORD written = 0;
        if (!::WriteFile(file, bytes.data() + offset, wanted, &written,
                         nullptr) || written == 0) {
            return false;
        }
        offset += written;
    }
    return true;
}
#else
bool write_all_fd(int fd, std::string_view bytes) {
    std::size_t offset = 0;
    while (offset < bytes.size()) {
        const ssize_t count =
            ::write(fd, bytes.data() + offset, bytes.size() - offset);
        if (count > 0) {
            offset += static_cast<std::size_t>(count);
        } else if (count < 0 && errno == EINTR) {
            continue;
        } else {
            return false;
        }
    }
    return true;
}
#endif

} // namespace

ProbeRun run_active_probes(TerminalTransport& terminal, const Clock& clock,
                           std::int64_t timeout_ms, bool probe_width,
                           bool probe_modes) {
    if (timeout_ms <= 0) {
        throw std::invalid_argument("active probe timeout must be positive");
    }
    if (timeout_ms > CapabilityProfile::kProbeTimeoutMs) {
        throw std::invalid_argument(
            "active probe timeout must stay within the 100 ms budget");
    }
    ProbeRun run;
    run.results.enabled = true;
    if (!terminal.write_all(probe_query(probe_width, probe_modes))) {
        return run;
    }

    std::string input;
    input.reserve(4096);
    bool end_of_input = false;
    const std::int64_t deadline = clock.now_ms() + timeout_ms;
    while (input.size() < kMaxProbeBytes) {
        const ReadResult read = terminal.read(
            std::min<std::size_t>(4096, kMaxProbeBytes - input.size()));
        if (read.status == ReadStatus::Data) {
            input += read.bytes;
            continue;
        }
        if (read.status == ReadStatus::EndOfInput) {
            end_of_input = true;
            break;
        }
        const std::int64_t remaining = deadline - clock.now_ms();
        if (remaining <= 0 || !terminal.wait_readable(remaining)) {
            break;
        }
    }
    ProbeRun parsed = parse_probe_responses(input, probe_width, probe_modes);
    parsed.end_of_input = end_of_input;
    return parsed;
}

std::filesystem::path default_probe_cache_path() {
#ifdef _WIN32
    if (const wchar_t* local = ::_wgetenv(L"LOCALAPPDATA")) {
        if (*local != L'\0') {
            return std::filesystem::path(local) / L"AVUI" /
                   L"terminal-probes.json";
        }
    }
    return {};
#else
    if (const char* xdg = std::getenv("XDG_CACHE_HOME")) {
        if (*xdg != '\0') {
            return std::filesystem::path(xdg) / "avui" /
                   "terminal-probes.json";
        }
    }
    if (const char* home = std::getenv("HOME")) {
        if (*home != '\0') {
            return std::filesystem::path(home) / ".cache" / "avui" /
                   "terminal-probes.json";
        }
    }
    return {};
#endif
}

std::optional<ActiveProbeResults>
load_probe_cache(const std::filesystem::path& path,
                 const std::string& terminal_key) noexcept {
    if (path.empty() || terminal_key.empty() ||
        terminal_key.size() > kMaxTerminalKeyBytes) {
        return std::nullopt;
    }
    try {
        const auto document = read_cache_document(path);
        if (!document.has_value()) {
            return std::nullopt;
        }
        const auto& entries = document->at("entries");
        if (!entries.contains(terminal_key)) {
            return std::nullopt;
        }
        return probe_from_json(entries.at(terminal_key));
    } catch (...) {
        return std::nullopt;
    }
}

void store_probe_cache(const std::filesystem::path& path,
                       const std::string& terminal_key,
                       const ActiveProbeResults& results) noexcept {
    if (path.empty() || terminal_key.empty() ||
        terminal_key.size() > kMaxTerminalKeyBytes ||
        results.completed.empty()) {
        return;
    }
    try {
        const std::filesystem::path parent = path.parent_path();
        if (parent.empty()) {
            return;
        }
        std::error_code error;
        const bool existed = std::filesystem::exists(parent, error);
        if (error) {
            return;
        }
        if (!existed) {
            if (!std::filesystem::create_directories(parent, error) || error) {
                return;
            }
#ifndef _WIN32
            std::filesystem::permissions(
                parent, std::filesystem::perms::owner_all,
                std::filesystem::perm_options::replace, error);
            if (error) {
                return;
            }
#endif
        }
        if (!secure_parent(parent)) {
            return;
        }

        nlohmann::json document =
            read_cache_document(path).value_or(
                nlohmann::json{{"version", 1}, {"entries", nlohmann::json::object()}});
        nlohmann::json& entries = document["entries"];
        entries[terminal_key] = probe_to_json(results);
        while (entries.size() > kMaxCacheEntries) {
            auto first = entries.begin();
            if (first.key() == terminal_key && entries.size() > 1) {
                ++first;
            }
            entries.erase(first);
        }
        const std::string bytes = document.dump();
        if (bytes.size() > kMaxCacheBytes) {
            return;
        }

        std::filesystem::path temporary;
#ifdef _WIN32
        HANDLE file = INVALID_HANDLE_VALUE;
        for (int attempt = 0; attempt < 8 && file == INVALID_HANDLE_VALUE;
             ++attempt) {
            temporary = path;
            temporary += L".tmp." + std::to_wstring(::GetCurrentProcessId()) +
                         L"." + std::to_wstring(attempt);
            file = ::CreateFileW(
                temporary.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW,
                FILE_ATTRIBUTE_NORMAL | FILE_FLAG_WRITE_THROUGH, nullptr);
            if (file == INVALID_HANDLE_VALUE) {
                const DWORD code = ::GetLastError();
                if (code != ERROR_FILE_EXISTS && code != ERROR_ALREADY_EXISTS) {
                    return;
                }
            }
        }
        if (file == INVALID_HANDLE_VALUE) {
            return;
        }
        const bool written =
            write_all_handle(file, bytes) && ::FlushFileBuffers(file) != FALSE;
        const bool closed = ::CloseHandle(file) != FALSE;
        if (!written || !closed ||
            !::MoveFileExW(temporary.c_str(), path.c_str(),
                           MOVEFILE_REPLACE_EXISTING |
                               MOVEFILE_WRITE_THROUGH)) {
            (void)::DeleteFileW(temporary.c_str());
        }
#else
        int fd = -1;
        for (int attempt = 0; attempt < 8 && fd < 0; ++attempt) {
            temporary = path;
            temporary += ".tmp." + std::to_string(::getpid()) + "." +
                         std::to_string(attempt);
            fd = ::open(temporary.c_str(),
                        O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
            if (fd < 0 && errno != EEXIST) {
                return;
            }
        }
        if (fd < 0) {
            return;
        }
        const bool written = write_all_fd(fd, bytes) && ::fsync(fd) == 0;
        const bool closed = ::close(fd) == 0;
        if (!written || !closed || ::rename(temporary.c_str(), path.c_str()) < 0) {
            (void)::unlink(temporary.c_str());
        }
#endif
    } catch (...) {
        // Cache is an optional acceleration. Discovery degrades without it.
    }
}

} // namespace avui::backend::ansi_vt
