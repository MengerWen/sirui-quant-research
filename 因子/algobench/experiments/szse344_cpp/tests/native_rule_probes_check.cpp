#include "native_rule_probes.hpp"

#include <bit>
#include <chrono>
#include <future>
#include <iostream>
#include <stdexcept>
#include <string>
#include <tuple>

using namespace szse344;

namespace {
using namespace std::chrono;
constexpr std::int64_t day = sys_days(2026y / July / 6).time_since_epoch().count() * 86'400 * probe_second;
constexpr std::int64_t open = probe_open * probe_second;
constexpr NativeProbeOptions options{probe_open + 300, 1000, 100};

void require(bool condition, std::string_view message) {
    if (!condition) throw std::runtime_error(std::string(message));
}

struct Fixture {
    std::vector<Event> events;
    std::int64_t time = open - probe_second;

    std::int64_t submit(Side side, std::int64_t price, std::int64_t quantity = 100, std::string_view type = "L") {
        const auto sequence = static_cast<std::int64_t>(events.size() + 1);
        events.push_back({Kind::order, sequence, 201, day + time, quantity, price * 100, sequence, 0, 0,
                          side == Side::buy ? "B" : "S", type});
        return sequence;
    }

    void trade(std::int64_t bid, std::int64_t ask, std::int64_t price, std::int64_t quantity = 100) {
        events.push_back({Kind::trade, static_cast<std::int64_t>(events.size() + 1), 201, day + time, quantity,
                          price * 100, 0, bid, ask, {}, {}});
    }

    void cancel(std::int64_t id, std::int64_t quantity) {
        events.push_back({Kind::cancel, static_cast<std::int64_t>(events.size() + 1), 201, day + time, quantity,
                          0, id, 0, 0, {}, {}});
    }

