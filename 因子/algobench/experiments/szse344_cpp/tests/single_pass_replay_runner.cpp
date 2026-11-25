#include "single_pass_replay_check.hpp"

// Compile against each checkout so that the opaque candidate columns are
// compared as well as the public factor surfaces.
#include "opening_candidates.cpp"
#include "opening_depth.hpp"
#include "opening_scored_orders.hpp"
#include "opening_window_states.hpp"
#ifdef S2A_SHARED
#include "opening_prestate.hpp"
#endif

#include <bit>
#include <type_traits>

namespace {
using namespace szse344;
constexpr std::int64_t second = 1'000'000'000, ms = 1'000'000;
constexpr std::int64_t start = (9 * 3600 + 30 * 60) * second;
constexpr auto end = start + 300 * second;

struct Capture {
    ReplayCheck& out;
    void section(std::string name) { out.sections.emplace_back(std::move(name), out.fields.size()); }
    void add(double value) {
        out.fields.push_back(std::bit_cast<std::uint64_t>(value));
        ++out.floats;
    }
    template<class T>
    requires (std::is_integral_v<T> || std::is_enum_v<T>)
    void add(T value) { out.fields.push_back(static_cast<std::uint64_t>(value)); }
    template<class T>
    void add(const std::optional<T>& value) {
        add(value.has_value());
        if (value) add(*value);
    }
    template<class R>
    void range(const R& values) {
        add(values.size());
        for (const auto& value : values) add(value);
    }
    template<class... T>
    void row(const T&... values) { (add(values), ...); }
    OpeningOrderScoreSink sink() {
        return [this](std::int64_t id, std::size_t factor, double value, bool observed) {
            row(id, factor, value, observed);
        };
    }
};

struct Fixture {
    struct Link {
        std::int64_t old_id, new_id, cancel_sequence, new_sequence, timestamp;
    };
    std::vector<Event> events;
    std::vector<Link> links;
    std::int64_t time = start - second, sequence = 0;
    int seed;

