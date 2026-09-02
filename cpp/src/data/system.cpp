// Bounded native system-provider snapshots — Table 7.7 (AVUI-DAT-010).
#include <avui/data/command.hpp>

#include <algorithm>
#include <charconv>
#include <cmath>
#include <cstddef>
#include <fstream>
#include <limits>
#include <set>
#include <sstream>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/text/utf8.hpp>

#ifdef __APPLE__
#include <ifaddrs.h>
#include <libproc.h>
#include <mach/mach.h>
#include <mach/mach_host.h>
#include <mach/processor_info.h>
#include <mach/vm_statistics.h>
#include <net/if.h>
#include <sys/resource.h>
#include <sys/statvfs.h>
#include <sys/sysctl.h>
#include <unistd.h>
#endif

#ifdef __APPLE__

namespace avui::data {
namespace {

extern const std::size_t kMaxInterfaces;
extern const std::size_t kMaxLogicalCpus;
extern const std::size_t kMaxInterfaceNameBytes;

PollResult system_failure(SystemMetric metric, std::string message);
PollResult system_good(SystemMetric metric, nlohmann::json value,
                       std::uint64_t bytes);
bool checked_multiply(std::uint64_t left, std::uint64_t right,
                      std::uint64_t& output);
bool checked_add(std::uint64_t left, std::uint64_t right,
                 std::uint64_t& output);
bool add_to(std::uint64_t value, std::uint64_t& total);

PollResult collect_darwin_cpu() {
    natural_t processor_count = 0;
    processor_info_array_t raw_info = nullptr;
    mach_msg_type_number_t info_count = 0;
    const kern_return_t queried = ::host_processor_info(
        ::mach_host_self(), PROCESSOR_CPU_LOAD_INFO, &processor_count,
        &raw_info, &info_count);
    if (queried != KERN_SUCCESS || raw_info == nullptr ||
        processor_count == 0 || processor_count > kMaxLogicalCpus ||
        info_count !=
            processor_count * PROCESSOR_CPU_LOAD_INFO_COUNT) {
        if (raw_info != nullptr) {
            (void)::vm_deallocate(
                ::mach_task_self(), reinterpret_cast<vm_address_t>(raw_info),
                static_cast<vm_size_t>(info_count) * sizeof(integer_t));
        }
        return system_failure(SystemMetric::Cpu,
                              "system: CPU counter query failed");
    }

    const auto* cpu_info =
        reinterpret_cast<processor_cpu_load_info_t>(raw_info);
    std::uint64_t user = 0;
    std::uint64_t system = 0;
    std::uint64_t idle = 0;
    bool valid = true;
    for (natural_t index = 0; index < processor_count; ++index) {
        valid = valid &&
                add_to(cpu_info[index].cpu_ticks[CPU_STATE_USER], user) &&
                add_to(cpu_info[index].cpu_ticks[CPU_STATE_NICE], user) &&
                add_to(cpu_info[index].cpu_ticks[CPU_STATE_SYSTEM], system) &&
                add_to(cpu_info[index].cpu_ticks[CPU_STATE_IDLE], idle);
    }
    const kern_return_t released = ::vm_deallocate(
        ::mach_task_self(), reinterpret_cast<vm_address_t>(raw_info),
        static_cast<vm_size_t>(info_count) * sizeof(integer_t));
    std::uint64_t total = 0;
    valid = valid && released == KERN_SUCCESS && add_to(user, total) &&
            add_to(system, total) && add_to(idle, total);
    const long ticks = ::sysconf(_SC_CLK_TCK);
    if (!valid || ticks <= 0) {
        return system_failure(SystemMetric::Cpu,
                              "system: malformed CPU counters");
    }
    return system_good(
        SystemMetric::Cpu,
        nlohmann::json{{"logical_count", processor_count},
                       {"tick_hz", static_cast<std::uint64_t>(ticks)},
                       {"user_ticks", user},
                       {"system_ticks", system},
                       {"idle_ticks", idle},
                       {"other_ticks", 0},
                       {"total_ticks", total}},
        0);
}

PollResult collect_darwin_memory() {
    std::uint64_t total = 0;
    std::size_t total_size = sizeof(total);
    if (::sysctlbyname("hw.memsize", &total, &total_size, nullptr, 0) != 0 ||
        total_size != sizeof(total) || total == 0) {
        return system_failure(SystemMetric::Memory,
                              "system: physical memory query failed");
    }

    vm_statistics64_data_t stats{};
    mach_msg_type_number_t count = HOST_VM_INFO64_COUNT;
    if (::host_statistics64(
            ::mach_host_self(), HOST_VM_INFO64,
            reinterpret_cast<host_info64_t>(&stats), &count) != KERN_SUCCESS ||
        count < HOST_VM_INFO64_REV1_COUNT) {
        return system_failure(SystemMetric::Memory,
                              "system: virtual memory query failed");
    }
    const long page_size_value = ::sysconf(_SC_PAGESIZE);
    if (page_size_value <= 0) {
        return system_failure(SystemMetric::Memory,
                              "system: memory page size unavailable");
    }
    const std::uint64_t page_size =
        static_cast<std::uint64_t>(page_size_value);
    std::uint64_t available_pages = stats.free_count;
    if (!add_to(stats.inactive_count, available_pages)) {
        return system_failure(SystemMetric::Memory,
                              "system: memory counters overflow");
    }
    std::uint64_t free_bytes = 0;
    std::uint64_t available_bytes = 0;
    std::uint64_t cached_bytes = 0;
    if (!checked_multiply(stats.free_count, page_size, free_bytes) ||
        !checked_multiply(available_pages, page_size, available_bytes) ||
        !checked_multiply(stats.external_page_count, page_size,
                          cached_bytes)) {
        return system_failure(SystemMetric::Memory,
                              "system: memory counters overflow");
    }
    available_bytes = std::min(available_bytes, total);
    free_bytes = std::min(free_bytes, total);
    cached_bytes = std::min(cached_bytes, total);

    xsw_usage swap{};
    std::size_t swap_size = sizeof(swap);
    if (::sysctlbyname("vm.swapusage", &swap, &swap_size, nullptr, 0) != 0 ||
        swap_size != sizeof(swap) || swap.xsu_avail > swap.xsu_total ||
        swap.xsu_used > swap.xsu_total) {
        return system_failure(SystemMetric::Memory,
                              "system: swap counter query failed");
    }
    return system_good(
        SystemMetric::Memory,
        nlohmann::json{{"total_bytes", total},
                       {"available_bytes", available_bytes},
                       {"used_bytes", total - available_bytes},
                       {"free_bytes", free_bytes},
                       {"cached_bytes", cached_bytes},
                       {"swap_total_bytes", swap.xsu_total},
                       {"swap_free_bytes", swap.xsu_avail}},
        0);
}

std::uint64_t darwin_timeval_ms(const timeval& value, bool& ok) {
    if (value.tv_sec < 0 || value.tv_usec < 0) {
        ok = false;
        return 0;
    }
    std::uint64_t seconds = 0;
    std::uint64_t result = 0;
    if (!checked_multiply(static_cast<std::uint64_t>(value.tv_sec), 1000,
                          seconds) ||
        !checked_add(seconds, static_cast<std::uint64_t>(value.tv_usec) / 1000,
                     result)) {
        ok = false;
        return 0;
    }
    return result;
}

PollResult collect_darwin_process() {
    const pid_t pid = ::getpid();
    const pid_t parent_pid = ::getppid();
    proc_taskinfo info{};
    if (pid <= 0 || parent_pid < 0 ||
        ::proc_pidinfo(pid, PROC_PIDTASKINFO, 0, &info, sizeof(info)) !=
            static_cast<int>(sizeof(info)) ||
        info.pti_threadnum <= 0) {
        return system_failure(SystemMetric::Process,
                              "system: process counter query failed");
    }
    rusage usage{};
    if (::getrusage(RUSAGE_SELF, &usage) != 0) {
        return system_failure(SystemMetric::Process,
                              "system: process CPU query failed");
    }
    bool valid = true;
    const std::uint64_t user_ms = darwin_timeval_ms(usage.ru_utime, valid);
    const std::uint64_t system_ms = darwin_timeval_ms(usage.ru_stime, valid);
    if (!valid) {
        return system_failure(SystemMetric::Process,
                              "system: process CPU counters overflow");
    }
    return system_good(
        SystemMetric::Process,
        nlohmann::json{
            {"pid", static_cast<std::uint64_t>(pid)},
            {"parent_pid", static_cast<std::uint64_t>(parent_pid)},
            {"resident_bytes", info.pti_resident_size},
            {"virtual_bytes", info.pti_virtual_size},
            {"thread_count", static_cast<std::uint64_t>(info.pti_threadnum)},
            {"user_cpu_ms", user_ms},
            {"system_cpu_ms", system_ms}},
        0);
}

PollResult collect_darwin_filesystem(const SystemSpec& spec) {
    struct statvfs stats {};
    if (::statvfs(spec.path.c_str(), &stats) != 0) {
        return system_failure(SystemMetric::Filesystem,
                              "system: filesystem counter query failed");
    }
    const std::uint64_t scale = stats.f_frsize != 0 ? stats.f_frsize
                                                    : stats.f_bsize;
    std::uint64_t total = 0;
    std::uint64_t free = 0;
    std::uint64_t available = 0;
    if (!checked_multiply(stats.f_blocks, scale, total) ||
        !checked_multiply(stats.f_bfree, scale, free) ||
        !checked_multiply(stats.f_bavail, scale, available) || free > total ||
        available > total) {
        return system_failure(SystemMetric::Filesystem,
                              "system: filesystem counters overflow");
    }
    PollResult result = system_good(
        SystemMetric::Filesystem,
        nlohmann::json{{"path", spec.path},
                       {"total_bytes", total},
                       {"used_bytes", total - free},
                       {"free_bytes", free},
                       {"available_bytes", available},
                       {"readonly", (stats.f_flag & ST_RDONLY) != 0}},
        0);
    result.metadata["path"] = spec.path;
    return result;
}

PollResult collect_darwin_network() {
    ifaddrs* head = nullptr;
    if (::getifaddrs(&head) != 0 || head == nullptr) {
        return system_failure(SystemMetric::Network,
                              "system: network counter query failed");
    }
    std::vector<nlohmann::json> rows;
    std::uint64_t receive_total = 0;
    std::uint64_t transmit_total = 0;
    bool valid = true;
    for (const ifaddrs* entry = head; entry != nullptr;
         entry = entry->ifa_next) {
        if (entry->ifa_addr == nullptr || entry->ifa_data == nullptr ||
            entry->ifa_name == nullptr ||
            entry->ifa_addr->sa_family != AF_LINK) {
            continue;
        }
        const std::string_view name(entry->ifa_name);
        const auto* counters = static_cast<const if_data*>(entry->ifa_data);
        if (name.empty() || name.size() > kMaxInterfaceNameBytes ||
            !text::is_valid_utf8(name) || rows.size() >= kMaxInterfaces ||
            !add_to(counters->ifi_ibytes, receive_total) ||
            !add_to(counters->ifi_obytes, transmit_total)) {
            valid = false;
            break;
        }
        rows.push_back(nlohmann::json{{"name", std::string(name)},
                                      {"rx_bytes", counters->ifi_ibytes},
                                      {"tx_bytes", counters->ifi_obytes}});
    }
    ::freeifaddrs(head);
    if (!valid || rows.empty()) {
        return system_failure(SystemMetric::Network,
                              "system: malformed network counters");
    }
    std::sort(rows.begin(), rows.end(), [](const nlohmann::json& left,
                                           const nlohmann::json& right) {
        return left.at("name").get_ref<const std::string&>() <
               right.at("name").get_ref<const std::string&>();
    });
    for (std::size_t index = 1; index < rows.size(); ++index) {
        if (rows[index - 1].at("name") == rows[index].at("name")) {
            return system_failure(SystemMetric::Network,
                                  "system: duplicate network interface");
        }
    }
    return system_good(
        SystemMetric::Network,
        nlohmann::json{{"interface_count", rows.size()},
                       {"rx_bytes", receive_total},
                       {"tx_bytes", transmit_total},
                       {"interfaces", std::move(rows)}},
        0);
}

} // namespace
} // namespace avui::data

