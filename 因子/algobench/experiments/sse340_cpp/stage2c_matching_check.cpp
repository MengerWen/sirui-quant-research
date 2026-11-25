#include "opening_f40_matching.hpp"
#include "sse_page_envelope.hpp"

#include <arrow/buffer.h>

#include <bit>
#include <fstream>
#include <iostream>
#include <iterator>

namespace {
using namespace sse340;

void check(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

void verify_slots(OpeningWorkerSlots& slots, int count) {
    int returned = 0;
    while (slots.try_acquire()) ++returned;
    if (returned) slots.release(returned);
    check(returned == count, "matching did not restore the idle slots");
}

void check_f40(int width, Integer price_gate, Integer expected_edges, bool large) {
    OpeningCandidateStock stock{Window{0}, {}, {}, {}, {}, {}, {}, {}};
    std::vector<Lifecycle> life(4 * width);
    std::vector<PublicOrder> public_orders(4 * width);
    std::vector<F40Episode> episodes;
    for (int side = 0; side < 2; ++side) {
        for (int i = 0; i < width; ++i) {
            const auto source = static_cast<std::size_t>(2 * side * width + i);
            for (int replacement = 0; replacement < 2; ++replacement) {
                const auto slot = source + replacement * width;
                auto& order = life[slot];
                order.order_id = static_cast<Integer>(slot + 1);
                order.price = 100'000 + i * 100 + (!large && i >= width / 2 ? 100'000 : 0);
                order.quantity = 100;
                order.submit_ts = stock.window.start + 2 * replacement * second;
                order.submit_seq = static_cast<Integer>(slot + 1);
                order.count_eligible = true;
                public_orders[slot].add_source = 1;
            }
            episodes.push_back({source, life[source].price, stock.window.start + second, life[source].submit_seq, 100.0});
        }
    }
    for (std::size_t i = 0; i < life.size(); ++i)
        stock.orders.push_back({&life[i], &public_orders[i], nullptr, i < life.size() / 2 ? Side::buy : Side::sell, false});
    const F40CandidateOptions options{second, 4 * width, static_cast<double>(price_gate), 1.0, 1e15, 2048.0, 1.0, 0.01};
    constexpr Integer budget = 256 * 1024 * 1024;
    OpeningWorkerSlots slots(15);
    const auto serial = match_f40_opening(stock, episodes, options, budget);
    const auto parallel = match_f40_opening(stock, episodes, options, budget, &slots);
    verify_slots(slots, 15);
    check(parallel.parallel_sides && (parallel.maximum_assignment_workers > 1) == large,
        "F40 did not exercise the expected worker path");
    check(serial.selected.size() == episodes.size() && parallel.selected.size() == serial.selected.size(),
        "unexpected F40 matching size");
    check(parallel.components == (large ? 2 : 4) && parallel.components == serial.components,
        "unexpected F40 component count");
    for (std::size_t side = 0; side < 2; ++side) {
        check(parallel.scans[side].eligible == expected_edges && parallel.scans[side].positive == expected_edges
                && serial.scans[side].eligible == expected_edges && serial.scans[side].positive == expected_edges,
            "F40 stress scan differs from the known graph");
    }
    for (std::size_t i = 0; i < serial.selected.size(); ++i) {
        const auto& a = serial.selected[i];
        const auto& b = parallel.selected[i];
        check(a.episode == b.episode && a.replacement == b.replacement && a.episode == i
                && a.replacement == episodes[i].order_slot + width
                && std::bit_cast<std::uint64_t>(a.weight) == std::bit_cast<std::uint64_t>(b.weight),
            "F40 stress selection differs");
    }
    bool rejected = false;
    try {
        match_f40_opening(stock, episodes, options, 384 * 1024, &slots);
    } catch (const std::length_error&) {
        rejected = true;
    }
    verify_slots(slots, 15);
    check(rejected, "F40 stress graph did not reject an insufficient memory budget");
    std::cout << "F40 " << 2 * expected_edges << " edges, " << serial.selected.size()
        << " exact selections, up to " << parallel.maximum_assignment_workers << " CSR/solver workers on one side\n";
}

void check_bbo(const char* fixture) {
    std::ifstream source(fixture, std::ios::binary);
    check(source.good(), "missing BBO stress fixture");
    auto buffer = arrow::Buffer::FromString(std::string(std::istreambuf_iterator<char>(source), {}));
    const auto page = decode_page(std::move(buffer), true);
    const auto replay = replay_opening(page.source, page.clock, page.window, page.phase_present);
    const auto prestate = prepare_opening_prestate(replay, page.window);
    const auto stock = prepare_opening_candidate_stock(replay, page.window, prestate.get());
    const auto moves = opening_bbo_moves(replay, page.window, prestate.get());
    constexpr OpeningPairOptions pair{1.0, 256.0, 1.0, 2.0, 2.0};
    constexpr OpeningBboOptions options{pair, 2.0, 1.0, 0.01};
    OpeningWorkerSlots slots(15);
    const auto actual = opening_bbo_matches(stock, moves, {options, options}, 64 * 1024 * 1024, &slots);
    verify_slots(slots, 15);
    check(actual.maximum_scan_workers > 1, "BBO did not borrow workers on the stress fixture");
    for (const auto& side : actual.retained_edges)
        for (auto count : side) check(count > 0, "BBO stress did not cover both factors and sides");
    bool rejected = false;
    try {
        opening_bbo_matches(stock, moves, {options, options}, 768 * 1024, &slots);
    } catch (const std::length_error&) {
        rejected = true;
    }
    verify_slots(slots, 15);
    check(rejected, "BBO stress graph did not reject an insufficient memory budget");
    std::cout << "BBO retained " << actual.retained_edges[0][0] << '/' << actual.retained_edges[0][1]
        << " own and " << actual.retained_edges[1][0] << '/' << actual.retained_edges[1][1]
        << " opponent edges, up to " << actual.maximum_scan_workers << " sweep workers\n";
}

void check_bbo_equal_scores() {
    OpeningCandidateStock stock{Window{0}, {}, {}, {}, {}, {}, {}, {}};
    std::array<Lifecycle, 6> life{};
    std::array<PublicOrder, 6> public_orders{};
    ActionState prestate{};
    prestate.before.sides[0].levels[0].price = 100'000;
    prestate.before.sides[1].levels[0].price = 102'000;
    const auto start = stock.window.start;
    for (std::size_t side = 0; side < 2; ++side) {
        const auto first = side * 3;
        const bool buy = side == 0;
        const auto old_price = buy ? 99'900 : 102'100;
        for (std::size_t j = 0; j < 3; ++j) {
            const auto slot = first + j;
            auto& order = life[slot];
            order.order_id = static_cast<Integer>(100 * side + (j == 0 ? 20 : j == 1 ? 10 : 30));
            order.price = j < 2 ? old_price : buy ? 100'000 : 102'000;
            order.quantity = 100;
            order.submit_ts = start + (j < 2 ? 0 : second);
            order.submit_seq = j < 2 ? static_cast<Integer>(slot + 1) : static_cast<Integer>(30 + side);
            order.terminal_ts = stock.window.end;
            order.terminal_pos = absent;
            order.count_eligible = true;
            public_orders[slot].add_source = 1;
            stock.orders.push_back({&order, &public_orders[slot], &prestate, buy ? Side::buy : Side::sell, false});
        }
        stock.replacement_axes[side].push_back(first + 2);
        for (std::size_t old = 0; old < 2; ++old)
            stock.retreats.push_back({first + old, static_cast<Integer>(50 + side * 2 + old),
                start + 2 * second, 100, 100, &prestate});
    }
    constexpr auto gap = second / 2;
    const std::array moves{OpeningBboMove{start + gap, 10, 100'000, 102'000, 100, true, 0.0},
        OpeningBboMove{start + gap, 11, 100'000, 102'000, 100, false, 0.0},
        OpeningBboMove{start + gap, 12, 100'000, 102'000, -100, true, 0.0},
        OpeningBboMove{start + gap, 13, 100'000, 102'000, -100, false, 0.0}};
    OpeningPairOptions pair{1.0, 16.0, 1.0, 2.0, 2.0};
    pair.time_weight = 0.0;  // Both retreats use the same action and differ only by old ID.
    const OpeningBboOptions options{pair, 2.0, 1.0, 0.001};
    const auto result = opening_bbo_matches(stock, moves, {options, options}, 2 * 1024 * 1024);
    for (std::size_t factor = 0; factor < result.selected.size(); ++factor) {
        check(result.selected[factor].size() == 2, "BBO equal-score graph should select one edge per side");
        for (std::size_t side = 0; side < 2; ++side) {
            check(result.retained_edges[factor][side] == 1 && result.selected[factor][side].retreat == side * 2 + 1,
                "BBO equal-score edge did not retain the lower old order ID");
        }
    }
    std::cout << "BBO own and opponent ties retained the lower old order ID on both sides\n";
}
}  // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 2, "usage: sse340_stage2c_matching_check stress.shpages");
        check_f40(300, 2, 1488, false);
        check_f40(1024, 1024, 1024 * 1024, true);
        check_bbo(argv[1]);
        check_bbo_equal_scores();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
