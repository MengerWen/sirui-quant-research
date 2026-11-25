#include "opening_f40_matching.hpp"
#include "kernels/f40_assignment/f40_assignment_v1.hpp"

#include <array>
#include <bit>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <iostream>
#include <numeric>
#include <string_view>
#include <sys/resource.h>
#include <thread>
#include <tuple>
#include <unistd.h>

namespace szse344 {
F40Matching s4c_baseline_match_f40_opening(std::span<const Event>, const ReplayPlan&, std::int64_t,
    std::span<const F40Episode>, const F40CandidateOptions&, std::int64_t, std::counting_semaphore<16>*);
OpeningF40Factors s4c_baseline_score_f40_opening(std::span<const Event>, const ReplayPlan&, std::int64_t,
    std::span<const F40Episode>, const F40Matching&, double, std::int64_t, const OpeningOrderScoreSink&);
}

extern "C" int s4c_baseline_pair_f40_assignment_certified_priced64_32(std::int64_t, std::int64_t,
    std::int64_t, const std::int64_t*, const std::int32_t*, const double*, std::int64_t*, std::int64_t,
    double, int*, int) noexcept;

namespace {
using namespace szse344;
using Clock = std::chrono::steady_clock;
constexpr auto start = 34200'000'000'000LL;

void check(bool condition, std::string_view message) {
    if (!condition) throw std::runtime_error(std::string(message));
}

std::uint64_t bits(double value) { return std::bit_cast<std::uint64_t>(value); }

struct Fixture {
    std::vector<Event> events;
    ReplayPlan plan;
    std::vector<F40Episode> episodes;

    std::size_t order(Side side, std::int64_t time, std::int64_t sequence, std::int64_t price, std::int64_t qty) {
        const auto slot = plan.orders.size();
        const auto index = events.size();
        const auto id = static_cast<std::int64_t>(index)*20'000'003+501;
        events.push_back({Kind::order, sequence, 1, start+time, qty, price, id, 0, 0,
            side == Side::buy ? "buy" : "sell", "limit"});
        plan.orders.push_back({index, side, OrderType::limit, 0, 0, 0, index});
        plan.slots.push_back({slot, 0});
        return slot;
    }

