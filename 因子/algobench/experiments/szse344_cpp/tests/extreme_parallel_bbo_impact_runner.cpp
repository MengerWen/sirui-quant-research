#include "extreme_parallel_bbo_impact_check.hpp"
#include "opening_candidates.cpp"
#include "opening_scored_orders.hpp"

#include <random>
#include <sys/resource.h>
#include <time.h>
#include <type_traits>

namespace {
using namespace szse344;
constexpr auto ms = INT64_C(1'000'000), second = 1000 * ms, opening = (9 * 3600 + 30 * 60) * second;

struct Capture {
    ExtremeOpeningRun& result;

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

struct Fixture {
    std::vector<Event> events;
    std::int64_t time = opening - second, seq = 0;
    int shape;

    std::int64_t submit(bool buy, std::int64_t price, std::int64_t qty) {
        const auto id = 5'000'000'000LL + (++seq * 1'000'003 + shape * 1021) % 1'000'000'007;
        events.push_back({Kind::order, seq, 7, time, qty, price, id, 0, 0, buy ? "B" : "S", "L"});
        return id;
    }
    void cancel(std::int64_t id, std::int64_t qty) {
        events.push_back({Kind::cancel, ++seq, 7, time, qty, 0, id, 0, 0, {}, {}});
    }
    void trade(std::int64_t buy, std::int64_t sell, std::int64_t price, std::int64_t qty) {
        events.push_back({Kind::trade, ++seq, 7, time, qty, price, 0, buy, sell, {}, {}});
    }

