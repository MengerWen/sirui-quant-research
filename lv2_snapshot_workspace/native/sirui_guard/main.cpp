#include "contract.hpp"

#include <iostream>

namespace guard {
namespace {
int entry(const Args& args) {
    if (args.size() < 2 || args[1] == "--help" || args[1] == "help") {
        std::cout << "sirui_guard [run] --name NAME --manifest-out POINTER [OPTIONS] -- COMMAND [ARG ...]\n"
                     "sirui_guard [run] --name NAME --dry-run [OPTIONS] -- COMMAND [ARG ...]\n"
                     "sirui_guard window --at ISO_TIMESTAMP [--query-budget-seconds N]\n"
                     "sirui_guard lock-status [--lock-name NAME]\n"
                     "sirui_guard freeze|thaw --unit guard-NAME.scope --log JOURNAL\n"
                     "Run defaults: --cpu-quota 1600% --memory-max 100G --memory-swap-max 0\n"
                     "See README.md for the complete option and receipt contract.\n";
        return args.size() < 2 ? 2 : 0;
    }
    const auto& verb = args[1];
    Cursor input{args, 2};
#ifdef SIRUI_GUARD_TESTS
    if (verb == "self-test") return self_test();
#ifdef __linux__
    if (verb == "systemd-test") return systemd_test();
    if (verb == "systemd-test-memory-child") return memory_test_child();
#endif
#endif
    if (verb == "window") {
        if (input.next() != "--at") throw UsageError("window requires --at ISO_TIMESTAMP");
        const auto moment = parse_moment(input.value("--at"));
        double budget = 0;
        if (!input.done()) {
            if (input.next() != "--query-budget-seconds") throw UsageError("unexpected window option");
            budget = number(input.value("--query-budget-seconds"), true);
        }
        if (!input.done()) throw UsageError("unexpected window argument");
        const auto value = window_at(moment, budget);
        std::cout << Json{{"status", static_cast<int>(value.day)}, {"wait_seconds", value.wait_seconds}}.dump() << '\n';
        return 0;
    }
    if (verb == "lock-status") {
        std::string name = "heavy_task";
        if (!input.done()) {
            if (input.next() != "--lock-name") throw UsageError("unexpected lock-status option");
            name = input.value("--lock-name");
        }
        if (!input.done()) throw UsageError("unexpected lock-status argument");
        valid_name(name);
        const auto path = locations().lock(name);
        bool busy = false;
        try { const Lock lock(path); }
        catch (const Busy&) { busy = true; }
        std::cout << Json{{"lock_path", path_text(path)}, {"state", busy ? "busy" : "available"}}.dump() << '\n';
        return busy ? 3 : 0;
    }
    if (verb == "freeze" || verb == "thaw") {
        const auto action = parse_action(verb, input);
#ifdef __linux__
        return run_action(action);
#else
        throw UsageError("live trading actions require Linux cgroup v2");
#endif
    }
    if (verb == "sentinel") {
        const auto sentinel = parse_sentinel(input);
#ifdef __linux__
        return run_sentinel(sentinel);
#else
        throw UsageError("live sentinel requires Linux");
#endif
    }
#ifdef __linux__
    if (verb == "preferred-child") return run_preferred_child(input.command());
#endif
    if (verb != "run") --input.index;
    auto options = parse_options(input);
    if (options.helper.empty()) {
        options.helper =
#ifdef __linux__
            fs::read_symlink("/proc/self/exe");
#else
            fs::absolute(path_arg(args[0]));
#endif
    }
    if (options.dry_run) {
        const auto paths = locations();
        const auto unit = "guard-" + options.name + "-dry-run.scope";
        const auto sentinel = sentinel_files(paths.runtime / unit, options.command, 0);
        std::cout << execution_plan(options, paths, unit, paths.journal(unit), sentinel).dump(2) << '\n';
        return 0;
    }
#ifdef __linux__
    return run_linux(std::move(options));
#else
    throw UsageError("live guard requires Linux cgroup v2; use --dry-run for a portable contract check");
#endif
}
}  // namespace
}  // namespace guard

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
#else
int main(int argc, char** argv) {
#endif
    try {
        guard::Args args;
        for (int i = 0; i < argc; ++i) {
#ifdef _WIN32
            args.push_back(guard::path_text(guard::fs::path(argv[i])));
#else
            args.emplace_back(argv[i]);
#endif
        }
        return guard::entry(args);
    } catch (const guard::UsageError& error) {
        std::cerr << error.what() << '\n';
        return 2;
    } catch (const guard::Busy& error) {
        std::cerr << error.what() << '\n';
        return 3;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 4;
    }
}
