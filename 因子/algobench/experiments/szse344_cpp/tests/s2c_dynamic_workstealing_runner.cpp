#include "s2c_dynamic_workstealing_check.hpp"
#include "opening_candidates.hpp"
#include "opening_f40.hpp"
#include "opening_f40_matching.hpp"
#include "opening_prestate.hpp"
#include "opening_scored_orders.hpp"

#include <algorithm>
#include <array>
#include <atomic>
#include <bit>
#include <chrono>
#include <random>
#include <semaphore>
#include <stdexcept>
#include <sys/resource.h>
#include <thread>
#include <time.h>
#include <type_traits>

namespace {
using namespace szse344;
constexpr auto ms = INT64_C(1'000'000), second = 1000 * ms, opening = (9 * 3600 + 30 * 60) * second;

struct Signature {
    double wall, events, quantity, price, power, wt, wq, wp, quantity_gate, marketability;
    std::int64_t sequence, quantity_source, include_price;
};
static_assert(sizeof(Signature) == 104);

struct Capture {
    S2cRunResult& result;

    void section(std::string name) { result.sections.emplace_back(std::move(name), result.fields.size()); }
    void add(double value) {
        result.fields.push_back(std::bit_cast<std::uint64_t>(value));
        ++result.floats;
    }
    template<class T>
    requires (std::is_integral_v<T> || std::is_enum_v<T>)
    void add(T value) { result.fields.push_back(static_cast<std::uint64_t>(value)); }
    template<class... T>
    void row(const T&... values) { (add(values), ...); }
    template<class Range>
    void range(const Range& values) {
        add(values.size());
        for (const auto& value : values) add(value);
    }
};

double clock_seconds(clockid_t clock) {
    timespec now{};
    if (clock_gettime(clock, &now) != 0) throw std::runtime_error("clock_gettime");
    return static_cast<double>(now.tv_sec) + 1e-9 * static_cast<double>(now.tv_nsec);
}

template<class Compute>
auto timed(S2cRunResult::Timing& timing, const Compute& compute) {
    const auto wall = clock_seconds(CLOCK_MONOTONIC);
    const auto cpu = clock_seconds(CLOCK_PROCESS_CPUTIME_ID);
    auto result = compute();
    timing = {clock_seconds(CLOCK_MONOTONIC) - wall, clock_seconds(CLOCK_PROCESS_CPUTIME_ID) - cpu};
    return result;
}

void check_permits(std::counting_semaphore<16>& slots, int expected) {
    int count = 0;
    while (count < expected && slots.try_acquire_for(std::chrono::milliseconds(100))) ++count;
    if (count != expected) throw std::logic_error("worker failed to return its permit");
    if (slots.try_acquire()) {
        slots.release();
        throw std::logic_error("worker returned extra permit");
    }
    slots.release(count);
}

std::int64_t current_rss_kib() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("getrusage");
    return usage.ru_maxrss;
}

struct EventBuilder {
    std::vector<Event> events;
    std::int64_t time = opening - second, seq = 0;
    std::int64_t salt = 0;

    std::int64_t submit(bool buy, std::int64_t price, std::int64_t qty) {
        const auto id = 6'000'000'000LL + (++seq * 1'000'003 + salt * 1021) % 1'000'000'007;
        events.push_back({Kind::order, seq, 7, time, qty, price, id, 0, 0, buy ? "B" : "S", "L"});
        return id;
    }
    void cancel(std::int64_t id, std::int64_t qty) {
        events.push_back({Kind::cancel, ++seq, 7, time, qty, 0, id, 0, 0, {}, {}});
    }
    void trade(std::int64_t buy, std::int64_t sell, std::int64_t price, std::int64_t qty) {
        events.push_back({Kind::trade, ++seq, 7, time, qty, price, 0, buy, sell, {}, {}});
    }
};