#endif

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#include <windows.h>
#include <iphlpapi.h>
#include <psapi.h>
#include <tlhelp32.h>
#ifndef WC_ERR_INVALID_CHARS
#define WC_ERR_INVALID_CHARS 0x00000080
#endif
#endif

#ifdef __linux__
#include <sys/resource.h>
#include <sys/statvfs.h>
#include <unistd.h>
#endif

namespace avui::data {
namespace {

#ifdef __linux__
constexpr std::size_t kMaxSystemFileBytes = 1024 * 1024;
#endif
constexpr std::size_t kMaxInterfaces = 1024;
#if defined(__linux__) || defined(_WIN32) || defined(__APPLE__)
constexpr std::size_t kMaxLogicalCpus = 1024;
#endif
constexpr std::size_t kMaxInterfaceNameBytes = 256;
constexpr std::size_t kMaxSystemPathBytes = 4096;
#ifdef _WIN32
constexpr std::size_t kMaxSystemProcessRows = 65536;
#endif

#ifdef __linux__
struct TextRead {
    bool ok = false;
    std::string text;
    std::uint64_t bytes = 0;
};
#endif

PollResult system_failure(SystemMetric metric, std::string message) {
    PollResult result = PollResult::failure(std::move(message));
    result.metadata["metric"] = to_string(metric);
    return result;
}

PollResult system_good(SystemMetric metric, nlohmann::json value,
                       std::uint64_t bytes = 0) {
    PollResult result = PollResult::good(std::move(value));
    result.metadata["metric"] = to_string(metric);
    if (bytes != 0) {
        result.metadata["bytes"] = bytes;
    }
    return result;
}

#ifdef __linux__
TextRead read_bounded(const char* path,
                      std::size_t limit = kMaxSystemFileBytes) {
    std::ifstream input(path, std::ios::binary);
    if (!input) {
        return {};
    }
    TextRead result;
    char buffer[8192];
    while (input) {
        input.read(buffer, sizeof(buffer));
        const std::streamsize count = input.gcount();
        if (count <= 0) {
            break;
        }
        const auto amount = static_cast<std::size_t>(count);
        if (amount > limit || result.text.size() > limit - amount) {
            return {};
        }
        result.text.append(buffer, amount);
    }
    if (!input.eof() || result.text.size() > limit) {
        return {};
    }
    result.ok = true;
    result.bytes = static_cast<std::uint64_t>(result.text.size());
    return result;
}

std::vector<std::string_view> lines(std::string_view text) {
    std::vector<std::string_view> result;
    std::size_t offset = 0;
    while (offset < text.size()) {
        const std::size_t end = text.find('\n', offset);
        const std::size_t length =
            end == std::string_view::npos ? text.size() - offset : end - offset;
        std::string_view line = text.substr(offset, length);
        if (!line.empty() && line.back() == '\r') {
            line.remove_suffix(1);
        }
        result.push_back(line);
        if (end == std::string_view::npos) {
            break;
        }
        offset = end + 1;
    }
    return result;
}

std::vector<std::string_view> fields(std::string_view value) {
    std::vector<std::string_view> result;
    std::size_t offset = 0;
    while (offset < value.size()) {
        while (offset < value.size() &&
               (value[offset] == ' ' || value[offset] == '\t')) {
            ++offset;
        }
        if (offset == value.size()) {
            break;
        }
        std::size_t end = offset;
        while (end < value.size() && value[end] != ' ' && value[end] != '\t') {
            ++end;
        }
        result.push_back(value.substr(offset, end - offset));
        offset = end;
    }
    return result;
}

bool parse_u64(std::string_view text, std::uint64_t& value) {
    if (text.empty()) {
        return false;
    }
    const char* begin = text.data();
    const char* end = begin + text.size();
    const auto parsed = std::from_chars(begin, end, value);
    return parsed.ec == std::errc{} && parsed.ptr == end;
}
#endif

bool checked_add(std::uint64_t left, std::uint64_t right,
                 std::uint64_t& output) {
    if (left > std::numeric_limits<std::uint64_t>::max() - right) {
        return false;
    }
    output = left + right;
    return true;
}

bool checked_multiply(std::uint64_t left, std::uint64_t right,
                      std::uint64_t& output) {
    if (left != 0 && right > std::numeric_limits<std::uint64_t>::max() / left) {
        return false;
    }
    output = left * right;
    return true;
}

bool add_to(std::uint64_t value, std::uint64_t& total) {
    return checked_add(total, value, total);
}

void validate_spec(SystemSpec& spec, const std::string& id) {
    SystemMetric parsed = SystemMetric::LoadAverage;
    if (!system_metric_from_string(to_string(spec.metric), parsed) ||
        parsed != spec.metric) {
        throw ProviderError("CREATED", "configure (invalid system metric)",
                            id);
    }
    if (spec.metric == SystemMetric::Filesystem) {
        if (spec.path.empty()) {
#ifdef _WIN32
            spec.path = "\\";
#else
            spec.path = "/";
#endif
        }
        if (spec.path.size() > kMaxSystemPathBytes ||
            spec.path.find('\0') != std::string::npos ||
            !text::is_valid_utf8(spec.path)) {
            throw ProviderError(
                "CREATED",
                "configure (system filesystem path must be non-empty valid "
                "UTF-8 within 4096 bytes)",
                id);
        }
        return;
    }
    if (!spec.path.empty()) {
        throw ProviderError("CREATED",
                            "configure (system path is valid only for the "
                            "filesystem metric)",
                            id);
    }
}

#ifdef __linux__

PollResult collect_load_average() {
    const TextRead read = read_bounded("/proc/loadavg", 4096);
    if (!read.ok || read.text.empty()) {
        return system_failure(SystemMetric::LoadAverage,
                              "system: cannot read /proc/loadavg");
    }
    std::istringstream stream(read.text);
    double load1 = 0.0;
    double load5 = 0.0;
    double load15 = 0.0;
    std::string run;
    std::string last;
    if (!(stream >> load1 >> load5 >> load15 >> run >> last) ||
        !std::isfinite(load1) || !std::isfinite(load5) ||
        !std::isfinite(load15) || load1 < 0.0 || load5 < 0.0 ||
        load15 < 0.0) {
        return system_failure(SystemMetric::LoadAverage,
                              "system: malformed /proc/loadavg");
    }
    const std::size_t slash = run.find('/');
    std::uint64_t runnable = 0;
    std::uint64_t threads = 0;
    std::uint64_t last_pid = 0;
    if (slash == std::string::npos ||
        !parse_u64(std::string_view(run).substr(0, slash), runnable) ||
        !parse_u64(std::string_view(run).substr(slash + 1), threads) ||
        runnable > threads || !parse_u64(last, last_pid)) {
        return system_failure(SystemMetric::LoadAverage,
                              "system: malformed /proc/loadavg");
    }
    return system_good(SystemMetric::LoadAverage,
                       nlohmann::json{{"load1", load1},
                                      {"load5", load5},
                                      {"load15", load15},
                                      {"runnable", runnable},
                                      {"threads", threads},
                                      {"last_pid", last_pid}},
                       read.bytes);
}

struct MemoryRead {
    bool ok = false;
    TextRead source;
    ParseOutcome parsed;
    std::map<std::string, std::uint64_t> values;
};

MemoryRead read_memory_info() {
    MemoryRead result;
    result.source = read_bounded("/proc/meminfo");
    if (!result.source.ok) {
        return result;
    }
    auto parser = RecordParser::create(ParserSpec{
        "proc", nlohmann::json{{"format", "meminfo"}}, std::nullopt});
    parser->feed(sanitize_for_parsing(result.source.text));
    result.parsed = parser->finish();
    for (const auto& record : result.parsed.records) {
        if (!record.is_object() || record.contains("_error")) {
            continue;
        }
        const auto name = record.find("name");
        const auto value = record.find("value");
        if (name == record.end() || !name->is_string() ||
            value == record.end() ||
            !(value->is_number_integer() || value->is_number_unsigned())) {
            return result;
        }
        std::uint64_t number = 0;
        if (value->is_number_unsigned()) {
            number = value->get<std::uint64_t>();
        } else {
            const std::int64_t signed_value = value->get<std::int64_t>();
            if (signed_value < 0) {
                return result;
            }
            number = static_cast<std::uint64_t>(signed_value);
        }
        std::uint64_t scale = 1;
        if (const auto unit = record.find("unit"); unit != record.end()) {
            if (!unit->is_string()) {
                return result;
            }
            if (unit->get<std::string>() == "kB") {
                scale = 1024;
            } else if (!unit->get<std::string>().empty()) {
                continue;
            }
        }
        std::uint64_t bytes = 0;
        if (!checked_multiply(number, scale, bytes)) {
            return result;
        }
        result.values[name->get<std::string>()] = bytes;
    }
    result.ok = true;
    return result;
}

PollResult collect_memory_info_legacy() {
    MemoryRead memory = read_memory_info();
    if (!memory.ok) {
        return system_failure(SystemMetric::MemoryInfo,
                              "system: cannot parse /proc/meminfo");
    }
    PollResult result = system_good(SystemMetric::MemoryInfo,
                                    std::move(memory.parsed.records),
                                    memory.source.bytes);
    result.malformed = memory.parsed.malformed;
    result.metadata["records"] = result.value.size();
    if (memory.parsed.run_error) {
        result.degraded = true;
        result.error = memory.parsed.error;
    }
    return result;
}

PollResult collect_cpu() {
    const TextRead read = read_bounded("/proc/stat", 64 * 1024);
    if (!read.ok) {
        return system_failure(SystemMetric::Cpu,
                              "system: cannot read /proc/stat");
    }
    std::vector<std::string_view> aggregate;
    std::set<std::uint64_t> logical_ids;
    for (const std::string_view line : lines(read.text)) {
        const auto row = fields(line);
        if (row.empty()) {
            continue;
        }
        if (row[0] == "cpu") {
            aggregate = row;
            continue;
        }
        if (row[0].size() > 3 && row[0].substr(0, 3) == "cpu") {
            const std::string_view suffix = row[0].substr(3);
            const bool numeric = !suffix.empty() &&
                                 std::all_of(suffix.begin(), suffix.end(),
                                             [](char value) {
                                                 return value >= '0' && value <= '9';
                                             });
            std::uint64_t index = 0;
            if (numeric && !parse_u64(suffix, index)) {
                return system_failure(SystemMetric::Cpu,
                                      "system: malformed /proc/stat");
            }
            if (numeric) {
                const auto inserted = logical_ids.insert(index);
                if (!inserted.second || logical_ids.size() > kMaxLogicalCpus) {
                    return system_failure(SystemMetric::Cpu,
                                          "system: malformed /proc/stat");
                }
            }
        }
    }
    if (aggregate.size() < 9 || logical_ids.empty()) {
        return system_failure(SystemMetric::Cpu,
                              "system: malformed /proc/stat");
    }
    std::uint64_t counters[8]{};
    for (std::size_t index = 0; index < 8; ++index) {
        if (!parse_u64(aggregate[index + 1], counters[index])) {
            return system_failure(SystemMetric::Cpu,
                                  "system: malformed /proc/stat");
        }
    }
    std::uint64_t user = 0;
    std::uint64_t system = 0;
    std::uint64_t idle = 0;
    std::uint64_t total = 0;
    if (!checked_add(counters[0], counters[1], user) ||
        !checked_add(counters[2], counters[5], system) ||
        !add_to(counters[6], system) ||
        !checked_add(counters[3], counters[4], idle) ||
        !add_to(user, total) || !add_to(system, total) ||
        !add_to(idle, total) || !add_to(counters[7], total)) {
        return system_failure(SystemMetric::Cpu,
                              "system: /proc/stat counters overflow");
    }
    const long ticks = ::sysconf(_SC_CLK_TCK);
    if (ticks <= 0) {
        return system_failure(SystemMetric::Cpu,
                              "system: CPU clock frequency unavailable");
    }
    return system_good(
        SystemMetric::Cpu,
        nlohmann::json{{"logical_count", logical_ids.size()},
                       {"tick_hz", static_cast<std::uint64_t>(ticks)},
                       {"user_ticks", user},
                       {"system_ticks", system},
                       {"idle_ticks", idle},
                       {"other_ticks", counters[7]},
                       {"total_ticks", total}},
        read.bytes);
}

PollResult collect_memory() {
    MemoryRead memory = read_memory_info();
    if (!memory.ok) {
        return system_failure(SystemMetric::Memory,
                              "system: malformed /proc/meminfo snapshot");
    }
    const auto total_it = memory.values.find("MemTotal");
    const auto free_it = memory.values.find("MemFree");
    if (total_it == memory.values.end() || free_it == memory.values.end()) {
        return system_failure(SystemMetric::Memory,
                              "system: malformed /proc/meminfo snapshot");
    }
    const std::uint64_t total = total_it->second;
    const std::uint64_t free = free_it->second;
    std::uint64_t available = 0;
    if (const auto found = memory.values.find("MemAvailable");
        found != memory.values.end()) {
        available = found->second;
    } else {
        available = free;
        for (const char* name : {"Buffers", "Cached"}) {
            const auto found = memory.values.find(name);
            if (found != memory.values.end() &&
                !add_to(found->second, available)) {
                return system_failure(SystemMetric::Memory,
                                      "system: memory counters overflow");
            }
        }
    }
    if (available > total || free > total) {
        return system_failure(SystemMetric::Memory,
                              "system: malformed /proc/meminfo snapshot");
    }
    std::uint64_t cached = 0;
    for (const char* name : {"Cached", "SReclaimable"}) {
        const auto found = memory.values.find(name);
        if (found != memory.values.end() && !add_to(found->second, cached)) {
            return system_failure(SystemMetric::Memory,
                                  "system: memory counters overflow");
        }
    }
    const auto value_or_zero = [&memory](const char* name) {
        const auto found = memory.values.find(name);
        return found == memory.values.end() ? std::uint64_t{0} : found->second;
    };
    PollResult result = system_good(
        SystemMetric::Memory,
        nlohmann::json{{"total_bytes", total},
                       {"available_bytes", available},
                       {"used_bytes", total - available},
                       {"free_bytes", free},
                       {"cached_bytes", cached},
                       {"swap_total_bytes", value_or_zero("SwapTotal")},
                       {"swap_free_bytes", value_or_zero("SwapFree")}},
        memory.source.bytes);
    result.malformed = memory.parsed.malformed;
    if (memory.parsed.run_error) {
        result.degraded = true;
        result.error = memory.parsed.error;
    }
    return result;
}

bool status_value(std::string_view text, std::string_view name,
                  bool kib, std::uint64_t& output) {
    const std::string prefix = std::string(name) + ":";
    for (const std::string_view line : lines(text)) {
        if (line.size() < prefix.size() ||
            line.substr(0, prefix.size()) != prefix) {
            continue;
        }
        const auto row = fields(line.substr(prefix.size()));
        if (row.size() != (kib ? 2u : 1u) ||
            (kib && row[1] != "kB") || !parse_u64(row[0], output)) {
            return false;
        }
        return !kib || checked_multiply(output, 1024, output);
    }
    return false;
}

std::uint64_t timeval_ms(const timeval& value, bool& ok) {
    if (value.tv_sec < 0 || value.tv_usec < 0) {
        ok = false;
        return 0;
    }
    std::uint64_t seconds = 0;
    if (!checked_multiply(static_cast<std::uint64_t>(value.tv_sec), 1000,
                          seconds)) {
        ok = false;
        return 0;
    }
    std::uint64_t result = 0;
    if (!checked_add(seconds, static_cast<std::uint64_t>(value.tv_usec) / 1000,
                     result)) {
        ok = false;
        return 0;
    }
    return result;
}

PollResult collect_process() {
    const TextRead read = read_bounded("/proc/self/status");
    if (!read.ok) {
        return system_failure(SystemMetric::Process,
                              "system: cannot read /proc/self/status");
    }
    std::uint64_t resident = 0;
    std::uint64_t virtual_bytes = 0;
    std::uint64_t threads = 0;
    if (!status_value(read.text, "VmRSS", true, resident) ||
        !status_value(read.text, "VmSize", true, virtual_bytes) ||
        !status_value(read.text, "Threads", false, threads)) {
        return system_failure(SystemMetric::Process,
                              "system: malformed /proc/self/status");
    }
    rusage usage{};
    if (::getrusage(RUSAGE_SELF, &usage) != 0) {
        return system_failure(SystemMetric::Process,
                              "system: process CPU query failed");
    }
    bool ok = true;
    const std::uint64_t user_ms = timeval_ms(usage.ru_utime, ok);
    const std::uint64_t system_ms = timeval_ms(usage.ru_stime, ok);
    if (!ok) {
        return system_failure(SystemMetric::Process,
                              "system: process CPU counters overflow");
    }
    return system_good(
        SystemMetric::Process,
        nlohmann::json{{"pid", static_cast<std::uint64_t>(::getpid())},
                       {"parent_pid", static_cast<std::uint64_t>(::getppid())},
                       {"resident_bytes", resident},
                       {"virtual_bytes", virtual_bytes},
                       {"thread_count", threads},
                       {"user_cpu_ms", user_ms},
                       {"system_cpu_ms", system_ms}},
        read.bytes);
}

PollResult collect_filesystem(const SystemSpec& spec) {
    struct statvfs stats {};
    if (::statvfs(spec.path.c_str(), &stats) != 0) {
        return system_failure(SystemMetric::Filesystem,
                              "system: filesystem counter query failed");
    }
    const std::uint64_t scale = stats.f_frsize != 0 ? stats.f_frsize
                                                    : stats.f_bsize;
    std::uint64_t total = 0;
    std::uint64_t free = 0;
    std::uint64_t available = 0;
    if (!checked_multiply(stats.f_blocks, scale, total) ||
        !checked_multiply(stats.f_bfree, scale, free) ||
        !checked_multiply(stats.f_bavail, scale, available) || free > total ||
        available > total) {
        return system_failure(SystemMetric::Filesystem,
                              "system: filesystem counters overflow");
    }
    PollResult result = system_good(
        SystemMetric::Filesystem,
        nlohmann::json{{"path", spec.path},
                       {"total_bytes", total},
                       {"used_bytes", total - free},
                       {"free_bytes", free},
                       {"available_bytes", available},
                       {"readonly", (stats.f_flag & ST_RDONLY) != 0}});
    result.metadata["path"] = spec.path;
    return result;
}

PollResult collect_network() {
    const TextRead read = read_bounded("/proc/net/dev");
    if (!read.ok) {
        return system_failure(SystemMetric::Network,
                              "system: cannot read /proc/net/dev");
    }
    nlohmann::json interfaces = nlohmann::json::array();
    std::uint64_t receive_total = 0;
    std::uint64_t transmit_total = 0;
    std::set<std::string> names;
    const auto rows = lines(read.text);
    for (std::size_t index = 2; index < rows.size(); ++index) {
        const std::size_t colon = rows[index].find(':');
        if (colon == std::string_view::npos) {
            return system_failure(SystemMetric::Network,
                                  "system: malformed /proc/net/dev");
        }
        std::string_view name = rows[index].substr(0, colon);
        while (!name.empty() && (name.front() == ' ' || name.front() == '\t')) {
            name.remove_prefix(1);
        }
        while (!name.empty() && (name.back() == ' ' || name.back() == '\t')) {
            name.remove_suffix(1);
        }
        const auto values = fields(rows[index].substr(colon + 1));
        std::uint64_t receive = 0;
        std::uint64_t transmit = 0;
        const std::string owned_name(name);
        if (name.empty() || name.size() > kMaxInterfaceNameBytes ||
            !text::is_valid_utf8(name) || values.size() < 16 ||
            !names.insert(owned_name).second ||
            !parse_u64(values[0], receive) ||
            !parse_u64(values[8], transmit) ||
            !add_to(receive, receive_total) ||
            !add_to(transmit, transmit_total) ||
            interfaces.size() >= kMaxInterfaces) {
            return system_failure(SystemMetric::Network,
                                  "system: malformed /proc/net/dev");
        }
        interfaces.push_back(nlohmann::json{{"name", owned_name},
                                            {"rx_bytes", receive},
                                            {"tx_bytes", transmit}});
    }
    if (interfaces.empty()) {
        return system_failure(SystemMetric::Network,
                              "system: no network interfaces reported");
    }
    return system_good(
        SystemMetric::Network,
        nlohmann::json{{"interface_count", interfaces.size()},
                       {"rx_bytes", receive_total},
                       {"tx_bytes", transmit_total},
                       {"interfaces", std::move(interfaces)}},
        read.bytes);
}

#endif

#ifdef _WIN32

std::uint64_t filetime_ticks(const FILETIME& value) {
    return (static_cast<std::uint64_t>(value.dwHighDateTime) << 32) |
           value.dwLowDateTime;
}

bool wide_to_utf8(std::wstring_view value, std::string& output) {
    output.clear();
    if (value.empty()) {
        return false;
    }
    if (value.size() > static_cast<std::size_t>(std::numeric_limits<int>::max())) {
        return false;
    }
    const int needed = ::WideCharToMultiByte(
        CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
        static_cast<int>(value.size()), nullptr, 0, nullptr, nullptr);
    if (needed <= 0 ||
        static_cast<std::size_t>(needed) > kMaxInterfaceNameBytes) {
        return false;
    }
    output.resize(static_cast<std::size_t>(needed));
    return ::WideCharToMultiByte(
               CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
               static_cast<int>(value.size()), output.data(), needed, nullptr,
               nullptr) == needed;
}

bool utf8_to_wide(std::string_view value, std::wstring& output) {
    output.clear();
    if (value.empty() ||
        value.size() > static_cast<std::size_t>(std::numeric_limits<int>::max())) {
        return false;
    }
    const int needed = ::MultiByteToWideChar(
        CP_UTF8, MB_ERR_INVALID_CHARS, value.data(),
        static_cast<int>(value.size()), nullptr, 0);
    if (needed <= 0) {
        return false;
    }
    output.resize(static_cast<std::size_t>(needed));
    return ::MultiByteToWideChar(
               CP_UTF8, MB_ERR_INVALID_CHARS, value.data(),
               static_cast<int>(value.size()), output.data(), needed) == needed;
}

PollResult collect_windows_cpu() {
    FILETIME idle_time{};
    FILETIME kernel_time{};
    FILETIME user_time{};
    if (!::GetSystemTimes(&idle_time, &kernel_time, &user_time)) {
        return system_failure(SystemMetric::Cpu,
                              "system: CPU counter query failed");
    }
    const std::uint64_t idle = filetime_ticks(idle_time);
    const std::uint64_t kernel = filetime_ticks(kernel_time);
    const std::uint64_t user = filetime_ticks(user_time);
    if (kernel < idle) {
        return system_failure(SystemMetric::Cpu,
                              "system: malformed CPU counters");
    }
    const std::uint64_t system = kernel - idle;
    std::uint64_t total = 0;
    if (!add_to(user, total) || !add_to(system, total) ||
        !add_to(idle, total)) {
        return system_failure(SystemMetric::Cpu,
                              "system: CPU counters overflow");
    }
    SYSTEM_INFO info{};
    ::GetNativeSystemInfo(&info);
    const DWORD processors = info.dwNumberOfProcessors;
    if (processors == 0 || processors > kMaxLogicalCpus) {
        return system_failure(SystemMetric::Cpu,
                              "system: CPU topology unavailable");
    }
    return system_good(
        SystemMetric::Cpu,
        nlohmann::json{{"logical_count", processors},
                       {"tick_hz", UINT64_C(10000000)},
                       {"user_ticks", user},
                       {"system_ticks", system},
                       {"idle_ticks", idle},
                       {"other_ticks", 0},
                       {"total_ticks", total}});
}

PollResult collect_windows_memory() {
    MEMORYSTATUSEX status{};
    status.dwLength = sizeof(status);
    if (!::GlobalMemoryStatusEx(&status) || status.ullAvailPhys > status.ullTotalPhys) {
        return system_failure(SystemMetric::Memory,
                              "system: memory counter query failed");
    }
    const std::uint64_t swap_total =
        status.ullTotalPageFile > status.ullTotalPhys
            ? status.ullTotalPageFile - status.ullTotalPhys
            : 0;
    const std::uint64_t swap_free =
        status.ullAvailPageFile > status.ullAvailPhys
            ? status.ullAvailPageFile - status.ullAvailPhys
            : 0;
    return system_good(
        SystemMetric::Memory,
        nlohmann::json{{"total_bytes", status.ullTotalPhys},
                       {"available_bytes", status.ullAvailPhys},
                       {"used_bytes", status.ullTotalPhys - status.ullAvailPhys},
                       {"free_bytes", status.ullAvailPhys},
                       {"cached_bytes", 0},
                       {"swap_total_bytes", swap_total},
                       {"swap_free_bytes", std::min(swap_free, swap_total)}});
}

PollResult collect_windows_process() {
    const HANDLE process = ::GetCurrentProcess();
    PROCESS_MEMORY_COUNTERS_EX memory{};
    memory.cb = sizeof(memory);
    if (!::GetProcessMemoryInfo(
            process, reinterpret_cast<PROCESS_MEMORY_COUNTERS*>(&memory),
            sizeof(memory))) {
        return system_failure(SystemMetric::Process,
                              "system: process memory query failed");
    }
    FILETIME created{};
    FILETIME exited{};
    FILETIME kernel{};
    FILETIME user{};
    if (!::GetProcessTimes(process, &created, &exited, &kernel, &user)) {
        return system_failure(SystemMetric::Process,
                              "system: process CPU query failed");
    }
    const DWORD pid = ::GetCurrentProcessId();
    DWORD parent_pid = 0;
    DWORD thread_count = 0;
    const HANDLE snapshot =
        ::CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snapshot == INVALID_HANDLE_VALUE) {
        return system_failure(SystemMetric::Process,
                              "system: process topology query failed");
    }
    PROCESSENTRY32W entry{};
    entry.dwSize = sizeof(entry);
    std::size_t scanned = 0;
    bool bounded = true;
    if (::Process32FirstW(snapshot, &entry)) {
        do {
            if (scanned == kMaxSystemProcessRows) {
                bounded = false;
                break;
            }
            ++scanned;
            if (entry.th32ProcessID == pid) {
                parent_pid = entry.th32ParentProcessID;
                thread_count = entry.cntThreads;
                break;
            }
        } while (::Process32NextW(snapshot, &entry));
    }
    ::CloseHandle(snapshot);
    if (!bounded || thread_count == 0) {
        return system_failure(SystemMetric::Process,
                              "system: current process not enumerated");
    }
    return system_good(
        SystemMetric::Process,
        nlohmann::json{
            {"pid", pid},
            {"parent_pid", parent_pid},
            {"resident_bytes", memory.WorkingSetSize},
            {"virtual_bytes", memory.PrivateUsage},
            {"thread_count", thread_count},
            {"user_cpu_ms", filetime_ticks(user) / UINT64_C(10000)},
            {"system_cpu_ms", filetime_ticks(kernel) / UINT64_C(10000)}});
}

PollResult collect_windows_filesystem(const SystemSpec& spec) {
    std::wstring path;
    if (!utf8_to_wide(spec.path, path)) {
        return system_failure(SystemMetric::Filesystem,
                              "system: filesystem path conversion failed");
    }
    ULARGE_INTEGER available{};
    ULARGE_INTEGER total{};
    ULARGE_INTEGER free{};
    if (!::GetDiskFreeSpaceExW(path.c_str(), &available, &total, &free) ||
        free.QuadPart > total.QuadPart ||
        available.QuadPart > total.QuadPart) {
        return system_failure(SystemMetric::Filesystem,
                              "system: filesystem counter query failed");
    }
    wchar_t volume_path[MAX_PATH]{};
    DWORD flags = 0;
    if (!::GetVolumePathNameW(path.c_str(), volume_path, MAX_PATH) ||
        !::GetVolumeInformationW(volume_path, nullptr, 0, nullptr, nullptr,
                                 &flags, nullptr, 0)) {
        return system_failure(SystemMetric::Filesystem,
                              "system: filesystem attribute query failed");
    }
    PollResult result = system_good(
        SystemMetric::Filesystem,
        nlohmann::json{{"path", spec.path},
                       {"total_bytes", total.QuadPart},
                       {"used_bytes", total.QuadPart - free.QuadPart},
                       {"free_bytes", free.QuadPart},
                       {"available_bytes", available.QuadPart},
                       {"readonly", (flags & FILE_READ_ONLY_VOLUME) != 0}});
    result.metadata["path"] = spec.path;
    return result;
}

PollResult collect_windows_network() {
    ULONG bytes = 0;
    const DWORD initial = ::GetIfTable(nullptr, &bytes, FALSE);
    const std::size_t table_limit =
        offsetof(MIB_IFTABLE, table) + kMaxInterfaces * sizeof(MIB_IFROW);
    if (initial != ERROR_INSUFFICIENT_BUFFER ||
        bytes < offsetof(MIB_IFTABLE, table) || bytes > table_limit) {
        return system_failure(SystemMetric::Network,
                              "system: network counter sizing failed");
    }
    const ULONG capacity = bytes;
    std::vector<std::uint64_t> storage(
        (static_cast<std::size_t>(capacity) + sizeof(std::uint64_t) - 1) /
        sizeof(std::uint64_t));
    auto* table = reinterpret_cast<MIB_IFTABLE*>(storage.data());
    if (::GetIfTable(table, &bytes, FALSE) != NO_ERROR ||
        bytes > capacity || table->dwNumEntries == 0 ||
        table->dwNumEntries > kMaxInterfaces ||
        offsetof(MIB_IFTABLE, table) +
                static_cast<std::size_t>(table->dwNumEntries) *
                    sizeof(MIB_IFROW) >
            bytes) {
        return system_failure(SystemMetric::Network,
                              "system: network counter query failed");
    }
    std::vector<nlohmann::json> rows;
    rows.reserve(table->dwNumEntries);
    std::uint64_t receive_total = 0;
    std::uint64_t transmit_total = 0;
    std::set<std::string> names;
    for (DWORD index = 0; index < table->dwNumEntries; ++index) {
        const MIB_IFROW& row = table->table[index];
        std::size_t name_length = 0;
        while (name_length < MAX_INTERFACE_NAME_LEN &&
               row.wszName[name_length] != L'\0') {
            ++name_length;
        }
        std::string name;
        if (!wide_to_utf8(std::wstring_view(row.wszName, name_length), name) ||
            !names.insert(name).second ||
            !add_to(row.dwInOctets, receive_total) ||
            !add_to(row.dwOutOctets, transmit_total)) {
            return system_failure(SystemMetric::Network,
                                  "system: malformed network counters");
        }
        rows.push_back(nlohmann::json{{"name", std::move(name)},
                                      {"rx_bytes", row.dwInOctets},
                                      {"tx_bytes", row.dwOutOctets}});
    }
    if (rows.empty()) {
        return system_failure(SystemMetric::Network,
                              "system: no network interfaces reported");
    }
    std::sort(rows.begin(), rows.end(), [](const nlohmann::json& left,
                                           const nlohmann::json& right) {
        return left.at("name").get_ref<const std::string&>() <
               right.at("name").get_ref<const std::string&>();
    });
    return system_good(
        SystemMetric::Network,
        nlohmann::json{{"interface_count", rows.size()},
                       {"rx_bytes", receive_total},
                       {"tx_bytes", transmit_total},
                       {"interfaces", std::move(rows)}});
}

#endif

} // namespace