    NativeProbeResult run(NativeProbeOptions configuration = options) const {
        const auto plan = make_replay_plan_until(events, day, {}, day + configuration.cut_seconds * probe_second);
        return collect_native_probes(events, plan, day, configuration);
    }
};

void check_rules() {
    const auto old_day = sys_days(2026y / July / 3).time_since_epoch().count() * 86'400 * probe_second;
    require(probe_rule_edition(old_day) == 2023 && probe_rule_edition(day) == 2026, "wrong rule effective date");
    validate_native_probe_options("000001", old_day, options);
    validate_native_probe_options("300001", day, options);
    for (const auto side : {Side::buy, Side::sell}) {
        const auto check = [&](std::int64_t base, std::int64_t expected, CageBinding binding) {
            const auto bound = cage_bound(side, base, 1800, 1600, 2000);
            require(bound && bound->cents == expected && bound->binding == binding
                    && bound->reference == CageReference::opposite, "wrong price cage bound or dominant rule");
        };
        const bool buy = side == Side::buy;
        check(499, buy ? 509 : 489, CageBinding::ten_ticks);
        check(500, buy ? 510 : 490, CageBinding::tie);
        check(501, buy ? 511 : 491, CageBinding::proportion);
        check(525, buy ? 536 : 515, CageBinding::proportion);
        check(2, buy ? 12 : 1, CageBinding::ten_ticks);
        require(cage_bound(side, 0, 490, 1000, 1100)->reference == CageReference::own, "own-side fallback");
        require(cage_bound(side, 0, 0, 1000, 1100)->reference == CageReference::last_trade, "last trade fallback");
        require(cage_bound(side, 0, 0, 0, 1100)->reference == CageReference::previous_close, "previous close fallback");
        require(!cage_bound(side, 0, 0, 0, 0), "missing reference became valid");
    }
}

Fixture crossing_fixture(Side active) {
    Fixture fixture;
    const auto passive = active == Side::buy ? Side::sell : Side::buy;
    const auto price = [active](std::int64_t cents) { return active == Side::buy ? cents : 2000 - cents; };
    fixture.submit(active, price(990));
    const auto first = fixture.submit(passive, price(1000));
    const auto second = fixture.submit(passive, price(1003));
    fixture.submit(passive, price(1025));
    fixture.time = open + 2 * probe_second;
    const auto incoming = fixture.submit(active, price(1020), 200);
    fixture.trade(active == Side::buy ? incoming : first, active == Side::buy ? first : incoming, price(1000));
    fixture.trade(active == Side::buy ? incoming : second, active == Side::buy ? second : incoming, price(1003));
    fixture.time += probe_second;
    fixture.submit(active, price(1015));
    fixture.submit(active, 0, 100, "U");
    const auto market = fixture.submit(active, price(1060), 100, "M");
    fixture.cancel(market, 100);
    return fixture;
}

void check_sweep() {
    for (const auto active : {Side::buy, Side::sell}) {
        const auto sample = crossing_fixture(active).run();
        const auto& result = sample.sides[active == Side::buy ? 0 : 1];
        const auto& sweep = result.sweep;
        require(sweep.raw_orders == 2 && sweep.eligible == 2 && sweep.exposed == 1
                && sweep.sweepable_levels == 2 && sweep.actual_levels == 2 && sweep.gap_levels == 0
                && sweep.gap_observed == 2 && sweep.zero_fill == 1, "wrong sweep, zero-fill or carry/market exclusion");
        require(result.cage[0].eligible == 2 && result.cage[0].clustered == std::array<std::int64_t, 3>{1, 1, 1},
                "wrong cage admission or binding for a two-level execution");
    }
    auto fixture = crossing_fixture(Side::buy);
    fixture.time += probe_second;
    fixture.submit(Side::buy, 1046, 200);
    const auto result = fixture.run().sides[0].sweep;
    require(result.exposed == 2 && result.gap_observed == 2 && result.eligible == 3,
            "marketable last submit was reported as a known zero fill");
}

void check_missing_and_supply() {
    Fixture missing;
    missing.time = open;
    missing.submit(Side::buy, 1000);
    missing.submit(Side::buy, 998);
    const auto observed = missing.run();
    const auto& side = observed.sides[0];
    require(side.sweep.raw_orders == 2 && side.sweep.eligible == 0 && side.cage[0].eligible == 2
            && side.cage[0].references[1] == 1 && side.cage[0].references[3] == 1
            && side.cage[0].depth_ns == 0, "one-sided BBO exclusion or reference fallback failed");
    require(missing.run({options.cut_seconds, 0, 100}).sides[0].cage[0].eligible == 1,
            "unavailable previous close was treated as observed");

    Fixture auction;
    const auto bid = auction.submit(Side::buy, 1000);
    const auto ask = auction.submit(Side::sell, 1000);
    auction.trade(bid, ask, 1000);
    auction.time = open;
    auction.submit(Side::buy, 1019);
    require(auction.run().sides[0].cage[0].references[2] == 1, "auction print was not a valid last trade");

    Fixture depth;
    depth.submit(Side::buy, 990);
    for (std::int64_t i = 0; i < 9; ++i) depth.submit(Side::sell, 1000 + i, 10);
    depth.submit(Side::sell, 1030, 10);
    depth.submit(Side::sell, 1040, 10'000);
    depth.time = (13 * 3600 + 1) * probe_second;
    depth.submit(Side::buy, 991);
    const auto time_cut = depth.run({13 * 3600 + 60, 1000, 100});
    const auto& cage = time_cut.sides[0].cage[0];
    require(time_cut.continuous_ns == 7260 * probe_second && cage.depth_ns == time_cut.continuous_ns
            && cage.eligible == 1 && cage.outside_share_ns / cage.depth_ns == 0.1
            && time_cut.sides[0].cage[2].depth_ns == cage.depth_ns
            && cage.reference_blocked_share_ns > 0, "wrong fixed top ten or lunch/time coverage");
}

void check_concurrency() {
    const auto fixture = crossing_fixture(Side::buy);
    const auto serial = fixture.run();
    std::array<std::future<NativeProbeResult>, 4> parallel;
    for (auto& task : parallel) task = std::async(std::launch::async, [&] { return fixture.run(); });
    for (auto& task : parallel) {
        const auto result = task.get();
        require(result.continuous_ns == serial.continuous_ns, "concurrent clock differs");
        for (std::size_t i = 0; i < result.sides.size(); ++i) {
            const auto& a = serial.sides[i];
            const auto& b = result.sides[i];
            const auto bits = [](double value) { return std::bit_cast<std::uint64_t>(value); };
            const auto sweep_bits = [&](const LimitSweepStats& s) {
                return std::tuple{s.raw_orders, s.eligible, s.exposed, s.gap_observed, s.zero_fill,
                    s.sweepable_levels, s.actual_levels, s.gap_levels, bits(s.submitted_amount), bits(s.weighted_distance)};
            };
            require(sweep_bits(a.sweep) == sweep_bits(b.sweep), "concurrent sweep differs");
            for (std::size_t j = 0; j < a.cage.size(); ++j) {
                require(a.cage[j].eligible == b.cage[j].eligible && a.cage[j].outside == b.cage[j].outside
                        && a.cage[j].clustered == b.cage[j].clustered && a.cage[j].references == b.cage[j].references
                        && a.cage[j].depth_ns == b.cage[j].depth_ns
                        && bits(a.cage[j].outside_share_ns) == bits(b.cage[j].outside_share_ns)
                        && bits(a.cage[j].reference_blocked_share_ns) == bits(b.cage[j].reference_blocked_share_ns),
                        "concurrent cage differs");
            }
        }
    }
}
}  // namespace

int main() try {
    check_rules();
    check_sweep();
    check_missing_and_supply();
    check_concurrency();
    std::cout << "SZSE rule/date, raw limit sweep, cage, causal coverage and concurrent replay passed\n";
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
