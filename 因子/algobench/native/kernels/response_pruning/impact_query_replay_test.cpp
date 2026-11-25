#include "opening_candidates.hpp"
#include "opening_impacts.hpp"

#include <algorithm>
#include <bit>
#include <chrono>
#include <iostream>
#include <stdexcept>
#include <string>
#include <tuple>

namespace s1d_test {
using namespace szse344;

constexpr std::int64_t opening = (9 * 3600 + 30 * 60) * 1000000000LL;
constexpr std::int64_t millisecond = 1000000;

struct SignatureBytes {
    double wall, events, quantity, price, power, wt, wq, wp, quantity_gate, marketability;
    std::int64_t sequence, quantity_source, include_price;
};
static_assert(sizeof(SignatureBytes) == 104);

struct Fixture {
    std::vector<Event> events;
    ReplayPlan plan;
    CandidateOptions candidate{120 * millisecond, -1, 100, 512LL << 20, 0.4, 100., false, false, true};
    ImpactResponseOptions response{4., 0.2, 0.2, 25 * millisecond, 768LL << 20, 0., true};
    SignatureBytes impact{0.3, 2000., 0.45, 2., 1., 1., 1., 1., 0.4, 1., 0, 2, 0};
    std::array<SignatureBytes, 3> repost;
    bool mixed_coordinates = false;
};

struct Capture {
    using Key = std::tuple<std::int64_t, std::size_t, std::uint64_t, bool>;
    using Audit = std::tuple<std::int64_t, std::int64_t, std::int64_t, std::int64_t, std::int64_t,
        std::int64_t, std::int64_t, std::string, std::uint64_t>;
    std::vector<Key> order_scores, fused_scores, repost_scores;
    std::vector<Audit> audit;
    std::vector<std::uint64_t> summary, query_winners;
    std::int64_t pairs = 0, replace_first = 0, mixed = 0, excluded = 0;
    bool fused_consumed = false;
    double build_ms = 0., query_ms = 0., full_ms = 0., fused_ms = 0.;
};

[[maybe_unused]] constexpr auto bits(double value) { return std::bit_cast<std::uint64_t>(value); }
}  // namespace s1d_test

using namespace s1d_test;

#if defined(S1D_BASELINE) || defined(S1D_CANDIDATE)

#ifdef S1D_BASELINE
#include "opening_candidates_baseline.cpp"
#else
#include "opening_candidates.cpp"
#endif

