#include "day_telemetry.hpp"

#include <iostream>
#ifdef __linux__
#include <sys/prctl.h>
#include <sys/resource.h>
#endif

namespace ds = sirui::doris_stream;

int main(int argc, char** argv) {
    try {
        const auto started = std::chrono::steady_clock::now();
        if (argc != 3) throw std::invalid_argument("usage: doris-day-telemetry DATE TRADING_CALENDAR.json");
#ifdef __linux__
        // A crash must not persist process memory containing raw L2 data.
        if (prctl(PR_SET_DUMPABLE, 0) != 0) throw std::runtime_error("could not disable process dumps");
#endif
        const auto plan = ds::day_telemetry_plan(argv[1]);
        ds::DayTelemetry telemetry(plan.date);
        ds::Options options;
        options.query_workers = 2;
        options.inflight_bytes = 2 * 3 * ds::hard_bytes;
        options.query_observer = [&](const ds::Query& q, const ds::Metrics& m, bool split) {
            telemetry.observe_query(q, m, split);
        };
        // No legacy subprocess or file-backed source, no IPC or identity output.
        const auto fetch = ds::doris_source(argv[2], options.query_workers, {}, ds::DorisTransport::text_fast);
        const auto metrics = ds::stream(plan, fetch, [&](const ds::Stock& stock) {
            telemetry.consume(stock);
        }, options);
        if (metrics.stocks != plan.codes.size()) throw std::logic_error("incomplete day coverage");
        auto result = telemetry.finish(metrics);
        const auto seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
        result["T_day_seconds"] = seconds;
#ifdef __linux__
        rusage usage{};
        if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("getrusage failed");
        const auto time = [](const timeval& tv) { return tv.tv_sec + tv.tv_usec * 1e-6; };
        const double cpu = time(usage.ru_utime) + time(usage.ru_stime);
        result["process_cpu_seconds"] = cpu;
        result["process_effective_cores"] = cpu / seconds;
        result["process_peak_rss_bytes"] = static_cast<std::uint64_t>(usage.ru_maxrss) * 1024;
#endif
        std::cout << result.dump(2) << '\n';
        if (!std::cout) throw std::runtime_error("aggregate output failed");
        return 0;
    } catch (...) {
        // Do not relay gateway diagnostics which may contain identifiers or source values.
        std::cerr << R"({"complete":false,"error":"day telemetry failed; no day receipt accepted"})" << '\n';
        return 1;
    }
}