    void build() {
        struct Order {
            std::int64_t id, quantity;
        };
        submit(true, 99'500, 800);
        submit(false, 100'500, 800);
        const std::array width = shape == 0 ? std::array{2300, 2300} : std::array{2500, 700};
        const auto waves = shape == 0 ? 10 : 16;
        std::mt19937 random(615 + shape);
        for (int wave = 0; wave < waves; ++wave) {
            const auto begin = opening + (10 + 6 * wave) * second;
            time = begin;
            std::array<std::vector<Order>, 2> old, replacements;
            for (std::size_t side = 0; side < width.size(); ++side) {
                for (int index = 0; index < width[side]; ++index) {
                    const auto quantity = shape == 2 && index % 3 ? 600 + index % 19 : 100 + index % 19;
                    old[side].push_back({submit(side == 0, side == 0 ? 99'600 : 100'400, quantity), quantity});
                }
                std::shuffle(old[side].begin(), old[side].end(), random);
            }
            for (int step = 0; step < 36; ++step) {
                time += 10 * ms;
                const auto bid = submit(true, 99'700 + step % 3 * 100, 100 + step);
                const auto ask = submit(false, 100'300 - step % 3 * 100, 100 + step);
                cancel(bid, 100 + step);
                cancel(ask, 100 + step);
            }
            const auto replacement = [&](std::size_t side, int index) {
                const auto quantity = 91 + (index + wave) % 17;
                const auto price = side == 0 ? 99'600 + index % 3 * 100 : 100'400 - index % 3 * 100;
                replacements[side].push_back({submit(side == 0, price, quantity), quantity});
            };
            time = begin + second;
            for (std::size_t side = 0; side < width.size(); ++side) {
                for (int i = 0; i < width[side] / 2; ++i) replacement(side, i);
            }
            time += 10 * ms;
            for (std::size_t side = 0; side < width.size(); ++side) {
                for (const auto& order : old[side]) cancel(order.id, order.quantity);
            }
            time += 10 * ms;
            for (std::size_t side = 0; side < width.size(); ++side) {
                for (int i = width[side] / 2; i < width[side]; ++i) replacement(side, i);
            }
            time += 200 * ms;
            for (const auto& side : replacements) for (const auto& order : side) cancel(order.id, order.quantity);
            time = begin + 2 * second;
            for (int i = 0; i < 12; ++i) {
                const auto passive = submit(false, 100'300, 250);
                const auto aggressor = submit(true, 100'300, 120);
                trade(aggressor, passive, 100'300, 120);
                time += ms;
                cancel(passive, 130);
                const auto refill = submit(false, 100'300, 250);
                time += ms;
                const auto follow = submit(true, 100'300, 60);
                trade(follow, refill, 100'300, 60);
                time += ms;
                cancel(refill, 190);
            }
        }
        keep_opening_events(events, 0);
    }
};

double seconds(clockid_t clock) {
    timespec now{};
    if (clock_gettime(clock, &now) != 0) throw std::runtime_error("clock_gettime");
    return static_cast<double>(now.tv_sec) + 1e-9 * static_cast<double>(now.tv_nsec);
}

template<class Compute>
auto timed(ExtremeOpeningRun::Timing& timing, const Compute& compute) {
    const auto wall = seconds(CLOCK_MONOTONIC);
    const auto cpu = seconds(CLOCK_PROCESS_CPUTIME_ID);
    auto result = compute();
    timing = {seconds(CLOCK_MONOTONIC) - wall, seconds(CLOCK_PROCESS_CPUTIME_ID) - cpu};
    return result;
}

void check_permits(std::counting_semaphore<16>& slots, int expected) {
    int count = 0;
    while (count < expected && slots.try_acquire_for(std::chrono::milliseconds(50))) ++count;
    if (count != expected) throw std::logic_error("opening worker failed to return its permit");
    slots.release(count);
}

#ifdef S2B_CURRENT
void verify_shuffled_bbo() {
    constexpr int cancels = 19, replacements = 5, quotes = 48;
    StockColumns columns;
    auto& integer = columns.integer;
    integer[StockColumns::child_offsets].push_back(0);
    auto& times = integer[StockColumns::submit_time];
    auto& sequences = integer[StockColumns::submit_seq];
    for (int i = 0; i < cancels + replacements; ++i) {
        integer[StockColumns::order_id].push_back(100 + i * 7 % 29);
        times.push_back(i < cancels ? opening - second : opening);
        sequences.push_back(i < cancels ? i + 1 : i + 100);
        columns.side.push_back(1);
    }
    for (int i = 0; i < cancels; ++i) {
        integer[StockColumns::cancel_owner].push_back(i);
        integer[StockColumns::cancel_time].push_back(opening + ms);
        integer[StockColumns::cancel_seq].push_back(i + 500);
    }
    std::array<BboQuoteAxis, 2> axes;
    std::array<std::int32_t, quotes> positions;
    std::array<std::int64_t, quotes> quote_sequence;
    std::array<double, quotes> bid, ask, delta, strength;
    for (int i = 0; i < quotes; ++i) {
        axes[1].ranks.push_back(i);
        axes[1].timestamps.push_back(opening - (quotes - i) * ms);
        positions[i] = i;
        quote_sequence[i] = 30 + i;
        bid[i] = 99'900;
        ask[i] = 100'100;
        delta[i] = i % 2 ? 100.0 : -100.0;
        strength[i] = .6 + (i % 5) * .05;
    }
    const std::vector<double> submit_seq(sequences.begin(), sequences.end());
    const std::vector<double> terminal_seq(cancels + replacements, 600.0);
    const std::vector<double> old_price(cancels + replacements, 99'800.0);
    const std::vector<std::int64_t> terminal_time(cancels + replacements, opening + ms);
    const BboSpec settings{0, 0, quotes, 1, 0, 1LL << 20, .3, 4000., 1., .002,
        axes[1].timestamps.data(), quote_sequence.data(), times.data(), terminal_time.data(),
        bid.data(), ask.data(), delta.data(), strength.data(), submit_seq.data(), terminal_seq.data(),
        old_price.data(), nullptr, nullptr, nullptr};
    std::array<int, cancels * replacements> order;
    std::iota(order.begin(), order.end(), 0);
    const auto graph_for = [&](bool prune) {
        using Edge = std::tuple<std::int64_t, std::int64_t, std::int64_t, std::uint64_t>;
        std::vector<Edge> edges;
        with_prepared_candidate_cursor(columns, CandidateOptions{50 * ms, -1, 100, 64LL << 20, .4, 3., false, true},
            [&](CandidateCursor& cursor) {
                OpeningBboEdges graph(cursor.p, 4096);
                graph.index_replacement_windows(axes, positions, settings, nullptr, 50 * ms, 1LL << 20,
                    nullptr, {}, 0, cancels + replacements);
                OpeningBboWindow window(axes, positions, true);
                std::array<std::array<BboActionCandidate, 2>, replacements> prior{};
                for (const auto key : order) {
                    const auto old = key % cancels;
                    const auto replacement = key / cancels + cancels;
                    const auto seq = sequences[replacement];
                    std::array amplitude{.1 + old % 7 * .05, .2 + old % 5 * .06};
                    const BboActionCandidate candidate{old, amplitude, 1};
                    if (prune) {
                        auto& incumbents = prior[replacement - cancels];
                        const auto* ids = integer[StockColumns::order_id].data();
                        const auto covered = incumbents[0].covered_amplitudes(candidate, settings, ids, opening, seq, true, nullptr)
                            | incumbents[1].covered_amplitudes(candidate, settings, ids, opening, seq, true, nullptr);
                        for (std::size_t kind = 0; kind < amplitude.size(); ++kind) {
                            auto& incumbent = incumbents[kind];
                            if (covered & (1U << kind)) {
                                amplitude[kind] = 0.0;
                            } else if (incumbent.old < 0 || amplitude[kind] > incumbent.amplitude[kind]
                                    || (amplitude[kind] == incumbent.amplitude[kind] && ids[old] < ids[incumbent.old])) {
                                incumbent = candidate;
                            }
                        }
                    }
                    const PairResponseInput row{old, replacement, 0.0, 0.0};
                    const bbo_sweep::QuoteWindow quote_window{0, quotes};
                    window.consume(settings, row, old, opening, seq, true, amplitude, nullptr, &quote_window,
                        prune && graph.has_incumbents(replacement), [&](auto tile) { return graph.lower_bound(replacement, tile); },
                        [&](auto event, const auto& candidate_row, auto value, auto time, auto sequence) {
                            graph.insert(event, candidate_row, value, time, sequence, [](auto) {});
                        });
                }
                for (std::int64_t rank = 0; rank < graph.count; ++rank) {
                    edges.emplace_back(graph.event_position(rank), graph.replacement_position(rank),
                        graph.cancel_position(rank), std::bit_cast<std::uint64_t>(graph.score(rank)));
                }
            });
        std::sort(edges.begin(), edges.end());
        return edges;
    };
    const auto reference = graph_for(false);
    if (reference.size() != quotes * replacements) throw std::logic_error("shuffle fixture has empty graph slots");
    std::mt19937 generator(229);
    for (int pass = 0; pass < 128; ++pass) {
        std::shuffle(order.begin(), order.end(), generator);
        if (graph_for(true) != reference) throw std::logic_error("shuffled BBO graph does not match exhaustive insertions");
    }
}
#endif

void audit_winners(Capture& capture, std::span<const Event> events, const ReplayPlan& plan,
    const OpeningScoredOrderOptions& options, const OpeningCandidateStock& candidates, const OpeningPrestate& tape) {
    OpeningPairWinners chain{};
    OpeningChainLinkScan chain_link{options.scoring, chain};
    std::vector<OpeningRetreat> retreat;
    const auto index = prepare_opening_response_index(events, plan, 0, options.impact_scoring,
        options.impact_response, &tape);
    const auto impact_audit = [&](const ImpactResponseWinner& row) {
        capture.row(row.factor, row.old_id, row.cancel_sequence, row.new_id, row.new_sequence, row.action_time,
            row.shock_sequence, row.score);
        capture.range(row.source);
        ++capture.result.impact_winners;
    };
    std::counting_semaphore<16> slots(16);
    OpeningImpactLinkScan* impact_link = nullptr;
#ifdef S2B_CURRENT
    OpeningImpactLinkScan fused{options.impact_scoring, options.impact_response, *index, {}, false, impact_audit};
    impact_link = &fused;
#endif
    capture.section("impact winner identity");
    const auto repost = opening_repost_factors(events, plan, 0, options.candidate, options.repost,
        options.refresh_ticks, options.repost_price_ticks, options.priority_price_ticks, options.priority_queue,
        {}, &retreat, options.impact_response.quantity_reduction, &candidates, &chain_link, &slots, impact_link);
#ifdef S2B_CURRENT
    if (!fused.consumed) throw std::logic_error("heavy repost did not consume the impact link");
#else
    opening_impact_responses(events, plan, 0, options.candidate, options.impact_scoring, options.impact_response,
        impact_audit, {}, &slots, &candidates, &tape, index.get());
#endif
    capture.section("repost and retreat");
    capture.range(repost.counts);
    capture.add(repost.denominator);
    for (const auto& direction : repost.directions) {
        capture.range(direction.value);
        capture.range(direction.numerator);
        capture.range(direction.observable);
        capture.add(direction.orders);
    }
    for (const auto& row : retreat) capture.row(row.order_id, row.action_time, row.score);
    complete_opening_chain_links(chain_link, candidates, events, plan, 0, options.candidate,
        options.impact_response, &tape, index.get());
    capture.section("chain winner identity");
    capture.range(chain.counts);
    capture.row(chain.special_positive_gap_edges, chain.rows.size());
    for (const auto& row : chain.rows) {
        capture.row(row.old_order_id, row.cancel_sequence, row.new_order_id, row.new_order_sequence,
            row.cancel_timestamp, row.delta_seconds, row.directed_price_ticks, row.old_queue_ahead,
            row.new_queue_ahead, row.unified_response, row.revision_cycle);
        capture.range(row.scores);
    }
    capture.result.chain_winners = chain.rows.size();
    check_permits(slots, 16);
}
}  // namespace

extern "C" __attribute__((visibility("default")))
void run_extreme_opening(int shape, int permits, bool verify, ExtremeOpeningRun& result) {
    using namespace szse344;
    Fixture fixture{{}, opening - second, 0, shape};
    fixture.build();
    const auto events = std::span<const Event>(fixture.events);
    const auto plan = make_replay_plan(events, 0);
    const auto tape = prepare_opening_prestate(events, plan, 0, true);
    const Signature signature{.3, 4000., .45, 3., 1., 1., 1., 1., .4, 2., 0, 2, 0};
    auto repost = std::array{signature, signature, signature};
    repost[0].quantity_source = 0;
    repost[1].quantity_source = repost[2].quantity_source = 1;
    repost[0].include_price = repost[1].include_price = 1;
    std::counting_semaphore<16> slots(permits);
    const auto bytes = std::as_bytes(std::span(&signature, 1));
    const auto residual = std::as_bytes(std::span(&repost[2], 1));
    const OpeningScoredOrderOptions options{
        {.3, 4000., 1., 2., 100}, {.3, 4000., .45, 2., 3., 2.},
        {50 * ms, -1, 100, 64LL << 20, shape == 2 ? .25 : .4, 3., false, true, true},
        {2., 2., .25, 0, 3., 2., 2., 2.},
        {3., .3, 2., 400 * ms, 4LL << 30, 2., true},
        {80 * ms, 100, 100, 5., .3, 4000., 2., .45, .02},
        128LL << 20, 30, .1, 2., 2., 3., 2., 2., .002,
        {.3, 4000., 2., 2., 0, 512LL << 20},
        bytes, std::as_bytes(std::span(repost)), bytes, true, &slots, true};
    const auto candidates = prepare_opening_candidate_stock(events, plan, 0, options.candidate, residual, tape.get());
    Capture capture{result};
    if (verify) capture.section("BBO score emissions");
    const OpeningOrderScoreSink bbo_sink = verify
        ? OpeningOrderScoreSink([&](auto id, auto factor, auto value, auto observed) { capture.row(id, factor, value, observed); })
        : OpeningOrderScoreSink{};
    const auto bbo = timed(result.bbo, [&] {
        return opening_bbo_matches(events, plan, 0, options.candidate, residual, options.impact_response,
            options.bbo_penalty, options.chain.horizon_ns, bbo_sink, candidates.get(), &slots, tape.get());
    });
    check_permits(slots, permits);
    OpeningStockMatchingEvidence evidence{};
    std::vector<OpeningRetreat> retreat;
    const auto rows = timed(result.full, [&] {
        return opening_scored_orders(events, plan, 0, options, &retreat, &evidence);
    });
    check_permits(slots, permits);
    result.events = events.size();
    result.windows = candidates->window_pairs;
    result.orders = rows.size();
    result.enumerated = bbo.enumerated_candidates;
    result.scored = bbo.scored_candidates;
    result.bbo_edges = bbo.retained_edges[0] + bbo.retained_edges[1];
    result.bbo_matches = bbo.rows.size();
    result.bbo_ordering_ns = bbo.ordering_nanoseconds;
    result.f40_matches = evidence.f40_matches;
    result.template_assignments = evidence.response_template_assignments;
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("getrusage");
    result.max_rss_kib = usage.ru_maxrss;
    if (result.windows < 100'000'000 || result.scored < 1'000'000 || bbo.retained_edges[0] == 0
            || bbo.retained_edges[1] == 0 || evidence.f40_matches == 0 || evidence.chain_matches == 0
            || evidence.response_template_assignments == 0) {
        throw std::logic_error("heavy regression fixture did not reach both BBO factors, F40, chains and templates");
    }
    if (!verify) return;
#ifdef S2B_CURRENT
    verify_shuffled_bbo();
#endif
    capture.section("BBO selected edges and counts");
    capture.range(bbo.retained_edges);
    capture.row(bbo.rows.size(), bbo.transitions, bbo.enumerated_candidates, bbo.scored_candidates);
    for (const auto& row : bbo.rows) {
        capture.row(row.factor, row.event_sequence, row.side, row.old_id, row.new_id, row.action_time,
            row.action_sequence, row.new_time, row.new_sequence, row.score);
    }
    capture.section("full scored orders");
    capture.row(rows.size(), opening_scored_order_columns.size());
    for (const auto& row : rows) {
        capture.row(row.id, row.side);
        for (std::size_t i = 0; i < row.observed.size(); ++i) capture.row(row.observed[i], row.contributions[i]);
    }
    capture.section("full matching evidence");
    capture.row(evidence.chain_candidates_examined, evidence.chain_candidates_retained, evidence.chain_matches,
        evidence.special_positive_gap_edges, evidence.f40_episodes, evidence.f40_candidates, evidence.f40_positive_edges,
        evidence.f40_matches, evidence.f40_valid_paths, evidence.f40_max_component_edges, evidence.bbo_transitions,
        evidence.bbo_edges, evidence.bbo_matches, evidence.bbo_enumerated_candidates, evidence.bbo_scored_candidates,
        evidence.response_template_assignments, evidence.aggressive_nodes, evidence.censored_nodes,
        evidence.positive_count_numerator, evidence.censored_positive_count_numerator);
    for (const auto& item : evidence.f40_edges) {
        const auto& row = item.match;
        capture.row(item.source_order_id, row.episode_id, row.episode_end_seq, row.replacement_order_id,
            row.replacement_submit_seq, row.weight, row.replacement_slot);
    }
    for (const auto& row : retreat) capture.row(row.order_id, row.action_time, row.score);
    audit_winners(capture, events, plan, options, *candidates, *tape);
}