const char* to_string(SystemMetric metric) {
    switch (metric) {
    case SystemMetric::LoadAverage: return "loadavg";
    case SystemMetric::MemoryInfo: return "meminfo";
    case SystemMetric::Cpu: return "cpu";
    case SystemMetric::Memory: return "memory";
    case SystemMetric::Process: return "process";
    case SystemMetric::Filesystem: return "filesystem";
    case SystemMetric::Network: return "network";
    }
    return "unknown";
}

bool system_metric_from_string(std::string_view value, SystemMetric& out) {
    for (const SystemMetric metric :
         {SystemMetric::LoadAverage, SystemMetric::MemoryInfo,
          SystemMetric::Cpu, SystemMetric::Memory, SystemMetric::Process,
          SystemMetric::Filesystem, SystemMetric::Network}) {
        if (value == to_string(metric)) {
            out = metric;
            return true;
        }
    }
    return false;
}

SystemProvider::SystemProvider(ProviderConfig config, SystemSpec spec)
    : Provider(std::move(config)), spec_(std::move(spec)),
      metric_name_(to_string(spec_.metric)) {
    validate_spec(spec_, id());
    mutable_config().mode = ProviderMode::Pull;
    mutable_config().default_merge = "replace";
}

SystemProvider::SystemProvider(ProviderConfig config, std::string metric)
    : Provider(std::move(config)) {
    if (!system_metric_from_string(metric, spec_.metric)) {
        throw ProviderError(
            "CREATED",
            "configure (unknown system metric '" + metric +
                "'; supported: loadavg, meminfo, cpu, memory, process, "
                "filesystem, network)",
            id());
    }
    metric_name_ = to_string(spec_.metric);
    validate_spec(spec_, id());
    mutable_config().mode = ProviderMode::Pull;
    mutable_config().default_merge = "replace";
}

