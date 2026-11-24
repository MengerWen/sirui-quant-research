#include "resources.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <regex>
#include <set>
#include <sstream>

namespace guard {
namespace {
constexpr std::array usage_keys{
    "wall_seconds", "cpu_usage_seconds", "cpu_user_seconds", "cpu_system_seconds",
    "cpu_throttled_seconds", "average_effective_cores", "io_read_bytes", "io_write_bytes",
    "io_read_operations", "io_write_operations", "memory_peak_bytes",
    "memory_current_end_bytes", "swap_peak_bytes"
};
const Counters zero_events{{"low", 0}, {"high", 0}, {"max", 0}, {"oom", 0}, {"oom_kill", 0}};

std::int64_t parse_integer(std::string_view text) {
    std::int64_t value{};
    const auto result = std::from_chars(text.data(), text.data() + text.size(), value);
    if (result.ec != std::errc{} || result.ptr != text.data() + text.size())
        throw std::runtime_error("invalid cgroup counter: " + std::string(text));
    return value;
}

Counters pairs(const std::string& text) {
    Counters values;
    std::istringstream input(text);
    for (std::string line; std::getline(input, line);) {
        if (trim(line).empty()) continue;
        std::istringstream row(line);
        std::string key, value, extra;
        if (!(row >> key >> value) || (row >> extra)) throw std::runtime_error("invalid counter row: " + line);
        if (key.ends_with(':')) key.pop_back();
        values[key] = parse_integer(value);
    }
    return values;
}

Counters optional_pairs(const fs::path& path) {
    try { return pairs(read(path)); }
    catch (const std::exception&) { return {}; }
}

Counters io_stat(const fs::path& scope) {
    const auto raw = maybe_read(scope / "io.stat");
    if (!raw) return {};
    Counters result{{"rbytes", 0}, {"wbytes", 0}, {"rios", 0}, {"wios", 0}};
    try {
        std::istringstream contents(*raw);
        for (std::string line; std::getline(contents, line);) {
            if (trim(line).empty()) continue;
            std::istringstream row(line);
            std::string device, token;
            row >> device;
            if (device.find(':') == std::string::npos) return {};
            while (row >> token) {
                const auto sep = token.find('=');
                if (sep == std::string::npos) return {};
                const auto at = result.find(token.substr(0, sep));
                if (at != result.end()) at->second += parse_integer(token.substr(sep + 1));
            }
        }
    } catch (const std::exception&) { return {}; }
    return result;
}

std::optional<std::int64_t> delta(const Counters& before, const Counters& after, const std::string& key) {
    if (!before.contains(key) || !after.contains(key) || after.at(key) < before.at(key)) return std::nullopt;
    return after.at(key) - before.at(key);
}

std::vector<int> pids(const fs::path& path) {
    const auto contents = maybe_read(path);
    if (!contents) return {};
    std::istringstream input(*contents);
    std::vector<int> values;
    for (int pid; input >> pid;) if (pid > 0) values.push_back(pid);
    return values;
}

fs::path proc(int pid) { return fs::path("/proc") / std::to_string(pid); }
}  // namespace

std::int64_t required_int(const fs::path& path) { return parse_integer(trim(read(path))); }

std::optional<std::int64_t> optional_int(const fs::path& path) {
    try { return required_int(path); }
    catch (const std::exception&) { return std::nullopt; }
}

Parent parent_preflight(const Options& o) {
    std::istringstream memberships(read("/proc/self/cgroup"));
    std::string line;
    fs::path path;
    static const std::regex slice("user-[0-9]+\\.slice");
    while (std::getline(memberships, line)) {
        if (!line.starts_with("0::/")) continue;
        for (const auto& component : fs::path(line.substr(4))) {
            path /= component;
            if (std::regex_match(component.string(), slice)) break;
        }
        break;
    }
    if (!std::regex_match(path.filename().string(), slice) || !fs::is_directory(cgroup_root / path))
        throw std::runtime_error("cannot resolve the current user slice cgroup");
    path = cgroup_root / path;
    auto limit = [&](const char* file) -> Json {
        const auto text = trim(read(path / file));
        return text == "max" ? Json(text) : Json(parse_integer(text));
    };
    const auto high = limit("memory.high");
    const auto maximum = limit("memory.max");
    if (high.is_string() && maximum.is_string())
        throw std::runtime_error("user slice memory.high and memory.max are both unlimited");
    const auto effective = std::min(high.is_string() ? INT64_MAX : high.get<std::int64_t>(),
                                    maximum.is_string() ? INT64_MAX : maximum.get<std::int64_t>());
    const auto memory = memory_size(o.memory);
    if (memory < gib) {
        if (static_cast<std::int64_t>(memory) > effective)
            throw std::runtime_error("small test quota exceeds the user slice limit");
    } else if (effective < static_cast<std::int64_t>(memory + 20 * gib)) {
        throw std::runtime_error("memory-max must be at least 20 GiB below the effective user slice limit");
    }
    return {path, {{"path", path_text(path)}, {"high", high}, {"max", maximum},
                   {"peak_bytes", required_int(path / "memory.current")}}};
}

std::vector<int> scope_pids(const fs::path& scope) {
    auto all = pids(scope / "cgroup.procs");
    std::error_code error;
    auto it = fs::recursive_directory_iterator(scope, fs::directory_options::skip_permission_denied, error);
    const fs::recursive_directory_iterator end;
    for (; !error && it != end; it.increment(error)) {
        if (it->path().filename() == "cgroup.procs" && it->path().parent_path() != scope) {
            const auto nested = pids(it->path());
            all.insert(all.end(), nested.begin(), nested.end());
        }
    }
    std::sort(all.begin(), all.end());
    all.erase(std::unique(all.begin(), all.end()), all.end());
    return all;
}

std::optional<TaskIdentity> task_identity(int pid) {
    const auto text = maybe_read(proc(pid) / "stat");
    if (!text) return std::nullopt;
    const auto split = text->rfind(')');
    if (split == std::string::npos) return std::nullopt;
    std::istringstream fields(text->substr(split + 1));
    std::string value;
    for (int i = 0; i < 20; ++i) if (!(fields >> value)) return std::nullopt;
    std::uint64_t ticks{};
    const auto parsed = std::from_chars(value.data(), value.data() + value.size(), ticks);
    if (parsed.ec != std::errc{} || parsed.ptr != value.data() + value.size()) return std::nullopt;
    return TaskIdentity{pid, ticks};
}

bool scope_contains(const fs::path& scope, const TaskIdentity& task) {
    const auto pids = scope_pids(scope);
    return std::binary_search(pids.begin(), pids.end(), task.pid) && task_identity(task.pid) == task;
}

bool scope_empty(const fs::path& scope) {
    if (!fs::exists(scope)) return true;
    const auto events = maybe_read(scope / "cgroup.events");
    if (!events) return false;
    const auto state = pairs(*events);
    return state.contains("populated") && state.at("populated") == 0;
}

bool frozen(const fs::path& scope) {
    return counter(optional_pairs(scope / "cgroup.events"), "frozen") == 1;
}

Counters memory_events(const fs::path& scope, bool local) {
    auto values = pairs(read(scope / (local ? "memory.events.local" : "memory.events")));
    values.insert(zero_events.begin(), zero_events.end());
    return values;
}

std::int64_t counter(const Counters& values, const std::string& key) {
    const auto it = values.find(key);
    return it == values.end() ? 0 : it->second;
}

Counters event_delta(const Counters& start, const Counters& end) {
    auto result = end;
    for (const auto& [key, value] : start) result[key] -= value;
    return result;
}

Json event_receipt(const Counters& start, const Counters& end, const std::string& source) {
    return {{"events_source", source}, {"events_start", start},
        {"events_end", end}, {"events_delta", event_delta(start, end)}};
}

std::string memory_pressure() { return trim(maybe_read("/proc/pressure/memory").value_or("")); }

std::optional<std::int64_t> cpu_usage(const fs::path& scope) {
    const auto cpu = optional_pairs(scope / "cpu.stat");
    if (!cpu.contains("usage_usec")) return std::nullopt;
    return cpu.at("usage_usec");
}

Json empty_usage() {
    Json result = Json::object();
    for (const auto key : usage_keys) result[key] = nullptr;
    return result;
}

Json empty_evidence() {
    Json result = Json::object();
    for (const auto key : usage_keys) result[key] = {{"status", "unavailable"}, {"source", nullptr}};
    return result;
}

bool violates_resources(const Json& r) {
    const auto& scope = r.at("scope").at("events_delta");
    const auto& parent = r.at("parent_slice").at("events_delta");
    for (const char* key : {"high", "max", "oom", "oom_kill"})
        if (scope.value(key, std::int64_t{}) > 0) return true;
    return parent.value("oom_kill", std::int64_t{}) > 0;
}

Resources::Resources(fs::path scope, const Parent& parent)
    : scope_(std::move(scope)), parent_(parent.path), scope_start_(memory_events(scope_)),
      parent_start_(memory_events(parent_, true)), cpu_start_(optional_pairs(scope_ / "cpu.stat")),
      io_start_(io_stat(scope_)), root_cpu_start_(optional_pairs(cgroup_root / "cpu.stat")),
      scope_peak_(required_int(scope_ / "memory.current")),
      parent_peak_(required_int(parent_ / "memory.current")), started_(steady_seconds()) {
    observe_proc(true);
}

void Resources::observe_proc(bool first) {
    std::map<TaskIdentity, Counters> current;
    for (const int pid : scope_pids(scope_)) {
        const auto identity = task_identity(pid);
        if (!identity) continue;
        auto counters = optional_pairs(proc(pid) / "io");
        if (counters.empty() || task_identity(pid) != identity) continue;
        proc_observed_ = true;
        if (!first) {
            const auto old = live_io_.find(*identity);
            for (const char* key : {"read_bytes", "write_bytes", "syscr", "syscw"}) {
                const auto prior = old == live_io_.end() ? 0 : counter(old->second, key);
                proc_io_[key] += std::max<std::int64_t>(0, counter(counters, key) - prior);
            }
        }
        current.emplace(*identity, std::move(counters));
    }
    live_io_ = std::move(current);
}

std::string Resources::sample() {
    const auto changes = event_delta(scope_start_, memory_events(scope_));
    scope_peak_ = std::max(scope_peak_, required_int(scope_ / "memory.current"));
    parent_peak_ = std::max(parent_peak_, required_int(parent_ / "memory.current"));
    observe_proc(false);
    const auto high = counter(changes, "high");
    high_growth_ = high > previous_high_ ? high_growth_ + 1 : 0;
    previous_high_ = high;
    if (counter(changes, "oom") > 0 || counter(changes, "oom_kill") > 0) return "cgroup_oom";
    if (counter(changes, "max") > 0) return "memory_max_guard_cleanup";
    if (high_growth_ >= 3) return "memory_high_sustained";
    return {};
}

void Resources::record(Json& r) {
    const auto cpu = optional_pairs(scope_ / "cpu.stat");
    const auto io = io_stat(scope_);
    const auto wall = steady_seconds() - started_;
    auto& usage = r["resource_usage"];
    auto& evidence = r["resource_evidence"];
    auto observe = [&](const char* key, const Json& value, const char* source = "cgroup_v2") {
        usage[key] = value;
        evidence[key] = {{"status", "observed"}, {"source", source}};
    };
    observe("wall_seconds", wall, "guard_monotonic_clock");
    for (const auto& [key, field] : std::array{
            std::pair{"usage_usec", "cpu_usage_seconds"}, std::pair{"user_usec", "cpu_user_seconds"},
            std::pair{"system_usec", "cpu_system_seconds"}, std::pair{"throttled_usec", "cpu_throttled_seconds"}}) {
        if (const auto value = delta(cpu_start_, cpu, key)) observe(field, *value / 1e6);
    }
    if (wall > 0 && usage["cpu_usage_seconds"].is_number())
        observe("average_effective_cores", usage["cpu_usage_seconds"].get<double>() / wall);
    if (usage["cpu_throttled_seconds"].is_null()) {
        const auto value = delta(root_cpu_start_, optional_pairs(cgroup_root / "cpu.stat"), "throttled_usec");
        if (value) {
            observe("cpu_throttled_seconds", *value / 1e6, "cgroup_v2_root_cpu.stat");
            evidence["cpu_throttled_seconds"]["status"] = "observed_upper_bound";
            evidence["cpu_throttled_seconds"]["alternative"] = "root_cgroup_upper_bound";
        } else {
            evidence["cpu_throttled_seconds"] = {{"status", "platform_counter_unavailable"},
                {"source", nullptr}, {"alternative", "no_scope_or_root_cgroup_counter"}};
        }
    }
    for (const auto& mapping : std::array{
            std::array{"rbytes", "io_read_bytes", "read_bytes"}, std::array{"wbytes", "io_write_bytes", "write_bytes"},
            std::array{"rios", "io_read_operations", "syscr"}, std::array{"wios", "io_write_operations", "syscw"}}) {
        if (const auto value = delta(io_start_, io, mapping[0])) observe(mapping[1], *value);
        else if (proc_observed_) observe(mapping[1], counter(proc_io_, mapping[2]), "procfs_cgroup_processes");
    }
    const auto peak = optional_int(scope_ / "memory.peak");
    r["scope_memory_peak_bytes"] = peak.value_or(scope_peak_);
    r["peak_source"] = peak ? "memory.peak" : "sampled";
    observe("memory_peak_bytes", r["scope_memory_peak_bytes"], peak ? "cgroup_v2" : "guard_poll");
    if (const auto value = optional_int(scope_ / "memory.current")) observe("memory_current_end_bytes", *value);
    if (const auto value = optional_int(scope_ / "memory.swap.peak")) observe("swap_peak_bytes", *value);
    r["scope"] = event_receipt(scope_start_, memory_events(scope_), "memory.events");
    auto& parent = r["parent_slice"];
    parent.update(event_receipt(parent_start_, memory_events(parent_, true), "memory.events.local"));
    parent["peak_bytes"] = std::max(parent_peak_, optional_int(parent_ / "memory.current").value_or(0));
    r["psi_memory"]["end"] = memory_pressure();
}
}  // namespace guard