namespace szse344 {
namespace {
using Clock = std::chrono::steady_clock;

double since(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

void serialize(Capture& capture, const auto& result) {
    for (const auto count : result.counts) capture.summary.push_back(count);
    capture.summary.push_back(result.denominator);
    for (const auto& direction : result.directions) {
        capture.summary.push_back(direction.orders);
        for (std::size_t i = 0; i < direction.value.size(); ++i) {
            capture.summary.insert(capture.summary.end(), {bits(direction.value[i]), bits(direction.numerator[i]),
                static_cast<std::uint64_t>(direction.observable[i])});
        }
    }
}

Capture run(const Fixture& fixture) {
    Capture output;
    const auto events = std::span(fixture.events);
    const auto& plan = fixture.plan;
    const auto signature_bytes = std::as_bytes(std::span(&fixture.impact, 1));
    const auto repost_bytes = std::as_bytes(std::span(fixture.repost));
    const auto& options = fixture.candidate;
    const auto& response = fixture.response;
    const auto spec = opening_score_signature(signature_bytes);
    const auto tape = prepare_opening_prestate(events, plan, 0);
    const auto stock = prepare_opening_candidate_stock(events, plan, 0, options,
        std::as_bytes(std::span(&fixture.repost[2], 1)));
    const auto start_build = Clock::now();
    const auto replay_index = prepare_opening_response_index(events, plan, 0, signature_bytes, response, tape.get());
    const auto save = [](auto& target) -> OpeningOrderScoreSink {
        return [&](auto id, auto factor, auto value, auto observed) { target.emplace_back(id, factor, bits(value), observed); };
    };

    const auto start_full = Clock::now();
    const auto result = opening_impact_responses(events, plan, 0, options, signature_bytes, response,
        [&](const ImpactResponseWinner& row) {
            output.audit.emplace_back(row.factor, row.old_id, row.cancel_sequence, row.new_id, row.new_sequence,
                row.action_time, row.shock_sequence, row.source, bits(row.score));
        }, save(output.order_scores), nullptr, stock.get(), tape.get(), replay_index.get());
    output.full_ms = since(start_full);
    output.build_ms = std::chrono::duration<double, std::milli>(start_full - start_build).count();
    serialize(output, result);
    {
        const auto fresh_index = prepare_opening_response_index(events, plan, 0, signature_bytes, response, tape.get());
        OpeningImpactLinkScan links{signature_bytes, response, *fresh_index, save(output.fused_scores)};
        const auto start_fused = Clock::now();
        const auto repost = opening_repost_factors(events, plan, 0, options, repost_bytes, 2., 4., 4., 0.5,
            save(output.repost_scores), nullptr, 1.0, stock.get(), nullptr, nullptr, &links);
        output.fused_ms = since(start_fused);
        output.fused_consumed = links.consumed;
        serialize(output, repost);
    }

    if (!replay_index->handle) throw std::runtime_error("fixture has no impacts");
    const auto& columns = stock->columns;
    with_prepared_candidate_cursor(columns, options, [&](const CandidateCursor& input) {
        struct ScoredRow { PairResponseInput row; ScoreComponents score; };
        std::vector<ScoredRow> rows;
        CandidateCounts counts{};
        CandidateCursor cursor(input.p, input.clock_seconds);
        cursor.select_window = input.select_window;
        cursor.monotone_identity = input.monotone_identity;
        scan_opening_pair_components(cursor, spec, counts, [&](const auto& candidate, const auto& score, double) {
            rows.push_back({candidate.response, score});
        });
        output.pairs = rows.size();
        auto axis = cursor.p;
        auto submit_times = columns.integer[StockColumns::submit_time];
        std::array<const std::int64_t*, std::tuple_size_v<decltype(columns.integer)>> integer;
        std::copy_n(axis.integer, integer.size(), integer.begin());
        if (fixture.mixed_coordinates) {
            for (const auto& scored : rows) {
                const auto& row = scored.row;
                if (integer[StockColumns::submit_seq][row.replacement] < integer[StockColumns::cancel_seq][row.cancel]) {
                    submit_times[row.replacement] = integer[StockColumns::cancel_time][row.cancel] + 1;
                }
            }
            integer[StockColumns::submit_time] = submit_times.data();
            axis.integer = integer.data();
        }
        for (const auto& scored : rows) {
            const auto& row = scored.row;
            const auto early = submit_times[row.replacement] < integer[StockColumns::cancel_time][row.cancel];
            output.replace_first += early;
            output.mixed += early != (integer[StockColumns::submit_seq][row.replacement]
                < integer[StockColumns::cancel_seq][row.cancel]);
        }
        CandidateCursor rebound(axis, cursor.clock_seconds);
        const auto start = Clock::now();
        const ImpactInputs inputs(columns, options, response, *replay_index);
#ifdef S1D_BASELINE
        auto reducer = inputs.bind(rebound, spec, response, 0, cursor.p.cancels, 1);
        for (const auto& scored : rows) {
            reducer->local.components[0] = scored.score;
            reducer->consume_responses(scored.row);
        }
        output.excluded = reducer->response_counters[2];
        const auto& winners = reducer->response_winners;
#else
        auto reducer = inputs.production(rebound.p, response, 0, cursor.p.cancels, 1);
        for (const auto& scored : rows) reducer.consume(scored.row, scored.score);
        const auto& winners = reducer.winners;
#endif
        output.query_ms = since(start);
        for (const auto& winner : winners) {
            output.query_winners.insert(output.query_winners.end(), {
                static_cast<std::uint64_t>(winner.local.cancel), static_cast<std::uint64_t>(winner.local.replacement),
                bits(winner.local.values[0]), bits(winner.local.values[1]), bits(winner.local.values[2]),
                bits(winner.local.values[3]), bits(winner.local.delta_time),
                static_cast<std::uint64_t>(winner.kind), static_cast<std::uint64_t>(winner.shock_sequence),
                static_cast<std::uint64_t>(winner.action_timestamp)});
        }
    });
    return output;
}
}  // namespace
}  // namespace szse344

#ifdef S1D_BASELINE
extern "C" void s1d_baseline(const Fixture& fixture, Capture& output) { output = szse344::run(fixture); }
#else
extern "C" void s1d_candidate(const Fixture& fixture, Capture& output) { output = szse344::run(fixture); }
#endif

#else

extern "C" void s1d_baseline(const Fixture&, Capture&);
extern "C" void s1d_candidate(const Fixture&, Capture&);

namespace {
Fixture make_fixture(std::int64_t groups, std::int64_t density, bool generic = false, bool repeat_trigger = false) {
    Fixture input;
    input.impact.power = generic ? 1.5 : 1.0;
    input.repost = {input.impact, input.impact, input.impact};
    input.repost[0].include_price = 1;
    input.repost[1].include_price = 1;
    input.repost[0].quantity_source = 0;
    input.repost[1].quantity_source = 1;
    input.repost[2].quantity_source = 1;
    if (generic) input.candidate.prepare_score_log_inputs = true;

    std::int64_t sequence = 0;
    const auto add_order = [&](std::int64_t id, std::int64_t time, std::int64_t price, std::string_view side,
                               std::int64_t quantity = 10000) {
        input.events.push_back({Kind::order, ++sequence, 1, time, quantity, price, id, 0, 0, side, "L"});
    };
    const auto cancel = [&](std::int64_t id, std::int64_t time, std::string_view side, std::int64_t quantity = 9800) {
        input.events.push_back({Kind::cancel, ++sequence, 1, time, quantity, 0, id, 0, 0, side, {}});
    };
    for (std::int64_t group = 0; group < groups; ++group) {
        const auto time = opening + group * 250 * millisecond;
        const auto id = group * (3 * density + 2) + 1;
        const auto side = group % 2 == 0 ? "B" : "S";
        const auto opposite = group % 2 == 0 ? "S" : "B";
        const auto price = group % 2 == 0 ? 10000 : 11000;
        const auto step = group % 2 == 0 ? 100 : -100;
        add_order(id, time, price - step, side);
        add_order(id + 1, time, price + 8 * step, opposite);
        if (repeat_trigger) {
            add_order(id + 2, time + millisecond, price, side, 10000 * density);
        } else {
            for (std::int64_t i = 0; i < density; ++i) {
                add_order(id + 2 + i, time + millisecond, price, side);
            }
        }
        // A trade names two triggers on the same evidence event.
        for (std::int64_t i = 0; i < density; ++i) {
            const auto old = repeat_trigger ? id + 2 : id + 2 + i;
            const auto aggressor = id + 2 + 2 * density + i;
            add_order(aggressor, time + 2 * millisecond, price, opposite, 200);
            input.events.push_back({Kind::trade, ++sequence, 1, time + 2 * millisecond, 200, price,
                0, group % 2 == 0 ? old : aggressor, group % 2 == 0 ? aggressor : old, {}, {}});
        }
        const auto replace_first = density - density / 4;
        const auto replacement_price = price + (repeat_trigger ? -step : step);
        for (std::int64_t i = 0; i < replace_first; ++i) {
            add_order(id + 2 + density + i, time + (i < replace_first / 2 ? 3 : 4) * millisecond, replacement_price, side);
        }
        for (std::int64_t i = 0; i < density; ++i) {
            cancel(repeat_trigger ? id + 2 : id + 2 + i, time + 5 * millisecond, side);
        }
        for (auto i = replace_first; i < density; ++i) {
            add_order(id + 2 + density + i, time + 6 * millisecond, replacement_price, side);
        }
        cancel(id + 1, time + 7 * millisecond, opposite, 10000);
        cancel(id, time + 8 * millisecond, side, 10000);
    }
    input.plan = make_replay_plan(input.events, 0);
    return input;
}

Fixture mixed_fixture() {
    auto fixture = make_fixture(10, 12);
    fixture.mixed_coordinates = true;
    fixture.response.lookback_ns = 3 * millisecond;
    return fixture;
}

void verify(const Capture& expected, const Capture& current) {
    if (expected.order_scores != current.order_scores || expected.audit != current.audit
        || expected.fused_scores != current.fused_scores || expected.repost_scores != current.repost_scores
        || expected.summary != current.summary || expected.query_winners != current.query_winners
        || expected.pairs != current.pairs || expected.mixed != current.mixed
        || expected.replace_first != current.replace_first || expected.fused_consumed != current.fused_consumed) {
        throw std::runtime_error("baseline/candidate differ");
    }
    if (!current.fused_consumed || !current.pairs || current.audit.empty()) {
        throw std::runtime_error("fixture fails to reach fused response and audit");
    }
}
}  // namespace

int main(int argc, char** argv) {
    const auto repetitions = argc > 1 ? std::stoi(argv[1]) : 3;
    for (const auto& [label, fixture] : {std::pair{"ordinary", make_fixture(50, 8)},
            std::pair{"dense", make_fixture(95, 48)}, std::pair{"exclusion-heavy", make_fixture(24, 96, false, true)},
            std::pair{"generic", make_fixture(12, 6, true)},
            std::pair{"mixed", mixed_fixture()}}) {
        Capture expected;
        s1d_baseline(fixture, expected);
        std::cout << label << " events=" << fixture.events.size() << " pairs=" << expected.pairs
                  << " replace_first=" << expected.replace_first << " mixed=" << expected.mixed
                  << " excluded=" << expected.excluded
                  << " audit=" << expected.audit.size() << " scores=" << expected.order_scores.size()
                  << " fused=" << expected.fused_scores.size() << " repost=" << expected.repost_scores.size()
                  << " winner_fields=" << expected.query_winners.size() << '\n';
        std::cout << "format: version index_ms query_reduction_ms complete_impact_ms fused_repost_ms\n";
        for (int rep = 0; rep < repetitions; ++rep) {
            for (const bool candidate : {false, true, true, false}) {
                Capture current;
                (candidate ? s1d_candidate : s1d_baseline)(fixture, current);
                verify(expected, current);
                std::cout << (candidate ? "new " : "old ") << current.build_ms << ' ' << current.query_ms
                          << ' ' << current.full_ms << ' ' << current.fused_ms << '\n';
            }
        }
    }
}
#endif
