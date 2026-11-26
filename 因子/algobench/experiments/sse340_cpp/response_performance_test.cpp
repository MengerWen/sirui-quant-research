#include "opening_candidates.hpp"
#include "opening_chains.hpp"

#include <bit>
#include <ctime>
#include <iostream>
#include <tuple>

namespace {
using namespace sse340;
using Clock = std::chrono::steady_clock;
using Reduction = OpeningFactorReduction<opening_impact_response_ids.size()>;
using OrderScore = std::tuple<Integer, std::size_t, std::uint64_t, bool>;
using Evidence = std::tuple<std::size_t, std::size_t, std::size_t, Integer, std::int32_t, std::uint64_t>;

std::uint64_t bits(double value) { return std::bit_cast<std::uint64_t>(value); }

void check_f41_rounding() {
    const Window window{0};
    OpeningCandidateStock stock{window, {}, {}, {}, {}, {}, {}, {}};
    ActionState before{};
    std::array<Lifecycle, 3> lifecycle{};
    const PublicOrder order{};
    constexpr std::array<Integer, 3> submit_offsets{0, 1'000'000, 5'520'000'000};
    for (std::size_t i = 0; i < lifecycle.size(); ++i) {
        auto& life = lifecycle[i];
        life.order_id = i + 1;
        life.submit_seq = 2 * i + 1;
        life.submit_ts = window.start + submit_offsets[i];
        life.quantity = 100;
        life.count_eligible = true;
        stock.orders.push_back({&life, &order, &before, Side::buy, false});
        if (i + 1 < lifecycle.size())
            stock.retreats.push_back({i, life.submit_seq + 1, life.submit_ts + 1, 100, 100, &before});
    }
    std::array<OpeningChainLink, 2> links{};
    for (std::size_t i = 0; i < links.size(); ++i) {
        links[i].winner.candidate.retreat = i;
        links[i].winner.candidate.replacement = i + 1;
        links[i].winner.score = 1.0;
        links[i].winner.quantity = 1.0;
        links[i].unified_response = 1.0;
    }
    // The unit response and unit chain quality expose the variance rounding
    // directly. The golden is the frozen scalar interval formula using libm pow.
    const auto expected = 0x3fdffe840327794bULL;
    std::vector<std::uint64_t> observed;
    opening_chain_factors(stock, links, {1, 1, 1, 1, 1}, {1, .01, .5, 1, 1, 1, 1}, {},
        [&](Integer, std::size_t, double score, bool known) {
            if (known) observed.push_back(bits(score));
        });
    if (observed != std::vector<std::uint64_t>(lifecycle.size(), expected)) {
        for (auto value : observed) std::cerr << "F41 " << std::hex << value << " expected " << expected << '\n';
        throw std::runtime_error("F41 reactive chain differs from the scalar variance reference");
    }
}

struct Fixture {
    Window window{0};
    OpeningReplay replay;
    OpeningCandidateStock stock{window, {}, {}, {}, {}, {}, {}, {}};
    ActionState before{};
    std::vector<Lifecycle> lifecycle;
    std::vector<PublicOrder> orders;

    Fixture(Integer retreats, Integer replacements, Integer events)
        : lifecycle(retreats + replacements), orders(retreats + replacements) {
        replay.events.resize(events);
        replay.states.resize(2 * events);
        auto& axis = stock.replacement_axes[0];
        before.qty_ahead = 50;
        before.before.sides[0].levels[0] = {100'000, 200};
        before.before.sides[1].levels[0] = {102'000, 200};
        for (Integer i = 0; i < events; ++i) {
            auto& e = replay.events[i];
            e.event.kind = Kind::trade;
            e.event.seq = i + 1;
            e.event.ts = window.start + i * 20'000;
            e.event.qty = 1 + (i % 31);
            e.event.bid = i % (retreats + replacements) + 1;
            e.event.ask = i % 7 == 0 ? 1 + (i * 17) % (retreats + replacements) : events + i + 1;
            e.vendor_side = i % 2 ? Side::buy : Side::sell;
            auto& state = replay.states[2 * i];
            state.event_pos = i;
            state.before.sides[0].levels[0] = {100'000 + (i % 3) * 100, 1 + (i % 57)};
            state.before.sides[1].levels[0] = {102'000 + (i % 11) * 100, 1 + (i % 43)};
        }
        const auto base = window.start + events * 20'000;
        for (Integer i = 0; i < retreats + replacements; ++i) {
            auto& life = lifecycle[i];
            life.order_id = i + 1;
            life.submit_ts = i < retreats ? window.start : base + 30'000 + (i - retreats) * 20;
            life.submit_seq = i < retreats ? i + 1 : events + 2 * retreats + i;
            life.price = 100'000 + (i % 7) * 100;
            life.quantity = 100 + (i % 29);
            life.count_eligible = true;
            orders[i].add_source = 1;
            stock.orders.push_back({&life, &orders[i], &before, Side::buy, false});
            if (i < retreats) stock.retreats.push_back({static_cast<std::size_t>(i), events + i + 1,
                base + i * 100, 80, 140, &before});
            else axis.push_back(static_cast<std::size_t>(i));
        }
        stock.events = replay.events;
    }

};

struct Result {
    Reduction reduction;
    std::vector<OrderScore> orders;
    std::vector<Evidence> evidence;

    void verify(const Result& other) const {
        const auto& a = reduction;
        const auto& b = other.reduction;
        if (orders != other.orders || evidence != other.evidence || a.denominator != b.denominator
                || a.orders != b.orders || a.observed != b.observed)
            throw std::runtime_error("response evidence, scores or identities differ");
        for (std::size_t side = 0; side < a.orders.size(); ++side)
            for (std::size_t i = 0; i < a.values[side].size(); ++i)
                if (bits(a.values[side][i]) != bits(b.values[side][i])
                        || bits(a.numerators[side][i]) != bits(b.numerators[side][i]))
                    throw std::runtime_error("response reduction differs at binary64 precision");
    }

    std::uint64_t fingerprint() const {
        std::uint64_t hash = 14695981039346656037ULL;
        const auto add = [&](auto value) { hash = (hash ^ static_cast<std::uint64_t>(value)) * 1099511628211ULL; };
        add(reduction.denominator);
        for (std::size_t side = 0; side < reduction.orders.size(); ++side) {
            add(reduction.orders[side]);
            for (std::size_t i = 0; i < reduction.values[side].size(); ++i) {
                add(bits(reduction.values[side][i]));
                add(bits(reduction.numerators[side][i]));
                add(reduction.observed[side][i]);
            }
        }
        for (const auto& row : orders) std::apply([&](auto... value) { (add(value), ...); }, row);
        for (const auto& row : evidence) std::apply([&](auto... value) { (add(value), ...); }, row);
        return hash;
    }
};

Result run(const Fixture& data, int threads) {
    const OpeningPairOptions pair{0.1, 5'000, .3, 1, 1};
    const OpeningResponseOptions response{.1, 2'000, 1, 1, 1, 1, 1, .5, 0, second, true};
    const auto index = prepare_opening_response_index(data.replay, data.window);
    OpeningWorkerSlots slots(threads - 1);
    Result result;
    const auto started = Clock::now();
    const auto cpu = std::clock();
    const auto scores = [&](Integer id, std::size_t factor, double score, bool observed) {
        result.orders.emplace_back(id, factor, bits(score), observed);
    };
    const auto evidence = [&](std::size_t factor, const auto& winner, const auto& hit) {
        result.evidence.emplace_back(factor, winner.candidate.retreat, winner.candidate.replacement,
            hit.sequence, hit.rule, bits(hit.score));
    };
#ifdef SSE340_RESPONSE_BASELINE
    result.reduction = opening_impact_responses(data.stock, pair, *index, response, scores, evidence);
#else
    int used = 0;
    result.reduction = opening_impact_responses(data.stock, pair, *index, response, scores, evidence,
        threads > 1 ? &slots : nullptr, 512ULL << 20, &used);
    if (used != threads) throw std::runtime_error("response scoring did not borrow the expected worker slots");
#endif
    const auto core = static_cast<double>(std::clock() - cpu) / CLOCKS_PER_SEC;
    const auto wall = std::chrono::duration<double>(Clock::now() - started).count();
    OpeningWorkerLease returned(&slots, threads - 1);
    if (returned.count() != threads || result.evidence.empty())
        throw std::runtime_error("worker slots leaked or response evidence is empty");
    std::cout << "threads=" << threads << " wall=" << wall << " core=" << core
        << " evidence=" << result.evidence.size() << " hash=" << result.fingerprint() << std::endl;
    return result;
}
}

int main(int argc, char** argv) {
    try {
        if (argc > 1 && std::string_view(argv[1]) == "f41") {
            check_f41_rounding();
            return 0;
        }
        const bool heavy = argc > 1;
        const bool stress = heavy && std::string_view(argv[1]) == "stress";
        const Fixture data(stress ? 1024 : heavy ? 384 : 104,
            stress ? 2048 : heavy ? 640 : 192, stress ? 32768 : heavy ? 8192 : 2048);
#ifdef SSE340_RESPONSE_BASELINE
        run(data, 1);
#else
        const auto one = run(data, 1);
        one.verify(run(data, 4));
        one.verify(run(data, 16));
        const auto fingerprint = stress ? 17393924514292190515ULL : heavy ? 17472812181332168713ULL : 11736144755225477445ULL;
        if (one.fingerprint() != fingerprint)
            throw std::runtime_error("response fingerprint differs from the frozen baseline");
#endif
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
