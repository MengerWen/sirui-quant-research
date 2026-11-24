#pragma once

#include "contract.hpp"

#include <cstdint>
#include <map>

namespace guard {
inline const fs::path cgroup_root("/sys/fs/cgroup");
using Counters = std::map<std::string, std::int64_t>;

struct Parent {
    fs::path path;
    Json receipt;
};

struct TaskIdentity {
    int pid;
    std::uint64_t start_ticks;
    auto operator<=>(const TaskIdentity&) const = default;
};

std::vector<int> scope_pids(const fs::path& scope);
std::optional<TaskIdentity> task_identity(int pid);
bool scope_contains(const fs::path& scope, const TaskIdentity& task);
bool scope_empty(const fs::path& scope);
bool frozen(const fs::path& scope);
std::int64_t required_int(const fs::path& path);
std::optional<std::int64_t> optional_int(const fs::path& path);
Parent parent_preflight(const Options& o);
Counters memory_events(const fs::path& scope, bool local = false);
Counters event_delta(const Counters& start, const Counters& end);
std::int64_t counter(const Counters& counters, const std::string& key);
Json event_receipt(const Counters& start, const Counters& end, const std::string& source);
std::string memory_pressure();
std::optional<std::int64_t> cpu_usage(const fs::path& scope);
Json empty_usage();
Json empty_evidence();
bool violates_resources(const Json& receipt);

class Resources {
public:
    Resources(fs::path scope, const Parent& parent);
    std::string sample();
    void record(Json& receipt);
private:
    void observe_proc(bool first);
    fs::path scope_, parent_;
    Counters scope_start_, parent_start_, cpu_start_, io_start_, root_cpu_start_;
    std::map<TaskIdentity, Counters> live_io_;
    Counters proc_io_;
    std::int64_t scope_peak_, parent_peak_, previous_high_ = 0;
    int high_growth_ = 0;
    bool proc_observed_ = false;
    double started_;
};
}  // namespace guard