// Heavily skewed BBO fixture:
// - Sell side dominates (~90% of work) AND within Sell side, 1 dense wave creates a very high
//   replacement-edge concentration where old `graph_budget / 12` trips OpeningBboGraphBudget
//   when memory_limit is tight (e.g. 2.2 GiB -> old per-side 1.1 GiB -> graph_budget 550 MiB ->
//   shard_budget ~45 MiB -> direct_+edges exceed 45 MiB in the dense shard!).
std::vector<Event> build_skewed_bbo_fixture() {
    EventBuilder b{{}, opening - second, 0, 17};
    b.submit(true, 99'500, 1000);
    b.submit(false, 100'500, 1000);
    struct Order { std::int64_t id, qty; };
    std::mt19937 rng(20260319);
    // 11 waves: wave 0 is an ultra-dense Sell burst (7,200 x 7,200 = 51.8M windows, high quote density)
    // followed by 10 medium Sell waves (2,300 x 2,300 = 52.9M windows) so total Sell windows > 100M
    // (>= 4x Buy), forcing baseline 9bbaf5f7a into 12-shard mode where `graph_budget / 12` trips
    // OpeningBboGraphBudget while S2c's shared atomic budget completes with zero retries.
    for (int wave = 0; wave < 11; ++wave) {
        const bool dense = (wave == 0);
        const int buy_n = dense ? 400 : 120;
        const int sell_n = dense ? 7200 : 2300;
        const int quote_steps = dense ? 450 : 28;
        const auto begin = opening + (5 + 8 * wave) * second;
        b.time = begin;
        std::array<std::vector<Order>, 2> old_orders, rep_orders;
        for (int i = 0; i < buy_n; ++i) {
            const auto qty = 100 + (i % 13);
            old_orders[0].push_back({b.submit(true, 99'600, qty), qty});
        }
        for (int i = 0; i < sell_n; ++i) {
            const auto qty = 100 + (i % 13);
            old_orders[1].push_back({b.submit(false, 100'400, qty), qty});
        }
        std::shuffle(old_orders[0].begin(), old_orders[0].end(), rng);
        std::shuffle(old_orders[1].begin(), old_orders[1].end(), rng);
        for (int step = 0; step < quote_steps; ++step) {
            b.time += dense ? 4 * ms : 10 * ms;
            const auto bid = b.submit(true, 99'700 + (step % 3) * 100, 100 + (step % 17));
            const auto ask = b.submit(false, 100'300 - (step % 3) * 100, 100 + (step % 17));
            b.cancel(bid, 100 + (step % 17));
            b.cancel(ask, 100 + (step % 17));
        }
        b.time = begin + 2 * second;
        const auto make_rep = [&](int side, int idx) {
            const auto qty = 92 + (idx + wave) % 15;
            const auto price = side == 0 ? 99'600 + (idx % 3) * 100 : 100'400 - (idx % 3) * 100;
            rep_orders[side].push_back({b.submit(side == 0, price, qty), qty});
        };
        for (int i = 0; i < buy_n / 2; ++i) make_rep(0, i);
        for (int i = 0; i < sell_n / 2; ++i) make_rep(1, i);
        b.time += 10 * ms;
        for (int s = 0; s < 2; ++s) {
            for (const auto& o : old_orders[s]) b.cancel(o.id, o.qty);
        }
        b.time += 10 * ms;
        for (int i = buy_n / 2; i < buy_n; ++i) make_rep(0, i);
        for (int i = sell_n / 2; i < sell_n; ++i) make_rep(1, i);
        b.time += 150 * ms;
        for (int s = 0; s < 2; ++s) {
            for (const auto& o : rep_orders[s]) b.cancel(o.id, o.qty);
        }
    }
    keep_opening_events(b.events, 0);
    return b.events;
}

// Heavy F40 + skewed BBO + full opening_scored_orders fixture:
// - Generates >= 12,000,000 F40 candidate pairs across Buy & Sell sides (well above the 4M parallel threshold!)
// - Also generates heavy skewed BBO (>100M window pairs) + repost/impact/chain/templates!
std::vector<Event> build_heavy_full_fixture(bool f40_focused) {
    EventBuilder b{{}, opening - second, 0, f40_focused ? 40 : 29};
    b.submit(true, 99'500, 1000);
    b.submit(false, 100'500, 1000);
    struct Order { std::int64_t id, qty; };
    std::mt19937 rng(20260401 + (f40_focused ? 1 : 0));

    // Part A: F40 passive episodes + dense post-trade limit order bursts within 80ms / 2000 event gap.
    const int f40_waves = f40_focused ? 24 : 14;
    const int episodes_per_wave = f40_focused ? 160 : 120;
    const int candidates_per_wave = f40_focused ? 2200 : 1400;
    for (int wave = 0; wave < f40_waves; ++wave) {
        const auto base_time = opening + (2 + 4 * wave) * second;
        b.time = base_time;
        for (int side = 0; side < 2; ++side) {
            const bool is_buy = (side == 0);
            const std::int64_t px = is_buy ? 99'800 : 100'200;
            std::vector<Order> passives;
            passives.reserve(episodes_per_wave);
            for (int i = 0; i < episodes_per_wave; ++i) {
                const auto qty = 200 + (i % 7) * 10;
                passives.push_back({b.submit(is_buy, px, qty), qty});
            }
            b.time += 2 * ms;
            for (int i = 0; i < episodes_per_wave; ++i) {
                const auto fill = 100 + (i % 5) * 10;
                const auto agg = b.submit(!is_buy, px, fill);
                if (is_buy) b.trade(passives[i].id, agg, px, fill);
                else b.trade(agg, passives[i].id, px, fill);
                b.cancel(passives[i].id, passives[i].qty - fill);
            }
            b.time += 5 * ms;
            std::vector<Order> refills;
            refills.reserve(candidates_per_wave);
            for (int i = 0; i < candidates_per_wave; ++i) {
                if (i % 200 == 0) b.time += ms;
                const auto rpx = px + ((i % 7) - 3) * 100;
                const auto rqty = (i % 3 == 0) ? (95 + (i % 19) * 5) : (400 + (i % 19) * 50);
                refills.push_back({b.submit(is_buy, rpx, rqty), rqty});
            }
            b.time += 120 * ms;
            for (const auto& o : refills) b.cancel(o.id, o.qty);
        }
    }

    if (!f40_focused) {
        // Part B: Heavy skewed BBO + repost/impact waves
        for (int wave = 0; wave < 10; ++wave) {
            const auto begin = opening + (64 + 6 * wave) * second;
            b.time = begin;
            const std::array<int, 2> width{600, 2600};
            std::array<std::vector<Order>, 2> old_orders, rep_orders;
            for (int s = 0; s < 2; ++s) {
                for (int i = 0; i < width[s]; ++i) {
                    const auto qty = 100 + i % 17;
                    old_orders[s].push_back({b.submit(s == 0, s == 0 ? 99'600 : 100'400, qty), qty});
                }
                std::shuffle(old_orders[s].begin(), old_orders[s].end(), rng);
            }
            for (int step = 0; step < 36; ++step) {
                b.time += 10 * ms;
                const auto bid = b.submit(true, 99'700 + (step % 3) * 100, 100 + step);
                const auto ask = b.submit(false, 100'300 - (step % 3) * 100, 100 + step);
                b.cancel(bid, 100 + step);
                b.cancel(ask, 100 + step);
            }
            b.time = begin + second;
            const auto add_rep = [&](int s, int idx) {
                const auto qty = 91 + (idx + wave) % 17;
                const auto px = s == 0 ? 99'600 + (idx % 3) * 100 : 100'400 - (idx % 3) * 100;
                rep_orders[s].push_back({b.submit(s == 0, px, qty), qty});
            };
            for (int s = 0; s < 2; ++s) {
                for (int i = 0; i < width[s] / 2; ++i) add_rep(s, i);
            }
            b.time += 10 * ms;
            for (int s = 0; s < 2; ++s) {
                for (const auto& o : old_orders[s]) b.cancel(o.id, o.qty);
            }
            b.time += 10 * ms;
            for (int s = 0; s < 2; ++s) {
                for (int i = width[s] / 2; i < width[s]; ++i) add_rep(s, i);
            }
            b.time += 200 * ms;
            for (int s = 0; s < 2; ++s) {
                for (const auto& o : rep_orders[s]) b.cancel(o.id, o.qty);
            }
        }
    }
    keep_opening_events(b.events, 0);
    return b.events;
}

OpeningScoredOrderOptions make_options(std::int64_t memory_limit, std::counting_semaphore<16>* slots,
        const Signature& sig, std::span<const Signature> repost, std::int64_t f40_event_gap) {
    const auto bytes = std::as_bytes(std::span(&sig, 1));
    return {
        {.3, 4000., 1., 2., 100},
        {.3, 4000., .45, 2., 3., 2.},
        {50 * ms, -1, 100, 64LL << 20, .4, 3., false, true, true},
        {2., 2., .25, 0, 3., 2., 2., 2.},
        {3., .3, 2., 400 * ms, memory_limit, 2., true},
        {100 * ms, f40_event_gap, 100, 5., .3, 4000., 2., .45, .02},
        512LL << 20, 30, .1, 2., 2., 3., 2., 2., .002,
        {.3, 4000., 2., 2., 0, 512LL << 20},
        bytes, std::as_bytes(repost), bytes, true, slots, true};
}
}  // namespace

extern "C" __attribute__((visibility("default")))
void run_s2c_skewed_bbo(int permits, std::int64_t memory_limit, bool verify, S2cRunResult& result) {
    result = {};
    const auto events_vec = build_skewed_bbo_fixture();
    const auto events = std::span<const Event>(events_vec);
    const auto plan = make_replay_plan(events, 0);
    const auto tape = prepare_opening_prestate(events, plan, 0, true);
    const Signature sig{.3, 4000., .45, 3., 1., 1., 1., 1., .4, 2., 0, 2, 0};
    auto repost = std::array{sig, sig, sig};
    repost[0].quantity_source = 0;
    repost[1].quantity_source = repost[2].quantity_source = 1;
    repost[0].include_price = repost[1].include_price = 1;
    const auto residual = std::as_bytes(std::span(&repost[2], 1));
    std::counting_semaphore<16> slots(std::max(permits, 0));
    auto* slot_ptr = permits < 0 ? nullptr : &slots;
    const auto options = make_options(memory_limit, slot_ptr, sig, repost, 200);
    const auto candidates = prepare_opening_candidate_stock(events, plan, 0, options.candidate, residual, tape.get());
    Capture capture{result};
    if (verify) capture.section("BBO score emissions");
    const OpeningOrderScoreSink bbo_sink = verify
        ? OpeningOrderScoreSink([&](auto id, auto factor, auto value, auto observed) { capture.row(id, factor, value, observed); })
        : OpeningOrderScoreSink{};
    const auto bbo = timed(result.bbo, [&] {
        return opening_bbo_matches(events, plan, 0, options.candidate, residual, options.impact_response,
            options.bbo_penalty, options.chain.horizon_ns, bbo_sink, candidates.get(), slot_ptr, tape.get());
    });
    if (slot_ptr) check_permits(slots, permits);
    result.events = static_cast<std::int64_t>(events.size());
    result.bbo_enumerated = bbo.enumerated_candidates;
    result.bbo_scored = bbo.scored_candidates;
    result.bbo_edges = bbo.retained_edges[0] + bbo.retained_edges[1];
    result.bbo_matches = static_cast<std::int64_t>(bbo.rows.size());
    result.bbo_ordering_ns = bbo.ordering_nanoseconds;
    result.bbo_assignment_ns = bbo.assignment_nanoseconds;
    result.max_rss_kib = current_rss_kib();
    if (bbo.retained_edges[0] == 0 || bbo.retained_edges[1] == 0 || bbo.rows.empty()) {
        throw std::logic_error("skewed BBO fixture produced empty BBO graph");
    }
    if (!verify) return;
    capture.section("BBO selected edges and counts");
    capture.range(bbo.retained_edges);
    capture.row(bbo.rows.size(), bbo.transitions, bbo.enumerated_candidates, bbo.scored_candidates);
    for (const auto& row : bbo.rows) {
        capture.row(row.factor, row.event_sequence, row.side, row.old_id, row.new_id, row.action_time,
            row.action_sequence, row.new_time, row.new_sequence, row.score);
    }
}

extern "C" __attribute__((visibility("default")))
void run_s2c_heavy_f40(int permits, bool verify, S2cRunResult& result) {
    result = {};
    const auto events_vec = build_heavy_full_fixture(true);
    const auto events = std::span<const Event>(events_vec);
    const auto plan = make_replay_plan(events, 0);
    const auto tape = prepare_opening_prestate(events, plan, 0, true);
    const auto marketable = opening_marketable_orders(*tape);
    const auto episodes = opening_f40_episodes(events, plan, 0, .1, 30, marketable);
    const F40CandidateOptions f40_opts{100 * ms, 4000, 100, 5., .3, 4000., 2., .45, .02};
    std::counting_semaphore<16> slots(std::max(permits, 0));
    auto* slot_ptr = permits < 0 ? nullptr : &slots;
    const auto matching = timed(result.f40_candidate, [&] {
        return match_f40_opening(events, plan, 0, episodes, f40_opts, 1LL << 30, slot_ptr);
    });
    if (slot_ptr) check_permits(slots, permits);
    Capture capture{result};
    if (verify) capture.section("F40 scores");
    const OpeningOrderScoreSink f40_sink = verify
        ? OpeningOrderScoreSink([&](auto id, auto factor, auto value, auto observed) { capture.row(id, factor, value, observed); })
        : OpeningOrderScoreSink{};
    const auto factors = score_f40_opening(events, plan, 0, episodes, matching, 2.0, 0, f40_sink);
    result.events = static_cast<std::int64_t>(events.size());
    result.f40_candidates = matching.scans[0].eligible + matching.scans[1].eligible;
    result.f40_positive_edges = matching.scans[0].positive + matching.scans[1].positive;
    result.f40_matches = static_cast<std::int64_t>(matching.selected.size());
    result.f40_candidate_ns = matching.candidate_nanoseconds;
    result.f40_graph_ns = matching.graph_nanoseconds;
    result.f40_assignment_ns = matching.assignment_nanoseconds;
    result.max_rss_kib = current_rss_kib();
    if (result.f40_candidates < 4'000'000 || result.f40_positive_edges == 0 || result.f40_matches == 0) {
        throw std::logic_error("heavy F40 fixture did not exceed 4M parallel candidate threshold");
    }
    if (!verify) return;
    capture.section("F40 matching and factors");
    capture.row(matching.scans[0].eligible, matching.scans[0].positive, matching.scans[1].eligible,
        matching.scans[1].positive, matching.components, matching.maximum_component_edges,
        factors.denominator, factors.valid_paths);
    for (const auto& s : factors.sides) capture.row(s.value, s.numerator, s.orders, s.observable);
    for (const auto& edge : matching.selected) {
        capture.row(episodes[edge.episode_id].order_id, edge.episode_id, edge.episode_end_seq,
            edge.replacement_order_id, edge.replacement_submit_seq, edge.weight, edge.replacement_slot);
    }
}

extern "C" __attribute__((visibility("default")))
void run_s2c_heavy_full(int permits, bool verify, S2cRunResult& result) {
    result = {};
    const auto events_vec = build_heavy_full_fixture(false);
    const auto events = std::span<const Event>(events_vec);
    const auto plan = make_replay_plan(events, 0);
    const Signature sig{.3, 4000., .45, 3., 1., 1., 1., 1., .4, 2., 0, 2, 0};
    auto repost = std::array{sig, sig, sig};
    repost[0].quantity_source = 0;
    repost[1].quantity_source = repost[2].quantity_source = 1;
    repost[0].include_price = repost[1].include_price = 1;
    std::counting_semaphore<16> slots(std::max(permits, 0));
    auto* slot_ptr = permits < 0 ? nullptr : &slots;
    const auto options = make_options(4LL << 30, slot_ptr, sig, repost, 4000);
    OpeningStockMatchingEvidence evidence{};
    std::vector<OpeningRetreat> retreat;
    const auto rows = timed(result.full, [&] {
        return opening_scored_orders(events, plan, 0, options, &retreat, &evidence);
    });
    if (slot_ptr) check_permits(slots, permits);
    result.events = static_cast<std::int64_t>(events.size());
    result.orders = static_cast<std::int64_t>(rows.size());
    result.bbo_enumerated = evidence.bbo_enumerated_candidates;
    result.bbo_scored = evidence.bbo_scored_candidates;
    result.bbo_edges = evidence.bbo_edges;
    result.bbo_matches = evidence.bbo_matches;
    result.bbo_ordering_ns = evidence.bbo_ordering_nanoseconds;
    result.bbo_assignment_ns = evidence.bbo_assignment_nanoseconds;
    result.f40_candidates = evidence.f40_candidates;
    result.f40_positive_edges = evidence.f40_positive_edges;
    result.f40_matches = evidence.f40_matches;
    result.f40_candidate_ns = evidence.f40_candidate_nanoseconds;
    result.f40_graph_ns = evidence.f40_graph_nanoseconds;
    result.f40_assignment_ns = evidence.f40_assignment_nanoseconds;
    result.template_assignments = evidence.response_template_assignments;
    result.max_rss_kib = current_rss_kib();
    if (result.f40_candidates < 4'000'000 || result.bbo_edges == 0 || result.bbo_matches == 0
            || evidence.chain_matches == 0 || evidence.response_template_assignments == 0) {
        throw std::logic_error("heavy full fixture missed required stage coverage");
    }
    if (!verify) return;
    Capture capture{result};
    capture.section("full 65-column scored orders");
    capture.row(rows.size(), opening_scored_order_columns.size());
    for (const auto& row : rows) {
        capture.row(row.id, row.side);
        for (std::size_t i = 0; i < row.observed.size(); ++i) capture.row(row.observed[i], row.contributions[i]);
    }
    capture.section("full matching evidence and F40 edges");
    capture.row(evidence.chain_candidates_examined, evidence.chain_candidates_retained, evidence.chain_matches,
        evidence.special_positive_gap_edges, evidence.f40_episodes, evidence.f40_candidates, evidence.f40_positive_edges,
        evidence.f40_matches, evidence.f40_valid_paths, evidence.f40_max_component_edges, evidence.bbo_transitions,
        evidence.bbo_edges, evidence.bbo_matches, evidence.bbo_enumerated_candidates, evidence.bbo_scored_candidates,
        evidence.response_template_assignments, evidence.aggressive_nodes, evidence.censored_nodes,
        evidence.positive_count_numerator, evidence.censored_positive_count_numerator);
    for (const auto& item : evidence.f40_edges) {
        const auto& edge = item.match;
        capture.row(item.source_order_id, edge.episode_id, edge.episode_end_seq, edge.replacement_order_id,
            edge.replacement_submit_seq, edge.weight, edge.replacement_slot);
    }
    for (const auto& r : retreat) capture.row(r.order_id, r.action_time, r.score);
}

extern "C" __attribute__((visibility("default")))
void run_s2c_elastic_repost(int initial_permits, int added_permits, bool verify, S2cRunResult& result) {
    result = {};
    const auto events_vec = build_skewed_bbo_fixture();
    const auto events = std::span<const Event>(events_vec);
    const auto plan = make_replay_plan(events, 0);
    const auto tape = prepare_opening_prestate(events, plan, 0, true);
    const Signature sig{.3, 4000., .45, 3., 1., 1., 1., 1., .4, 2., 0, 2, 0};
    auto repost_sig = std::array{sig, sig, sig};
    repost_sig[0].quantity_source = 0;
    repost_sig[1].quantity_source = repost_sig[2].quantity_source = 1;
    repost_sig[0].include_price = repost_sig[1].include_price = 1;
    const auto residual = std::as_bytes(std::span(&repost_sig[2], 1));
    std::counting_semaphore<16> slots(std::max(initial_permits, 0));
    auto* slot_ptr = initial_permits < 0 ? nullptr : &slots;
    const auto options = make_options(4LL << 30, slot_ptr, sig, repost_sig, 200);
    const auto candidates = prepare_opening_candidate_stock(events, plan, 0, options.candidate, residual, tape.get());
    const auto response_index = prepare_opening_response_index(events, plan, 0, options.impact_scoring,
        options.impact_response, tape.get());

    Capture capture{result};
    OpeningPairWinners chain{};
    OpeningChainLinkScan chain_link{options.scoring, chain};
    std::vector<OpeningRetreat> retreat;
    std::vector<ImpactResponseWinner> impact_rows;
    OpeningImpactLinkScan impact_link{options.impact_scoring, options.impact_response, *response_index, {}, false,
        verify ? std::function<void(ImpactResponseWinner)>([&](ImpactResponseWinner w) { impact_rows.push_back(std::move(w)); })
               : std::function<void(ImpactResponseWinner)>{}};

    std::atomic<bool> done{false};
    std::atomic<std::int64_t> peak_borrowed{0};
    std::thread feeder;
    if (slot_ptr && added_permits > 0) {
        feeder = std::thread([&] {
            // Wait briefly for initial workers to acquire initial_permits, then release added_permits mid-flight.
            std::this_thread::sleep_for(std::chrono::milliseconds(15));
            slots.release(added_permits);
            const int total_pool = initial_permits + added_permits;
            // Sample free slots briefly to observe mid-flight borrowing above initial_permits.
            while (!done.load(std::memory_order_relaxed)) {
                int grabbed = 0;
                while (grabbed < total_pool && slots.try_acquire()) ++grabbed;
                const auto borrowed_now = static_cast<std::int64_t>(total_pool - grabbed);
                if (grabbed > 0) slots.release(grabbed);
                auto prev = peak_borrowed.load(std::memory_order_relaxed);
                while (borrowed_now > prev
                        && !peak_borrowed.compare_exchange_weak(prev, borrowed_now, std::memory_order_relaxed)) {}
                std::this_thread::sleep_for(std::chrono::milliseconds(2));
            }
        });
    }

    const auto repost = timed(result.elastic_repost, [&] {
        return opening_repost_factors(events, plan, 0, options.candidate, options.repost,
            options.refresh_ticks, options.repost_price_ticks, options.priority_price_ticks, options.priority_queue,
            {}, &retreat, options.impact_response.quantity_reduction, candidates.get(), &chain_link,
            slot_ptr, &impact_link);
    });
    done.store(true, std::memory_order_relaxed);
    if (feeder.joinable()) feeder.join();
    if (!impact_link.consumed) throw std::logic_error("elastic repost did not fuse impact");
    if (slot_ptr) check_permits(slots, initial_permits + added_permits);
    complete_opening_chain_links(chain_link, *candidates, events, plan, 0, options.candidate,
        options.impact_response, tape.get(), response_index.get());

    result.events = static_cast<std::int64_t>(events.size());
    result.impact_winners = static_cast<std::int64_t>(impact_rows.size());
    result.chain_winners = static_cast<std::int64_t>(chain.rows.size());
    result.elastic_peak_borrowed = peak_borrowed.load(std::memory_order_relaxed);
    result.max_rss_kib = current_rss_kib();
    if (!verify) return;
    capture.section("repost and retreat");
    capture.range(repost.counts);
    capture.add(repost.denominator);
    for (const auto& d : repost.directions) {
        capture.range(d.value);
        capture.range(d.numerator);
        capture.range(d.observable);
        capture.add(d.orders);
    }
    for (const auto& r : retreat) capture.row(r.order_id, r.action_time, r.score);
    capture.section("impact winners");
    capture.add(impact_rows.size());
    for (const auto& w : impact_rows) {
        capture.row(w.factor, w.old_id, w.cancel_sequence, w.new_id, w.new_sequence, w.action_time,
            w.shock_sequence, w.score);
        capture.range(w.source);
    }
    capture.section("chain winners");
    capture.range(chain.counts);
    capture.row(chain.special_positive_gap_edges, chain.rows.size());
    for (const auto& row : chain.rows) {
        capture.row(row.old_order_id, row.cancel_sequence, row.new_order_id, row.new_order_sequence,
            row.cancel_timestamp, row.delta_seconds, row.directed_price_ticks, row.old_queue_ahead,
            row.new_queue_ahead, row.unified_response, row.revision_cycle);
        capture.range(row.scores);
    }
}