    std::int64_t submit(bool buy, std::int64_t price, std::int64_t qty, std::string_view type = "L") {
        const auto seq = ++sequence;
        // Sparse, permuted IDs independent of native channel sequence.
        const auto id = 5'000'000'000LL + ((seq * 1'000'003 + seed * 1021) % 67'108'863);
        events.push_back({Kind::order, seq, 7, time, qty, price, id, 0, 0, buy ? "B" : "S", type});
        return id;
    }
    void cancel(std::int64_t id, std::int64_t qty) {
        events.push_back({Kind::cancel, ++sequence, 7, time, qty, 0, id, 0, 0, {}, {}});
    }
    void trade(std::int64_t bid, std::int64_t ask, std::int64_t price, std::int64_t qty) {
        events.push_back({Kind::trade, ++sequence, 7, time, qty, price, 0, bid, ask, {}, {}});
    }
    void build(int groups) {
        for (int i = 0; i < 32 + seed % 13; ++i) {
            submit(true, 99'900 - i * 100, 800 + i);
            submit(false, 101'000 + i * 100, 800 + i);
        }
        for (int g = 0; g < groups; ++g) {
            time = start + (298 * second / groups) * g;
            const auto quantity = 100 + 10 * ((g + seed) % 17);
            const auto buy = (g + seed) % 3 != 0;
            const auto price = buy ? 100'000 : 100'900;
            const auto first = submit(buy, price, quantity);
            const auto queue = submit(buy, price, quantity + 10);
            time += ms;
            const auto shock = submit(!buy, buy ? 100'800 : 100'100, 80);
            time += ms;
            cancel(first, quantity);
            const auto second_id = submit(buy, price, quantity);
            links.push_back({first, second_id, sequence - 1, sequence, time});
            time += 2 * ms;
            cancel(second_id, quantity);
            const auto third = submit(buy, price, quantity);
            links.push_back({second_id, third, sequence - 1, sequence, time});
            time += 2 * ms;
            const auto own = submit(buy, 0, 80, "U");
            cancel(queue, quantity + 10);
            cancel(third, quantity);
            cancel(own, 80);
            cancel(shock, 80);
            time += 2 * ms;
            const auto ask1 = submit(false, 100'100, 100);
            const auto ask2 = submit(false, 100'200, 120);
            const auto sweep = submit(true, 0, 270, "M");
            trade(sweep, ask1, 100'100, 100);
            trade(sweep, ask2, 100'200, 120);
            cancel(sweep, 50);
            time += 2 * ms;
            const auto partly_filled = submit(false, 100'300, 250);
            const auto active = submit(true, 100'300, 120);
            trade(active, partly_filled, 100'300, 120);
            time += 2 * ms;
            cancel(partly_filled, 130);
            const auto replacement = submit(false, 100'300, 250);
            time += 2 * ms;
            const auto next_active = submit(true, 100'300, 60);
            trade(next_active, replacement, 100'300, 60);
            time += 2 * ms;
            cancel(replacement, 190);
        }
        time = end;
        submit(false, 101'500, 500);
        keep_opening_events(events, 0);
    }
};

OpeningPairWinners chain_fixture(const Fixture& fixture, const ReplayPlan& plan) {
    OpeningPairWinners winners{};
    for (const auto& order : plan.orders) {
        const auto& e = fixture.events[order.event];
        if (e.timestamp >= start && is_observable_opening_event(e, order)) {
            winners.order_prestate.push_back({e.id, static_cast<double>(e.price), 100'000.0, 0.25});
        }
    }
    for (const auto& row : fixture.links) {
        winners.rows.push_back({row.old_id, row.cancel_sequence, row.new_id, row.new_sequence,
            row.timestamp, 0.0, {.9, .8, .7, .8}, 0.0, 60, 20, .2, .1});
    }
    return winners;
}

template<class Directions>
void directions(Capture& c, const Directions& rows) {
    for (const auto& row : rows) {
        c.range(row.numerator);
        c.range(row.value);
        c.range(row.observable);
        if constexpr (requires { row.orders; }) c.add(row.orders);
        else c.add(row.order_count);
    }
}

void candidate_columns(Capture& c, const OpeningCandidateStock& prepared) {
    const auto& stock = prepared.columns;
    for (const auto& values : stock.integer) c.range(values);
    for (const auto& values : stock.floating) c.range(values);
    c.range(stock.side);
    c.range(stock.kind);
    c.range(stock.order_ahead);
    c.range(stock.cancel_ahead);
    c.range(stock.cancel_best);
    c.range(stock.execution_speed);
    c.range(stock.marketability);
    c.range(stock.terminal_time);
    c.range(stock.terminal_sequence);
}

void check_plan(Capture& c, std::span<const Event> events, const ReplayPlan& plan) {
    c.section("replay plan and FIFO");
    for (const auto& row : plan.orders) {
        c.row(row.event, row.side, row.type, row.initial_quantity, row.initial_levels, row.initial_messages,
            row.initial_end, row.contiguous, row.market_price, row.visible_price, row.published_remainder,
            row.visibility, row.automatic, row.uncertain, row.terminal, row.terminal_proof,
            row.removed_cancel_sequence, row.witness_sequence);
    }
    OpeningReplay replay(events, plan, 0, true);
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& slots = plan.slots[i];
        c.row(slots.first, slots.second, replay.quantity_ahead_of_next());
        if (events[i].kind == Kind::trade) c.add(replay.quantity_ahead_of_next(1));
        replay.apply_next();
        const auto& book = replay.depth();
        c.row(book.bid_quantity, book.ask_quantity, book.bids.size(), book.asks.size());
        for (const auto& [price, qty] : book.bids) c.row(price, qty);
        for (const auto& [price, qty] : book.asks) c.row(price, qty);
    }
}

void check_rejected_ids(std::span<const Event> events) {
    const auto reject = [](std::span<const Event> input, std::string_view expected) {
        try {
            make_replay_plan(input, 0);
        } catch (const std::runtime_error& error) {
            if (error.what() == expected) return;
        }
        throw std::logic_error("order identity validation differs from the frozen contract");
    };
    std::array rows{events[0], events[1]};
    rows[1].id = rows[0].id;
    reject(rows, "duplicate SZSE order identity");
    rows[1].id = 1;
    rows[1].kind = Kind::cancel;
    reject(rows, "unknown SZSE trade or cancel reference");
}

void check_responses(Capture& c, std::span<const Event> events, const ReplayPlan& plan, const OpeningPrestate* tape) {
    c.section("impact snapshots");
    c.range(opening_marketable_orders(*tape));
    visit_opening_impacts(events, plan, 0, [&](const OpeningImpact& row) {
        c.row(row.sequence, row.timestamp, row.event_position, row.trigger_first, row.trigger_second, row.kind, row.response_side);
        c.range(row.values);
    }, tape);
    c.section("BBO moves");
    for (const auto& row : opening_bbo_moves(events, plan, 0, tape)) {
        c.row(row.timestamp, row.sequence, row.bid, row.ask, row.delta, row.bid_changed, row.strength);
    }
    c.section("template events");
    visit_opening_template_events(events, plan, 0, [&](std::size_t factor, Side side, TemplateProfile profile,
            const TemplateEvent& row) {
        c.row(factor, side, profile, row.timestamp, row.sequence, row.first_trigger, row.second_trigger,
            row.before_bid, row.before_ask, row.after_bid, row.after_ask, row.trigger_price, row.trigger_quantity,
            row.trigger_side);
    }, tape);
}

double millis(std::chrono::steady_clock::time_point began) {
    return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - began).count();
}
}  // namespace

#if defined(S2A_SHARED)
#define RUN_REPLAY run_new
#define SHARED_REPLAY , tape.get()
#else
#define RUN_REPLAY run_old
#define SHARED_REPLAY
#endif

extern "C" __attribute__((visibility("default")))
void RUN_REPLAY(int groups, int seed, bool check, bool parallel, ReplayCheck& result) {
    Fixture fixture{{}, {}, start - second, 0, seed};
    fixture.build(groups);
    const auto events = std::span<const szse344::Event>(fixture.events);
    const Signature signature{.3, 2000., .45, 3., 1., 1., 1., 1., .4, 2., 0, 2, 0};
    auto repost = std::array{signature, signature, signature};
    repost[0].quantity_source = 0;
    repost[1].quantity_source = repost[2].quantity_source = 1;
    repost[0].include_price = repost[1].include_price = 1;
    const auto bytes = std::as_bytes(std::span(&signature, 1));
    const auto execution_bytes = std::as_bytes(std::span(&repost[2], 1));
    const OpeningScoredOrderOptions options{
        {.3, 2000., 1., 2., 100}, {.3, 2000., .45, 2., 3., 2.},
        {40 * ms, -1, 100, 64LL << 20, .4, 3., false, true, true},
        {2., 2., .25, 0, 3., 2., 2., 2.},
        {3., .3, 2., 40 * ms, 512LL << 20, 2., true},
        {80 * ms, 100, 100, 5., .3, 2000., 2., .45, .02},
        128LL << 20, 30, .1, 2., 2., 3., 2., 2., .02,
        {.3, 2000., 2., 2., 0, 512LL << 20},
        bytes, std::as_bytes(std::span(repost)), bytes, parallel};
    const OpeningContextOptions context{100., 2., 2., 2., .3, 2000., 1., 2., 2.};
    Capture c{result};
    const auto sink = check ? c.sink() : OpeningOrderScoreSink{};
    const auto began = std::chrono::steady_clock::now();
    const auto plan = make_replay_plan(events, 0);
    if (check) {
        check_plan(c, events, plan);
        if (!groups) check_rejected_ids(events);
    }
#ifdef S2A_SHARED
    const auto tape = prepare_opening_prestate(events, plan, 0, true, check);
#endif
    if (check) c.section("cancel lifecycle");
    const auto lifecycle = opening_cancel_lifecycle_factors(events, plan, 0, options.cancellation, sink SHARED_REPLAY);
    const auto prepared = prepare_opening_candidate_stock(events, plan, 0, options.candidate, execution_bytes SHARED_REPLAY);
#ifndef S2A_SHARED
    const auto tape = prepare_opening_prestate(events, plan, 0);
#endif
    if (check) {
        c.add(lifecycle.denominator);
        directions(c, lifecycle.directions);
        c.section("prepared candidates");
        candidate_columns(c, *prepared);
        check_responses(c, events, plan, tape.get());
        c.section("aggressive orders");
    }
    const auto aggressive = opening_aggressive_factors(events, plan, 0, options.aggressive, sink SHARED_REPLAY);
    const auto depth = opening_depth_factors(events, plan, 0 SHARED_REPLAY);
    const auto window = opening_window_states(events, plan, 0, context.tick, .0001 SHARED_REPLAY);
    if (check) {
        c.row(aggressive.denominator, aggressive.aggressive_orders, aggressive.clusters, aggressive.censored_nodes,
            aggressive.positive_count_numerator, aggressive.censored_positive_count_numerator);
        directions(c, aggressive.directions);
        c.section("depth factors");
        c.add(depth.orders);
        c.range(depth.side_orders);
        for (const auto& side : depth.sides) for (const auto& field : side) {
            c.row(field.value, field.numerator, field.entropy, field.observable);
            c.range(field.unknown);
        }
        c.section("window states");
        c.range(window.values);
        c.range(window.observed);
        c.row(window.changes, window.trades, window.trade_pairs, window.impact_trades);
        c.section("chain factors");
    }
    const auto winners = chain_fixture(fixture, plan);
    const auto chain = opening_chain_factors(events, plan, 0, winners, options.chain, sink);
    result.inner_ms = millis(began);
    if (check) {
        c.row(chain.denominator, chain.components, chain.valid_paths, chain.edges);
        directions(c, chain.directions);
        c.section("scored orders and matching evidence");
    }
    OpeningStockMatchingEvidence evidence{};
    std::vector<OpeningRetreat> retreat;
    const auto full_plan = make_replay_plan(events, 0);
    const auto scored_start = std::chrono::steady_clock::now();
    const auto rows = opening_scored_orders(events, full_plan, 0, options, &retreat, &evidence);
    result.full_ms = millis(scored_start);
    result.events = events.size();
    result.orders = plan.orders.size();
    result.scored = rows.size();
    result.chains = chain.valid_paths;
    result.aggressive = aggressive.aggressive_orders;
    result.f40 = evidence.f40_matches;
    result.bbo = evidence.bbo_matches;
    result.templates = evidence.response_template_assignments;
    if (!check) return;
    c.add(rows.size());
    for (const auto& row : rows) {
        c.row(row.id, row.side);
        for (std::size_t i = 0; i < row.observed.size(); ++i) c.row(row.observed[i], row.contributions[i]);
    }
    c.add(retreat.size());
    for (const auto& row : retreat) c.row(row.order_id, row.action_time, row.score);
    c.row(evidence.chain_candidates_examined, evidence.chain_candidates_retained, evidence.chain_matches,
        evidence.f40_episodes, evidence.f40_candidates, evidence.f40_positive_edges, evidence.f40_matches,
        evidence.f40_valid_paths, evidence.f40_max_component_edges, evidence.bbo_transitions, evidence.bbo_edges,
        evidence.bbo_matches, evidence.bbo_enumerated_candidates, evidence.bbo_scored_candidates,
        evidence.response_template_assignments, evidence.aggressive_nodes, evidence.censored_nodes,
        evidence.special_positive_gap_edges, evidence.positive_count_numerator, evidence.censored_positive_count_numerator);
    for (const auto& item : evidence.f40_edges) {
        const auto& row = item.match;
        c.row(item.source_order_id, row.episode_id, row.episode_end_seq, row.replacement_order_id,
            row.replacement_submit_seq, row.weight, row.replacement_slot);
    }
    c.section("contexts, window and purpose proxies");
    const auto proxies = reduce_opening_proxies(events, full_plan, 0, rows, context, .0001,
        retreat, 2.0 SHARED_REPLAY);
    for (const auto& row : proxies.consensus) c.range(row);
    for (const auto& row : proxies.contexts) c.range(row);
    for (const auto& row : proxies.windows) c.range(row);
    for (const auto& row : proxies.purposes) c.range(row);
}