    void group(int count, Side side, std::int64_t epoch, bool sparse, bool contested = false) {
        constexpr std::int64_t step = 100;
        const auto price = side == Side::buy ? 10000 : 20000;
        const auto qty = [&](int index) { return 10000LL + 64LL * (contested ? index / 2 : index); };
        for (int row = 0; row < count; ++row) {
            const auto owner = order(side, epoch-1, 1, price, qty(row));
            episodes.push_back({events[owner].id, price, start+epoch+row*step,
                10+row, side, static_cast<double>(qty(row)), owner});
        }
        std::reverse(episodes.end()-count, episodes.end());
        for (int col = 0; col < count; ++col) {
            const auto time = sparse ? col*2200+1 : count*step+col;
            order(side, epoch+time, 100000+col, price, qty(col) + (contested ? col % 2 : 0));
        }
    }
};

using Score = std::tuple<std::int64_t, std::size_t, std::uint64_t, bool>;
struct Receipt {
    F40Matching matching;
    OpeningF40Factors factors;
    std::vector<Score> scores;
};

auto edge_fields(const F40Candidate& edge) {
    return std::tuple{edge.episode_id, edge.episode_end_seq, edge.replacement_order_id,
        edge.replacement_submit_seq, bits(edge.weight), edge.replacement_slot};
}
auto factor_fields(const F40Direction& side) {
    return std::tuple{bits(side.value), bits(side.numerator), side.orders, side.observable};
}

std::uint64_t fingerprint(const Receipt& receipt) {
    std::uint64_t hash = 0xcbf29ce484222325ULL;
    const auto add = [&](auto... values) {
        ((hash = (hash ^ static_cast<std::uint64_t>(values)) * 0x100000001b3ULL), ...);
    };
    add(receipt.factors.denominator, receipt.factors.valid_paths, receipt.matching.components,
        receipt.matching.maximum_component_edges, receipt.matching.selected.size(), receipt.scores.size());
    for (const auto& scan : receipt.matching.scans) add(scan.eligible, scan.positive);
    for (const auto& edge : receipt.matching.selected) std::apply(add, edge_fields(edge));
    for (const auto& side : receipt.factors.sides) std::apply(add, factor_fields(side));
    for (const auto& score : receipt.scores) std::apply(add, score);
    return hash;
}

void compare(const Receipt& a, const Receipt& b) {
    check(a.matching.components == b.matching.components
        && a.matching.maximum_component_edges == b.matching.maximum_component_edges, "分量计数差异");
    for (std::size_t side = 0; side < a.matching.scans.size(); ++side) {
        check(a.matching.scans[side].eligible == b.matching.scans[side].eligible
            && a.matching.scans[side].positive == b.matching.scans[side].positive, "候选计数差异");
        check(factor_fields(a.factors.sides[side]) == factor_fields(b.factors.sides[side]), "因子位型差异");
    }
    check(a.factors.denominator == b.factors.denominator && a.factors.valid_paths == b.factors.valid_paths,
        "路径或分母差异");
    check(a.matching.selected.size() == b.matching.selected.size(), "选边数量差异");
    for (std::size_t i = 0; i < a.matching.selected.size(); ++i) {
        check(edge_fields(a.matching.selected[i]) == edge_fields(b.matching.selected[i]), "选边或权重位型差异");
    }
    check(a.scores == b.scores && fingerprint(a) == fingerprint(b), "逐单输出或逻辑指纹差异");
}

rusage usage() {
    rusage value{};
    check(getrusage(RUSAGE_SELF, &value) == 0, "getrusage");
    return value;
}

double cpu_seconds(const rusage& value) {
    return value.ru_utime.tv_sec + value.ru_utime.tv_usec / 1e6
        + value.ru_stime.tv_sec + value.ru_stime.tv_usec / 1e6;
}

class SampledRss {
    long peak_ = 0;
    std::jthread sampler_{[this](std::stop_token stop) {
        auto* statm = std::fopen("/proc/self/statm", "r");
        if (!statm) return;
        do {
            long pages = 0, rss = 0;
            std::rewind(statm);
            if (std::fscanf(statm, "%ld %ld", &pages, &rss) == 2) peak_ = std::max(peak_, rss);
            std::this_thread::sleep_for(std::chrono::milliseconds(4));
        } while (!stop.stop_requested());
        std::fclose(statm);
    }};
public:
    long finish() {
        sampler_.request_stop();
        sampler_.join();
        check(peak_ > 0, "RSS 采样为空");
        return peak_ * sysconf(_SC_PAGESIZE) / 1024;
    }
};

void check_slots(std::counting_semaphore<16>& slots, int expected) {
    int count = 0;
    while (slots.try_acquire()) ++count;
    check(count == expected, "空闲工位数量变化");
}

Receipt run(const Fixture& fixture, const F40CandidateOptions& options, std::string_view name,
        bool old, int workers, double* total = nullptr) {
    std::counting_semaphore<16> slots(workers-1);
    const auto match = old ? s4c_baseline_match_f40_opening : match_f40_opening;
    const auto score = old ? s4c_baseline_score_f40_opening : score_f40_opening;
    Receipt result{};
    SampledRss rss;
    const auto before = usage();
    const auto started = Clock::now();
    result.matching = match(fixture.events, fixture.plan, 0, fixture.episodes, options, 6LL << 30, &slots);
    const auto matched = Clock::now();
    result.factors = score(fixture.events, fixture.plan, 0, fixture.episodes, result.matching, 5., 3,
        [&](std::int64_t id, std::size_t column, double value, bool observed) {
            result.scores.emplace_back(id, column, bits(value), observed);
        });
    const auto finished = Clock::now();
    const auto after = usage();
    const auto peak = rss.finish();
    check_slots(slots, workers-1);
    const auto seconds = [](auto duration) { return std::chrono::duration<double>(duration).count(); };
    if (total) *total = seconds(finished-started);
    std::cout << name << " version=" << (old ? "old" : "new") << " workers=" << workers
        << " candidate_s=" << result.matching.candidate_nanoseconds / 1e9
        << " graph_s=" << result.matching.graph_nanoseconds / 1e9
        << " assignment_s=" << result.matching.assignment_nanoseconds / 1e9
        << " match_s=" << seconds(matched-started) << " score_s=" << seconds(finished-matched)
        << " total_s=" << seconds(finished-started) << " cpu_s=" << cpu_seconds(after)-cpu_seconds(before)
        << " sampled_rss_kib=" << peak << " process_hwm_kib=" << after.ru_maxrss
        << " max_component=" << result.matching.maximum_component_edges
        << " components=" << result.matching.components << " matched=" << result.matching.selected.size()
        << " fingerprint=" << std::hex << fingerprint(result) << std::dec << std::endl;
    return result;
}

constexpr F40CandidateOptions normal{1'000'000, 1'000'000, 100, 2., 1e8, 1e12, 1., 1., 0.125};

void opening_case(int count, bool contested, std::string_view mode) {
    Fixture fixture;
    fixture.group(count, Side::buy, 1000, false, contested);
    fixture.group(500, Side::sell, 60'000'000, true);
    fixture.group(19, Side::buy, 100'000'000, false);
    const auto name = contested ? "contested" : "dense";
    if (mode == "baseline") {
        run(fixture, normal, name, true, 8);
        return;
    }
    if (mode == "exact") {
        const auto baseline = run(fixture, normal, name, true, 1);
        compare(baseline, run(fixture, normal, name, true, 8));
        for (const auto workers : {1, 8, 16}) compare(baseline, run(fixture, normal, name, false, workers));
        check(baseline.matching.maximum_component_edges >= 30'000'000 && baseline.matching.components >= 3,
            "样本未覆盖重分量与混合分量");
        return;
    }
    std::array<double, 4> times{};
    const auto baseline = run(fixture, normal, name, true, 8, &times[0]);
    compare(baseline, run(fixture, normal, name, false, 16, &times[1]));
    compare(baseline, run(fixture, normal, name, false, 16, &times[2]));
    compare(baseline, run(fixture, normal, name, true, 8, &times[3]));
    std::cout << name << " abba_reduction_pct=" << 100 * (1 - (times[1]+times[2]) / (times[0]+times[3]))
        << " exact=1" << std::endl;
}

void boundary_cases() {
    Fixture empty;
    compare(run(empty, normal, "empty", true, 8), run(empty, normal, "empty", false, 16));
    Fixture fixture;
    fixture.group(2600, Side::buy, 1000, false);
    for (const auto old : {true, false}) {
        for (const auto workers : {1, 8, 16}) {
            std::counting_semaphore<16> slots(workers-1);
            const auto match = old ? s4c_baseline_match_f40_opening : match_f40_opening;
            constexpr std::int64_t node_budget = 7800 * 256;
            bool hit = false;
            try {
                match(fixture.events, fixture.plan, 0, fixture.episodes, normal,
                    node_budget + 100'000 * 32, &slots);
            } catch (const std::runtime_error& error) {
                hit = std::string_view(error.what()) == "F40 graph exceeds the recorded edge budget";
            }
            check(hit, "超预算应返回同一异常");
            check_slots(slots, workers-1);
        }
    }
    std::cout << "empty_and_budget exact=1" << std::endl;
}

void solver_case(bool tie) {
    const std::int64_t rows = tie ? 257 : 5770;
    const std::int64_t edges = rows * rows;
    constexpr std::int32_t origin = 17;
    std::vector<std::int64_t> offsets(rows+1);
    auto indices = std::make_unique_for_overwrite<std::int32_t[]>(edges);
    auto weights = std::make_unique_for_overwrite<double[]>(edges);
    for (std::int64_t i = 0; i < rows; ++i) {
        offsets[i+1] = offsets[i] + rows;
        for (std::int64_t j = 0; j < rows; ++j) {
            indices[offsets[i]+j] = static_cast<std::int32_t>(j) + origin;
            weights[offsets[i]+j] = tie ? 0.5 : j == i ? 1.0
                : std::nextafter(0.125, std::numeric_limits<double>::infinity());
        }
    }
    std::vector<std::int64_t> answer(rows), baseline(rows);
    const auto run_solver = [&](auto solve, bool old, int workers, auto& output) {
        int certified = -1;
        const auto began = Clock::now();
        const auto before = usage();
        check(!solve(rows, 2*rows, edges, offsets.data(), indices.get(), weights.get(), output.data(),
            origin, 0.125, &certified, workers), "定价指派返回错误");
        check(certified == (tie ? 0 : 2), "定价指派证书路径差异");
        const auto wall = std::chrono::duration<double>(Clock::now()-began).count();
        std::cout << "solver version=" << (old ? "old" : "new") << " workers=" << workers << " edges=" << edges
            << " certified=" << certified << " wall_s=" << wall
            << " cpu_s=" << cpu_seconds(usage())-cpu_seconds(before) << std::endl;
        return wall;
    };
    for (const auto workers : {1, 8}) {
        run_solver(s4c_baseline_pair_f40_assignment_certified_priced64_32, true, workers, baseline);
        run_solver(pair_f40_assignment_certified_priced64_32, false, workers, answer);
        check(answer == baseline, "定价指派结果差异");
    }
    run_solver(pair_f40_assignment_certified_priced64_32, false, 16, answer);
    check(answer == baseline, "16 工位定价指派结果差异");
    if (!tie) {
        const auto old_first = run_solver(s4c_baseline_pair_f40_assignment_certified_priced64_32, true, 8, baseline);
        const auto new_first = run_solver(pair_f40_assignment_certified_priced64_32, false, 16, answer);
        check(answer == baseline, "首轮定价配对差异");
        const auto new_second = run_solver(pair_f40_assignment_certified_priced64_32, false, 16, answer);
        const auto old_second = run_solver(s4c_baseline_pair_f40_assignment_certified_priced64_32, true, 8, baseline);
        check(answer == baseline, "次轮定价配对差异");
        std::cout << "solver abba_reduction_pct=" << 100 * (1 - (new_first+new_second) / (old_first+old_second))
            << " exact=1" << std::endl;
    }
}

void csr_case() {
    using namespace f40_assignment;
    constexpr Position rows = 1300, columns = 1800;
    constexpr Offset edges = static_cast<Offset>(rows)*columns;
    CsrBuilderV1 old(rows, edges);
    ChunkedCsrBuilderV2 current(rows, 3);
    std::array<std::vector<Position>, 2> component_rows;
    std::vector<Position> map(2 * columns);
    for (Position column = 0; column < 2 * columns; ++column) map[column] = column / 2;
    // 在同一页混排不同分量的行，跨任务边界的页仍须读取完整。
    for (Position row = rows-1; row >= 0; --row) {
        const auto side = row % 2;
        for (Position column = 0; column < columns; ++column) {
            const auto weight = column == row / 2 ? 1. : 0.5 + column / 8192.;
            old.append(row, 2*column + side, weight);
            current.append(row % 3, row, 2*column + side, weight);
        }
    }
    for (Position row = 0; row < rows; ++row) component_rows[row % 2].push_back(row);
    check(current.index_rows() == edges, "直接 CSR 边数差异");
    const std::array<ChunkedCsrBuilderV2::ComponentRows, 2> layout{{
        {component_rows[0], true}, {component_rows[1], true}}};
    std::counting_semaphore<16> slots(15);
    const auto graphs = current.compact(layout, map, &slots);
    for (std::size_t graph = 0; graph < graphs.size(); ++graph) {
        const auto expected = old.compact(component_rows[graph], map, 2);
        const auto a = expected.view(), b = graphs[graph].view();
        check(std::ranges::equal(a.offsets, b.offsets) && std::ranges::equal(a.columns, b.columns),
            "直接 CSR 行偏移或列秩差异");
        check(std::ranges::equal(a.weights, b.weights, [](auto x, auto y) { return bits(x) == bits(y); }),
            "直接 CSR 权重位型差异");
        std::vector<std::int64_t> old_selected(component_rows[graph].size()), selected(old_selected.size());
        check(expected.select_unique_row_maxima(columns, 0.125, old_selected)
            && graphs[graph].select_unique_row_maxima(columns, 0.125, selected)
            && old_selected == selected, "直接 CSR 的逐行唯一最优证书差异");
    }
    check_slots(slots, 15);
    std::cout << "direct_csr edges=" << edges << " components=2 exact=1" << std::endl;
}
}

int main(int argc, char** argv) {
    try {
        const std::string_view mode = argc > 1 ? argv[1] : "exact";
        if (mode == "solver") {
            solver_case(true);
            solver_case(false);
        } else if (mode == "boundary") {
            boundary_cases();
            csr_case();
        } else if (mode == "baseline" || mode == "bench" || mode == "exact") {
            const std::string_view scenario = argc > 2 ? argv[2] : "all";
            if (scenario == "all" || scenario == "dense") opening_case(7746, false, mode);
            if (scenario == "all" || scenario == "contested") opening_case(5760, true, mode);
            check(scenario == "all" || scenario == "dense" || scenario == "contested", "未知负载");
        } else {
            throw std::invalid_argument("未知运行模式");
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
