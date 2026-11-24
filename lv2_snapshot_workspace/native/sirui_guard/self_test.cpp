#include "contract.hpp"
#ifdef __linux__
#include "linux_process.hpp"
#include "resources.hpp"
#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <unistd.h>
#endif

#include <algorithm>
#include <array>
#include <cmath>
#include <exception>
#include <iostream>
#include <memory>
#include <thread>

namespace guard {
namespace {
void require(bool condition, const char* label) {
    if (!condition) throw std::runtime_error(std::string("self-test: ") + label);
}

template<class Error, class Function>
void rejects(Function action, const char* label) {
    try { action(); }
    catch (const Error&) { return; }
    require(false, label);
}

struct Fixture {
    Fixture() : dir(fs::temp_directory_path() / ("sirui-guard-test-" + unique_id())) {
        fs::create_directory(dir);
    }
    ~Fixture() {
        std::error_code error;
        fs::remove_all(dir, error);
    }
    const fs::path dir;
};

void test_plan(const fs::path& root) {
    const Args argv{"--name", "a3.test", "--memory-high=90G", "--dry-run", "--",
                    "command with space", "quoted \"argument\"", "", "--child"};
    auto options = parse_options({argv, 0});
    const auto binary = root / "sirui_guard";
    options.helper = binary;
    const std::string unit = "guard-a3.test-check.scope";
    const Location location{root / "scratch", root / "output", root / "runtime"};
    const auto files = sentinel_files(root / "sync", options.command, 123);
    const auto journal = location.journal(unit);
    const auto plan = execution_plan(options, location, unit, journal, files);
    const auto call = plan.at("scope_argv").get<Args>();
    const Args prefix{"systemd-run", "--user", "--scope", "--unit=" + unit, "-p", "CPUQuota=1600%",
                      "-p", "MemoryHigh=90G", "-p", "MemoryMax=100G", "-p", "MemorySwapMax=0",
                      "-p", "OOMPolicy=continue", "--", path_text(binary), "sentinel"};
    require(call.size() > prefix.size() && std::equal(prefix.begin(), prefix.end(), call.begin()),
            "scope command and hard quotas");
    require(parse_sentinel({call, prefix.size()}).command == options.command, "sentinel forwards exact argv");
    require(parse_sentinel({call, prefix.size()}).guard_pid == 123, "sentinel guard identity argument");
    const auto& timers = plan.at("timer_argv");
    require(timers.size() == 2 && timers[0][4] == "--on-calendar=Mon..Fri 08:50:00 Asia/Shanghai" &&
            timers[1][4] == "--on-calendar=Mon..Fri 09:35:00 Asia/Shanghai", "paired trading calendar timers");
    options.test_window = Window{parse_moment("2026-11-24T07:00:00+08:00"), parse_moment("2026-11-24T07:00:20+08:00")};
    options.skip_timers = {"freeze"};
    const auto override = execution_plan(options, location, unit, journal, files).at("timer_argv");
    require(override.size() == 1 && override[0][4] == "--on-calendar=2026-11-24 07:00:20 Asia/Shanghai",
            "test timer override and skip");
    require(!fs::exists(location.scratch) && !fs::exists(location.runtime), "dry-run has no guard I/O");
    for (const Args& invalid : {Args{"--cpu-quota", "1601%"}, {"--memory-max", "101G"},
                               {"--memory-swap-max", "1"}, {"--lock-name", "../escape"},
                               {"--watchdog-timeout", "1"}, {"--memory-high", "500G"}}) {
        Args args{"--name", "test", "--dry-run"};
        args.insert(args.end(), invalid.begin(), invalid.end());
        args.insert(args.end(), {"--", "true"});
        rejects<UsageError>([&] { parse_options({args, 0}); }, "reject unsafe options");
    }
}

void test_windows() {
    auto value = [](const char* when, double budget = 0) { return window_at(parse_moment(when), budget); };
    require(value("2026-11-24T08:49:59.999999+08:00").wait_seconds == 0, "before quiet window");
    require(value("2026-11-24T00:50:00Z").wait_seconds == 2700, "inclusive quiet start and UTC conversion");
    require(std::abs(value("2026-11-24T09:34:59.999999+08:00").wait_seconds - 1e-6) < 1e-12,
            "subsecond end boundary");
    require(value("2026-11-24T09:35:00+08:00").wait_seconds == 0, "exclusive quiet end");
    require(value("2026-11-24T08:49:00+08:00", 60).wait_seconds == 2760, "query budget starts wait early");
    require(value("2026-11-22T09:00:00+08:00").day == trading_window::DayStatus::closed, "weekend");
    require(value("2026-10-01T09:00:00+08:00").wait_seconds == 0, "exchange holiday");
    require(value("2039-04-01T09:00:00+08:00").day == trading_window::DayStatus::unknown_year,
            "unknown-year weekday fails closed");
}

void test_storage(const fs::path& root) {
    const auto path = root / "guard.json";
    atomic_write(path, "{\"exit_code\":0}\n", true);
    rejects<fs::filesystem_error>([&] { atomic_write(path, "overwrite", true); }, "immutable manifest");
    require(Json::parse(read(path)).at("exit_code") == 0, "existing manifest preserved");
    atomic_write(root / "pointer", path_text(path) + "\n", true);
    require(trim(read(root / "pointer")) == path_text(path), "exact manifest pointer");
    {
        const Lock held(root / "locks" / "heavy_task.lock");
        rejects<Busy>([&] { const Lock second(root / "locks" / "heavy_task.lock"); }, "nonblocking shared lock");
    }
    const Lock released(root / "locks" / "heavy_task.lock");
    const auto events = root / "collect.jsonl";
    append_json(events, {{"seed", true}});
    std::array<std::exception_ptr, 6> errors{};
    std::vector<std::jthread> threads;
    for (std::size_t i = 0; i < errors.size(); ++i) {
        threads.emplace_back([&, i] {
            try {
                for (int seq = 0; seq < 16; ++seq) append_json(events, {{"worker", i}, {"seq", seq}});
            } catch (...) { errors[i] = std::current_exception(); }
        });
    }
    threads.clear();
    for (const auto& error : errors) if (error) std::rethrow_exception(error);
    require(read_journal(events).size() == 97, "concurrent append has no missing or corrupt JSONL records");
}

void test_intervals(const fs::path& root) {
    const auto a = root / "a.jsonl";
    const auto b = root / "b.jsonl";
    auto event = [](const char* kind, double epoch) { return Json{{"event", kind}, {"epoch", epoch}}; };
    append_json(a, event("freeze_requested", 100));
    append_json(a, event("frozen", 102));
    append_json(a, event("freeze_requested", 104));
    append_json(a, event("thaw", 112));
    append_json(a, event("frozen", 113));
    append_json(b, event("freeze_requested", 108));
    append_json(b, event("frozen", 110));
    append_json(b, event("thaw_observed", 117));
    using Spans = std::vector<std::pair<double, double>>;
    require(pause_intervals({a, b}, 120) == Spans{{100, 117}}, "union of duplicate/overlapping active pauses");
    require(pause_intervals({a, b}, 120, true) == Spans{{102, 117}}, "actual freeze interval excludes pending freeze");
    const auto c = root / "c.jsonl";
    append_json(c, {{"event", "freeze_requested"}, {"epoch", 100},
                    {"planned_thaw_at", "1970-01-01T08:02:00+08:00"}, {"pause_grace_seconds", 7}});
    append_json(c, event("thaw", 140));
    append_json(c, event("freeze_requested", 200));
    require(pause_intervals({c}, 250) == Spans{{100, 127}, {200, 250}}, "late thaw clipped and next pause retained");
}

#ifdef __linux__
void test_log_mirror(const fs::path& root) {
    struct Redirect {
        int pipe[2]{-1, -1};
        int original = -1;
        ~Redirect() {
            if (original >= 0) {
                dup2(original, STDOUT_FILENO);
                close(original);
            }
            for (const auto fd : pipe) if (fd >= 0) close(fd);
        }
    } redirect;
    std::cout.flush();
    require(pipe2(redirect.pipe, O_CLOEXEC | O_NONBLOCK) == 0, "create test console pipe");
    const std::array<char, 4096> payload{};
    while (write(redirect.pipe[1], payload.data(), payload.size()) > 0) {}
    require(errno == EAGAIN && fcntl(redirect.pipe[1], F_SETFL, 0) == 0, "fill blocking console pipe");
    redirect.original = fcntl(STDOUT_FILENO, F_DUPFD_CLOEXEC, 3);
    require(redirect.original >= 0 && dup2(redirect.pipe[1], STDOUT_FILENO) >= 0, "redirect the test console");
    const auto log = root / "slow-console.log";
    Process child({"/bin/sh", "-c", "printf guarded-business-output"}, true, log);
    require(child.wait(2) == 0 && read(log) == "guarded-business-output", "full console does not block log or guard");
    require((fcntl(redirect.pipe[1], F_GETFL) & O_NONBLOCK) == 0, "caller console mode is unchanged");
}

void test_sentinel(const fs::path& root) {
    auto await_file = [](const fs::path& path) {
        const auto deadline = steady_seconds() + 5;
        while (!fs::exists(path) && steady_seconds() < deadline) sleep_for(0.01);
        require(fs::exists(path), "sentinel handshake file");
    };
    const auto binary = fs::read_symlink("/proc/self/exe");
    const auto file = root / "child-entered";
    const auto command = Args{"/bin/sh", "-c",
        "read score < /proc/self/oom_score_adj; [ \"$score\" = 1000 ] || exit 91; : > \"$1\"; exit 17",
        "test-sentinel", path_text(file)};
    auto sentinel = sentinel_files(root / "sentinel", command, getpid());
    Process process(sentinel_command(binary, sentinel), true, {}, true);
    try {
        await_file(sentinel.ready);
        require(!fs::exists(file), "ready does not run the child");
        atomic_write(sentinel.start, "");
        await_file(sentinel.exit_code);
        require(fs::exists(file) && trim(read(sentinel.exit_code)) == "17", "child OOM preference and status");
        require(!process.poll(), "sentinel alive after business exit");
        const auto timing = Json::parse(read(sentinel.timing));
        require(timing.at("exit_code") == 17 && timing.at("schema_version") == "guard-business-command-timing-v1",
                "business command timing receipt");
        atomic_write(sentinel.release, "");
        require(process.wait(2) == 17, "sentinel releases with business exit code");
    } catch (...) {
        process.signal(SIGKILL, true);
        process.wait(2, false);
        throw;
    }

    sentinel = sentinel_files(root / "timeout", {"/bin/true"}, getpid());
    auto call = sentinel_command(binary, sentinel);
    const auto delimiter = std::find(call.begin(), call.end(), "--");
    call.insert(delimiter, {"--start-timeout", "0.05"});
    Process timeout(call, true, {}, true);
    require(timeout.wait(2) == 125 && trim(read(sentinel.exit_code)) == "125", "sentinel refuses missing start release");
}

void test_resources(const fs::path& root) {
    const auto scope = root / "scope";
    const auto parent = root / "slice";
    atomic_write(scope / "memory.events", "high 0\nmax 0\noom 0\noom_kill 0\n");
    atomic_write(scope / "memory.current", "100\n");
    atomic_write(scope / "io.stat", "8:0 rbytes=100 wbytes=0 rios=1 wios=0\n");
    atomic_write(scope / "cpu.stat", "usage_usec 1000\nuser_usec 600\nsystem_usec 400\n");
    atomic_write(parent / "memory.events.local", "high 0\noom_kill 0\n");
    atomic_write(parent / "memory.current", "1000\n");
    atomic_write(scope / "cgroup.events", "populated 1\nfrozen 0\n");
    require(!frozen(scope) && !scope_empty(scope), "cgroup population state");
    Resources sample(scope, {parent, Json::object()});
    for (int i = 1; i <= 3; ++i) {
        atomic_write(scope / "memory.events", "high " + std::to_string(i) + "\n");
        require(sample.sample() == (i == 3 ? "memory_high_sustained" : ""), "sustained memory.high");
    }
    atomic_write(scope / "memory.events", "high 3\nmax 1\n");
    require(sample.sample() == "memory_max_guard_cleanup", "memory.max cleanup");
    atomic_write(scope / "memory.events", "high 3\nmax 1\noom 1\n");
    require(sample.sample() == "cgroup_oom", "OOM outranks memory.max");
    atomic_write(scope / "memory.peak", "500\n");
    atomic_write(scope / "cpu.stat", "usage_usec 2000\nuser_usec 1400\nsystem_usec 600\n");
    atomic_write(scope / "io.stat", "8:0 rbytes=300 wbytes=0 rios=2 wios=0\n");
    Json receipt{{"resource_usage", empty_usage()}, {"resource_evidence", empty_evidence()},
                 {"parent_slice", Json::object()}, {"psi_memory", Json::object()}};
    sample.record(receipt);
    require(receipt["resource_usage"]["io_read_bytes"] == 200 && receipt["scope_memory_peak_bytes"] == 500 &&
            receipt["resource_usage"]["cpu_usage_seconds"] == 0.001 && violates_resources(receipt),
            "cgroup CPU/I/O/memory deltas and resource exit");
}
#endif
}  // namespace

int self_test() {
    const Fixture fixture;
    test_plan(fixture.dir);
    test_windows();
    test_storage(fixture.dir);
    test_intervals(fixture.dir);
    std::cout << "PASS argv/limits, calendar/window, receipt/JSONL/lock, pause accounting\n";
#ifdef __linux__
    test_log_mirror(fixture.dir);
    test_sentinel(fixture.dir);
    test_resources(fixture.dir);
    std::cout << "PASS slow-console logging, sentinel gate/release/OOM preference and cgroup resource fixtures\n";
#endif
    return 0;
}

#ifdef __linux__
int memory_test_child() {
    auto block = std::make_unique<unsigned char[]>(128 * 1024 * 1024);
    volatile unsigned char* touch = block.get();
    for (std::size_t i = 0; i < 128 * 1024 * 1024; i += 4096) touch[i] = 1;
    return 90;  // The 64 MiB test scope should stop the child first.
}

int systemd_test() {
    const Fixture fixture;
    const auto binary = path_text(fs::read_symlink("/proc/self/exe"));
    const Environment env{{"SIRUI_SCRATCH_ROOT", path_text(fixture.dir / "scratch")},
        {"SIRUI_OUTPUT_ROOT", path_text(fixture.dir / "output")},
        {"SIRUI_GUARD_RUNTIME_ROOT", path_text(fixture.dir / "runtime")},
        {"SIRUI_TRADING_EVENT_LOGS", "[]"}};
    auto run = [&](const std::string& name, const Args& options, const Args& command,
                   int expected, bool interrupt = false, bool fallback = false) {
        const auto log = fixture.dir / (name + ".log");
        const auto pointer = fixture.dir / (name + ".pointer");
        Args call{binary, "run", "--name", name, "--manifest-out", path_text(pointer), "--log", path_text(log),
            "--cpu-quota", "100%", "--memory-max", "64M", "--memory-swap-max", "0", "--poll-interval", "0.05"};
        call.insert(call.end(), options.begin(), options.end());
        call.push_back("--");
        call.insert(call.end(), command.begin(), command.end());
        auto child_env = env;
        if (fallback) child_env["PATH"] = "";
        Process child(call, true, {}, true, child_env);
        try {
            if (interrupt) {
                const auto deadline = steady_seconds() + 5;
                while (steady_seconds() < deadline) {
                    const auto bytes = maybe_read(log);
                    if (bytes && bytes->find("ready-to-interrupt") != std::string::npos) break;
                    child.pump();
                    sleep_for(0.05);
                }
                child.signal(SIGTERM);
            }
            const auto code = child.wait(25);
            if (code != expected) throw std::runtime_error(name + " unexpected exit: " +
                (code ? std::to_string(*code) : "timeout") + "\n" + child.stderr_text);
            const auto receipt = Json::parse(read(path_arg(trim(read(pointer)))));
            require(receipt.at("guard_exit_code") == expected &&
                    receipt.at("mode") == (fallback ? "fallback" : "systemd"), "live receipt");
            if (fallback) require(receipt.at("scope_unit").is_null(), "fallback has no scope");
            else require(resolve_scope(receipt.at("scope_unit").get<std::string>()).empty(), "live scope removed");
            std::cout << name << " exit=" << *code << " reason=" << receipt.at("termination_reason").dump()
                      << " frozen=" << receipt.at("trading_window").at("frozen_seconds").dump()
                      << " cpu=" << receipt.at("resource_usage").at("cpu_usage_seconds").dump()
                      << " peak_bytes=" << receipt.at("scope_memory_peak_bytes").dump()
                      << " cgroup_wall=" << receipt.at("resource_usage").at("wall_seconds").dump() << '\n';
            return receipt;
        } catch (...) {
            child.signal(SIGTERM);
            if (!child.wait(8, false)) {
                child.signal(SIGKILL);
                child.wait(1, false);
            }
            throw;
        }
    };
    const Args off{"--trading-window", "off"};
    const auto normal = run("normal", off, {"/bin/sh", "-ec",
        "read group < /proc/self/cgroup; scope=/sys/fs/cgroup${group#0::}; "
        "read quota period < \"$scope/cpu.max\"; test \"$quota\" = \"$period\"; "
        "read memory < \"$scope/memory.max\"; test \"$memory\" = 67108864; "
        "read swap < \"$scope/memory.swap.max\"; test \"$swap\" = 0; "
        "printf scope-output; exit 17"}, 17);
    require(normal.at("sentinel_exit_code") == 17 && normal.at("business_command_timing").at("exit_code") == 17
            && read(fixture.dir / "normal.log").find("scope-output") != std::string::npos,
            "live sentinel, logging and nonzero business status");
    const auto watchdog = run("watchdog", {"--trading-window", "off", "--watchdog-timeout", "0.5",
        "--watchdog-check-interval", "0.1"}, {"/bin/sleep", "10"}, 124);
    require(watchdog.at("watchdog").at("triggered") == true &&
            watchdog.at("scope_empty_after_cleanup") == true, "live watchdog cleanup");
    const auto oom = run("oom", off, {binary, "systemd-test-memory-child"}, 4);
    require(oom.at("exit_code") == 137 && oom.at("scope_empty_after_cleanup") == true &&
            (oom.at("termination_reason") == "cgroup_oom" ||
             oom.at("termination_reason") == "memory_max_guard_cleanup"), "live OOM cleanup");
    const auto interrupted = run("signal", off, {"/bin/sh", "-c", "printf ready-to-interrupt; exec /bin/sleep 10"},
                                 143, true);
    require(interrupted.at("termination_reason") == "guard_signal" &&
            interrupted.at("scope_empty_after_cleanup") == true, "live interruption cleanup");
    for (const bool backup : {false, true}) {
        const auto initial = now();
        Args options{"--trading-test-window", iso(initial + ch::seconds(5)), iso(initial + ch::seconds(11)),
                     "--trading-test-drain-seconds", "0"};
        if (backup) options.insert(options.end(), {"--trading-test-skip-timer", "freeze",
                                                    "--trading-test-skip-timer", "thaw"});
        const auto result = run(backup ? "backup" : "timers", options, {"/bin/sleep", "16"}, 0);
        const auto& trading = result.at("trading_window");
        require(trading.at("frozen_seconds").get<double>() >= 2 && trading.at("freeze_intervals").size() == 1,
                "live confirmed freeze and thaw");
        const auto attempts = trading.at("backup").at("attempts").size();
        require(backup ? attempts >= 2 : attempts == 0, "live scheduled and backup actions");
    }
    const auto initial = now();
    const auto fallback = run("fallback", {"--allow-fallback", "--trading-test-window",
        iso(initial + ch::seconds(2)), iso(initial + ch::seconds(4))},
        {"/bin/sh", "-c", "/bin/sleep 6; exit 17"}, 17, false, true);
    require(fallback.at("termination_reason").is_null() && fallback.at("fallback_pause_intervals").size() == 1 &&
            fallback.at("trading_window").at("frozen_seconds").get<double>() >= 1,
            "explicit fallback preserves business status and the POSIX process group pause interval");
    return 0;
}
#endif
}  // namespace guard