PollResult SystemProvider::poll() {
#ifdef __linux__
    switch (spec_.metric) {
    case SystemMetric::LoadAverage: return collect_load_average();
    case SystemMetric::MemoryInfo: return collect_memory_info_legacy();
    case SystemMetric::Cpu: return collect_cpu();
    case SystemMetric::Memory: return collect_memory();
    case SystemMetric::Process: return collect_process();
    case SystemMetric::Filesystem: return collect_filesystem(spec_);
    case SystemMetric::Network: return collect_network();
    }
#elif defined(__APPLE__)
    switch (spec_.metric) {
    case SystemMetric::Cpu: return collect_darwin_cpu();
    case SystemMetric::Memory: return collect_darwin_memory();
    case SystemMetric::Process: return collect_darwin_process();
    case SystemMetric::Filesystem: return collect_darwin_filesystem(spec_);
    case SystemMetric::Network: return collect_darwin_network();
    case SystemMetric::LoadAverage:
    case SystemMetric::MemoryInfo:
        return system_failure(
            spec_.metric,
            "system: legacy Linux metric is unavailable on macOS");
    }
#elif defined(_WIN32)
    switch (spec_.metric) {
    case SystemMetric::Cpu: return collect_windows_cpu();
    case SystemMetric::Memory: return collect_windows_memory();
    case SystemMetric::Process: return collect_windows_process();
    case SystemMetric::Filesystem: return collect_windows_filesystem(spec_);
    case SystemMetric::Network: return collect_windows_network();
    case SystemMetric::LoadAverage:
    case SystemMetric::MemoryInfo:
        return system_failure(
            spec_.metric,
            "system: legacy Linux metric is unavailable on Windows");
    }
#else
    return system_failure(
        spec_.metric,
        "system: requested counters are unavailable on this platform");
#endif
    return system_failure(spec_.metric, "system: unknown metric");
}

} // namespace avui::data
