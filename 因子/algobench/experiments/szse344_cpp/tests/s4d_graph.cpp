#include "s4d_run.hpp"
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wsubobject-linkage"
#include <opening_candidates.cpp>
#pragma GCC diagnostic pop

#include <fstream>
#include <sys/resource.h>
#include <time.h>

namespace szse344 {
namespace {
struct GraphFixture {
    static constexpr int left = 512, right = 96'000;
    const std::int64_t count;
    bool broken = false;
    std::int64_t event_position(std::int64_t row) const { return broken && row == count / 2 ? left : row / right; }
    std::int64_t replacement_position(std::int64_t row) const { return right - row % right; }
    std::int64_t cancel_position(std::int64_t) const { return 0; }
    double score(std::int64_t row) const { return row / right + 1 == replacement_position(row) ? .9 : .2; }
};

double clock_value(clockid_t clock) {
    timespec now{};
    if (clock_gettime(clock, &now) != 0) throw std::runtime_error("clock_gettime");
    return static_cast<double>(now.tv_sec) + 1e-9 * static_cast<double>(now.tv_nsec);
}
}

extern "C" __attribute__((visibility("default")))
void run_s4d_graph(int, int workers, bool verify, S4dRun& result) {
    result = {};
    std::ofstream reset("/proc/self/clear_refs");
    reset << '5' << std::flush;
    if (!reset) throw std::runtime_error("process VmHWM reset failed");
    StockColumns stock;
    auto& c = stock.integer;
    auto& ids = c[StockColumns::order_id];
    ids.resize(GraphFixture::right + 1);
    std::iota(ids.begin(), ids.end(), 100);
    c[StockColumns::submit_time].resize(ids.size(), 50);
    c[StockColumns::submit_seq].resize(ids.size(), 51);
    c[StockColumns::cancel_owner] = {0};
    c[StockColumns::cancel_time] = {25};
    c[StockColumns::cancel_seq] = {31};
    stock.side.resize(ids.size(), -1);
    std::vector<OpeningBboMove> moves(GraphFixture::left);
    for (int i = 0; i < GraphFixture::left; ++i) moves[i].sequence = 200 + i;
    std::counting_semaphore<16> slots(workers - 1);
    OpeningBboMatches evidence{};
    const auto solve = [&](const GraphFixture& graph) {
        return solve_bbo_graph(graph, stock, moves, .1, 0, 8LL << 30, evidence
#ifdef S4D_CURRENT
            , &slots
#endif
        );
    };
    const GraphFixture graph{static_cast<std::int64_t>(GraphFixture::left) * GraphFixture::right};
    const auto wall = clock_value(CLOCK_MONOTONIC), cpu = clock_value(CLOCK_PROCESS_CPUTIME_ID);
    const auto matches = solve(graph);
    result.wall = clock_value(CLOCK_MONOTONIC) - wall;
    result.cpu = clock_value(CLOCK_PROCESS_CPUTIME_ID) - cpu;
    result.bbo_edges = graph.count;
    result.ordering = evidence.ordering_nanoseconds;
    if (matches.size() != GraphFixture::left) throw std::logic_error("giant graph missed matches");
    for (std::size_t i = 0; i < matches.size(); ++i) {
        const auto& m = matches[i].match;
        if (m.new_id != ids[i + 1] || m.score != .9) throw std::logic_error("giant graph did not select the unique optimum");
        if (verify) result.fields.insert(result.fields.end(), {
            static_cast<std::uint64_t>(m.event_sequence), static_cast<std::uint64_t>(m.old_id),
            static_cast<std::uint64_t>(m.new_id), std::bit_cast<std::uint64_t>(m.score)});
    }
    std::ifstream status("/proc/self/status");
    for (std::string name; status >> name;) {
        if (name == "VmHWM:") {
            status >> result.rss;
            break;
        }
        std::getline(status, name);
    }
    if (!result.rss) throw std::logic_error("missing peak RSS");
    if (verify) {
        bool rejected = false;
        try {
            solve({3LL * GraphFixture::right, true});
        } catch (const std::invalid_argument&) {
            rejected = true;
        }
        if (!rejected) throw std::logic_error("giant graph did not exercise the CSR exception");
        moves.resize(270'000);
        const auto sparse = solve({3LL * GraphFixture::right});
        if (sparse.size() != 3) throw std::logic_error("sparse CSR fixture missed matches");
        for (const auto& match : sparse) {
            result.fields.push_back(static_cast<std::uint64_t>(match.match.new_id));
            result.fields.push_back(std::bit_cast<std::uint64_t>(match.match.score));
        }
    }
    for (int i = 1; i < workers; ++i) {
        if (!slots.try_acquire_for(std::chrono::milliseconds(100))) throw std::logic_error("CSR leaked a permit");
    }
    if (slots.try_acquire()) throw std::logic_error("CSR returned an extra permit");
}
}  // namespace szse344
