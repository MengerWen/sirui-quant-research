#include "opening_bbo_sweep_shared.hpp"
#include "opening_f40_gate_shared.hpp"
#include "opening_impact_response_index.hpp"
#include "opening_matching_resources.hpp"

#include <chrono>
#include <iostream>
#include <random>
#include <string_view>

namespace {
using namespace opening_cpp;

constexpr auto nan = std::numeric_limits<double>::quiet_NaN();
constexpr auto inf = std::numeric_limits<double>::infinity();

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

std::uint64_t bits(double value) { return std::bit_cast<std::uint64_t>(value); }

std::int32_t scalar_maximum(std::span<const double> scores, std::int32_t first, std::int32_t last) {
    std::int32_t best = -1;
    for (auto i = first; i < last; ++i)
        if (scores[i] > 0.0 && (best < 0 || scores[i] >= scores[best])) best = i;
    return best;
}

double scalar_decay(std::int64_t shock, std::int64_t action, std::int64_t shock_seq,
    std::int64_t action_seq, double wall_scale, double event_scale, double power, bool symmetric) {
    const auto delta = static_cast<__int128>(action) - shock;
    auto seconds = delta / 1'000'000'000;
    auto fraction = delta % 1'000'000'000;
    auto gap = static_cast<__int128>(action_seq) - shock_seq;
    if (symmetric) {
        if (fraction < 0) { --seconds; fraction += 1'000'000'000; }
        if (gap < 0) gap = -gap;
    }
    const double wall = std::abs(static_cast<double>(seconds) + static_cast<double>(fraction / 1000) / 1e6);
    const double event = static_cast<double>(gap > 0 ? gap - 1 : 0);
    const auto weighted = [&](double x) { return symmetric && power == 1.0 ? x : std::pow(x, power); };
    return std::sqrt(std::exp(-weighted(wall / wall_scale)) * std::exp(-weighted(event / event_scale)));
}

void response_contract(std::mt19937_64& rng) {
    const auto full_gap = response_causal_gap(INT64_MIN, INT64_MAX, INT64_MIN, INT64_MAX);
    require(full_gap.wall_us == static_cast<std::int64_t>(UINT64_MAX / 1000) && full_gap.events == UINT64_MAX - 1,
        "response full integer gap");
    const auto reverse_gap = response_symmetric_gap(1001, 0, 10, 8);
    require(reverse_gap.wall_us == -2 && reverse_gap.events == 1, "response signed microsecond floor");
    for (const std::int32_t size : {0, 1, 31, 32, 33, 63, 64, 65, 129, 513}) {
        std::vector<double> strengths(size);
        const std::array values{nan, -0.0, 0.0, -1.0, 0.25, 0.25, 0.5, 1.0, inf};
        for (auto& score : strengths) score = values[rng() % values.size()];
        const ResponseStrengthIndex index(strengths);
        for (std::int32_t first = 0; first <= size; ++first)
            for (auto last = first; last <= size; ++last)
                require(index.maximum(first, last) == scalar_maximum(strengths, first, last), "response RMQ");
        for (std::int32_t first = 0; first < size; first += response_block) {
            for (auto end = first; end <= std::min(first + response_block, size); ++end) {
                std::uint32_t expected = 0;
                for (auto i = first; i < end; ++i)
                    if (strengths[i] > 0) expected |= std::uint32_t{1} << (i - first);
                require(index.positive_through(first, end) == expected, "response positive mask");
            }
        }
    }

    for (const auto power : {0.5, 1.0, 1.75, 2.0}) {
        for (const auto wall_scale : {0.001, 2.125, 1e14}) {
            constexpr auto event_scale = 1.75;
            ResponseWindow cache(wall_scale, event_scale, power);
            std::vector<ResponseDecayGap> gaps;
            std::vector<double> reference;
            const auto append = [&](auto a, auto b, auto sa, auto sb, bool symmetric) {
                gaps.push_back(symmetric ? response_symmetric_gap(a, b, sa, sb) : response_causal_gap(a, b, sa, sb));
                reference.push_back(scalar_decay(a, b, sa, sb, wall_scale, event_scale, power, symmetric));
            };
            append(0, 0, 0, 0, false);
            append(1, 0, 9, 8, true);
            append(999, 0, 9, 8, true);
            append(1000, 0, 9, 8, true);
            append(1001, 0, 9, 8, true);
            append(1'000'000'001, 0, 9, 8, true);
            append(INT64_MIN, INT64_MAX, INT64_MIN, INT64_MAX, false);
            append(INT64_MAX, INT64_MIN, INT64_MAX, INT64_MIN, true);
            append(744'000'000, 0, 0, 0, true);
            append(0, 745'000'000, 0, 0, false);
            require(bits(cache.decay_symmetric(1001, 0, 9, 8, 0, 1002)) == bits(reference[4]),
                "response active Shenzhen boundary");
            require(bits(cache.decay_symmetric(1001, 0, 9, 8, 0, 1001)) == bits(0.0)
                && bits(cache.decay_symmetric(1001, 0, 9, 8, 1, 1002)) == bits(0.0),
                "response exclusive Shenzhen boundary");
            for (int i = 0; i < 501; ++i) {
                const auto time = static_cast<std::int64_t>(rng() % 800'000'000'000);
                const auto event = static_cast<std::int64_t>(rng() % 1'800);
                append(0, time, 0, event, false);
                append(time, 0, event, 0, true);
            }
            std::vector<double> output(gaps.size());
            for (const auto width : {1U, 2U, 3U, 4U, 5U, 37U, 1024U}) {
                for (std::size_t first = 0; first < gaps.size(); first += width) {
                    const auto count = std::min<std::size_t>(width, gaps.size() - first);
                    cache.decay(std::span(gaps).subspan(first, count), std::span(output).subspan(first, count));
                }
                for (std::size_t i = 0; i < output.size(); ++i)
                    require(bits(output[i]) == bits(reference[i]), "response vector decay: binary64");
            }
            for (std::size_t i = 0; i < output.size(); ++i)
                require(bits(cache.decay(gaps[i])) == bits(reference[i]), "response scalar decay: binary64");
        }
    }
    try {
        ResponseWindow invalid(nan, 1, 1);
        require(false, "response NaN scale was accepted");
    } catch (const std::invalid_argument&) {}

    // Compare winner values and identities, with duplicate scores and whole
    // ranges whose maximum is excluded by trigger order.
    std::vector<double> strengths(577), decay(577);
    for (std::size_t i = 0; i < strengths.size(); ++i) {
        strengths[i] = i % 23 == 0 ? nan : static_cast<double>(rng() % 17) / 16.0;
        decay[i] = static_cast<double>(i / 23 + 1) / 32.0;
    }
    const ResponseStrengthIndex index(strengths);
    for (int repetition = 0; repetition < 3000; ++repetition) {
        const auto first = static_cast<std::int32_t>(rng() % strengths.size());
        const auto last = static_cast<std::int32_t>(first + rng() % (strengths.size() - first + 1));
        const auto excluded = rng() % 5;
        const double weight = static_cast<double>(rng() % 4 + 1) / 4.0;
        std::pair<double, std::int32_t> expected{0, -1}, actual{0, -1};
        const auto product = [&](double strength, double time) { return std::clamp(strength * time * weight, 0.0, 1.0); };
        const auto consider = [&](auto& best, std::int32_t i) {
            if (strengths[i] > 0 && static_cast<unsigned>(i) % 5 != excluded)
                best = std::max(best, std::pair(product(strengths[i], decay[i]), i));
        };
        for (auto i = first; i < last; ++i) consider(expected, i);
        visit_response_candidates(index, first, last, [&](auto maximum, auto latest) {
            return std::pair(product(strengths[maximum], decay[latest]), latest) >= actual;
        }, [&](auto i) { consider(actual, i); });
        require(actual.second == expected.second && bits(actual.first) == bits(expected.first), "response winner");
    }
}

template<bool KeepTies>
std::uint32_t scalar_bbo(std::uint32_t positions, std::uint32_t retreat, const double* weights,
    const double* normal, const double* priority, const BboAmplitudes& amplitudes) {
    std::uint32_t mask = 0;
    for (unsigned lane = 0; lane < 32; ++lane) {
        const auto bit = std::uint32_t{1} << lane;
        if (!(positions & bit)) continue;
        const auto kind = (retreat & bit) != 0;
        const auto a = weights[lane] * amplitudes[0][kind];
        const auto b = weights[lane] * amplitudes[1][kind];
        if ((KeepTies ? a >= normal[lane] : a > normal[lane])
                || (KeepTies ? b >= priority[lane] : b > priority[lane])) mask |= bit;
    }
    return mask;
}

void bbo_contract(std::mt19937_64& rng) {
    const std::array values{nan, inf, -inf, -0.0, 0.0, 0.125, 0.25, 0.5, 1.0,
        std::numeric_limits<double>::denorm_min()};
    const auto number = [&] { return values[rng() % values.size()]; };
    for (int test = 0; test < 5000; ++test) {
        const auto count = 1 + rng() % 32;
        const auto valid = static_cast<std::uint32_t>((std::uint64_t{1} << count) - 1);
        const auto positions = static_cast<std::uint32_t>(rng()) & valid;
        const auto retreat = static_cast<std::uint32_t>(rng());
        const BboAmplitudes amplitudes{{{number(), number()}, {number(), number()}}};
        std::vector<double> weights(count), normal(count), priority(count);
        for (unsigned i = 0; i < count; ++i) {
            weights[i] = number();
            const auto kind = (retreat >> i) & 1;
            normal[i] = i % 2 == 0 ? number() : weights[i] * amplitudes[0][kind];
            priority[i] = i % 3 == 0 ? number() : weights[i] * amplitudes[1][kind];
        }
        for (const auto ties : {false, true}) {
            const auto check = [&]<bool Ties> {
                require(competitive_bbo_quotes<Ties>(positions, retreat, weights.data(), normal.data(),
                    priority.data(), amplitudes) == scalar_bbo<Ties>(positions, retreat, weights.data(),
                    normal.data(), priority.data(), amplitudes), "BBO ordered competitive mask");
                const BboAmplitudes single{amplitudes[0], amplitudes[0]};
                require(competitive_bbo_quotes<Ties>(positions, retreat, weights.data(), normal.data(),
                    amplitudes[0]) == scalar_bbo<Ties>(positions, retreat, weights.data(),
                    normal.data(), normal.data(), single), "BBO one-variant competitive mask");
            };
            if (ties) check.template operator()<true>();
            else check.template operator()<false>();
        }
    }

    for (int test = 0; test < 50; ++test) {
        const auto count = 1 + rng() % 32;
        std::vector<double> scores(count);
        BboIncumbentTile tile;
        for (int update = 0; update < 500; ++update) {
            const auto lane = rng() % count;
            const auto previous = scores[lane];
            const auto candidate = update % 19 == 0 ? nan : static_cast<double>(rng() % 31) / 32;
            scores[lane] = std::max(previous, candidate);
            tile.raise(lane, previous, scores[lane]);
            if (update % 7 != 0) continue;
            const auto get = [&](auto i) { return scores[i]; };
            const auto* bound = tile.bound(get);
            double minimum = inf;
            std::uint32_t occupied = 0;
            for (unsigned i = 0; i < count; ++i) {
                if (scores[i] > 0.0) {
                    minimum = std::min(minimum, scores[i]);
                    occupied |= std::uint32_t{1} << i;
                }
            }
            require(bound->occupied == occupied && bits(bound->lower) == bits(minimum), "BBO refreshed actual minimum");
            require(!bound->defeats(occupied, minimum), "BBO bound retains ties");
            require(tile.bound([&](auto) { require(false, "BBO clean tile reread"); return 0.0; }) == bound,
                "BBO retained tile address");
        }
    }

    BboIncumbentTile two_variant_tile;
    std::array normal{0.8, 0.4}, priority{0.2, 0.5};
    const auto minimum_of_variants = [&](auto lane) { return std::min(normal[lane], priority[lane]); };
    two_variant_tile.raise(0, 0, minimum_of_variants(0));
    two_variant_tile.raise(1, 0, minimum_of_variants(1));
    normal[0] = 0.9;
    two_variant_tile.raise(0, 0.2, minimum_of_variants(0));
    require(bits(two_variant_tile.bound(minimum_of_variants)->lower) == bits(0.2), "BBO one variant unchanged");
    priority[0] = 0.6;
    two_variant_tile.raise(0, 0.2, minimum_of_variants(0));
    require(bits(two_variant_tile.bound(minimum_of_variants)->lower) == bits(0.4), "BBO two variants refreshed");

    struct Candidate { int rank, strength; };
    using Buckets = BboActionBuckets<Candidate>;
    constexpr std::size_t actions = 4, quote_count = 69, batch_limit = 2048;
    const auto bytes = BboReplacementWeights::workspace_bytes(quote_count);
    require(Buckets::capacity(actions, bytes, bytes - 1) == 0, "BBO budget before weights");
    require(Buckets::capacity(actions, bytes, bytes + 12 * actions) == 0, "BBO budget before candidates");
    const auto reservation = bytes + 12 * actions + 12 * batch_limit;
    const auto capacity = Buckets::capacity(actions, bytes, reservation, batch_limit);
    require(capacity == batch_limit && Buckets::capacity(actions, bytes, reservation - 1, batch_limit) == capacity - 1,
        "BBO exact reservation budget");
    require(BboReplacementWeights::workspace_bytes(SIZE_MAX) == UINT64_MAX, "BBO size overflow");
    require(Buckets::capacity(SIZE_MAX, 0, UINT64_MAX) == 0, "BBO 32-bit ranks");
    Buckets batch(actions, capacity);
    const auto peak = [](const Candidate& c) { return c.strength; };
    std::array<int, actions> preparations{};
    std::array<std::vector<int>, actions> order;
    for (int i = 0; i < 12; ++i)
        batch.collect(i % actions, {i, (i / static_cast<int>(actions)) % 2}, peak);
    BboReplacementWeights weights;
    weights.reserve(quote_count);
    std::size_t arguments = 0;
    const auto exponent = [&](int action, auto rank) {
        if (rank == 17) return -inf;
        const auto power = [](double x, double p) { return std::pow(x, p); };
        return OpeningBboWindow::decay_argument(1'000'001 * rank, rank + action, 0.75, 4.25, 1.5, power);
    };
    const auto exp = [](std::span<double> input) { for (auto& x : input) x = std::exp(x); };
    const auto quote = [](auto rank) -> BboQuoteWeight {
        return {rank == 28 ? nan : static_cast<double>(rank % 12) / 16.0,
            static_cast<std::int64_t>(100 + rank % 17), rank % 3 == 0};
    };
    batch.drain([&](auto action, const auto& visit) {
        const bool buy = action % 2 == 0;
        ++preparations[action];
        weights.prepare({3, 3 + quote_count}, buy, true, [&](auto rank) {
            ++arguments;
            return exponent(action, rank);
        }, exp, quote);
        std::array<double, 2> all{};
        visit([&](const Candidate& candidate) {
            order[action].push_back(candidate.rank);
            for (std::size_t tile = 0; tile < 3; ++tile) {
                std::uint32_t kinds = 0;
                std::array<double, 2> maximum{};
                std::int64_t price = buy ? INT64_MAX : INT64_MIN;
                for (std::size_t i = 32 * tile; i < std::min(quote_count, 32 * (tile + 1)); ++i) {
                    const auto rank = weights.first + i;
                    const auto [strength, opposing, retreat, eligible] = quote(rank);
                    require(eligible, "BBO window fixture quote");
                    const auto wall = (static_cast<double>(1'000'001 * rank) / 1e9) / 0.75;
                    const auto events = static_cast<double>(rank + action) / 4.25;
                    const auto argument = rank == 17 ? -inf : -0.5 * std::pow(wall, 1.5) - 0.5 * std::pow(events, 1.5);
                    const auto expected = std::exp(argument) * strength;
                    require(bits(expected) == bits(weights.values[i]), "BBO shared weight: binary64");
                    maximum[retreat] = std::max(maximum[retreat], expected);
                    all[retreat] = std::max(all[retreat], expected);
                    kinds |= std::uint32_t{retreat} << (i % 32);
                    price = buy ? std::min(price, opposing) : std::max(price, opposing);
                }
                require(weights.bounds[tile].positions[1] == kinds && weights.prices[tile] == price,
                    "BBO tile kind and price");
                for (std::size_t i = 0; i < 2; ++i)
                    require(bits(weights.bounds[tile].maximum[i]) == bits(maximum[i]), "BBO tile maximum");
            }
        });
        require(weights.maximum_by_kind == all, "BBO global maximum");
    });
    require(arguments == actions * quote_count, "BBO reused one weight preparation per action");
    for (int action = 0; action < static_cast<int>(actions); ++action) {
        require(preparations[action] == 1 && order[action] == std::vector<int>{action + 4, action + 8, action},
            "BBO action order");
    }
    weights.prepare({5, 5}, false, false, [&](auto rank) { return exponent(0, rank); }, exp, quote);
    require(weights.first == 5 && weights.values.empty() && weights.bounds.empty()
        && weights.prices.empty() && weights.maximum_by_kind == std::array<double, 2>{}, "BBO clears reused weights");

    constexpr auto layout = BboWeightTiles::quote_axis;
    constexpr std::size_t first_quote = 31, last_quote = 99;
    weights.reserve(last_quote - first_quote, layout);
    weights.prepare({first_quote, last_quote}, false, false,
        [](auto rank) { return rank == 32 ? 0.0 : -static_cast<double>(rank) / 8; }, exp,
        [](auto rank) -> BboQuoteWeight {
            return {rank == 32 ? nan : 0.75, static_cast<std::int64_t>(rank), rank % 2 == 0, rank != 32};
        }, layout, [](double decay, double strength) { return strength * decay; });
    require(weights.first == first_quote && weights.tile_origin == 0 && weights.bounds.size() == 4
        && weights.prices.empty(), "BBO tiles align to the native quote axis");
    for (std::size_t tile = 0; tile < weights.bounds.size(); ++tile) {
        const auto first = tile * 32;
        std::array<double, 2> maximum{}, minimum{inf, inf};
        std::array<std::uint32_t, 2> positions{};
        for (auto rank = std::max(first, first_quote); rank < std::min(first + 32, last_quote); ++rank) {
            const auto value = rank == 32 ? 0.0 : 0.75 * std::exp(-static_cast<double>(rank) / 8);
            require(bits(weights.values[rank - first_quote]) == bits(value), "BBO quote-axis weight: binary64");
            if (rank == 32) continue;
            const auto kind = rank % 2 == 0;
            positions[kind] |= std::uint32_t{1} << (rank - first);
            minimum[kind] = std::min(minimum[kind], value);
            maximum[kind] = std::max(maximum[kind], value);
        }
        const auto& block = weights.bounds[tile];
        require(block.positions == positions && block.minimum == minimum && block.maximum == maximum,
            "BBO quote-axis eligibility, positions and bounds");
    }
    require(BboReplacementWeights::workspace_bytes(last_quote - first_quote, layout)
        == BboReplacementWeights::workspace_bytes(last_quote - first_quote) + sizeof(bbo_sweep::AmplitudeBounds)
            + sizeof(std::int64_t), "BBO extra unaligned tile reservation");
    Buckets bounded(2, 1);
    bounded.collect(1, {1, 1}, peak);
    try {
        bounded.collect(0, {2, 2}, peak);
        require(false, "BBO overfilled a reserved batch");
    } catch (const std::length_error&) {}
    bounded.drain([](auto, const auto& visit) { visit([](const Candidate&) {}); });
    require(!bounded.full(), "BBO can reuse drained reservation");
}

struct F40Row { std::int64_t time; double sequence, price; };
struct F40Options {
    std::int64_t wall_ns = 1'000'000'000, maximum_event_gap = 20;
    double raw_units_per_tick = 2.0, maximum_price_gap = 4.0, wall_scale = 0.2, event_scale = 5.0;
};

bool f40_passes(const F40Row& row, double sequence, double price, const F40Options& options) {
    const auto gap = row.sequence - sequence;
    return gap > 0 && gap <= static_cast<double>(options.maximum_event_gap)
        && std::abs(row.price - price) / options.raw_units_per_tick <= options.maximum_price_gap;
}

void f40_contract(std::mt19937_64& rng) {
    for (const bool ordered : {false, true}) {
        for (const auto size : {0U, 1U, 63U, 64U, 65U, 193U, 529U}) {
            std::vector<F40Row> axis(size);
            for (unsigned i = 0; i < size; ++i)
                axis[i] = {static_cast<std::int64_t>(i / 3) * 20'000'000,
                    ordered ? static_cast<double>(i / 2) : i % 17 == 0 ? nan : static_cast<double>(rng() % 300),
                    i % 29 == 0 ? nan : static_cast<double>(80 + 60 * (i / 64) + rng() % 16)};
            const F40GateIndex index(size, [&](auto i) { return std::pair(axis[i].sequence, axis[i].price); });
            const auto timestamp = [](const F40Row& row) { return row.time; };
            const auto sequence_of = [](const F40Row& row) { return row.sequence; };
            const F40Options options;
            auto hint = axis.cbegin();
            for (int i = 0; i < 1500; ++i) {
                const auto time = (static_cast<std::int64_t>(rng() % 200) - 4) * 20'000'000;
                const auto sequence = static_cast<double>(rng() % 300);
                const auto price = i % 53 == 0 ? nan : static_cast<double>(rng() % 600);
                const auto [first, last] = f40_time_event_window(axis.cbegin(), axis.cend(), time, sequence, hint,
                    ordered, options, timestamp, sequence_of);
                auto time_first = axis.cbegin();
                while (time_first != axis.cend() && time_first->time <= time) ++time_first;
                auto expected_first = time_first;
                auto expected_last = expected_first;
                while (expected_last != axis.cend() && expected_last->time <= time + options.wall_ns) ++expected_last;
                if (ordered) {
                    while (expected_first != expected_last && expected_first->sequence <= sequence) ++expected_first;
                    auto stop = expected_first;
                    while (stop != expected_last && stop->sequence - sequence <= options.maximum_event_gap) ++stop;
                    expected_last = stop;
                }
                require(first == expected_first && last == expected_last && hint == time_first, "F40 time/event prefix");
                const double cutoff = (i % 3 == 0) ? inf : static_cast<double>(rng() % 24) / 4.0;
                const auto end = f40_penalty_prefix_end(first, last, time, sequence, ordered, cutoff, options,
                    timestamp, sequence_of);
                auto scalar_end = first;
                for (; scalar_end != last; ++scalar_end) {
                    const auto wall = static_cast<double>(scalar_end->time - time) / 1e9;
                    const auto gap = ordered ? scalar_end->sequence - sequence : 0.0;
                    if (0.5 * (wall / options.wall_scale) + 0.5 * (gap / options.event_scale) > cutoff) break;
                }
                require(end == scalar_end, "F40 score upper-bound prefix");
                const std::size_t begin = first - axis.cbegin(), stop = end - axis.cbegin();
                const auto [lo, hi] = index.clip(begin, stop, sequence, price, options);
                std::size_t upper = 0, ref_lo = begin, ref_hi = begin;
                for (auto j = begin; j < stop;) {
                    const auto start = j / 64 * 64;
                    const auto finish = std::min<std::size_t>(size, start + 64);
                    double seq_min = inf, seq_max = -inf, price_min = inf, price_max = -inf;
                    for (auto k = start; k < finish; ++k) {
                        seq_min = std::min(seq_min, axis[k].sequence);
                        seq_max = std::max(seq_max, axis[k].sequence);
                        price_min = std::min(price_min, axis[k].price);
                        price_max = std::max(price_max, axis[k].price);
                    }
                    const auto next = std::min(stop, finish);
                    const double price_dist = std::max({0.0, price_min - price, price - price_max});
                    const bool possible = !std::isnan(price) && price_min <= price_max
                        && seq_min - sequence <= options.maximum_event_gap && seq_max - sequence > 0
                        && price_dist / options.raw_units_per_tick <= options.maximum_price_gap;
                    if (possible) {
                        if (!upper) ref_lo = j;
                        ref_hi = next;
                        upper += next - j;
                    }
                    j = next;
                }
                require(lo == ref_lo && hi == ref_hi && index.upper_count(begin, stop, sequence, price, options) == upper,
                    "F40 conservative block reference");
                for (auto j = begin; j < stop; ++j)
                    if (f40_passes(axis[j], sequence, price, options))
                        require(lo <= j && j < hi, "F40 live edge survived clip");
            }
        }
    }
    const double rounded = 0x1p53;
    const std::array extremes{F40Row{INT64_MAX - 2, rounded, 10.0}, F40Row{INT64_MAX - 1, rounded + 2, 18.0},
        F40Row{INT64_MAX, rounded + 4, 18.0}};
    auto hint = extremes.begin();
    const F40Options options{10, 2};
    const auto [first, last] = f40_time_event_window(extremes.begin(), extremes.end(), INT64_MAX - 3,
        rounded, hint, true, options, [](const F40Row& row) { return row.time; },
        [](const F40Row& row) { return row.sequence; });
    require(first == extremes.begin() + 1 && last == first + 1, "F40 saturated time and rounded event boundaries");
    require(f40_passes(*first, rounded, 10, options), "F40 exact price/event equality");
    const F40GateIndex integer_index(1, [](auto) {
        return std::pair{std::int64_t{9'007'199'254'740'995}, std::int64_t{18}};
    });
    require(integer_index.upper_count(0, 1, rounded + 2, 10, options) == 1, "F40 rounded integer projection");

    OpeningGraphBudget graph(100);
    {
        OpeningGraphBudget::Reservation reserved(graph, 20);
        constexpr std::uint64_t edge_bytes = 8;
        const auto allowed = graph.available() / edge_bytes;
        F40EdgeUpperBound bound(allowed + 1);
        require(!bound.add(3) && !bound.add(7) && bound.edges() == allowed, "F40 exact-fit graph reservation");
        require(bound.add(UINT64_MAX) && bound.edges() == allowed + 1 && bound.add(1), "F40 saturated edge total");
        reserved.grow(edge_bytes * allowed);
        require(graph.available() == 0, "F40 exact graph lease");
    }
    require(graph.available() == graph.capacity(), "F40 reservation returned");
}

template<class Scalar, class Shared>
void paired_benchmark(std::string_view name, const Scalar& scalar, const Shared& shared) {
    const auto expected = scalar();
    require(shared() == expected, "benchmark warmup checksum");
    std::array<double, 6> a{}, b{};
    const auto measure = [&](const auto& run) {
        const auto start = std::chrono::steady_clock::now();
        const auto checksum = run();
        const auto elapsed = std::chrono::steady_clock::now() - start;
        require(checksum == expected, "benchmark checksum");
        return std::chrono::duration<double, std::milli>(elapsed).count();
    };
    for (std::size_t i = 0; i < a.size(); i += 2) {
        a[i] = measure(scalar);
        b[i] = measure(shared);
        b[i + 1] = measure(shared);
        a[i + 1] = measure(scalar);
    }
    std::ranges::sort(a);
    std::ranges::sort(b);
    const auto median = [](const auto& x) { return (x[2] + x[3]) / 2.0; };
    std::cout << name << " scalar_ms=" << median(a) << " shared_ms=" << median(b)
        << " speedup=" << median(a) / median(b) << " checksum=" << expected << '\n';
}

void benchmark() {
    std::mt19937_64 rng(0x1301);
    std::vector<double> strengths(65'533);
    for (auto& x : strengths) x = static_cast<double>(rng() % 1024) / 1024.0;
    std::vector<std::pair<std::int32_t, std::int32_t>> queries(50'000);
    for (auto& [first, last] : queries) {
        first = rng() % (strengths.size() - 1024);
        last = first + 1 + rng() % 1024;
    }
    paired_benchmark("response_rmq_including_build", [&] {
        std::uint64_t sum = 0;
        for (const auto& [first, last] : queries) sum += scalar_maximum(strengths, first, last);
        return sum;
    }, [&] {
        const ResponseStrengthIndex index(strengths);
        std::uint64_t sum = 0;
        for (const auto& [first, last] : queries) sum += index.maximum(first, last);
        return sum;
    });

    constexpr std::int64_t action = 10'000'000'000, sequence = 100;
    std::vector<ResponseDecayGap> gaps(262'141);
    for (auto& gap : gaps) gap = {static_cast<std::int64_t>(rng() % 256), rng() % 64};
    std::vector<double> decay(gaps.size());
    const auto decay_checksum = [&] {
        std::uint64_t sum = 0;
        for (auto x : decay) sum += bits(x);
        return sum;
    };
    const auto vector_decay = [&] {
        ResponseWindow window(0.002, 20, 1.5);
        window.decay(gaps, decay);
        return decay_checksum();
    };
    paired_benchmark("response_decay_libm_vs_avx2_cache", [&] {
        for (std::size_t i = 0; i < gaps.size(); ++i)
            decay[i] = scalar_decay(action - gaps[i].wall_us * 1000, action, sequence - gaps[i].events - 1,
                sequence, 0.002, 20, 1.5, false);
        return decay_checksum();
    }, vector_decay);
    paired_benchmark("response_decay_scalar_cache_vs_avx2_cache", [&] {
        ResponseWindow window(0.002, 20, 1.5);
        for (std::size_t i = 0; i < gaps.size(); ++i) decay[i] = window.decay(gaps[i]);
        return decay_checksum();
    }, vector_decay);

    std::vector<std::array<double, 32>> weight(191), normal(191), priority(191);
    for (std::size_t i = 0; i < weight.size(); ++i) {
        for (std::size_t lane = 0; lane < 32; ++lane) {
            weight[i][lane] = static_cast<double>(rng() % 1024) / 1024.0;
            normal[i][lane] = static_cast<double>(rng() % 1024) / 1024.0;
            priority[i][lane] = static_cast<double>(rng() % 1024) / 1024.0;
        }
    }
    std::vector<BboAmplitudes> actions(2048);
    for (auto& variants : actions)
        for (auto& kind : variants)
            for (auto& amp : kind) amp = static_cast<double>(rng() % 1024) / 1024.0;
    const auto bbo = [&]<bool Shared>() {
        std::uint64_t sum = 0;
        for (std::size_t action_id = 0; action_id < actions.size(); ++action_id) {
            const auto& amplitude = actions[action_id];
            const auto retreat = static_cast<std::uint32_t>(action_id * 0x9e3779b9U);
            for (std::size_t i = 0; i < weight.size(); ++i) {
                if constexpr (Shared)
                    sum += competitive_bbo_quotes<true>(UINT32_MAX, retreat, weight[i].data(),
                        normal[i].data(), priority[i].data(), amplitude);
                else
                    sum += scalar_bbo<true>(UINT32_MAX, retreat, weight[i].data(), normal[i].data(),
                        priority[i].data(), amplitude);
            }
        }
        return sum;
    };
    paired_benchmark("bbo_competitive_avx2", [&] { return bbo.template operator()<false>(); },
        [&] { return bbo.template operator()<true>(); });

    constexpr std::size_t bbo_actions = 256, cancels_per_action = 32, bbo_quotes = 67;
    const auto make_argument = [](auto action_id, auto lane) {
        const auto power = [](double x, double p) { return std::pow(x, p); };
        return OpeningBboWindow::decay_argument(lane * 137'001, action_id + lane, 0.25, 250, 1.5, power);
    };
    const auto bbo_quote = [](auto lane) -> BboQuoteWeight {
        return {static_cast<double>(lane + 1) / 128.0, static_cast<std::int64_t>(lane), lane % 2 == 0};
    };
    const auto bbo_exp = [](std::span<double> v) { for (auto& x : v) x = std::exp(x); };
    paired_benchmark("bbo_action_weight_reuse", [&] {
        std::uint64_t sum = 0;
        for (std::size_t action_id = 0; action_id < bbo_actions; ++action_id)
            for (std::size_t cancel = 0; cancel < cancels_per_action; ++cancel)
                for (std::size_t lane = cancel; lane < bbo_quotes; ++lane)
                    sum += bits(std::exp(make_argument(action_id, lane)) * bbo_quote(lane).strength);
        return sum;
    }, [&] {
        BboActionBuckets<std::size_t> buckets(bbo_actions, bbo_actions * cancels_per_action);
        for (std::size_t cancel = 0; cancel < cancels_per_action; ++cancel)
            for (std::size_t action_id = 0; action_id < bbo_actions; ++action_id)
                buckets.collect(action_id, cancel, [](auto rank) { return rank; });
        BboReplacementWeights weights;
        weights.reserve(bbo_quotes);
        std::uint64_t sum = 0;
        buckets.drain([&](auto action_id, const auto& visit) {
            weights.prepare({0, bbo_quotes}, true, true, [&](auto lane) { return make_argument(action_id, lane); },
                bbo_exp, bbo_quote);
            visit([&](auto cancel) {
                for (std::size_t lane = cancel; lane < bbo_quotes; ++lane) sum += bits(weights.values[lane]);
            });
        });
        return sum;
    });

    std::vector<F40Row> rows(16'381);
    for (std::size_t i = 0; i < rows.size(); ++i)
        rows[i] = {static_cast<std::int64_t>(i), static_cast<double>(1 + rng() % 20),
            static_cast<double>(100 + 25 * (i / 64))};
    std::vector<double> prices(4'000);
    for (auto& price : prices) price = static_cast<double>(100 + 25 * (rng() % 256));
    const F40Options options;
    paired_benchmark("f40_gate_including_build", [&] {
        std::uint64_t sum = 0;
        for (const auto price : prices)
            for (const auto& row : rows) sum += f40_passes(row, 0, price, options);
        return sum;
    }, [&] {
        const F40GateIndex index(rows.size(), [&](auto i) { return std::pair(rows[i].sequence, rows[i].price); });
        std::uint64_t sum = 0;
        for (const auto price : prices) sum += index.upper_count(0, rows.size(), 0, price, options);
        return sum;
    });
}

}  // namespace

int main(int argc, char** argv) try {
    if (argc == 2 && std::string_view(argv[1]) == "--benchmark") {
        benchmark();
        return 0;
    }
    std::mt19937_64 rng(0x13'01'2026);
    response_contract(rng);
    bbo_contract(rng);
    f40_contract(rng);
    std::cout << "response, BBO and F40 scalar differential checks passed\n";
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
