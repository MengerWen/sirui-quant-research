#include "fixture.hpp"
#include "probes.hpp"

#include <chrono>
#include <ctime>
#include <iostream>

#ifdef __linux__
#include <sys/resource.h>
#endif

namespace ms = algobench::v2_microstructure;
namespace {

struct Count final : ms::Sink {
    std::uint64_t buckets{}, cohorts{}, exits{}, credited{}, fingerprint{};
    void on_bucket(const ms::Bucket& row) override {
        ++buckets;
        if (row.recovery) {
            credited += static_cast<std::uint64_t>(row.recovery->filled);
            fingerprint = 31 * fingerprint + static_cast<std::uint64_t>(row.recovery->alive + row.recovery->filled);
        }
    }
    void on_half_recovery(const ms::HalfRecovery&) override { ++cohorts; }
    void on_exit(const ms::Exit&) override { ++exits; }
};

}  // namespace

int main() {
    constexpr ms::Integer events = 1'000'000;
    Count count;
    auto depth = ms::Integer{10'000'000};
    const auto snapshot = [&] { return ms::fixture::book(99, 200, 101, depth); };
    const auto start = std::chrono::steady_clock::now();
    const auto cpu_start = std::clock();
    ms::Probe probe(count, ms::morning_open, snapshot());
    for (ms::Integer i = 0; i < events; i += 4) {
        const auto wall = ms::morning_open + i;
        const auto id = 20 + i / 4;
        const auto previous_depth = depth;
        depth -= 8;
        probe.push({wall, i, ms::Kind::trade, ms::Side::ask, 10, 101, 8, previous_depth}, snapshot());
        depth += 16;
        probe.push({wall + 1, i + 1, ms::Kind::add, ms::Side::ask, id, 101, 16}, snapshot());
        depth -= 8;
        probe.push({wall + 2, i + 2, ms::Kind::cancel, ms::Side::ask, id, 101, 8}, snapshot());
        depth -= 8;
        probe.push({wall + 3, i + 3, ms::Kind::trade, ms::Side::ask, id, 101, 8, depth + 8}, snapshot());
    }
    probe.finish(ms::morning_open + events + 10'000);
    const auto elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    const auto cpu = static_cast<double>(std::clock() - cpu_start) / CLOCKS_PER_SEC;
    const auto stats = probe.stats();
    std::cout << "events=" << events << " cohorts=" << count.cohorts << " buckets=" << count.buckets
              << " exits=" << count.exits << " filled_bucket_shares=" << count.credited << " fingerprint=" << count.fingerprint
              << " wall_seconds=" << elapsed << " cpu_seconds=" << cpu << " events_per_second=" << events / elapsed
              << " peak_cohorts=" << stats.peak_cohorts << " peak_orders=" << stats.peak_orders
              << " peak_allocations=" << stats.peak_allocations;
#ifdef __linux__
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) == 0) std::cout << " peak_rss_kib=" << usage.ru_maxrss;
#endif
    std::cout << '\n';
    // Some allocations are made after the shorter recovery buckets closed.
    if (count.cohorts != events / 2 || count.buckets != 4 * count.cohorts || count.credited == 0
        || count.credited > 8'000'000) {
        std::cerr << "benchmark output did not exercise the expected workload\n";
        return 1;
    }
}
