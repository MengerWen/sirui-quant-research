#include "opening_candidates.hpp"

#include "../../native/opening_cpp/opening_math.hpp"
#include "../../native/opening_cpp/opening_f40_scan.hpp"
#include "../../native/kernels/response_pruning/causal_window.hpp"
#include "../../native/kernels/response_pruning/impact_query_v1.hpp"

#include <atomic>
#include <bit>
#include <mutex>
#include <optional>
#include <tuple>

#ifdef SSE340_STAGE2C
#include "opening_assignment.hpp"
#include "../../native/opening_cpp/opening_bbo.hpp"
#include "../../native/opening_cpp/opening_bbo_sweep_shared.hpp"
#include "../../native/kernels/bbo_sweep/bbo_replacement_outer_v1.hpp"

#include <deque>
#include <unordered_map>

extern "C" int pair_sparse_assignment_packed(std::int64_t rows, std::int64_t columns,
    const std::int32_t* left, const std::int64_t* offsets, const void* edges,
    double penalty, std::int64_t* selected) noexcept;
#endif

namespace sse340 {
namespace {

using opening_cpp::opening_math::depth_log;
using opening_cpp::opening_math::phase_exp;
constexpr double tick = 100.0;

std::size_t side_index(Side side) { return side == Side::buy ? 0 : 1; }

double saturation(double distance, double scale) {
    if (!std::isfinite(distance)) return opening_missing;
    return distance <= 0.0 ? 0.0 : 1.0 - std::exp(-distance / scale);
}

template<std::size_t Size, class Value = double>
class SaturationCache {
    struct Entry { double input = -1.0; Value value{}; };
    std::array<Entry, Size> entries_{};
public:
    template<class Score>
    Value get(double input, const Score& score) {
        auto bits = std::bit_cast<std::uint64_t>(input);
        bits ^= bits >> 32;
        bits ^= bits >> 16;
        bits ^= bits >> 8;
        auto& entry = entries_[bits % Size];
        if (std::bit_cast<std::uint64_t>(input) != std::bit_cast<std::uint64_t>(entry.input))
            entry = {input, score(input)};
        return entry.value;
    }
};

double numpy_saturation(double distance, double scale) {
    std::array<double, 1> exponent{-std::max(distance, 0.0) / scale};
    phase_exp(exponent);
    return 1.0 - exponent[0];
}

double pair_seconds(Integer delta) {
    // The reference decomposes a signed Timedelta before taking its absolute value.
    const auto days = delta < 0 ? -1 : 0;
    const auto remainder = delta - days * day_ns;
    return std::abs(days * 86400.0 + static_cast<double>(remainder / second)
        + static_cast<double>((remainder % second) / 1000) / 1e6
        + static_cast<double>(remainder % 1000) / 1e9);
}

double hybrid_decay(Integer wall_gap, Integer event_gap, double wall_scale, double event_scale, double exponent) {
    const auto dt = static_cast<double>(wall_gap / second) + static_cast<double>(wall_gap % second / 1000) / 1e6;
    const auto de = static_cast<double>(std::max<Integer>(event_gap - 1, 0));
    return std::sqrt(std::exp(-std::pow(dt / wall_scale, exponent)) * std::exp(-std::pow(de / event_scale, exponent)));
}

double ratio_distance(double a, double b) { return std::max(a, b) / std::min(a, b) - 1.0; }

void validate(const OpeningPairOptions& options) {
    for (double scale : {options.wall_scale, options.event_scale, options.quantity_scale,
                         options.price_scale, options.marketability_scale, options.power}) {
        if (!(scale > 0.0) || !std::isfinite(scale)) throw std::invalid_argument("invalid opening pair scale");
    }
    for (double weight : {options.time_weight, options.quantity_weight, options.price_weight, options.quantity_gate}) {
        if (!(weight >= 0.0) || !std::isfinite(weight)) throw std::invalid_argument("invalid opening pair weight or gate");
    }
    if (!(options.limit_price_gate >= 0.0) || options.candidate_window_ns < 0
            || options.candidate_window_ns > 300 * second || options.horizon_ns < 0)
        throw std::invalid_argument("invalid opening pair window");
}

bool better(const OpeningCandidateStock& stock, const OpeningCandidate& candidate, double score,
    const OpeningPairWinner& previous) {
    if (score != previous.score) return score > previous.score;
    if (candidate.seconds != previous.candidate.seconds) return candidate.seconds < previous.candidate.seconds;
    const auto& lhs = *stock.orders[candidate.replacement].life;
    const auto& rhs = *stock.orders[previous.candidate.replacement].life;
    return std::tie(lhs.submit_seq, lhs.order_id) < std::tie(rhs.submit_seq, rhs.order_id);
}

bool better(const OpeningCandidateStock& stock, const OpeningPairWinner& candidate,
    const OpeningPairWinner& previous) {
    return better(stock, candidate.candidate, candidate.score, previous);
}

#ifndef SSE340_CONTRACT_MATH
[[gnu::target("avx512f,avx512dq,avx512bw,avx512vl,avx512cd,fma")]]
double frozen_power(double base, double exponent) {
    const auto values = __svml_pow8_ha(_mm512_set1_pd(base), _mm512_set1_pd(exponent));
    double result;
    _mm512_mask_storeu_pd(&result, 1, values);
    return result;
}
#endif

double power(double base, double exponent) {
    if (exponent == 1.0) return base;
#if defined(SSE340_CONTRACT_MATH)
    return std::pow(base, exponent);
#else
    if (exponent == 0.0) return 1.0;
    if (exponent == 0.5) return std::sqrt(base);
    if (exponent == 2.0) return base * base;
    return frozen_power(base, exponent);
#endif
}

OpeningPairWinner score_pair(const OpeningCandidateStock& stock, const OpeningCandidate& candidate,
    const OpeningPairOptions& options, const OpeningMatchOptions& match) {
    const auto& retreat = stock.retreats[candidate.retreat];
    const auto& next = stock.orders[candidate.replacement];
    OpeningPairWinner result{candidate, opening_missing, opening_missing, opening_missing, opening_missing};
    if ((match.displayed_only && !next.order->has_add())
            || (match.sequence == OpeningPairSequence::cancel_first && next.life->submit_seq < retreat.sequence)
            || (match.sequence == OpeningPairSequence::replacement_first && next.life->submit_seq > retreat.sequence))
        return result;

    const auto distance = match.quantity == OpeningPairQuantity::cancelled ? candidate.cancelled_distance
        : match.quantity == OpeningPairQuantity::residual ? candidate.residual_distance
        : candidate.best_distance;
    if (match.quantity_screen && distance > std::log1p(options.quantity_gate)) return result;
    std::array<double, 4> terms{-power(candidate.seconds / options.wall_scale, options.power),
        -power(candidate.events / options.event_scale, options.power), -distance / options.quantity_scale,
        !match.price ? 0.0 : std::isfinite(candidate.adverse_gap)
            ? -candidate.adverse_gap / options.marketability_scale : -candidate.price_distance / options.price_scale};
    phase_exp(terms);
    result.time = std::sqrt(terms[0] * terms[1]);
    result.quantity = terms[2];
    result.score = power(result.time, options.time_weight) * power(result.quantity, options.quantity_weight);
    if (match.price) {
        result.price = terms[3];
        result.score *= power(result.price, options.price_weight);
    }
    return result;
}

std::array<double, 6> repost_pair_terms(const OpeningCandidate& edge, const OpeningPairOptions& pair) {
    std::array terms{-power(edge.seconds / pair.wall_scale, pair.power),
        -power(edge.events / pair.event_scale, pair.power), -edge.cancelled_distance / pair.quantity_scale,
        -edge.residual_distance / pair.quantity_scale, -edge.best_distance / pair.quantity_scale,
        std::isfinite(edge.adverse_gap) ? -edge.adverse_gap / pair.marketability_scale
            : -edge.price_distance / pair.price_scale};
    phase_exp(terms);
    return terms;
}

struct AttributedScore {
    double value = 0.0;
    Integer anchor = absent;

    void consider(double next, Integer at) {
        if (std::isfinite(next) && (next > value || (next == value && at > anchor))) {
            value = next;
            anchor = at;
        }
    }
};

template <std::size_t N>
OpeningFactorReduction<N> summarize(const OpeningCandidateStock& stock,
    std::span<const std::array<AttributedScore, N>> scores, Integer horizon, const OpeningOrderScoreSink& sink) {
    OpeningFactorReduction<N> result;
    std::array<std::array<std::vector<double>, N>, 2> contributions;
    for (std::size_t i = 0; i < stock.orders.size(); ++i) {
        const auto& order = stock.orders[i];
        if (!order.life->count_eligible) continue;
        ++result.denominator;
        const auto side = side_index(order.side);
        ++result.orders[side];
        const auto last = order.life->last_cancel;
        const auto default_anchor = last == absent ? absent : stock.events[last].event.ts;
        for (std::size_t j = 0; j < N; ++j) {
            const auto& score = scores[i][j];
            const auto anchor = score.value > 0.0 ? score.anchor : std::max(default_anchor, score.anchor);
            const auto observed = stock.window.evidence(anchor) && anchor <= stock.window.end - horizon;
            if (observed) {
                ++result.observed[side][j];
                contributions[side][j].push_back(score.value);
            }
            if (sink) sink(order.life->order_id, j, observed ? score.value : 0.0, observed);
        }
    }
    for (std::size_t side = 0; side < 2; ++side) {
        for (std::size_t j = 0; j < N; ++j) {
            const auto sum = 0.0 + opening_cpp::opening_math::numpy_pairwise_sum(contributions[side][j]);
            result.numerators[side][j] = sum;
            result.values[side][j] = result.denominator ? sum / static_cast<double>(result.denominator) : opening_missing;
        }
    }
    return result;
}

}  // namespace

OpeningCandidateStock prepare_opening_candidate_stock(const OpeningReplay& replay, const Window& window,
    const OpeningPrestate* shared) {
    OpeningCandidateStock stock{window, {}, {}, {}, {}, replay.events, replay.children, {}};
    if (!shared) {
        stock.owned_prestate = prepare_opening_prestate(replay, window);
        shared = stock.owned_prestate.get();
    }
    const auto submits = opening_submit_states(*shared);
    const auto marketable = opening_marketable_orders(*shared);
    stock.event_states = opening_event_states(*shared);
    stock.orders.reserve(replay.lifecycle.size());
    std::vector<const ActionState*> cancels(replay.events.size());
    for (const auto& state : stock.event_states) {
        if (state.event->event.kind == Kind::cancel) cancels.at(state.action->event_pos) = state.action;
    }
    for (std::size_t i = 0; i < replay.lifecycle.size(); ++i) {
        const auto& life = replay.lifecycle[i];
        const auto* submit = submits[i];
        const auto side = submit->order->side;
        stock.orders.push_back({&life, submit->order, submit->action, side, marketable[i] != 0});
        if (!life.count_eligible) continue;
        stock.replacement_axes[side_index(side)].push_back(i);
        for (const auto& child : std::span(replay.children).subspan(life.child_begin, life.child_end-life.child_begin)) {
            if (child.leg != Leg::cancel || !cancels[child.event_pos]) continue;
            const auto& event = replay.events[child.event_pos].event;
            if (child.before > child.after && child.before > 0)
                stock.retreats.push_back({i, event.seq, event.ts, child.before - child.after,
                                         child.before, cancels[child.event_pos]});
        }
    }
    return stock;
}

namespace {

std::span<const std::size_t> candidate_range(const OpeningCandidateStock& stock, const OpeningPairOptions& options,
    std::size_t c) {
    const auto& retreat = stock.retreats[c];
    const auto& old = stock.orders[retreat.owner];
    const auto& axis = stock.replacement_axes[side_index(old.side)];
    const auto first = std::partition_point(axis.begin(), axis.end(), [&](std::size_t i) {
        const auto& life = *stock.orders[i].life;
        return life.submit_ts < retreat.timestamp - options.candidate_window_ns || life.submit_seq <= old.life->submit_seq;
    });
    const auto last = std::upper_bound(first, axis.end(), retreat.timestamp + options.candidate_window_ns,
        [&](Integer ts, std::size_t i) { return ts < stock.orders[i].life->submit_ts; });
    return {first, last};
}

// 热循环从紧凑记录读取资格与盘口字段，避免反复追踪回放状态。
struct PairScanOrder {
    Integer submit_sequence, submit_time, quantity, price, opponent;
    Integer terminal_sequence, first_trade_sequence;
    bool displayed, terminal, traded;
};

std::vector<PairScanOrder> pair_scan_orders(const OpeningCandidateStock& stock) {
    std::vector<PairScanOrder> result;
    if (stock.retreats.empty()) return result;
    result.reserve(stock.orders.size());
    for (const auto& order : stock.orders) {
        const auto& life = *order.life;
        result.push_back({life.submit_seq, life.submit_ts, life.quantity, life.price,
            order.prestate->before.sides[1 - side_index(order.side)].levels[0].price,
            life.terminal_pos == absent ? INT64_MAX : stock.events[life.terminal_pos].event.seq,
            life.first_trade == absent ? INT64_MAX : stock.events[life.first_trade].event.seq,
            order.order->has_add(), life.terminal_pos != absent, life.first_trade != absent});
    }
    return result;
}

template<bool Count = true, bool MemoizeQuantity = false, bool Projected = false, class Visitor>
void visit_candidate_window(const OpeningCandidateStock& stock, const OpeningPairOptions& options,
    std::size_t c, std::span<const std::size_t> replacements, OpeningCandidateCounts& counts, const Visitor& visitor,
    std::span<const PairScanOrder> orders = {}) {
    const auto& retreat = stock.retreats[c];
    const auto& old = stock.orders[retreat.owner];
    const auto cancelled = static_cast<double>(retreat.quantity);
    const auto remaining = static_cast<double>(retreat.remaining);
    const auto gate = 1.0 + options.quantity_gate;
    struct Quantity {
        Integer input = -1;
        std::array<double, 3> distances{};
    };
    std::array<Quantity, MemoizeQuantity ? 32 : 0> cached{};
    if constexpr (Count) counts.window += static_cast<Integer>(replacements.size());
    for (auto slot : replacements) {
        const auto& replacement = stock.orders[slot];
        const auto& life = *replacement.life;
        const auto* projected = Projected ? &orders[slot] : nullptr;
        const auto sequence = Projected ? projected->submit_sequence : life.submit_seq;
        if (sequence <= old.life->submit_seq) continue;
        const bool cancel_first = sequence > retreat.sequence;
        if (sequence == retreat.sequence) continue;
        if constexpr (Projected) {
            if (!cancel_first && projected->terminal && projected->terminal_sequence <= retreat.sequence
                    && (!projected->traded || projected->first_trade_sequence > retreat.sequence)) continue;
        } else {
            if (!cancel_first && life.terminal_pos != absent
                    && stock.events[life.terminal_pos].event.seq <= retreat.sequence
                    && (life.first_trade == absent || stock.events[life.first_trade].event.seq > retreat.sequence)) continue;
        }
        const auto size_key = Projected ? projected->quantity : life.quantity;
        const auto size = static_cast<double>(size_key);
        Quantity* quantity = nullptr;
        if constexpr (MemoizeQuantity) {
            const auto key = static_cast<std::uint64_t>(size_key);
            quantity = &cached[(key ^ (key >> 5) ^ (key >> 10)) % cached.size()];
        }
        const bool hit = MemoizeQuantity && size_key >= 0 && quantity->input == size_key;
        double reference{};
        if (!hit) {
            reference = ratio_distance(size, cancelled) <= ratio_distance(size, remaining) ? cancelled : remaining;
            if (std::max(size, reference) > std::min(size, reference) * gate) continue;
        }
        const auto price = Projected ? projected->price : life.price;
        const auto displayed = Projected ? projected->displayed : replacement.order->has_add();
        const auto directed = static_cast<int>(old.side) * (static_cast<double>(price)
            - static_cast<double>(old.life->price)) / tick;
        const auto opponent = Projected ? projected->opponent
            : replacement.prestate->before.sides[1 - side_index(old.side)].levels[0].price;
        if (displayed && opponent <= 0) continue;
        const bool special = !displayed
            || (opponent > 0 && static_cast<int>(old.side) * (opponent - price) <= 0);
        if (!special && std::abs(directed) > options.limit_price_gate) continue;
        std::array<double, 3> quantities;
        if (hit) {
            quantities = quantity->distances;
        } else {
            quantities = {(size + 1e-12) / (cancelled + 1e-12),
                (size + 1e-12) / (remaining + 1e-12), size / reference};
            depth_log(quantities);
            if constexpr (MemoizeQuantity) *quantity = {size_key, quantities};
        }
        const auto seq_gap = std::abs(sequence - retreat.sequence);
        const auto submit = Projected ? projected->submit_time : life.submit_ts;
        const OpeningCandidate candidate{c, slot, pair_seconds(submit - retreat.timestamp),
            static_cast<double>(seq_gap - 1), directed, special ? opening_missing : std::abs(directed),
            special ? 0.0 : opening_missing,
            std::abs(quantities[0]), std::abs(quantities[1]), std::abs(quantities[2])};
        if constexpr (Count) {
            ++counts.admitted;
            counts.special_positive_gap_edges += special && candidate.adverse_gap > 0.0;
            if (cancel_first) ++counts.cancel_first;
            else ++counts.replacement_first;
        }
        visitor(candidate);
    }
}

void order_pair_winners(const OpeningCandidateStock& stock, std::vector<OpeningPairWinner>& winners) {
    std::erase_if(winners, [](const auto& row) { return row.score < 0.0; });
    std::sort(winners.begin(), winners.end(), [&](const auto& a, const auto& b) {
        const auto& left = stock.retreats[a.candidate.retreat];
        const auto& right = stock.retreats[b.candidate.retreat];
        return std::tie(stock.orders[left.owner].life->order_id, left.sequence)
             < std::tie(stock.orders[right.owner].life->order_id, right.sequence);
    });
}

}  // namespace

OpeningCandidateCounts visit_opening_candidates(const OpeningCandidateStock& stock, const OpeningPairOptions& options,
    const OpeningCandidateVisitor& visitor) {
    validate(options);
    OpeningCandidateCounts counts;
    for (std::size_t c = 0; c < stock.retreats.size(); ++c) {
        visit_candidate_window(stock, options, c, candidate_range(stock, options, c), counts, [&](const auto& candidate) {
            if (visitor) visitor(candidate);
        });
    }
    return counts;
}

std::vector<OpeningPairWinner> match_opening_candidates(const OpeningCandidateStock& stock,
    const OpeningPairOptions& options, const OpeningMatchOptions& match, const OpeningPairTransform& transform,
    OpeningCandidateCounts* telemetry) {
    std::vector<OpeningPairWinner> best(stock.retreats.size());
    for (auto& value : best) value.score = -1.0;
    const auto counts = visit_opening_candidates(stock, options, [&](const OpeningCandidate& candidate) {
        auto score = score_pair(stock, candidate, options, match);
        if (!std::isfinite(score.score)) return;
        if (transform) score.score = transform(candidate, score.score);
        if (std::isfinite(score.score) && better(stock, score, best[candidate.retreat]))
            best[candidate.retreat] = score;
    });
    if (telemetry) *telemetry = counts;
    order_pair_winners(stock, best);
    return best;
}

OpeningFactorReduction<opening_repost_ids.size()> opening_repost_factors(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& options, const OpeningOrderScoreSink& sink, const OpeningPairEvidenceSink& evidence) {
    return opening_repost_factors(stock, options, sink, evidence, nullptr, 0);
}

template<class ImpactWork = void>
static OpeningFactorReduction<opening_repost_ids.size()> score_opening_reposts(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& options, const OpeningOrderScoreSink& sink, const OpeningPairEvidenceSink& evidence,
    OpeningWorkerSlots* idle_slots, Integer workspace_bytes, int* workers, OpeningRepostPairWinners* pairs,
    const std::function<void(int)>& initial_workers = {}, ImpactWork* impacts = nullptr) {
    constexpr auto n = opening_repost_ids.size();
    std::vector<std::array<AttributedScore, n>> output(stock.orders.size());
    const auto& pair = options.pair;
    for (double scale : {options.same_level_scale, options.price_scale, options.queue_scale}) {
        if (!(scale > 0.0) || !std::isfinite(scale)) throw std::invalid_argument("invalid opening repost scale");
    }

    validate(pair);
    const auto quantity_limit = std::log1p(pair.quantity_gate);
    using Execution = std::optional<std::pair<double, double>>;
    using Evidence = std::pair<std::size_t, OpeningPairWinner>;
    struct Attribution { std::size_t replacement{}; double value = opening_missing; };
    const auto attribute = [&](std::size_t retreat, std::size_t next, std::size_t factor, double score) {
        const auto& cancel = stock.retreats[retreat];
        for (auto i : {cancel.owner, next}) output[i][factor].consider(score, cancel.timestamp);
    };
    auto cache_bytes = static_cast<Integer>(stock.orders.size()) * sizeof(Execution);
    auto buffered_bytes = stock.retreats.size() * (sizeof(Integer) + (pairs ? 2 * sizeof(OpeningPairWinner) : 0)
        + n * (evidence ? 2 * sizeof(Evidence) : sizeof(Attribution)));
    if constexpr (!std::is_void_v<ImpactWork>) {
        buffered_bytes += stock.retreats.size() * ImpactWork::retreat_bytes;
        cache_bytes += ImpactWork::worker_bytes;
    }
    int limit = 1;
    std::vector<std::size_t> boundaries{0};
    if (idle_slots && stock.retreats.size() >= 32 && workspace_bytes > 0
            && buffered_bytes < static_cast<std::uint64_t>(workspace_bytes)) {
        const auto available = static_cast<std::uint64_t>(workspace_bytes) - buffered_bytes;
        const auto max_workers = std::min<std::uint64_t>(16, available / std::max<std::uint64_t>(1, cache_bytes));
        std::vector<Integer> cumulative;
        cumulative.reserve(stock.retreats.size());
        Integer work = 0;
        for (std::size_t c = 0; c < stock.retreats.size(); ++c) {
            work += static_cast<Integer>(candidate_range(stock, pair, c).size());
            cumulative.push_back(work);
        }
        if (max_workers >= 2 && work >= 32'768) {
            const auto target = (work - 1) / std::max<Integer>(32, 4 * max_workers) + 1;
            Integer first = 0;
            for (std::size_t c = 0; c < cumulative.size(); ++c) {
                if (cumulative[c] - first < target) continue;
                boundaries.push_back(c + 1);
                first = cumulative[c];
            }
            limit = static_cast<int>(max_workers);
        }
    }
    if (boundaries.back() != stock.retreats.size()) boundaries.push_back(stock.retreats.size());
    std::vector<std::vector<Execution>> caches(limit);
    std::vector<std::array<Attribution, n>> retained;
    std::vector<std::vector<Evidence>> evidence_blocks;
    std::vector<OpeningCandidateCounts> pair_counts;
    if (pairs) {
        OpeningPairWinner missing{};
        missing.score = -1.0;
        pairs->chain.assign(stock.retreats.size(), missing);
        pairs->templates.assign(stock.retreats.size(), missing);
        pairs->retreat.assign(stock.retreats.size(), missing);
        pair_counts.resize(boundaries.size() - 1);
    }
    if (limit > 1) {
        if (evidence) evidence_blocks.resize(boundaries.size() - 1);
        else retained.resize(stock.retreats.size());
    }
    if constexpr (!std::is_void_v<ImpactWork>) impacts->prepare(limit);
    const auto order_axis = pair_scan_orders(stock);
    const auto score_cancel_shards = [&](int worker, std::size_t block) {
        auto& execution = caches[worker];
        if (execution.empty()) execution.resize(stock.orders.size());
        const auto execution_features = [&](std::size_t i) {
            auto& cached = execution[i];
            if (cached) return *cached;
            const auto& row = stock.orders[i];
            const auto& life = *row.life;
            const auto opposite = row.prestate->before.sides[1 - side_index(row.side)].levels[0].price;
            const auto gap = std::max(static_cast<int>(row.side) * static_cast<double>(opposite - life.price), 0.0) / tick;
            const auto marketability = life.visible_initial_quantity > 0 ? 1.0
                : opposite > 0 ? std::max(std::exp(-gap / pair.marketability_scale),
                    std::numeric_limits<double>::denorm_min()) : opening_missing;
            double weighted = 0.0;
            for (const auto& child : stock.children.subspan(life.child_begin, life.child_end - life.child_begin)) {
                if (child.leg == Leg::cancel) continue;
                const auto& event = stock.events[child.event_pos].event;
                weighted += static_cast<double>(child.before - child.after)
                    * hybrid_decay(event.ts - life.submit_ts, event.seq - life.submit_seq, pair.wall_scale, pair.event_scale, pair.power);
            }
            cached.emplace(marketability, weighted / static_cast<double>(life.quantity));
            return *cached;
        };

        // Preserve the same local winner and audit order within each cancellation.
        std::array<OpeningPairWinner, n> winners{};
        const auto reset = [&] { for (auto& winner : winners) winner.score = -1.0; };
        reset();
        std::size_t current = stock.retreats.size();
        double urgency = 0.0;
        SaturationCache<64, std::array<double, 2>> price_adjustments;
        const auto output_winner = [&](std::size_t factor, const OpeningPairWinner& winner) {
            if (limit == 1) {
                attribute(winner.candidate.retreat, winner.candidate.replacement, factor, winner.score);
                if (evidence) evidence(factor, winner);
            } else if (evidence) {
                evidence_blocks[block].emplace_back(factor, winner);
            } else {
                retained[winner.candidate.retreat][factor] = {winner.candidate.replacement, winner.score};
            }
        };
        const auto flush = [&] {
            for (std::size_t j = 0; j < n; ++j) {
                if (j >= 8 && j <= 11) continue;
                if (winners[j].score >= 0.0) output_winner(j, winners[j]);
            }
            if (winners[8].score < 0.0) return;
            const auto& edge = winners[8].candidate;
            const auto& next = stock.orders[edge.replacement];
            const auto old_ahead = stock.retreats[edge.retreat].prestate->qty_ahead;
            const auto new_ahead = next.prestate->qty_ahead;
            std::array<double, 4> weights{opening_missing, opening_missing, opening_missing, opening_missing};
            if (old_ahead >= 0 && new_ahead >= 0) {
                const bool same = edge.directed == 0.0;
                weights[0] = same && old_ahead > new_ahead
                    ? numpy_saturation(static_cast<double>(old_ahead - new_ahead) / old_ahead, options.queue_scale) : 0.0;
                weights[1] = numpy_saturation(edge.directed, options.price_scale);
                weights[2] = same && old_ahead == 0 && new_ahead == 0 ? 1.0 : 0.0;
                weights[3] = 0.0;
                if (next.order->has_add()) {
                    if (edge.directed < 0.0) weights[3] = numpy_saturation(-edge.directed, options.price_scale);
                    if (same && new_ahead > old_ahead)
                        weights[3] = numpy_saturation(static_cast<double>(new_ahead - old_ahead) / new_ahead, options.queue_scale);
                }
            }
            for (std::size_t j = 0; j < weights.size(); ++j) {
                auto winner = winners[8];
                winner.score *= weights[j];
                output_winner(8 + j, winner);
            }
        };
        const auto score = [&](const OpeningCandidate& edge) {
            const auto& cancel = stock.retreats[edge.retreat];
            if (current != edge.retreat) {
                flush();
                reset();
                current = edge.retreat;
                const auto& life = *stock.orders[cancel.owner].life;
                urgency = hybrid_decay(cancel.timestamp - life.submit_ts, cancel.sequence - life.submit_seq,
                    pair.wall_scale, pair.event_scale, pair.power);
            }
            const bool cancel_first = stock.orders[edge.replacement].life->submit_seq > cancel.sequence;
            const auto terms = repost_pair_terms(edge, pair);
            const auto time = std::sqrt(terms[0] * terms[1]);
            const auto time_weight = power(time, pair.time_weight);
            const auto price_weight = power(terms[5], pair.price_weight);
            const auto link_weight = pairs ? time_weight * power(terms[4], pair.quantity_weight) : 0.0;
            if constexpr (!std::is_void_v<ImpactWork>)
                impacts->consider(worker, edge, time, terms[4], link_weight);
            // 候选胜出后才写入证据，仍按原先的分数和同分顺序比较。
            const auto consider = [&](OpeningPairWinner& winner, double value, double quantity, double price) {
                if (std::isfinite(value) && better(stock, edge, value, winner))
                    winner = {edge, value, time, quantity, price};
            };
            const auto cancelled = terms[2];
            if (!(edge.cancelled_distance > quantity_limit)) {
                const auto value = (time_weight * power(cancelled, pair.quantity_weight)) * price_weight;
                const auto price = terms[5];
                consider(winners[cancel_first ? 0 : 1], value, cancelled, price);
                consider(winners[2], value, cancelled, price);
                consider(winners[3], value * urgency, cancelled, price);
                if (pairs) consider(pairs->retreat[edge.retreat], value, cancelled, price);
            }
            if (pairs) consider(pairs->chain[edge.retreat], link_weight * price_weight, terms[4], terms[5]);
            if (edge.residual_distance > quantity_limit) return;
            const auto residual = terms[3];
            const auto plain = time_weight * power(residual, pair.quantity_weight);
            if (!std::isfinite(plain)) return;
            if (pairs) consider(pairs->templates[edge.retreat], plain, residual, opening_missing);
            consider(winners[4], plain * price_weight, residual, terms[5]);
            const auto [same_level, displacement] = price_adjustments.get(std::abs(edge.directed), [&](double distance) {
                return std::array{std::exp(-distance / options.same_level_scale), saturation(distance, options.price_scale)};
            });
            consider(winners[5], plain * same_level, residual, opening_missing);
            consider(winners[6], plain * (edge.directed < 0.0 ? displacement : 0.0), residual, opening_missing);
            consider(winners[7], plain * (edge.directed > 0.0 ? displacement : 0.0), residual, opening_missing);
            consider(winners[8], plain, residual, opening_missing);
            if (cancel_first) {
                const auto [marketability, speed] = execution_features(edge.replacement);
                consider(winners[12], (plain * marketability) * speed, residual, opening_missing);
            }
        };
        OpeningCandidateCounts discarded;
        auto& counts = pairs ? pair_counts[block] : discarded;
        for (auto c = boundaries[block]; c < boundaries[block + 1]; ++c) {
            if constexpr (!std::is_void_v<ImpactWork>) impacts->reset(c);
            visit_candidate_window<true, true, true>(stock, pair, c, candidate_range(stock, pair, c), counts, score, order_axis);
            if constexpr (!std::is_void_v<ImpactWork>) impacts->attribute_serial();
        }
        flush();
    };
    {
        OpeningWorkerLease slots(idle_slots, limit - 1);
        if (initial_workers) initial_workers(slots.count());
        const auto peak = score_opening_blocks(boundaries.size() - 1, slots, limit, score_cancel_shards);
        if (workers) *workers = peak;
    }
    for (const auto& block : evidence_blocks) {
        for (const auto& [factor, winner] : block) {
            attribute(winner.candidate.retreat, winner.candidate.replacement, factor, winner.score);
            evidence(factor, winner);
        }
    }
    for (std::size_t cancel = 0; cancel < retained.size(); ++cancel)
        for (std::size_t factor = 0; factor < n; ++factor) {
            const auto& winner = retained[cancel][factor];
            if (std::isfinite(winner.value)) attribute(cancel, winner.replacement, factor, winner.value);
        }
    if (pairs) {
        for (const auto& counts : pair_counts) {
            pairs->counts.window += counts.window;
            pairs->counts.admitted += counts.admitted;
            pairs->counts.cancel_first += counts.cancel_first;
            pairs->counts.replacement_first += counts.replacement_first;
            pairs->counts.special_positive_gap_edges += counts.special_positive_gap_edges;
        }
        order_pair_winners(stock, pairs->chain);
        order_pair_winners(stock, pairs->templates);
        order_pair_winners(stock, pairs->retreat);
    }
    return summarize<n>(stock, output, pair.horizon_ns, sink);
}

OpeningFactorReduction<opening_repost_ids.size()> opening_repost_factors(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& options, const OpeningOrderScoreSink& sink, const OpeningPairEvidenceSink& evidence,
    OpeningWorkerSlots* idle_slots, Integer workspace_bytes, int* workers) {
    return score_opening_reposts(stock, options, sink, evidence, idle_slots, workspace_bytes, workers, nullptr);
}

OpeningFactorReduction<opening_repost_ids.size()> opening_repost_factors(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& options, const OpeningOrderScoreSink& sink, const OpeningPairEvidenceSink& evidence,
    OpeningWorkerSlots* idle_slots, Integer workspace_bytes, int* workers, const std::function<void(int)>& initial_workers) {
    return score_opening_reposts(stock, options, sink, evidence, idle_slots, workspace_bytes, workers, nullptr, initial_workers);
}

OpeningRepostPairWinners score_opening_reposts_and_pairs(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& options, const OpeningOrderScoreSink& scores,
    OpeningWorkerSlots* idle_slots, Integer workspace_bytes) {
    OpeningRepostPairWinners pairs{};
    score_opening_reposts(stock, options, scores, {}, idle_slots, workspace_bytes, nullptr, &pairs);
    return pairs;
}

namespace {

constexpr std::int32_t response_block = 32;

}  // namespace

class ResponseStrengthIndex {
public:
    explicit ResponseStrengthIndex(std::span<const double> scores)
        : scores_(scores), blocks_((scores.size() + response_block - 1) / response_block),
          masks_(scores.size()), positive_(blocks_), maxima_(blocks_ * std::bit_width(blocks_), -1) {
        for (std::uint32_t block = 0; block < blocks_; ++block) {
            const auto first = static_cast<std::int32_t>(block * response_block);
            const auto last = first + std::min(response_block, static_cast<std::int32_t>(scores.size()) - first);
            std::uint32_t mask = 0, positive = 0;
            // 每个前缀保留单调栈。等强度保留较晚位置，区间左端可直接清掉较早的位。
            for (auto i = first; i < last; ++i) {
                if (scores_[i] > 0.0) {
                    positive |= std::uint32_t{1} << (i - first);
                    while (mask) {
                        const auto top = std::bit_width(mask) - 1;
                        if (scores_[first + top] > scores_[i]) break;
                        mask ^= std::uint32_t{1} << top;
                    }
                    mask |= std::uint32_t{1} << (i - first);
                }
                masks_[i] = mask;
            }
            positive_[block] = positive;
            maxima_[block] = within_block(first, last);
        }
        const auto levels = static_cast<std::uint32_t>(std::bit_width(blocks_));
        for (std::uint32_t level = 1; level < levels; ++level) {
            const auto half = 1U << (level - 1);
            for (std::uint32_t begin = 0; begin + 2 * half <= blocks_; ++begin)
                maxima_[level * blocks_ + begin] = more(entry(level - 1, begin), entry(level - 1, begin + half));
        }
    }

    std::int32_t maximum(std::int32_t left, std::int32_t right) const {
        if (left == right) return -1;
        const auto first = static_cast<std::uint32_t>(left / response_block);
        const auto last = static_cast<std::uint32_t>((right - 1) / response_block);
        if (first == last) return within_block(left, right);
        const auto edges = more(within_block(left, (first + 1) * response_block),
            within_block(last * response_block, right));
        const auto blocks = last - first - 1;
        if (!blocks) return edges;
        const auto level = std::bit_width(blocks) - 1;
        return more(edges, more(entry(level, first + 1), entry(level, last - (1U << level))));
    }

    std::uint32_t positive_through(std::int32_t block_start, std::int32_t last) const {
        return positive_[block_start / response_block]
            & (~std::uint32_t{0} >> (response_block - (last - block_start)));
    }

private:
    std::int32_t more(std::int32_t a, std::int32_t b) const {
        if (a < 0) return b;
        if (b < 0) return a;
        return scores_[a] > scores_[b] || (scores_[a] == scores_[b] && a > b) ? a : b;
    }

    std::int32_t within_block(std::int32_t first, std::int32_t last) const {
        const auto offset = first % response_block;
        const auto mask = masks_[last - 1] & (~std::uint32_t{0} << offset);
        return mask ? first - offset + std::countr_zero(mask) : -1;
    }

    std::int32_t entry(std::uint32_t level, std::uint32_t block) const {
        return maxima_[level * blocks_ + block];
    }

    std::span<const double> scores_;
    std::uint32_t blocks_;
    std::vector<std::uint32_t> masks_;
    std::vector<std::uint32_t> positive_;
    std::vector<std::int32_t> maxima_;
};

class OpeningResponseIndex {
    struct Lane {
        std::vector<double> strengths;
        std::optional<ResponseStrengthIndex> maxima;
        double maximum{};
    };
    // 买卖两侧共有四条报价、两条价差和一条波动序列，只索引一次。
    static constexpr std::array sell_lanes{2, 3, 0, 1, 12, 13, 14, 7, 8, 15, 16, 11};
    static constexpr std::array sell_rules{4, 5, 6, 9, 10};
    std::array<Lane, 17> lanes_;

    const Lane& lane(std::size_t side, std::size_t rule) const {
        return lanes_[side == 0 ? rule : sell_lanes[rule]];
    }

public:
    std::vector<Integer> time, sequence;
    std::vector<std::array<Integer, 2>> trigger_ids;

    void reserve(std::size_t size) {
        time.reserve(size);
        sequence.reserve(size);
        trigger_ids.reserve(size);
        for (auto& lane : lanes_) lane.strengths.reserve(size);
    }

    void append(const OpeningImpact& impact) {
        const auto add = [&](std::size_t i, double strength) {
            auto& lane = lanes_[i];
            lane.strengths.push_back(strength);
            lane.maximum = std::max(lane.maximum, strength);
        };
        if (impact.response_side == Side::buy) {
            time.push_back(impact.timestamp);
            sequence.push_back(impact.sequence);
            // 单订单事件重复第一腿，缺失的第二腿不参与排除。
            trigger_ids.push_back({impact.trigger_first,
                impact.trigger_second > 0 ? impact.trigger_second : impact.trigger_first});
            for (std::size_t rule = 0; rule < sell_lanes.size(); ++rule) add(rule, impact.values[rule]);
        } else {
            for (auto rule : sell_rules) add(sell_lanes[rule], impact.values[rule]);
        }
    }

    void build_maxima() {
        if (time.size() <= response_block) return;
        for (auto& lane : lanes_)
            if (lane.maximum > 0.0) lane.maxima.emplace(lane.strengths);
    }

    const auto& strengths(std::size_t side, std::size_t rule) const { return lane(side, rule).strengths; }
    double maximum_strength(std::size_t side, std::size_t rule) const { return lane(side, rule).maximum; }
    const ResponseStrengthIndex& maxima(std::size_t side, std::size_t rule) const { return *lane(side, rule).maxima; }
};

std::shared_ptr<const OpeningResponseIndex> prepare_opening_response_index(
    const OpeningReplay& replay, const Window& window, const OpeningPrestate* shared) {
    auto index = std::make_shared<OpeningResponseIndex>();
    const auto owned = shared ? nullptr : prepare_opening_prestate(replay, window);
    const auto* prestate = shared ? shared : owned.get();
    const auto events = opening_event_states(*prestate).size();
    if (events > INT32_MAX) throw std::logic_error("opening response exceeds the 32-bit event axis");
    index->reserve(events ? events - 1 : 0);
    visit_opening_impacts(replay, window, [&](const OpeningImpact& impact) { index->append(impact); }, prestate);
    if (index->time.size() >= INT32_MAX || !std::is_sorted(index->time.begin(), index->time.end())
            || !std::is_sorted(index->sequence.begin(), index->sequence.end()))
        throw std::logic_error("opening response requires a monotone 32-bit event axis");
    index->build_maxima();
    return index;
}

namespace {

namespace query = algobench::response_pruning;
constexpr std::array profile_for_rule{0, 1, 1, 0, 2, 0, 1, 0, 1, 0, 1, 1};
constexpr std::array factor_for_rule{0, 0, 0, 0, 0, 1, 1, 2, 3, 4, 4, 5};
// Lexicographic response_kind order for equal shock scores.
constexpr std::array rule_precedence{3, 4, 6, 5, 7, 10, 11, 8, 9, 1, 2, 12};

void validate_response(const OpeningResponseOptions& options) {
    for (const auto value : {options.wall_scale, options.event_scale, options.marketability_scale,
            options.price_scale, options.quantity_reduction_scale, options.queue_improvement_scale, options.power})
        if (!(value > 0.0) || !std::isfinite(value)) throw std::invalid_argument("invalid opening response scale");
    if (options.lookback_ns <= 0 || options.lookback_ns > 300 * second || options.horizon_ns < 0
            || !(options.no_shock_score >= 0.0 && options.no_shock_score <= 1.0))
        throw std::invalid_argument("invalid opening response window or fallback");
}

struct ResponseProfiles {
    SaturationCache<256> price, quantity, queue;
};

class ImpactPairScorer {
public:
    OpeningPairWinner score(const OpeningCandidate& candidate, const OpeningPairOptions& pair) {
        const std::array input{candidate.seconds, candidate.events, candidate.best_distance};
        std::array<Entry*, input.size()> slots{};
        std::array<double, input.size()> exponent{};
        std::array<std::size_t, input.size()> missing{};
        std::size_t count = 0;
        for (std::size_t term = 0; term < input.size(); ++term) {
            const auto key = std::bit_cast<std::uint64_t>(input[term]);
            const auto hash = (key ^ (key >> 27)) * 0x9e3779b97f4a7c15ULL;
            auto& entry = cache_[term][hash >> 53];
            slots[term] = &entry;
            if (entry.key == key) continue;
            missing[count] = term;
            if (term == 0) exponent[count] = -power(input[term] / pair.wall_scale, pair.power);
            if (term == 1) exponent[count] = -power(input[term] / pair.event_scale, pair.power);
            if (term == 2) exponent[count] = -input[term] / pair.quantity_scale;
            ++count;
        }
        if (count) {
            phase_exp(std::span(exponent).first(count));
            for (std::size_t i = 0; i < count; ++i) {
                const auto term = missing[i];
                *slots[term] = {std::bit_cast<std::uint64_t>(input[term]), exponent[i]};
            }
        }
        const auto time = std::sqrt(slots[0]->value * slots[1]->value);
        const auto quantity = slots[2]->value;
        return {candidate, power(time, pair.time_weight) * power(quantity, pair.quantity_weight),
            time, quantity, opening_missing};
    }

private:
    struct Entry {
        std::uint64_t key = UINT64_MAX;
        double value{};
    };
    std::array<std::array<Entry, 2048>, 3> cache_{};
};

std::array<double, 3> response_profile(const OpeningCandidateStock& stock, const OpeningCandidate& candidate,
    const OpeningResponseOptions& options, ResponseProfiles& profiles) {
    const auto& cancel = stock.retreats[candidate.retreat];
    const auto& old = stock.orders[cancel.owner];
    const auto& next = stock.orders[candidate.replacement];
    const auto price = [&](double delta) {
        return delta <= 0.0 ? 0.0 : profiles.price.get(delta, [&](double value) {
            return saturation(value, options.price_scale);
        });
    };
    auto chase = price(candidate.directed);
    const auto reduction = static_cast<double>(std::max<Integer>(cancel.remaining - next.life->quantity, 0))
        / static_cast<double>(cancel.remaining);
    const auto shrink = reduction == 0.0 ? 0.0 : profiles.quantity.get(reduction, [&](double value) {
        return saturation(value, options.quantity_reduction_scale);
    });
    const bool displayed = next.order->has_add();
    const auto retreat = displayed ? std::max(price(-candidate.directed), shrink) : shrink;
    if (!displayed && options.active_priority_only) {
        const auto opponent = next.prestate->before.sides[1 - side_index(old.side)].levels[0].price;
        chase = opponent > 0 ? numpy_saturation(static_cast<int>(old.side) * static_cast<double>(opponent - old.life->price),
            tick * options.marketability_scale) : opening_missing;
    }
    const auto before = cancel.prestate->qty_ahead, after = next.prestate->qty_ahead;
    const auto queue = before > after && after >= 0
        ? profiles.queue.get(static_cast<double>(before - after) / static_cast<double>(before),
            [&](double value) { return saturation(value, options.queue_improvement_scale); }) : 0.0;
    return {chase, retreat, queue};
}

class ResponseWindow {
public:
    void reset(const OpeningResponseIndex& index, Integer start, Integer time, Integer sequence,
               const OpeningResponseOptions& options) {
        if (time == time_ && sequence == sequence_) return;
        time_ = time;
        sequence_ = sequence;
        const auto hash = static_cast<std::uint64_t>(sequence) * 0x9e3779b97f4a7c15ULL
            ^ static_cast<std::uint64_t>(time);
        auto& range = ranges_[hash >> 53];
        if (range.time != time || range.sequence != sequence) {
            const auto [first, last] = query::causal_window_v1(index.time.begin(), index.time.end(),
                std::max(start, time - options.lookback_ns), time, std::numeric_limits<Integer>::min(), sequence,
                [](Integer ts) { return ts; }, [&](const Integer& ts) { return index.sequence[&ts - index.time.data()]; });
            range = {time, sequence, static_cast<std::int32_t>(first - index.time.begin()),
                static_cast<std::int32_t>(last - index.time.begin())};
        }
        left = range.left;
        right = range.right;
        if (++generation_ == 0) {
            for (auto& entry : cache_) entry.key = 0;
            for (auto& lane : root_)
                for (auto& entry : lane) entry.generation = 0;
            ++generation_;
        }
    }

    std::int32_t maximum(const OpeningResponseIndex& index, std::size_t side, std::size_t rule) {
        auto& entry = root_[side][rule];
        if (entry.generation != generation_)
            entry = {generation_, index.maxima(side, rule).maximum(left, right)};
        return entry.position;
    }

    double decay(const OpeningResponseIndex& index, std::int32_t event, const OpeningResponseOptions& options) {
        auto& entry = cache_[static_cast<std::size_t>(event) % cache_.size()];
        const auto key = (std::uint64_t{generation_} << 32) | static_cast<std::uint32_t>(event);
        if (entry.key != key) {
            const auto wall_us = (time_ - index.time[event]) / 1000;
            const auto count = std::max<Integer>(sequence_ - index.sequence[event] - 1, 0);
            // Cache each scalar libm term on its own axis. Keep the frozen
            // conversion and product order, including subnormal results.
            const auto dt = axis_decay(wall_cache_, wall_us, options.wall_scale, options.power, [&] {
                return static_cast<double>(wall_us / 1'000'000) + static_cast<double>(wall_us % 1'000'000) / 1e6;
            });
            const auto de = axis_decay(event_cache_, count, options.event_scale, options.power,
                [&] { return static_cast<double>(count); });
            entry = {key, std::sqrt(dt * de)};
        }
        return entry.value;
    }

    std::int32_t left{}, right{};
    ResponseProfiles profiles;

private:
    struct Range {
        Integer time = std::numeric_limits<Integer>::min(), sequence{};
        std::int32_t left{}, right{};
    };
    struct Entry { std::uint64_t key{}; double value; };
    struct Root { std::uint32_t generation{}; std::int32_t position; };
    struct AxisEntry { Integer gap = std::numeric_limits<Integer>::min(); double value{}; };
    using AxisCache = std::array<AxisEntry, 2048>;
    template<class Convert>
    static double axis_decay(AxisCache& cache, Integer gap, double scale, double exponent, const Convert& convert) {
        auto& entry = cache[(static_cast<std::uint64_t>(gap) * 0x9e3779b97f4a7c15ULL) >> 53];
        if (entry.gap != gap) entry = {gap, std::exp(-std::pow(convert() / scale, exponent))};
        return entry.value;
    }
    std::array<Entry, 4096> cache_{};
    std::array<std::array<Root, 12>, 2> root_{};
    std::array<Range, 2048> ranges_{};
    AxisCache wall_cache_, event_cache_;
    Integer time_ = std::numeric_limits<Integer>::min(), sequence_ = std::numeric_limits<Integer>::min();
    std::uint32_t generation_{};
};

template<bool Unified>
auto score_responses(const OpeningCandidateStock& stock, const OpeningPairWinner& edge,
    const OpeningResponseIndex& index, const OpeningResponseOptions& options, ResponseWindow& window,
    std::span<const OpeningPairWinner> incumbents = {}) {
    std::array<OpeningResponseEvidence, opening_impact_response_ids.size()> responses{};
    double unified_response = options.no_shock_score;
    const auto output = [&] {
        if constexpr (Unified) return OpeningChainLink{edge, responses, unified_response};
        else return responses;
    };
    if constexpr (!Unified) {
        if (!(edge.score > 0.0)) return output();
    }
    const auto& cancel = stock.retreats[edge.candidate.retreat];
    const auto& old = stock.orders[cancel.owner];
    const auto& next = stock.orders[edge.candidate.replacement];
    if constexpr (!Unified) {
        // 价位、残余量和排队位置都没有改善时，三个响应权重均为零。
        if (edge.candidate.directed == 0.0 && next.order->has_add() && next.life->quantity >= cancel.remaining
                && !(cancel.prestate->qty_ahead > next.prestate->qty_ahead && next.prestate->qty_ahead >= 0)) {
            return output();
        }
    }
    const auto time = std::min(cancel.timestamp, next.life->submit_ts);
    const auto sequence = std::min(cancel.sequence, next.life->submit_seq);
    window.reset(index, stock.window.start, time, sequence, options);
    const auto left = window.left, right = window.right;
    if (left == right) return output();
    const auto action = response_profile(stock, edge.candidate, options, window.profiles);
    const auto side = side_index(old.side);
    const auto old_order = old.life->order_id, next_order = next.life->order_id;
    const auto decay = [&](auto i) { return window.decay(index, i, options); };
    std::array<query::ImpactChoiceV1, 6> best{};
    const std::array weights{std::clamp(edge.score * action[0], 0.0, 1.0),
        std::clamp(edge.score * action[1], 0.0, 1.0), std::clamp(edge.score * action[2], 0.0, 1.0)};
    const auto bind_rule = [&]<std::size_t Rule>() {
        constexpr auto rule = Rule;
        const auto weight = weights[profile_for_rule[rule]];
        if (!(weight > 0.0)) return;
        constexpr auto factor = factor_for_rule[rule];
        const auto floor = Unified ? (rule < 4 ? unified_response : 0.0)
            : std::max(incumbents[factor].score, best[factor].value);
        // 强度上界与最大可能衰减 1 仍达不到门槛时，跳过该规则的索引与衰减。
        // 等分保留，后续仍用原来的序号及规则优先级。
        const auto maximum = index.maximum_strength(side, rule);
        if (!(maximum > 0.0) || std::min(maximum * weight, 1.0) < floor) return;
        const auto& strength = index.strengths(side, rule);
        query::ImpactChoiceV1 hit;
        const auto product = [&](double amplitude, double time_weight) {
            return std::clamp(amplitude * time_weight * weight, 0.0, 1.0);
        };
        const auto score_at = [&](auto i) {
            const auto value = product(strength[i], decay(i));
            if (value >= floor) hit.consider(value, index.sequence[i], rule_precedence[rule]);
        };
        const auto can_win = [&](double upper, std::int32_t latest) {
            return upper >= floor && (upper > hit.value
                || (upper == hit.value && index.sequence[latest] > hit.sequence));
        };
        const auto eligible = [&](std::int32_t i) {
            const auto [first, second] = index.trigger_ids[i];
            return first != old_order && first != next_order && second != old_order && second != next_order;
        };
        const auto scan_point = [&](std::int32_t i) {
            if (can_win(product(strength[i], 1.0), i) && eligible(i)) score_at(i);
        };
        if (index.time.size() <= response_block) {
            for (auto i = right; i-- > left;)
                if (strength[i] > 0.0) scan_point(i);
        } else {
            const auto& maxima = index.maxima(side, rule);
            const auto scan = [&](std::int32_t begin, std::int32_t end) {
                while (begin < end) {
                    const auto block = (end - 1) / response_block * response_block;
                    auto positive = maxima.positive_through(block, end)
                        & (~std::uint32_t{0} << std::max(0, begin - block));
                    while (positive) {
                        const auto lane = std::bit_width(positive) - 1;
                        positive ^= std::uint32_t{1} << lane;
                        scan_point(block + lane);
                    }
                    end = block;
                }
            };
            std::array<std::pair<std::int32_t, std::int32_t>, 32> pending;
            std::size_t count = 0;
            auto begin = left, end = right;
            bool root = true;
            for (;;) {
                if (end - begin <= response_block) {
                    scan(begin, end);
                } else if (const auto max = root ? window.maximum(index, side, rule) : maxima.maximum(begin, end); max >= 0) {
                    // 未排除的最大强度只作上界，证据仍用原来的触发订单约束。
                    const auto upper = product(strength[max], decay(end - 1));
                    if (can_win(upper, end - 1)) {
                        auto first = begin;
                        if (eligible(max)) {
                            score_at(max);
                            // 最大强度已可用。更早的证据衰减更大，同分时序号也不会更晚。
                            first = max + 1;
                        }
                        if (first < end && can_win(upper, end - 1)) {
                            const auto middle = begin + (end - begin) / 2;
                            const auto aligned = middle / response_block * response_block;
                            const auto split = aligned > begin ? aligned : middle;
                            if (first < split) pending[count++] = {first, split};
                            begin = std::max(first, split);
                            root = false;
                            continue;
                        }
                    }
                }
                if (count == 0) break;
                const auto [first, last] = pending[--count];
                begin = first;
                end = last;
            }
        }
        if (hit.kind < 0) return;
        if constexpr (Unified) unified_response = std::max(unified_response, hit.value);
        if constexpr (rule >= 4) {
            best[factor].consider(hit.value, hit.sequence, hit.kind);
            if (best[factor].kind == hit.kind && best[factor].sequence == hit.sequence)
                responses[factor] = {hit.sequence, static_cast<std::int32_t>(rule), hit.value};
        }
    };
    constexpr std::size_t first_rule = Unified ? 0 : 4;
    [&]<std::size_t... Rules>(std::index_sequence<Rules...>) {
        (bind_rule.template operator()<first_rule + Rules>(), ...);
    }(std::make_index_sequence<profile_for_rule.size() - first_rule>{});
    return output();
}

constexpr auto impact_factor_count = opening_impact_response_ids.size();

struct ImpactSelection {
    std::array<OpeningPairWinner, impact_factor_count> winners{};
    std::array<OpeningResponseEvidence, impact_factor_count> hits{};
    double minimum = -1.0;

    void reset() {
        for (auto& winner : winners) winner.score = -1.0;
        minimum = -1.0;
    }
};

void select_impact(const OpeningCandidateStock& stock, const OpeningResponseIndex& index,
    const OpeningResponseOptions& options, const OpeningPairWinner& quality, ResponseWindow& window,
    ImpactSelection& selection) {
    // 每个冲击分数都由链接质量乘以 [0, 1] 内的数得到。
    if (selection.minimum > quality.score) return;
    const auto responses = score_responses<false>(stock, quality, index, options, window, selection.winners);
    bool minimum_changed = false;
    for (std::size_t j = 0; j < selection.winners.size(); ++j) {
        auto& winner = selection.winners[j];
        const auto value = responses[j].score;
        if (better(stock, quality.candidate, value, winner)) {
            minimum_changed |= winner.score == selection.minimum && value > selection.minimum;
            winner = {quality.candidate, value, quality.time, quality.quantity, quality.price};
            selection.hits[j] = responses[j];
        }
    }
    if (minimum_changed)
        selection.minimum = std::min_element(selection.winners.begin(), selection.winners.end(),
            [](const auto& a, const auto& b) { return a.score < b.score; })->score;
}

using ImpactScores = std::vector<std::array<AttributedScore, impact_factor_count>>;

void attribute_impacts(const OpeningCandidateStock& stock, const ImpactSelection& selection,
    ImpactScores& output, const OpeningImpactEvidenceSink& evidence) {
    for (std::size_t j = 0; j < selection.winners.size(); ++j) {
        const auto& winner = selection.winners[j];
        if (winner.score < 0.0) continue;
        const auto& cancel = stock.retreats[winner.candidate.retreat];
        const auto& order = *stock.orders[winner.candidate.replacement].life;
        const auto time = std::min(cancel.timestamp, order.submit_ts);
        output[cancel.owner][j].consider(winner.score, time);
        output[winner.candidate.replacement][j].consider(winner.score, time);
        if (evidence) evidence(j, winner, selection.hits[j]);
    }
}

class RepostImpactWork {
public:
    static constexpr auto retreat_bytes = sizeof(ImpactSelection);
    static constexpr auto worker_bytes = sizeof(ResponseWindow);

    RepostImpactWork(const OpeningCandidateStock& stock, const OpeningResponseIndex& index,
        const OpeningResponseOptions& options)
        : stock_(stock), index_(index), options_(options), output_(stock.orders.size()) {}

    void prepare(int workers) {
        if (workers == 1) return;
        by_retreat_.resize(stock_.retreats.size());
        windows_.resize(workers);
    }

    void reset(std::size_t retreat) { selection(retreat).reset(); }

    void consider(int worker, const OpeningCandidate& candidate, double time, double quantity, double score) {
        auto* window = &window_;
        if (!windows_.empty()) {
            auto& scratch = windows_[worker];
            if (!scratch) scratch = std::make_unique<ResponseWindow>();
            window = scratch.get();
        }
        select_impact(stock_, index_, options_, {candidate, score, time, quantity, opening_missing},
            *window, selection(candidate.retreat));
    }

    void attribute_serial() {
        if (by_retreat_.empty()) attribute_impacts(stock_, selection_, output_, {});
    }

    void finish(const OpeningOrderScoreSink& sink) {
        for (const auto& selected : by_retreat_) attribute_impacts(stock_, selected, output_, {});
        summarize<impact_factor_count>(stock_, output_, options_.horizon_ns, sink);
    }

private:
    ImpactSelection& selection(std::size_t retreat) {
        return by_retreat_.empty() ? selection_ : by_retreat_[retreat];
    }

    const OpeningCandidateStock& stock_;
    const OpeningResponseIndex& index_;
    const OpeningResponseOptions& options_;
    ImpactScores output_;
    ResponseWindow window_;
    ImpactSelection selection_;
    std::vector<ImpactSelection> by_retreat_;
    std::vector<std::unique_ptr<ResponseWindow>> windows_;
};

}  // namespace

OpeningRepostPairWinners score_opening_reposts_and_impacts(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& repost, const OpeningResponseIndex& index, const OpeningResponseOptions& options,
    const OpeningOrderScoreSink& repost_sink, const OpeningOrderScoreSink& impact_sink,
    OpeningWorkerSlots* idle_slots, Integer workspace_bytes) {
    validate_response(options);
    RepostImpactWork impacts(stock, index, options);
    OpeningRepostPairWinners pairs{};
    score_opening_reposts(stock, repost, repost_sink, {}, idle_slots, workspace_bytes, nullptr, &pairs, {}, &impacts);
    impacts.finish(impact_sink);
    return pairs;
}

std::vector<OpeningChainLink> complete_opening_chain_links(const OpeningCandidateStock& stock,
    std::span<const OpeningPairWinner> winners, const OpeningResponseIndex& index, const OpeningResponseOptions& options) {
    validate_response(options);
    std::vector<OpeningChainLink> links;
    links.reserve(winners.size());
    ResponseWindow window;
    for (const auto& winner : winners) links.push_back(score_responses<true>(stock, winner, index, options, window));
    return links;
}

OpeningFactorReduction<opening_impact_response_ids.size()> opening_impact_responses(const OpeningCandidateStock& stock,
    const OpeningPairOptions& pair, const OpeningResponseIndex& index, const OpeningResponseOptions& options,
    const OpeningOrderScoreSink& sink, const OpeningImpactEvidenceSink& evidence) {
    return opening_impact_responses(stock, pair, index, options, sink, evidence, nullptr, 0);
}

OpeningFactorReduction<opening_impact_response_ids.size()> opening_impact_responses(const OpeningCandidateStock& stock,
    const OpeningPairOptions& pair, const OpeningResponseIndex& index, const OpeningResponseOptions& options,
    const OpeningOrderScoreSink& sink, const OpeningImpactEvidenceSink& evidence,
    OpeningWorkerSlots* idle_slots, Integer workspace_bytes, int* workers) {
    validate_response(options);
    validate(pair);
    ImpactScores output(stock.orders.size());
    const auto attribute = [&](const ImpactSelection& selected) { attribute_impacts(stock, selected, output, evidence); };
    struct Scratch { ResponseWindow window; ImpactPairScorer pairs; };
    using CandidateRange = std::span<const std::size_t>;
    const auto order_axis = pair_scan_orders(stock);
    const auto score_retreat = [&](std::size_t retreat, CandidateRange range, Scratch& scratch, ImpactSelection& selected) {
        selected.reset();
        OpeningCandidateCounts ignored;
        visit_candidate_window<false, true, true>(stock, pair, retreat, range, ignored, [&](const auto& candidate) {
            const auto quality = scratch.pairs.score(candidate, pair);
            select_impact(stock, index, options, quality, scratch.window, selected);
        }, order_axis);
    };
    const auto retreats = stock.retreats.size();
    const auto buffered = retreats * (sizeof(ImpactSelection) + sizeof(CandidateRange) + sizeof(std::uint64_t));
    const auto bytes = std::max<Integer>(workspace_bytes, 0);
    int limit = 1;
    std::vector<std::size_t> boundaries{0};
    std::vector<CandidateRange> ranges;
    std::vector<std::uint64_t> cumulative;
    if (idle_slots && retreats >= 16 && buffered < static_cast<std::uint64_t>(bytes)) {
        const auto workers_fit = (bytes - buffered) / sizeof(Scratch);
        ranges.reserve(retreats);
        cumulative.resize(retreats + 1);
        for (std::size_t i = 0; i < retreats; ++i) {
            ranges.push_back(candidate_range(stock, pair, i));
            cumulative[i + 1] = cumulative[i] + ranges.back().size();
        }
        if (workers_fit >= 2 && cumulative.back() >= 16'384) {
            limit = std::min<std::size_t>(16, workers_fit);
            const auto target = (cumulative.back() - 1) / (4 * limit) + 1;
            for (std::size_t i = 1; i < retreats; ++i)
                if (cumulative[i] - cumulative[boundaries.back()] >= target) boundaries.push_back(i);
        }
    }
    if (boundaries.size() == 1) {
        Scratch scratch;
        ImpactSelection selected;
        for (std::size_t i = 0; i < retreats; ++i) {
            score_retreat(i, ranges.empty() ? candidate_range(stock, pair, i) : ranges[i], scratch, selected);
            attribute(selected);
        }
        if (workers) *workers = 1;
    } else {
        boundaries.push_back(retreats);
        const auto blocks = boundaries.size() - 1;
        limit = std::min<std::size_t>(limit, blocks);
        std::vector<ImpactSelection> selected(retreats);
        std::vector<std::unique_ptr<Scratch>> scratch(limit);
        const auto dispatch = opening_cpp::largest_blocks_first(blocks, [&](std::size_t block) {
            return cumulative[boundaries[block + 1]] - cumulative[boundaries[block]];
        });
        OpeningWorkerLease slots(idle_slots, limit - 1);
        const auto used = score_opening_blocks(blocks, slots, limit, [&](int worker, std::size_t job) {
            auto& local = scratch[worker];
            if (!local) local = std::make_unique<Scratch>();
            const auto block = dispatch[job];
            for (auto i = boundaries[block]; i < boundaries[block + 1]; ++i) score_retreat(i, ranges[i], *local, selected[i]);
        });
        if (workers) *workers = used;
        for (const auto& row : selected) attribute(row);
    }
    return summarize<impact_factor_count>(stock, output, options.horizon_ns, sink);
}

#ifdef SSE340_STAGE2C
namespace {

namespace sweep = algobench::bbo_sweep;
constexpr OpeningMatchOptions bbo_pair{OpeningPairSequence::both, OpeningPairQuantity::residual,
    /*price=*/false, /*displayed_only=*/false, /*quantity_screen=*/true};

struct BboQuoteAxis {
    std::vector<std::size_t> moves;
    std::vector<Integer> times, sequences;
    std::vector<double> strengths;
    std::vector<Integer> bids, asks;
    std::vector<std::uint8_t> retreat_mask;
    bool ordered_sequence;
};

struct BboAction {
    Integer time, sequence, old_id;
    auto key() const { return std::tuple(time, sequence, old_id); }
};

BboAction bbo_action(const OpeningCandidateStock& stock, std::size_t c, std::size_t replacement) {
    const auto& old = stock.retreats[c];
    const auto& next = *stock.orders[replacement].life;
    return {std::min(old.timestamp, next.submit_ts), std::min(old.sequence, next.submit_seq),
        stock.orders[old.owner].life->order_id};
}

struct BboOldOrder {
    Integer price, time, sequence, terminal_time, terminal_sequence;
    bool buy;
    bool covers(const OpeningBboMove& move, Integer action_sequence) const {
        return time < move.timestamp && move.timestamp <= terminal_time
            && sequence < move.sequence && move.sequence < action_sequence && move.sequence <= terminal_sequence
            && (buy ? price < move.ask : price > move.bid);
    }
};

BboOldOrder bbo_old_order(const OpeningCandidateStock& stock, std::size_t c) {
    const auto& order = stock.orders[stock.retreats[c].owner];
    const auto& life = *order.life;
    return {life.price, life.submit_ts, life.submit_seq, life.terminal_ts,
        life.terminal_pos == absent ? INT64_MAX : stock.events[life.terminal_pos].event.seq, order.side == Side::buy};
}

sweep::QuoteWindow clip_bbo_window(const BboQuoteAxis& axis, sweep::QuoteWindow window,
    const BboOldOrder& old, Integer action_sequence) {
    const auto [first, last] = opening_cpp::OpeningBboWindow::clip_times(axis.times, window, old.time, old.terminal_time);
    if (!axis.ordered_sequence) return {first, last};
    // On the actual time slice, old's birth is exclusive and terminal is inclusive.
    // A mapped sequence equal to the reacting action cannot explain that action.
    const auto begin = std::upper_bound(axis.sequences.begin() + first,
        axis.sequences.begin() + last, old.sequence);
    const auto end = std::partition_point(begin, axis.sequences.begin() + last,
        [&](Integer sequence) { return sequence < action_sequence && sequence <= old.terminal_sequence; });
    return {std::size_t(begin - axis.sequences.begin()), std::size_t(end - axis.sequences.begin())};
}

class OpeningBboWindow {
    struct QuoteBlock {
        sweep::AmplitudeBounds bounds;
        std::size_t tile, begin, end;
    };
    struct WeightedQuote { std::size_t rank, kind; };
    struct CachedAction {
        BboAction action{};
        bool valid{};
        std::vector<WeightedQuote> quotes;
        std::vector<double> weights;
        std::vector<QuoteBlock> blocks;
    };

public:
    OpeningBboWindow(const BboQuoteAxis& axis, std::span<const OpeningBboMove> moves,
        const OpeningPairOptions& pair, std::size_t action_slots)
        : axis_(axis), moves_(moves), pair_(pair), cache_(action_slots) {}

    std::size_t quote_count() const { return axis_.moves.size(); }

    template<class LowerBound, class Emit>
    void consume(sweep::QuoteWindow time_window, const BboOldOrder& old, const BboAction& action,
        const std::array<double, 2>& amplitude, double penalty, const LowerBound& lower, const Emit& emit,
        OpeningBboDiagnostics* diagnostics) {
        consume_weighted(time_window, old, action, amplitude, penalty, lower,
            [&](auto rank, auto, auto, double score) { emit(rank, score); }, diagnostics);
    }

    template<class LowerBound, class Emit>
    void consume_weighted(sweep::QuoteWindow time_window, const BboOldOrder& old, const BboAction& action,
        const std::array<double, 2>& amplitude, double penalty, const LowerBound& lower, const Emit& emit,
        OpeningBboDiagnostics* diagnostics) {
        const auto maximum = std::max(amplitude[0], amplitude[1]);
        if (!(maximum > penalty)) return;
        const auto window = clip_bbo_window(axis_, time_window, old, action.sequence);
        if (window.first == window.last) return;
        // The clipped quote slice is a superset even for nonmonotone sequences.
        // Strength and both decays are at most one, so strict defeat is safe.
        const auto width = static_cast<Integer>(window.last - window.first);
        if (diagnostics) diagnostics->quote_positions += width;
        if (opening_cpp::OpeningBboWindow::covered(window, amplitude, lower)) {
            if (diagnostics) diagnostics->covered_positions += width;
            return;
        }
        const auto key = static_cast<std::uint64_t>(action.sequence) * 0x9e3779b97f4a7c15ULL
            ^ static_cast<std::uint64_t>(action.old_id) * 0xbf58476d1ce4e5b9ULL
            ^ static_cast<std::uint64_t>(action.time);
        auto& cached = cache_[(key ^ (key >> 32)) % cache_.size()];
        if (!cached.valid || action.key() != cached.action.key()) prepare(cached, window, old, action);
        for (const auto& block : cached.blocks) {
            const auto* incumbent = lower(block.tile);
            std::array<bool, 2> viable{};
            for (std::size_t kind = 0; kind < viable.size(); ++kind) {
                const auto upper = opening_cpp::OpeningBboWindow::upper_bound(block.bounds, amplitude, kind);
                const bool defeated = incumbent && incumbent->defeats(block.bounds.positions[kind], upper);
                viable[kind] = upper > penalty && !defeated;
                if (diagnostics && upper > penalty && defeated)
                    diagnostics->dominated_products += std::popcount(block.bounds.positions[kind]);
            }
            if (!viable[0] && !viable[1]) continue;
            for (auto i = block.begin; i < block.end; ++i) {
                const auto [rank, kind] = cached.quotes[i];
                if (!viable[kind]) continue;
                if (diagnostics) ++diagnostics->products;
                const auto score = cached.weights[i] * amplitude[kind];
                if (score > penalty) emit(rank, kind, cached.weights[i], score);
            }
        }
    }

private:
    void prepare(CachedAction& cache, sweep::QuoteWindow window, const BboOldOrder& old, const BboAction& action) {
        cache.action = action;
        cache.valid = true;
        auto& quotes = cache.quotes;
        auto& weights = cache.weights;
        auto& blocks = cache.blocks;
        quotes.clear();
        weights.clear();
        blocks.clear();
        for (auto rank = window.first; rank < window.last; ++rank) {
            const auto& move = moves_[axis_.moves[rank]];
            // clip_bbo_window 已完成单调轴上的时间和序号检查。
            if (axis_.ordered_sequence ? (old.buy ? old.price >= move.ask : old.price <= move.bid)
                                       : !old.covers(move, action.sequence)) continue;
            const auto chase = old.buy ? move.delta > 0 : move.delta < 0;
            quotes.push_back({rank, chase ? 0u : 1u});
            weights.push_back(opening_cpp::OpeningBboWindow::decay_argument(action.time - move.timestamp,
                action.sequence - move.sequence - 1, pair_.wall_scale, pair_.event_scale, pair_.power, power));
        }
        phase_exp(weights);
        for (std::size_t i = 0; i < quotes.size(); ++i) {
            const auto [rank, kind] = quotes[i];
            const auto tile = rank / sweep::tile_width;
            weights[i] *= axis_.strengths[rank];
            if (blocks.empty() || blocks.back().tile != tile) blocks.push_back({{}, tile, i, i});
            auto& block = blocks.back();
            block.bounds.add(rank % sweep::tile_width, kind, weights[i]);
            block.end = i + 1;
        }
    }

    const BboQuoteAxis& axis_;
    std::span<const OpeningBboMove> moves_;
    const OpeningPairOptions& pair_;
    std::vector<CachedAction> cache_;
};

struct BboAmplitudeCache {
    SaturationCache<64> chase, price;
    SaturationCache<1024> quantity;
};

std::array<double, 2> bbo_amplitudes(const OpeningCandidateStock& stock, const OpeningCandidate& row,
    const OpeningBboOptions& options, BboAmplitudeCache& cache) {
    const auto& cancel = stock.retreats[row.retreat];
    const auto& next = stock.orders[row.replacement];
    const auto& old = stock.orders[cancel.owner];
    auto chase = cache.chase.get(std::max(row.directed, 0.0), [&](double input) {
        auto value = -input / options.chase_price_scale;
        opening_cpp::opening_math::numpy_expm1({&value, 1});
        return -value;
    });
    const auto reduction = static_cast<double>(std::max<Integer>(cancel.remaining - next.life->quantity, 0))
        / static_cast<double>(cancel.remaining);
    double retreat;
    if (next.order->has_add()) {
        retreat = std::max(cache.price.get(std::max(-row.directed, 0.0),
            [&](double input) { return saturation(input, options.chase_price_scale); }),
            cache.quantity.get(reduction, [&](double input) { return saturation(input, options.retreat_quantity_scale); }));
    } else {
        retreat = cache.quantity.get(reduction, [&](double input) { return saturation(input, options.retreat_quantity_scale); });
        if (options.active_pure) {
            const auto opponent = next.prestate->before.sides[1 - side_index(old.side)].levels[0].price;
            chase = opponent > 0 ? numpy_saturation(static_cast<int>(old.side) * static_cast<double>(opponent - old.life->price),
                tick * options.pair.marketability_scale) : 0.0;
        }
    }
    if (!(chase > 0.0 || retreat > 0.0)) return {};
    const auto score = score_pair(stock, row, options.pair, bbo_pair).score;
    return {std::clamp(score * chase, 0.0, 1.0), std::clamp(score * retreat, 0.0, 1.0)};
}

struct BboEdge { std::int32_t quote, retreat, replacement; double score; };

class BboGraphBudget {
public:
    BboGraphBudget(OpeningGraphBudget& local, OpeningBboMemoryGate* gate) : local_(local), gate_(gate) {}

    class Reservation {
    public:
        explicit Reservation(BboGraphBudget& budget, Integer bytes = 0)
            : shared_{budget.gate_}, local_(budget.local_) {
            if (bytes) grow(bytes);
        }

        void grow(Integer bytes) {
            if (shared_.gate) shared_.gate->acquire(bytes);
            try {
                local_.grow(bytes);
            } catch (...) {
                if (shared_.gate) shared_.gate->release(bytes);
                throw;
            }
            shared_.bytes += bytes;
        }

    private:
        struct SharedReservation {
            OpeningBboMemoryGate* gate;
            Integer bytes{};
            ~SharedReservation() { if (gate && bytes) gate->release(bytes); }
        } shared_;
        OpeningGraphBudget::Reservation local_;
    };

    Integer capacity() const { return local_.capacity(); }
    Integer available() const {
        const auto local = local_.available();
        return gate_ ? std::min(local, gate_->available()) : local;
    }
    bool constrained() const { return gate_ && gate_->available() < local_.available(); }

private:
    OpeningGraphBudget& local_;
    OpeningBboMemoryGate* gate_;
};

struct BboRetreatWindow {
    std::size_t retreat, first, last, lane_rank;
    sweep::QuoteWindow lifetime{};
};

struct BboActionWindows {
    std::vector<sweep::QuoteWindow> submits, cancels;
    std::vector<std::size_t> submit_cut, cancel_cut;
    std::size_t maximum{};
};

class BboReplacementWeights {
public:
    void prepare(const BboQuoteAxis& axis, const OpeningPairOptions& pair,
        sweep::QuoteWindow window, const BboAction& action, bool buy, const BboOldOrder* old) {
        first = window.first;
        values.resize(window.last - first);
        const auto tiles = (values.size() + sweep::tile_width - 1) / sweep::tile_width;
        retreat.assign(tiles, 0);
        maximum.assign(tiles, {});
        prices.assign(old ? 0 : tiles, buy ? INT64_MAX : INT64_MIN);
        maximum_by_kind = {};
        const auto& opposing = buy ? axis.asks : axis.bids;
        const auto mask = buy ? 1U : 2U;
        for (std::size_t i = 0; i < values.size(); ++i) {
            const auto rank = first + i;
            const auto eligible = !old || (buy ? old->price < opposing[rank] : old->price > opposing[rank]);
            // 有单据的窗口已经按生命周期和动作序号裁过，只剩对手价检查。
            values[i] = eligible
                ? opening_cpp::OpeningBboWindow::decay_argument(action.time - axis.times[rank],
                    action.sequence - axis.sequences[rank] - 1, pair.wall_scale, pair.event_scale, pair.power, power)
                : -std::numeric_limits<double>::infinity();
        }
        phase_exp(values);
        for (std::size_t tile = 0; tile < tiles; ++tile) {
            const auto begin = tile * sweep::tile_width;
            const auto count = std::min(sweep::tile_width, values.size() - begin);
            std::array<double, 2> peak{};
            std::uint32_t kinds = 0;
            auto price = buy ? INT64_MAX : INT64_MIN;
            for (std::size_t i = 0; i < count; ++i) {
                const auto rank = first + begin + i;
                const auto kind = static_cast<unsigned>((axis.retreat_mask[rank] & mask) != 0);
                auto& value = values[begin + i];
                value *= axis.strengths[rank];
                kinds |= kind << i;
                peak[kind] = std::max(peak[kind], value);
                if (!old) price = buy ? std::min(price, opposing[rank]) : std::max(price, opposing[rank]);
            }
            retreat[tile] = kinds;
            maximum[tile] = peak;
            if (!old) prices[tile] = price;
            for (std::size_t kind = 0; kind < peak.size(); ++kind)
                maximum_by_kind[kind] = std::max(maximum_by_kind[kind], peak[kind]);
        }
    }

    std::size_t first{};
    std::vector<double> values;
    std::vector<std::uint32_t> retreat;
    std::vector<std::array<double, 2>> maximum;
    std::vector<Integer> prices;
    std::array<double, 2> maximum_by_kind{};
};

class BboCancelWeightCache {
    struct Entry {
        std::once_flag initialize;
        std::atomic_bool ready{false};
        BboReplacementWeights weights;
    };

public:
    static Integer workspace(std::size_t cancels, std::size_t quote_width) {
        return static_cast<Integer>(cancels) * (sizeof(Entry) + 24 * static_cast<Integer>(quote_width));
    }

    explicit BboCancelWeightCache(std::size_t cancels) : entries_(std::make_unique<Entry[]>(cancels)) {}

    template<class Prepare>
    const BboReplacementWeights& get(std::size_t cancel, const Prepare& prepare) {
        auto& entry = entries_[cancel];
        if (!entry.ready.load(std::memory_order_acquire)) {
            std::call_once(entry.initialize, [&] {
                prepare(entry.weights);
                entry.ready.store(true, std::memory_order_release);
            });
        }
        return entry.weights;
    }

private:
    std::unique_ptr<Entry[]> entries_;
};

struct BboReplacementCandidate {
    std::size_t retreat, last_replacement, lane_rank;
    sweep::QuoteWindow quotes;
    std::array<double, 2> amplitude;
};

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
[[gnu::target("avx2")]]
std::uint32_t compare_bbo_products(const double* weights, const double* previous, std::uint32_t kinds, std::size_t count,
    const std::array<double, 2>& amplitude, double* scores) {
    const auto bits = _mm256_set_epi64x(8, 4, 2, 1);
    const auto chase = _mm256_set1_pd(amplitude[0]), retreat = _mm256_set1_pd(amplitude[1]);
    std::uint32_t viable = 0;
    for (std::size_t offset = 0; offset < count; offset += 4) {
        const auto selected = _mm256_and_si256(_mm256_set1_epi64x(kinds >> offset), bits);
        const auto retreat_mask = _mm256_castsi256_pd(_mm256_cmpeq_epi64(selected, bits));
        const auto scale = _mm256_blendv_pd(chase, retreat, retreat_mask);
        const auto values = _mm256_mul_pd(_mm256_loadu_pd(weights + offset), scale);
        _mm256_storeu_pd(scores + offset, values);
        const auto mask = _mm256_movemask_pd(_mm256_cmp_pd(values, _mm256_loadu_pd(previous + offset), _CMP_GE_OQ));
        viable |= static_cast<std::uint32_t>(mask) << offset;
    }
    return viable;
}
#endif

bool collect_bbo_replacement_shard(const OpeningCandidateStock& stock, const OpeningBboOptions& options,
    const BboQuoteAxis& axis, std::span<const OpeningBboMove> moves, std::span<const std::size_t> replacements,
    std::span<const BboRetreatWindow> candidates, const BboActionWindows& windows, std::size_t begin,
    std::size_t end, std::size_t quote_width, std::size_t cache_slots, BboCancelWeightCache* cancel_weights,
    BboGraphBudget& budget, std::vector<BboEdge>& edges,
    BboGraphBudget::Reservation& retained, OpeningBboDiagnostics* diagnostics, Integer reserved_edge_bytes) {
    struct EarlyWeights {
        std::size_t retreat = SIZE_MAX;
        std::size_t last_replacement{};
        BboReplacementWeights weights;
    };
    BboGraphBudget::Reservation scratch(budget);
    try {
        scratch.grow(static_cast<Integer>(candidates.size())
            * (4 * sizeof(std::size_t) + sizeof(BboReplacementCandidate))
            + static_cast<Integer>((cancel_weights ? 0 : cache_slots) + 2)
                * (sizeof(EarlyWeights) + 24 * static_cast<Integer>(quote_width))
            + 2 * sweep::ReplacementWinnersV1::bytes_per_quote * quote_width + sizeof(BboAmplitudeCache));
    } catch (const OpeningBudgetExceeded&) {
        return false;
    }
    std::vector<std::size_t> starts(candidates.size()), ends(candidates.size()), positions(candidates.size()), active;
    std::iota(starts.begin(), starts.end(), 0);
    std::iota(ends.begin(), ends.end(), 0);
    std::sort(starts.begin(), starts.end(), [&](auto a, auto b) { return candidates[a].first < candidates[b].first; });
    std::sort(ends.begin(), ends.end(), [&](auto a, auto b) { return candidates[a].last < candidates[b].last; });
    active.reserve(candidates.size());
    std::vector<BboReplacementCandidate> admitted;
    // A scheduling block can contain arbitrarily many window pairs. Only one
    // replacement's cancels are buffered, and that workspace is reused per rank.
    admitted.reserve(candidates.size());
    std::vector<EarlyWeights> early(cancel_weights ? 0 : cache_slots);
    BboAmplitudeCache amplitudes;
    BboReplacementWeights at_submit, mixed_clock;
    sweep::ReplacementWinnersV1 winners;
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
    const bool avx2 = __builtin_cpu_supports("avx2");
#endif
    OpeningCandidateCounts discarded;
    std::size_t start = 0, finish = 0;
    for (auto rank = begin; rank < end; ++rank) {
        while (finish < ends.size() && candidates[ends[finish]].last <= rank) {
            const auto position = positions[ends[finish++]];
            positions[active.back()] = position;
            active[position] = active.back();
            active.pop_back();
        }
        while (start < starts.size() && candidates[starts[start]].first <= rank) {
            const auto index = starts[start++];
            positions[index] = active.size();
            active.push_back(index);
        }
        if (active.empty()) continue;
        const auto next = replacements[rank];
        const auto& life = *stock.orders[next].life;
        const auto raw_window = [&](std::size_t c, const BboAction& action) {
            return action.time == stock.retreats[c].timestamp ? windows.cancels[c] : windows.submits[next];
        };
        const auto action_key = [&](std::int32_t c) {
            const auto action = bbo_action(stock, c, next);
            return sweep::ReplacementActionKey{action.time, action.sequence, action.old_id, c};
        };
        sweep::QuoteWindow support{axis.moves.size(), 0};
        std::size_t seed = 0;
        double largest = options.penalty;
        admitted.clear();
        for (const auto index : active) {
            const auto& candidate = candidates[index];
            const auto c = candidate.retreat;
            const auto action = bbo_action(stock, c, next);
            const auto raw = raw_window(c, action);
            const sweep::QuoteWindow quotes{std::max(raw.first, candidate.lifetime.first),
                std::min({raw.last, candidate.lifetime.last, windows.cancel_cut[c], windows.submit_cut[next]})};
            if (quotes.first >= quotes.last) continue;
            visit_candidate_window<false>(stock, options.pair, c, replacements.subspan(rank, 1), discarded,
                [&](const OpeningCandidate& row) {
                    const auto amplitude = bbo_amplitudes(stock, row, options, amplitudes);
                    const auto top = std::max(amplitude[0], amplitude[1]);
                    if (!(top > options.penalty)) return;
                    if (top > largest) {
                        largest = top;
                        seed = admitted.size();
                    }
                    admitted.push_back({c, candidate.last, candidate.lane_rank, quotes, amplitude});
                    support.first = std::min(support.first, quotes.first);
                    support.last = std::max(support.last, quotes.last);
                });
        }
        if (admitted.empty()) continue;
        winners.reset(support.last - support.first, options.penalty);
        bool submit_prepared = false;
        struct SubmitWitness {
            sweep::QuoteWindow quotes;
            std::array<double, 2> amplitude;
            Integer price;
            sweep::ReplacementActionKey action;
        };
        std::optional<SubmitWitness> submit_witness;
        const auto consume = [&](const BboReplacementCandidate& row) {
            const auto [first, last] = row.quotes;
            const auto& amplitude = row.amplitude;
            if (diagnostics) diagnostics->quote_positions += last - first;
            if (winners.defeats(first - support.first, last - support.first, std::max(amplitude[0], amplitude[1]))) {
                if (diagnostics) diagnostics->covered_positions += last - first;
                return;
            }
            const auto action = bbo_action(stock, row.retreat, next);
            const auto key = sweep::ReplacementActionKey{action.time, action.sequence, action.old_id,
                static_cast<std::int32_t>(row.retreat)};
            const auto old = bbo_old_order(stock, row.retreat);
            const auto& cancel = stock.retreats[row.retreat];
            const auto window = raw_window(row.retreat, action);
            const auto defeated = [&](const std::array<double, 2>& maximum, std::size_t left, std::size_t right) {
                const auto upper = std::max(maximum[0] * amplitude[0], maximum[1] * amplitude[1]);
                if (!winners.defeats(left - support.first, right - support.first, upper)) return false;
                if (diagnostics) diagnostics->covered_positions += right - left;
                return true;
            };
            const auto apply = [&](const BboReplacementWeights& weights, std::size_t left, std::size_t right) {
                if (diagnostics) diagnostics->products += right - left;
                while (left < right) {
                    const auto tile = (left - weights.first) / sweep::tile_width;
                    const auto origin = weights.first + tile * sweep::tile_width;
                    const auto end = std::min(right, origin + sweep::tile_width);
                    if (defeated(weights.maximum[tile], left, end)) {
                        left = end;
                        continue;
                    }
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
                    if (avx2 && left + 4 <= end) {
                        const auto kinds = weights.retreat[tile] >> (left - origin);
                        const auto count = (end - left) / 4 * 4;
                        std::array<double, sweep::tile_width> scores;
                        const auto prior = winners.scores().data() + (left - support.first);
                        auto viable = compare_bbo_products(weights.values.data() + (left - weights.first),
                            prior, kinds, count, amplitude, scores.data());
                        for (; viable; viable &= viable - 1) {
                            const auto lane = std::countr_zero(viable);
                            winners.consider(left - support.first + lane, scores[lane], key, action_key);
                        }
                        left += count;
                    }
#endif
                    for (; left < end; ++left) {
                        const auto position = left - weights.first;
                        const auto kind = (weights.retreat[tile] >> (position % sweep::tile_width)) & 1U;
                        winners.consider(left - support.first, weights.values[position] * amplitude[kind], key, action_key);
                    }
                }
            };
            if (action.time != life.submit_ts || action.sequence != life.submit_seq) {
                const auto* weights = &mixed_clock;
                if (action.time == cancel.timestamp && action.sequence == cancel.sequence) {
                    const auto prepare = [&](auto& target) {
                        target.prepare(axis, options.pair, row.quotes, action, old.buy, &old);
                    };
                    if (cancel_weights) {
                        weights = &cancel_weights->get(row.lane_rank, prepare);
                    } else {
                        auto& cached = early[row.retreat % early.size()];
                        if (cached.retreat != row.retreat && cached.last_replacement <= rank) {
                            prepare(cached.weights);
                            cached.retreat = row.retreat;
                            cached.last_replacement = row.last_replacement;
                        }
                        if (cached.retreat == row.retreat) weights = &cached.weights;
                    }
                }
                if (weights == &mixed_clock) {
                    mixed_clock.prepare(axis, options.pair, row.quotes, action, old.buy, &old);
                }
                if (!defeated(weights->maximum_by_kind, first, last)) apply(*weights, first, last);
                return;
            }
            if (!submit_prepared) {
                const sweep::QuoteWindow needed{std::max(window.first, support.first),
                    std::min({window.last, support.last, windows.submit_cut[next]})};
                at_submit.prepare(axis, options.pair, needed, action, old.buy, nullptr);
                submit_prepared = true;
            }
            // 同一提交动作共享报价权重。只有价格覆盖、两个振幅和同分顺序
            // 都占优时，前一张撤单才可证明当前撤单不会改变边。
            if (submit_witness && submit_witness->quotes.first <= first && last <= submit_witness->quotes.last
                    && (old.buy ? submit_witness->price <= old.price : submit_witness->price >= old.price)
                    && submit_witness->amplitude[0] >= amplitude[0] && submit_witness->amplitude[1] >= amplitude[1]
                    && submit_witness->action.tie() <= key.tie()) {
                if (diagnostics) diagnostics->covered_positions += last - first;
                return;
            }
            if (!submit_witness) submit_witness.emplace(row.quotes, amplitude, old.price, key);
            if (defeated(at_submit.maximum_by_kind, first, last)) return;
            for (auto left = first; left < last;) {
                const auto tile = (left - at_submit.first) / sweep::tile_width;
                const auto right = std::min(last, at_submit.first + (tile + 1) * sweep::tile_width);
                const auto& top = at_submit.maximum[tile];
                const auto upper = std::max(top[0] * amplitude[0], top[1] * amplitude[1]);
                if (winners.defeats(left - support.first, right - support.first, upper)) {
                    if (diagnostics) diagnostics->dominated_products += right - left;
                } else if (old.buy ? old.price < at_submit.prices[tile] : old.price > at_submit.prices[tile]) {
                    apply(at_submit, left, right);
                } else {
                    for (auto quote = left; quote < right; ++quote) {
                        if (!old.covers(moves[axis.moves[quote]], action.sequence)) continue;
                        const auto position = quote - at_submit.first;
                        const auto kind = (at_submit.retreat[tile] >> (position % sweep::tile_width)) & 1U;
                        if (diagnostics) ++diagnostics->products;
                        winners.consider(quote - support.first, at_submit.values[position] * amplitude[kind], key, action_key);
                    }
                }
                left = right;
            }
        };
        consume(admitted[seed]);
        for (std::size_t i = 0; i < admitted.size(); ++i) if (i != seed) consume(admitted[i]);
        const auto cancels = winners.cancels();
        const auto scores = winners.scores();
        for (std::size_t i = 0; i < cancels.size(); ++i) {
            if (cancels[i] < 0) continue;
            if (edges.size() == static_cast<std::size_t>(INT32_MAX))
                throw std::length_error("BBO graph exceeds native edge ranks");
            constexpr std::size_t reservation_edges = 256;
            if (edges.size() % reservation_edges == 0) retained.grow(reservation_edges * reserved_edge_bytes);
            edges.push_back({static_cast<std::int32_t>(support.first + i), cancels[i], static_cast<std::int32_t>(next), scores[i]});
        }
    }
    return true;
}

struct BboTile {
    opening_cpp::BboIncumbentTile incumbent;
    std::array<std::int32_t, sweep::tile_width> indices;
    std::uint32_t occupied{};

    const sweep::IncumbentTile* bound(std::span<const BboEdge> edges) {
        return incumbent.bound([&](std::size_t lane) { return edges[indices[lane]].score; });
    }
};

void collect_bbo_shard(const OpeningCandidateStock& stock,
    const OpeningBboOptions& options, std::span<const std::size_t> replacements,
    std::span<const BboRetreatWindow> candidates, std::span<const sweep::QuoteWindow> cancel_windows,
    std::span<const sweep::QuoteWindow> submit_windows, std::size_t begin, std::size_t end,
    BboGraphBudget& budget, std::vector<BboEdge>& edges, BboGraphBudget::Reservation& retained,
    OpeningBboWindow& window, BboAmplitudeCache& amplitude_cache, OpeningBboDiagnostics* diagnostics,
    Integer reserved_edge_bytes) {
    BboGraphBudget::Reservation scratch(budget);
    std::unordered_map<std::uint64_t, BboTile> tiles;
    const bool unique_cancel = candidates.size() == 1;
    const auto quote_tiles = (window.quote_count() + sweep::tile_width - 1) / sweep::tile_width;
    std::vector<BboTile> compact_tiles;
    if (!unique_cancel && quote_tiles && stock.orders.size() <= 512 / quote_tiles) {
        const auto slots = stock.orders.size() * quote_tiles;
        const auto bytes = static_cast<Integer>(slots * sizeof(BboTile));
        const auto edge_bytes = static_cast<Integer>(slots * sweep::tile_width) * reserved_edge_bytes;
        if (bytes + edge_bytes <= budget.available()) {
            // The same inline scan can index its incumbents directly on small axes.
            try {
                scratch.grow(bytes);
                compact_tiles.resize(slots);
            } catch (const OpeningBudgetExceeded&) {
                // Concurrent shards can take the headroom before the reservation.
            }
        }
    }
    const auto key = [](std::size_t replacement, std::size_t quote) {
        return (std::uint64_t(replacement) << 32) | quote;
    };
    OpeningCandidateCounts discarded;
    for (const auto& candidate : candidates) {
        const auto first = std::max(candidate.first, begin), last = std::min(candidate.last, end);
        if (first >= last) continue;
        const auto c = candidate.retreat;
        const auto old = bbo_old_order(stock, c);
        visit_candidate_window(stock, options.pair, c, replacements.subspan(first, last - first), discarded,
            [&](const OpeningCandidate& row) {
                const auto next = row.replacement;
                const auto action = bbo_action(stock, c, next);
                const auto amplitude = bbo_amplitudes(stock, row, options, amplitude_cache);
                const auto raw = action.time == stock.retreats[c].timestamp ? cancel_windows[c] : submit_windows[next];
                const auto append_edge = [&](std::size_t quote, double score) {
                    if (edges.size() == static_cast<std::size_t>(INT32_MAX))
                        throw std::length_error("BBO graph exceeds native edge ranks");
                    constexpr std::size_t reservation_edges = 256;
                    if (edges.size() % reservation_edges == 0) retained.grow(reservation_edges * reserved_edge_bytes);
                    edges.push_back({static_cast<std::int32_t>(quote), static_cast<std::int32_t>(c),
                        static_cast<std::int32_t>(next), score});
                };
                if (unique_cancel) {
                    window.consume(raw, old, action, amplitude, options.penalty,
                        [](std::size_t) -> const sweep::IncumbentTile* { return nullptr; }, append_edge, diagnostics);
                    return;
                }
                auto last_position = UINT64_MAX;
                BboTile* last_tile = nullptr;
                const auto lower = [&](std::size_t tile) -> const sweep::IncumbentTile* {
                    if (!compact_tiles.empty()) {
                        last_tile = &compact_tiles[next * quote_tiles + tile];
                        return last_tile->bound(edges);
                    }
                    last_position = key(next, tile);
                    const auto found = tiles.find(last_position);
                    last_tile = found == tiles.end() ? nullptr : &found->second;
                    return last_tile ? last_tile->bound(edges) : nullptr;
                };
                window.consume(raw, old, action, amplitude, options.penalty, lower, [&](std::size_t quote, double score) {
                    // consume called lower for this exact tile before emitting any quote in it.
                    if (!last_tile) {
                        if (tiles.size() % 64 == 0) scratch.grow(64 * 256);
                        last_tile = &tiles.try_emplace(last_position).first->second;
                    }
                    auto& tile = *last_tile;
                    const auto lane = quote % sweep::tile_width;
                    if (tile.occupied & (std::uint32_t{1} << lane)) {
                        auto& edge = edges[tile.indices[lane]];
                        if (score > edge.score || (score == edge.score && action.key() < bbo_action(stock, edge.retreat, next).key())) {
                            tile.incumbent.raise(lane, edge.score, score);
                            edge = {static_cast<std::int32_t>(quote), static_cast<std::int32_t>(c),
                                static_cast<std::int32_t>(next), score};
                        }
                        return;
                    }
                    tile.indices[lane] = static_cast<std::int32_t>(edges.size());
                    append_edge(quote, score);
                    tile.occupied |= std::uint32_t{1} << lane;
                    tile.incumbent.raise(lane, 0.0, score);
                }, diagnostics);
            });
    }
}

std::vector<OpeningBboMatch> solve_bbo_side(const OpeningCandidateStock& stock, const BboQuoteAxis& axis,
    std::span<const OpeningBboMove> moves, std::span<const BboEdge> edges, double penalty, BboGraphBudget& budget,
    OpeningWorkerSlots* idle_slots, Integer csr_scratch_limit) {
    if (edges.empty()) return {};
    if (edges.size() > static_cast<std::size_t>(INT32_MAX)) throw std::length_error("BBO graph exceeds native edge ranks");
    std::vector<std::int32_t> earliest(stock.orders.size(), -1), ranks(stock.orders.size(), -1);
    std::vector<std::int32_t> replacements;
    for (const auto& edge : edges) {
        auto& first = earliest[edge.replacement];
        if (first < 0) replacements.push_back(edge.replacement);
        if (first < 0 || bbo_action(stock, edge.retreat, edge.replacement).key()
                < bbo_action(stock, first, edge.replacement).key()) first = edge.retreat;
    }
    const auto right_key = [&](auto replacement) {
        return std::tuple_cat(bbo_action(stock, earliest[replacement], replacement).key(),
            std::tie(stock.orders[replacement].life->order_id));
    };
    std::sort(replacements.begin(), replacements.end(), [&](auto a, auto b) { return right_key(a) < right_key(b); });
    for (std::size_t i = 0; i < replacements.size(); ++i) ranks[replacements[i]] = static_cast<std::int32_t>(i);
    const auto csr = [&] {
        const auto rows = static_cast<std::int32_t>(axis.moves.size());
        const auto columns = static_cast<std::int32_t>(replacements.size());
        const auto endpoints = [&](auto row) { return sweep::Endpoint{edges[row].quote, ranks[edges[row].replacement]}; };
        const auto score = [&](auto row) { return edges[row].score; };
        const auto sources = static_cast<std::int32_t>(edges.size());
        if (!idle_slots || sources < 262'144 || rows > 262'144)
            return sweep::component_csr_v1(rows, columns, sources, penalty, endpoints, score);
        const auto bytes_per_worker = 12 * static_cast<Integer>(rows) + 4 * static_cast<Integer>(columns);
        // Keep per-worker forests and row slices dense and budgeted. Release
        // both the scratch reservation and the workers before assignment.
        const auto available = std::min({budget.available(), csr_scratch_limit, 64 * (Integer{1} << 20)});
        const auto limit = std::clamp<Integer>(available / bytes_per_worker, 1, 16);
        OpeningWorkerLease workers(idle_slots, static_cast<int>(limit - 1));
        BboGraphBudget::Reservation scratch(budget);
        auto count = workers.count();
        if (count > 1) {
            try {
                scratch.grow(bytes_per_worker * count);
            } catch (const OpeningBudgetExceeded&) {
                workers.release();
                count = 1;
            }
        }
        return sweep::component_csr_parallel_v1(rows, columns, sources, penalty, endpoints, score, count);
    }();
    std::vector<OpeningBboMatch> result;
    for (const auto& component : csr.components) {
        std::vector<Integer> selected(component.left.size(), -1);
        if (csr.whole_dense || std::max(selected.size(), static_cast<std::size_t>(component.right_count)) <= 128) {
            const auto rows = std::ssize(selected);
            const BboGraphBudget::Reservation dense(budget, 8 * rows * (component.right_count + rows));
            solve_opening_dense(selected, component.right_count, [&](auto row, auto costs) {
                const auto quote = component.left[row];
                for (auto i = csr.offsets[quote]; i < csr.offsets[quote + 1]; ++i)
                    costs[csr.edges[i].right] = csr.edges[i].score - penalty;
            }, "opening dense assignment failed", "opening dense assignment row order differs");
        } else if (pair_sparse_assignment_packed(static_cast<Integer>(component.left.size()), component.right_count,
                component.left.data(), csr.offsets.data(), csr.edges.get(), penalty, selected.data())) {
            throw std::runtime_error("BBO sparse assignment failed");
        }
        for (std::size_t row = 0; row < selected.size(); ++row) {
            const auto column = selected[row];
            if (column < 0) throw std::logic_error("BBO assignment omitted a row");
            if (column >= component.right_count) continue;
            const auto quote = component.left[row];
            const sweep::CsrEdge* data = csr.edges.get();
            const auto* end = data + csr.offsets[quote + 1];
            const auto* edge = std::lower_bound(data + csr.offsets[quote], end, column,
                [](const auto& value, auto key) { return value.right < key; });
            if (edge == end || edge->right != column) throw std::logic_error("BBO assignment returned an absent edge");
            const auto& source = edges[edge->source];
            result.push_back({axis.moves[quote], static_cast<std::size_t>(source.retreat),
                static_cast<std::size_t>(source.replacement), source.score});
        }
    }
    std::sort(result.begin(), result.end(), [&](const auto& a, const auto& b) {
        const auto& lhs = *stock.orders[a.replacement].life;
        const auto& rhs = *stock.orders[b.replacement].life;
        return std::tie(moves[a.move].timestamp, moves[a.move].sequence, lhs.submit_ts, lhs.submit_seq, ranks[a.replacement])
             < std::tie(moves[b.move].timestamp, moves[b.move].sequence, rhs.submit_ts, rhs.submit_seq, ranks[b.replacement]);
    });
    return result;
}

}  // namespace

static Integer bbo_time_graph_bytes(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, Integer maximum) {
    constexpr Integer scratch = 64LL << 20, node_bytes = 512, edge_bytes = 192;
    const auto nodes = std::ssize(stock.orders) + std::ssize(stock.retreats) + std::ssize(moves);
    if (maximum <= scratch || nodes > (maximum - scratch) / node_bytes) return maximum;
    const auto fixed = scratch + node_bytes * nodes;
    if (moves.empty() || stock.retreats.empty()) return fixed;
    const auto floor = std::min<Integer>(default_graph_bytes, maximum);
    // 两种因素合计每个撤换订单最多配到每个报价一次。
    // 普通股即使用笛卡尔上界仍落在额度下限，无需构建时间轴。
    if (maximum <= floor || (fixed <= floor
            && std::ssize(stock.orders) <= (floor - fixed) / edge_bytes / std::ssize(moves))) return floor;
    constexpr Integer parallel_graph_bytes = Integer{2} << 30;
    const auto per_lane_limit = (maximum - fixed) / edge_bytes;
    std::array<std::vector<Integer>, 2> quote_times, cancel_times, submit_times;
    for (const auto& move : moves) quote_times[move.bid_changed ? 0 : 1].push_back(move.timestamp);
    for (const auto& cancel : stock.retreats) {
        const auto& order = stock.orders[cancel.owner];
        if (order.order->has_add() && order.life->price > 0)
            cancel_times[side_index(order.side)].push_back(cancel.timestamp);
    }
    for (std::size_t side = 0; side < submit_times.size(); ++side) {
        if (cancel_times[side].empty()) continue;
        auto& times = submit_times[side];
        times.reserve(stock.replacement_axes[side].size());
        for (auto slot : stock.replacement_axes[side]) times.push_back(stock.orders[slot].life->submit_ts);
    }
    const auto order = [](auto& axes) {
        for (auto& axis : axes)
            if (!std::ranges::is_sorted(axis)) std::ranges::sort(axis);
    };
    order(quote_times);
    order(cancel_times);
    order(submit_times);
    Integer total_edges = 0, peak_edges = 0;
    for (std::size_t factor = 0; factor < options.size(); ++factor) {
        const auto reach = options[factor].pair.candidate_window_ns;
        for (std::size_t side = 0; side < cancel_times.size(); ++side) {
            const auto& quotes = quote_times[side ^ factor];
            const auto& cancels = cancel_times[side];
            if (quotes.empty() || cancels.empty()) continue;
            Integer lane_edges = 0;
            auto cancel = cancels.begin();
            auto first = quotes.begin(), last = quotes.begin();
            for (auto submit : submit_times[side]) {
                while (cancel != cancels.end() && *cancel < submit - reach) ++cancel;
                if (cancel == cancels.end()) break;
                if (*cancel > submit + reach) continue;
                // Each lane stores at most one edge per replacement and
                // quote. The action is anchored at the earlier endpoint.
                const auto earliest = std::min(submit, *cancel) - opening_pair_window_ns;
                while (first != quotes.end() && *first < earliest) ++first;
                last = std::max(first, last);
                while (last != quotes.end() && *last <= submit) ++last;
                if (last - first > per_lane_limit - lane_edges) return maximum;
                lane_edges += last - first;
            }
            peak_edges = std::max(peak_edges, lane_edges);
            total_edges += std::min(lane_edges, per_lane_limit + 1 - total_edges);
        }
    }
    // 小图逐路计算并释放，预算只需覆盖同时存在的一路。
    // 大图保留原有四路并发的合计额度和执行条件。
    const bool serial_lanes = maximum <= parallel_graph_bytes ||
        (fixed <= parallel_graph_bytes && total_edges <= (parallel_graph_bytes - fixed) / edge_bytes
            && total_edges <= per_lane_limit);
    const auto edges = serial_lanes ? peak_edges : total_edges;
    if (edges > per_lane_limit) return maximum;
    return std::clamp(fixed + edges * edge_bytes, floor, maximum);
}

OpeningBboGraphPlan opening_bbo_graph_plan(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, Integer maximum) {
    using Source = OpeningBboGraphPlan::Source;
    const auto time_bytes = bbo_time_graph_bytes(stock, moves, options, maximum);
    constexpr Integer parallel_bytes = Integer{2} << 30;
    if (time_bytes <= parallel_bytes) return {time_bytes, false, Source::time};

    const auto nodes = std::ssize(stock.orders) + std::ssize(stock.retreats) + std::ssize(moves);
    // The fixed portion covers axes, node ranks, and the capped parallel CSR workspace.
    const auto fixed = (128LL << 20) + 512 * nodes;
    if (fixed >= maximum) return {time_bytes, time_bytes == maximum, Source::fixed_limit};

    std::array<BboQuoteAxis, 2> quotes;
    for (std::size_t i = 0; i < moves.size(); ++i) quotes[moves[i].bid_changed ? 0 : 1].moves.push_back(i);
    for (auto& axis : quotes) {
        const auto key = [&](auto i) { return std::tie(moves[i].timestamp, moves[i].sequence); };
        if (!std::ranges::is_sorted(axis.moves, {}, key))
            std::stable_sort(axis.moves.begin(), axis.moves.end(), [&](auto a, auto b) { return key(a) < key(b); });
        for (auto i : axis.moves) {
            axis.times.push_back(moves[i].timestamp);
            axis.sequences.push_back(moves[i].sequence);
        }
        axis.ordered_sequence = std::ranges::is_sorted(axis.sequences);
    }

    std::array<std::vector<std::size_t>, 2> cancels;
    for (std::size_t c = 0; c < stock.retreats.size(); ++c) {
        const auto& order = stock.orders[stock.retreats[c].owner];
        if (order.order->has_add() && order.life->price > 0) cancels[side_index(order.side)].push_back(c);
    }
    for (auto& side : cancels) {
        const auto key = [&](auto c) { return stock.retreats[c].timestamp; };
        if (!std::ranges::is_sorted(side, {}, key)) std::ranges::sort(side, {}, key);
    }
    auto replacements = stock.replacement_axes;
    for (auto& side : replacements) {
        const auto key = [&](auto r) { return stock.orders[r].life->submit_ts; };
        if (!std::ranges::is_sorted(side, {}, key)) std::ranges::sort(side, {}, key);
    }

    Integer peak = fixed;
    for (std::size_t factor = 0; factor < options.size(); ++factor) {
        const auto reach = options[factor].pair.candidate_window_ns;
        if (reach < 0 || reach > 300 * second) return {time_bytes, false, Source::unsupported_window};
        for (std::size_t side = 0; side < cancels.size(); ++side) {
            const auto& axis = quotes[side ^ factor];
            if (axis.moves.empty() || cancels[side].empty() || replacements[side].empty()) continue;
            const auto opposing = [&](std::size_t i) {
                const auto& move = moves[axis.moves[i]];
                return side == 0 ? move.ask : move.bid;
            };
            const auto stronger = [&](Integer a, Integer b) { return side == 0 ? a > b : a < b; };
            auto extreme = opposing(0);
            std::vector<Integer> prefix(axis.moves.size()), suffix(axis.moves.size());
            for (std::size_t i = 0; i < axis.moves.size(); ++i) {
                if (stronger(opposing(i), extreme)) extreme = opposing(i);
                prefix[i] = extreme;
            }
            extreme = opposing(axis.moves.size() - 1);
            for (std::size_t i = axis.moves.size(); i-- > 0;) {
                if (stronger(opposing(i), extreme)) extreme = opposing(i);
                suffix[i] = extreme;
            }
            struct CancelRange { Integer time; std::size_t first, last, retreat; };
            std::vector<CancelRange> ranges;
            for (auto c : cancels[side]) {
                const auto& cancel = stock.retreats[c];
                const auto old = bbo_old_order(stock, c);
                const auto earliest = sweep::window_start(cancel.timestamp, reach + opening_pair_window_ns);
                const auto first = std::lower_bound(axis.times.begin(), axis.times.end(), earliest);
                const auto last = std::upper_bound(first, axis.times.end(), cancel.timestamp);
                const auto window = clip_bbo_window(axis,
                    {std::size_t(first - axis.times.begin()), std::size_t(last - axis.times.begin())}, old, cancel.sequence);
                const auto possible = [&](Integer price) { return stronger(price, old.price); };
                const auto left = std::partition_point(prefix.begin() + window.first, prefix.begin() + window.last,
                    [&](Integer price) { return !possible(price); });
                if (left == prefix.begin() + window.last) continue;
                const auto right = std::partition_point(suffix.begin() + (left - prefix.begin()),
                    suffix.begin() + window.last, possible);
                ranges.push_back({cancel.timestamp, std::size_t(left - prefix.begin()),
                    std::size_t(right - suffix.begin()), c});
            }
            if (ranges.empty()) continue;
            // At most 61 scan blocks, each with a charged list of intersecting cancels,
            // plus per-worker replacement buffers and fixed-size reservation rounding.
            constexpr Integer per_cancel = 2 * 61 * sizeof(BboRetreatWindow)
                + 16 * (4 * sizeof(std::size_t) + sizeof(BboReplacementCandidate));
            Integer lane_bytes = fixed + (8LL << 20) + per_cancel * std::ssize(ranges)
                + 16 * 128 * std::ssize(axis.moves);
            if (lane_bytes >= maximum) return {time_bytes, time_bytes == maximum, Source::lane_fixed_limit};
            std::deque<std::size_t> first_ranges, last_ranges;
            std::size_t added = 0, expired = 0;
            for (auto slot : replacements[side]) {
                const auto& life = *stock.orders[slot].life;
                // The active extrema enclose the union of all cancelling orders that can
                // explain this replacement. The submit time and event can only narrow it.
                const auto latest = life.submit_ts > INT64_MAX - reach ? INT64_MAX : life.submit_ts + reach;
                while (added < ranges.size() && ranges[added].time <= latest) {
                    const auto& range = ranges[added];
                    while (!first_ranges.empty() && ranges[first_ranges.back()].first >= range.first) first_ranges.pop_back();
                    while (!last_ranges.empty() && ranges[last_ranges.back()].last <= range.last) last_ranges.pop_back();
                    first_ranges.push_back(added);
                    last_ranges.push_back(added++);
                }
                const auto lower = sweep::window_start(life.submit_ts, reach);
                while (!first_ranges.empty() && ranges[first_ranges.front()].time < lower) first_ranges.pop_front();
                while (!last_ranges.empty() && ranges[last_ranges.front()].time < lower) last_ranges.pop_front();
                if (first_ranges.empty()) continue;
                const auto first = first_ranges.front(), last = last_ranges.front();
                while (expired < added && ranges[expired].time < lower) ++expired;
                if (added - expired == 1) {
                    const auto& cancel = stock.retreats[ranges[expired].retreat];
                    const auto& order = stock.orders[slot];
                    const auto old_price = stock.orders[cancel.owner].life->price;
                    // An unchanged displayed price and no reduction produce zero on both BBO legs.
                    if (order.order->has_add() && life.price == old_price && life.quantity >= cancel.remaining)
                        continue;
                }
                const auto begin = axis.times.begin() + ranges[first].first;
                const auto end = axis.times.begin() + ranges[last].last;
                const auto lo = std::lower_bound(begin, end, sweep::window_start(lower, opening_pair_window_ns));
                auto hi = std::upper_bound(lo, end, life.submit_ts);
                if (axis.ordered_sequence)
                    hi = axis.times.begin() + (std::lower_bound(axis.sequences.begin() + (lo - axis.times.begin()),
                        axis.sequences.begin() + (hi - axis.times.begin()), life.submit_seq) - axis.sequences.begin());
                const Integer edges = hi - lo;
                if (!edges) continue;
                // A replacement stores one edge per quote and at most one incumbent per tile.
                const Integer tiles = (hi - axis.times.begin() - 1) / sweep::tile_width
                    - (lo - axis.times.begin()) / sweep::tile_width + 1;
                // A streamed lane keeps at most 48 B/edge in shard vectors and
                // then either a 24 B/edge merge or 48 B/edge solver reservation.
                const auto bytes = 4 * static_cast<Integer>(sizeof(BboEdge)) * edges + 256 * tiles;
                if (bytes > maximum - lane_bytes) return {time_bytes, time_bytes == maximum, Source::lane_edge_limit};
                lane_bytes += bytes;
            }
            peak = std::max(peak, lane_bytes);
        }
    }
    // The scoring cache can use up to one eighth of the granted reservation.
    const auto cache_headroom = (peak + 6) / 7;
    if (cache_headroom >= time_bytes - peak) return {time_bytes, time_bytes == maximum, Source::time_cheaper};
    return {std::max<Integer>(default_graph_bytes, peak + cache_headroom), true, Source::streamed};
}

Integer opening_bbo_graph_bytes(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, Integer maximum) {
    const auto plan = opening_bbo_graph_plan(stock, moves, options, maximum);
    if (!plan.stream_lanes) return plan.bytes;
    // The standalone small-graph path retains a 192-byte edge charge through
    // merge and assignment. Above its threshold it may fan out all four lanes.
    constexpr Integer serial_limit = Integer{2} << 30;
    if (plan.bytes <= serial_limit * 2 / 5) return 2 * plan.bytes + plan.bytes / 2;
    return bbo_time_graph_bytes(stock, moves, options, maximum);
}

OpeningBboMatches opening_bbo_matches(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, Integer graph_budget_bytes,
    OpeningWorkerSlots* idle_slots, const OpeningOrderScoreSink& sink, const OpeningBboEvidenceSink& evidence,
    StreamTimings* timings) {
    return opening_bbo_matches(stock, moves, options, graph_budget_bytes, idle_slots, sink, evidence, timings, nullptr);
}

OpeningBboMatches opening_bbo_matches(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, Integer graph_budget_bytes,
    OpeningWorkerSlots* idle_slots, const OpeningOrderScoreSink& sink, const OpeningBboEvidenceSink& evidence,
    StreamTimings* timings, OpeningBboDiagnostics* diagnostics) {
    return opening_bbo_matches(stock, moves, options, graph_budget_bytes, idle_slots, sink, evidence, timings,
        diagnostics, nullptr);
}

static OpeningBboMatches match_opening_bbo(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, BboGraphBudget& budget,
    OpeningWorkerSlots* idle_slots, const OpeningOrderScoreSink& sink, const OpeningBboEvidenceSink& evidence,
    StreamTimings* timings, OpeningBboDiagnostics* diagnostics, OpeningBboReplacementStats* replacement_stats,
    bool elastic, bool stream_lanes = false, const std::atomic_bool* f40_finished = nullptr,
    bool batch_after_f40 = false) {
    using opening_cpp::opening_math::numpy_expm1;
    using opening_cpp::opening_math::numpy_pairwise_sum;
    if (stock.orders.size() > static_cast<std::size_t>(INT32_MAX) || stock.retreats.size() > static_cast<std::size_t>(INT32_MAX)
            || moves.size() > static_cast<std::size_t>(INT32_MAX)) throw std::length_error("BBO graph exceeds native node ranks");
    BboGraphBudget::Reservation axes(budget);
    axes.grow(160 * static_cast<Integer>(stock.orders.size() + stock.retreats.size() + moves.size()));
    std::array<BboQuoteAxis, 2> quotes;
    for (std::size_t i = 0; i < moves.size(); ++i) quotes[moves[i].bid_changed ? 0 : 1].moves.push_back(i);
    for (auto& axis : quotes) {
        const auto key = [&](auto i) { return std::tie(moves[i].timestamp, moves[i].sequence); };
        if (!std::ranges::is_sorted(axis.moves, {}, key))
            std::stable_sort(axis.moves.begin(), axis.moves.end(), [&](auto a, auto b) { return key(a) < key(b); });
        for (auto i : axis.moves) {
            const auto& move = moves[i];
            axis.times.push_back(move.timestamp);
            axis.sequences.push_back(move.sequence);
            axis.strengths.push_back(-std::abs(static_cast<double>(move.delta)) / static_cast<double>(move.ask - move.bid));
        }
        axis.ordered_sequence = std::is_sorted(axis.sequences.begin(), axis.sequences.end());
        numpy_expm1(axis.strengths);
        for (auto& value : axis.strengths) value = -value;
    }
    auto replacements = stock.replacement_axes;
    std::vector<Integer> submit_times, cancel_times;
    for (const auto& order : stock.orders) submit_times.push_back(order.life->submit_ts);
    for (const auto& cancel : stock.retreats) cancel_times.push_back(cancel.timestamp);
    for (auto& axis : replacements) {
        const auto time = [&](auto i) { return submit_times[i]; };
        if (!std::ranges::is_sorted(axis, {}, time))
            std::stable_sort(axis.begin(), axis.end(), [&](auto a, auto b) { return time(a) < time(b); });
    }

    OpeningBboMatches result;
    struct Winner { double value{}; BboAction action{}; Integer anchor = absent; };
    std::array<BboActionWindows, 2> action_windows;
    struct Lane {
        std::vector<BboRetreatWindow> candidates;
        Integer work{};
        std::size_t replacement_quote_width{};
    };
    using Clock = std::chrono::steady_clock;
    std::array<Lane, 4> lanes;
    std::array<std::vector<std::size_t>, 2> retreats_by_side;
    for (std::size_t c = 0; c < stock.retreats.size(); ++c) {
        const auto& order = stock.orders[stock.retreats[c].owner];
        if (order.order->has_add() && order.life->price > 0)
            retreats_by_side[side_index(order.side)].push_back(c);
    }
    for (std::size_t factor = 0; factor < options.size(); ++factor) {
        const auto& params = options[factor];
        validate(params.pair);
        if (!(params.chase_price_scale > 0.0) || !std::isfinite(params.chase_price_scale)
                || !(params.retreat_quantity_scale > 0.0) || !std::isfinite(params.retreat_quantity_scale)
                || !(params.penalty >= 0.0 && params.penalty <= 1.0)) throw std::invalid_argument("invalid F42 scales or penalty");
        for (std::size_t side = 0; side < replacements.size(); ++side) {
            auto& axis = quotes[side ^ factor];
            const auto& replacement = replacements[side];
            if (axis.moves.empty() || replacement.empty()) continue;
            auto& lane = lanes[2 * factor + side];
            auto& [candidates, work, replacement_quote_width] = lane;
            auto& windows = action_windows[side ^ factor];
            // Both factors indexing this quote axis use the same action times and lookback.
            if (windows.submits.empty()) {
                const auto prepare = [&](std::span<const Integer> times, auto& ranges) {
                    ranges.resize(times.size());
                    sweep::linear_windows_v1(axis.times, times, opening_pair_window_ns, [&](auto index, auto range) {
                        ranges[index] = range;
                        windows.maximum = std::max(windows.maximum, range.last - range.first);
                    });
                };
                prepare(submit_times, windows.submits);
                prepare(cancel_times, windows.cancels);
            }
            const auto sequence_less = [&](auto a, auto b) {
                return stock.orders[a].life->submit_seq < stock.orders[b].life->submit_seq;
            };
            const bool ordered_replacements = std::is_sorted(replacement.begin(), replacement.end(), sequence_less);
            const auto lower_time = [&](auto begin, Integer time) {
                return std::lower_bound(begin, replacement.end(), time,
                    [&](auto slot, Integer target) { return submit_times[slot] < target; });
            };
            for (const auto c : retreats_by_side[side]) {
                const auto& retreat = stock.retreats[c];
                const auto old = bbo_old_order(stock, c);
                const auto time = retreat.timestamp - params.pair.candidate_window_ns;
                const auto quote_begin = std::lower_bound(axis.times.begin(), axis.times.end(),
                    sweep::window_start(time, opening_pair_window_ns));
                const auto eligible = clip_bbo_window(axis, {std::size_t(quote_begin - axis.times.begin()), windows.cancels[c].last},
                    old, retreat.sequence);
                auto quote = eligible.first;
                while (quote < eligible.last && !old.covers(moves[axis.moves[quote]], retreat.sequence)) ++quote;
                if (quote == eligible.last) continue;
                auto first = lower_time(replacement.begin(), std::max(time, axis.times[quote]));
                if (axis.ordered_sequence && ordered_replacements) {
                    first = std::upper_bound(first, replacement.end(), axis.sequences[quote],
                        [&](Integer value, auto slot) { return value < stock.orders[slot].life->submit_seq; });
                }
                const auto last = std::upper_bound(first, replacement.end(), retreat.timestamp + params.pair.candidate_window_ns,
                    [&](Integer target, auto slot) { return target < submit_times[slot]; });
                if (first == last) continue;
                candidates.push_back({c, std::size_t(first - replacement.begin()),
                    std::size_t(last - replacement.begin()), candidates.size()});
                work += last - first;
            }
            // Pay to bound the union of cancel-first and submit-first quote
            // windows only when the lane has enough pairs to benefit.
            if (axis.ordered_sequence && work >= 2'000'000) {
                const auto lookback = opening_pair_window_ns + params.pair.candidate_window_ns;
                sweep::linear_windows_v1(axis.times, submit_times, lookback, [&](auto, auto range) {
                    replacement_quote_width = std::max(replacement_quote_width, range.last - range.first);
                });
                if (replacement_quote_width > sweep::ReplacementWinnersV1::maximum_quotes) replacement_quote_width = 0;
                if (replacement_quote_width) {
                    const auto cut = [&](Integer sequence) {
                        return static_cast<std::size_t>(
                            std::lower_bound(axis.sequences.begin(), axis.sequences.end(), sequence) - axis.sequences.begin());
                    };
                    if (windows.submit_cut.empty()) {
                        windows.submit_cut.reserve(stock.orders.size());
                        windows.cancel_cut.reserve(stock.retreats.size());
                        for (const auto& order : stock.orders) windows.submit_cut.push_back(cut(order.life->submit_seq));
                        for (const auto& cancel : stock.retreats) windows.cancel_cut.push_back(cut(cancel.sequence));
                        axis.bids.reserve(axis.moves.size());
                        axis.asks.reserve(axis.moves.size());
                        axis.retreat_mask.reserve(axis.moves.size());
                        for (const auto move : axis.moves) {
                            axis.bids.push_back(moves[move].bid);
                            axis.asks.push_back(moves[move].ask);
                            axis.retreat_mask.push_back(static_cast<std::uint8_t>(
                                (moves[move].delta <= 0 ? 1U : 0U) | (moves[move].delta >= 0 ? 2U : 0U)));
                        }
                    }
                    for (auto& candidate : candidates)
                        candidate.lifetime = clip_bbo_window(axis, {0, axis.moves.size()},
                            bbo_old_order(stock, candidate.retreat), INT64_MAX);
                }
            }
        }
    }

    std::array<Integer, 4> scan_ns{}, solve_ns{};
    const bool large_graph = stream_lanes || budget.capacity() > (Integer{2} << 30);
    // Keep the frozen small-graph admission envelope. Large graphs account for
    // edge storage and short-lived tile/solver workspace separately.
    const Integer reserved_edge_bytes = large_graph ? 48 : 192;
    bool publishing = false;
    const auto process = [&](std::span<const std::size_t> requested, int scan_limit, bool parallel_assignment) {
        publishing = false;
        struct Block {
            std::size_t lane, begin, end;
            Integer work;
            std::vector<BboRetreatWindow> candidates{};
            std::unique_ptr<BboGraphBudget::Reservation> retained{};
            std::vector<BboEdge> edges{};
            Clock::time_point started{}, finished{};
            bool replacement_outer{};
        };
        BboGraphBudget::Reservation lists(budget);
        std::vector<Block> blocks;
        const auto work_total = std::accumulate(requested.begin(), requested.end(), Integer{0},
            [&](Integer sum, auto lane) { return sum + lanes[lane].work; });
        if (!work_total) return;
        const auto target = (work_total - 1) / std::max(1, scan_limit * 4 - 3) + 1;
        std::array<std::size_t, 5> block_offsets{};
        for (const auto index : requested) {
            const auto& lane = lanes[index];
            block_offsets[index] = blocks.size();
            const auto size = replacements[index % 2].size();
            if (lane.work && scan_limit == 1) {
                blocks.push_back({index, 0, size, lane.work});
            } else if (lane.work) {
                BboGraphBudget::Reservation scan_plan(budget);
                scan_plan.grow(sizeof(Integer) * static_cast<Integer>(size + 1));
                std::vector<Integer> overlaps(size + 1);
                for (const auto& candidate : lane.candidates) {
                    ++overlaps[candidate.first];
                    --overlaps[candidate.last];
                }
                Integer active = 0, work = 0;
                std::size_t begin = 0;
                for (std::size_t end = 1; end <= size; ++end) {
                    active += overlaps[end - 1];
                    work += active;
                    if (work < target && end != size) continue;
                    if (work) blocks.push_back({index, begin, end, work});
                    begin = end;
                    work = 0;
                }
                // Each block only visits intersecting cancels, in original order.
                const auto last = blocks.end();
                for (const auto& candidate : lane.candidates) {
                    const auto first = std::partition_point(blocks.begin() + block_offsets[index], last,
                        [&](const auto& block) { return block.end <= candidate.first; });
                    for (auto block = first; block != last && block->begin < candidate.last; ++block) {
                        if (block->candidates.size() % 256 == 0) lists.grow(256 * 2 * sizeof(BboRetreatWindow));
                        block->candidates.push_back(candidate);
                    }
                }
            }
            block_offsets[index + 1] = blocks.size();
        }
        std::vector<std::size_t> dispatch(blocks.size());
        std::iota(dispatch.begin(), dispatch.end(), 0);
        std::stable_sort(dispatch.begin(), dispatch.end(), [&](auto a, auto b) {
            const auto& lhs = blocks[a];
            const auto& rhs = blocks[b];
            if (elastic) return lhs.work > rhs.work;
            return std::tuple(lhs.work > 2 * target, lanes[lhs.lane].work)
                 > std::tuple(rhs.work > 2 * target, lanes[rhs.lane].work);
        });

        int workers;
        OpeningBboDiagnostics recorded;
        {
            OpeningWorkerLease slots(idle_slots, std::min(scan_limit, int(blocks.size())) - 1);
            const auto cache_unit = [&](auto lane) {
                return 128 * static_cast<Integer>(action_windows[(lane % 2) ^ (lane / 2)].maximum + 1);
            };
            const auto cache_total = std::accumulate(requested.begin(), requested.end(), Integer{},
                [&](Integer sum, auto lane) { return sum + (lanes[lane].work ? cache_unit(lane) : 0); });
            const auto worker_limit = elastic ? std::min(scan_limit, int(blocks.size())) : slots.count();
            BboGraphBudget::Reservation cancel_cache_reservation(budget);
            auto cache_remaining = budget.available() / 8;
            std::array<std::unique_ptr<BboCancelWeightCache>, 4> cancel_cache;
            for (const auto index : requested) {
                const auto& lane = lanes[index];
                if (!lane.replacement_quote_width) continue;
                const auto bytes = BboCancelWeightCache::workspace(lane.candidates.size(), lane.replacement_quote_width);
                if (bytes > cache_remaining) continue;
                cancel_cache_reservation.grow(bytes);
                cache_remaining -= bytes;
                cancel_cache[index] = std::make_unique<BboCancelWeightCache>(lane.candidates.size());
            }
            const auto cache_limit = std::clamp<Integer>(cache_remaining / worker_limit / cache_total, 1, 4096);
            struct WorkerLane {
                BboGraphBudget::Reservation cache_reservation;
                BboAmplitudeCache amplitudes;
                OpeningBboWindow window;
                WorkerLane(BboGraphBudget& budget, const BboQuoteAxis& axis, std::span<const OpeningBboMove> moves,
                    const OpeningPairOptions& params, std::size_t slots, Integer bytes)
                    : cache_reservation(budget, bytes + sizeof(BboAmplitudeCache)), window(axis, moves, params, slots) {}
            };
            std::vector<std::array<std::unique_ptr<WorkerLane>, 4>> scratch(worker_limit);
            std::vector<OpeningBboDiagnostics> worker_metrics(worker_limit);
            workers = score_opening_blocks(blocks.size(), slots, elastic ? worker_limit : 1, [&](int worker, std::size_t job) {
                auto& block = blocks[dispatch[job]];
                const auto index = block.lane;
                const auto factor = index / 2, side = index % 2;
                const auto& lane = lanes[index];
                if (timings) block.started = Clock::now();
                block.retained = std::make_unique<BboGraphBudget::Reservation>(budget);
                const auto& candidates = scan_limit == 1 ? lane.candidates : block.candidates;
                auto* metrics = diagnostics ? &worker_metrics[worker] : nullptr;
                const auto& axis = quotes[side ^ factor];
                const auto& windows = action_windows[side ^ factor];
                if (const auto width = lane.replacement_quote_width) {
                    const auto cache_slots = std::clamp<Integer>(cache_unit(index) * cache_limit
                        / (128 + 24 * static_cast<Integer>(width)), 1, 4096);
                    if (collect_bbo_replacement_shard(stock, options[factor], axis, moves, replacements[side], candidates,
                            windows, block.begin, block.end, width, cache_slots, cancel_cache[index].get(), budget, block.edges,
                            *block.retained, metrics, reserved_edge_bytes)) {
                        block.replacement_outer = true;
                        if (timings) block.finished = Clock::now();
                        return;
                    }
                }
                auto& cache = scratch[worker][index];
                if (!cache) cache = std::make_unique<WorkerLane>(budget, quotes[side ^ factor], moves,
                    options[factor].pair, cache_limit, cache_unit(index) * cache_limit);
                collect_bbo_shard(stock, options[factor], replacements[side], candidates, windows.cancels, windows.submits,
                    block.begin, block.end, budget, block.edges, *block.retained, cache->window, cache->amplitudes,
                    metrics, reserved_edge_bytes);
                if (timings) block.finished = Clock::now();
            });
            for (const auto& metric : worker_metrics) {
                recorded.quote_positions += metric.quote_positions;
                recorded.products += metric.products;
                recorded.covered_positions += metric.covered_positions;
                recorded.dominated_products += metric.dominated_products;
            }
        }

        struct LaneOutput {
            std::unique_ptr<BboGraphBudget::Reservation> retained{};
            std::vector<BboEdge> edges{};
            std::vector<OpeningBboMatch> matches{};
            std::size_t edge_count{};
        };
        std::array<LaneOutput, 4> outputs;
        std::vector<std::size_t> active;
        Integer solve_work = 0;
        for (const auto lane : requested) {
            const std::span<Block> range = std::span(blocks).subspan(block_offsets[lane],
                block_offsets[lane + 1] - block_offsets[lane]);
            const auto count = std::accumulate(range.begin(), range.end(), std::size_t{0},
                [](auto size, const auto& block) { return size + block.edges.size(); });
            if (timings && !range.empty()) {
                auto start = range.front().started, finish = range.front().finished;
                for (const auto& block : range) {
                    start = std::min(start, block.started);
                    finish = std::max(finish, block.finished);
                }
                scan_ns[lane] = std::chrono::duration_cast<std::chrono::nanoseconds>(finish - start).count();
            }
            if (!count) continue;
            if (count > static_cast<std::size_t>(INT32_MAX)) throw std::length_error("BBO graph exceeds native edge ranks");
            active.push_back(lane);
            auto& graph = outputs[lane];
            graph.edge_count = count;
            graph.retained = std::make_unique<BboGraphBudget::Reservation>(budget);
            if (range.size() == 1) {
                graph.retained.swap(range[0].retained);
                graph.edges = std::move(range[0].edges);
            } else {
                graph.retained->grow(sizeof(BboEdge) * static_cast<Integer>(count));
                graph.edges.reserve(count);
                for (auto& block : range) {
                    graph.edges.insert(graph.edges.end(), block.edges.begin(), block.edges.end());
                    std::vector<BboEdge>().swap(block.edges);
                    block.retained.reset();
                }
            }
            solve_work += 48 * static_cast<Integer>(count);
        }
        int assignments;
        {
            // Preserve headroom for dense LSAP and per-order temporary ranks.
            const auto headroom = 128 * static_cast<Integer>(stock.orders.size() + moves.size()) * std::ssize(active);
            const auto extra = budget.available() - solve_work - headroom;
            const bool fanout = parallel_assignment && extra >= 0;
            const auto csr_scratch_limit = fanout && active.size() > 1
                ? extra / std::ssize(active) : std::numeric_limits<Integer>::max();
            OpeningWorkerLease slots(idle_slots, fanout ? int(active.size()) - 1 : 0);
            assignments = score_opening_blocks(active.size(), slots, 1, [&](int, std::size_t job) {
                const auto lane = active[job], factor = lane / 2, side = lane % 2;
                const auto& axis = quotes[side ^ factor];
                auto& graph = outputs[lane];
                OpeningMatchClock clock(timings != nullptr);
                if (evidence) {
                    std::sort(graph.edges.begin(), graph.edges.end(), [](const auto& a, const auto& b) {
                        return std::tie(a.quote, a.replacement) < std::tie(b.quote, b.replacement);
                    });
                }
                BboGraphBudget::Reservation workspace(budget);
                workspace.grow(48 * static_cast<Integer>(graph.edges.size()));
                graph.matches = solve_bbo_side(stock, axis, moves, graph.edges, options[factor].penalty,
                    budget, idle_slots, csr_scratch_limit);
                if (timings) solve_ns[lane] = clock.step();
                if (!evidence && large_graph) {
                    // A finished lane can give its bytes to a still-running
                    // assignment even while F40 holds its CSR.
                    std::vector<BboEdge>().swap(graph.edges);
                    graph.retained.reset();
                }
            });
        }
        publishing = true;
        for (const auto lane : active) {
            const auto factor = lane / 2, side = lane % 2;
            const auto& axis = quotes[side ^ factor];
            const auto& graph = outputs[lane];
            if (evidence)
                for (const auto& edge : graph.edges) evidence(factor, {axis.moves[edge.quote],
                    static_cast<std::size_t>(edge.retreat), static_cast<std::size_t>(edge.replacement), edge.score});
            result.retained_edges[factor][side] = static_cast<Integer>(graph.edge_count);
            result.selected[factor].insert(result.selected[factor].end(), graph.matches.begin(), graph.matches.end());
        }
        result.maximum_scan_workers = std::max(result.maximum_scan_workers, workers);
        if (replacement_stats) {
            replacement_stats->total_blocks += blocks.size();
            for (const auto& block : blocks) {
                replacement_stats->eligible_blocks += lanes[block.lane].replacement_quote_width != 0;
                if (block.replacement_outer) {
                    ++replacement_stats->replacement_blocks;
                    replacement_stats->largest_replacement_block_pairs =
                        std::max(replacement_stats->largest_replacement_block_pairs, block.work);
                }
            }
        }
        if (diagnostics) {
            diagnostics->quote_positions += recorded.quote_positions;
            diagnostics->products += recorded.products;
            diagnostics->covered_positions += recorded.covered_positions;
            diagnostics->dominated_products += recorded.dominated_products;
            diagnostics->scan_workers = std::max(diagnostics->scan_workers, workers);
            diagnostics->assignment_workers = std::max(diagnostics->assignment_workers, assignments);
        }
    };

    const std::array<std::size_t, 4> all{0, 1, 2, 3};
    if (diagnostics) *diagnostics = {};
    if (replacement_stats) *replacement_stats = {};
    const auto process_lane = [&](std::size_t lane, bool streaming) {
        const auto one = std::span(&lane, 1);
        const auto available = replacements[lane % 2].size();
        int threads = idle_slots ? static_cast<int>(std::min<std::size_t>(16, (available + 63) / 64)) : 1;
        if (streaming && idle_slots && large_graph && lanes[lane].work >= 32'768) threads = 16;
        if (f40_finished && !batch_after_f40 && !f40_finished->load(std::memory_order_relaxed))
            threads = std::min(threads, 6);
        try {
            process(one, std::max(1, threads), false);
        } catch (const OpeningBudgetExceeded&) {
            if (publishing || threads <= 1 || !large_graph) throw;
            if (diagnostics) ++diagnostics->budget_retries;
            process(one, 1, false);
        }
    };
    // Finish and retire each lane while F40's reservation limits the overlap.
    // Once F40 releases it, the remaining lanes can fan out together again.
    auto pending = std::span<const std::size_t>(all);
    const auto keep_streaming = [&] {
        const bool can_batch = batch_after_f40 && f40_finished && f40_finished->load(std::memory_order_relaxed);
        return budget.constrained() || (stream_lanes && !can_batch);
    };
    while (!pending.empty() && !evidence && keep_streaming()) {
        process_lane(pending.front(), true);
        pending = pending.subspan(1);
    }
    bool complete = false;
    const auto work = std::accumulate(pending.begin(), pending.end(), Integer{}, [&](auto sum, auto lane) {
        return sum + lanes[lane].work;
    });
    if (idle_slots && large_graph && work >= 32'768) {
        try {
            process(pending, 16, true);
            complete = true;
        } catch (const OpeningBudgetExceeded&) {
            if (publishing) throw;
            if (diagnostics) ++diagnostics->budget_retries;
        }
    }
    if (!complete)
        for (const auto lane : pending) process_lane(lane, batch_after_f40 && stream_lanes);
    if (timings)
        for (const auto lane : all) {
            (*timings)[f42_own_buy_scan_ns + 2 * lane] = scan_ns[lane];
            (*timings)[f42_own_buy_scan_ns + 2 * lane + 1] = solve_ns[lane];
        }

    auto& factors = result.factors;
    std::vector<std::array<Winner, 2>> old(stock.orders.size()), next(stock.orders.size());
    for (std::size_t factor = 0; factor < options.size(); ++factor) {
        for (const auto& edge : result.selected[factor]) {
            const auto action = bbo_action(stock, edge.retreat, edge.replacement);
            const auto anchor = std::max(action.time, submit_times[edge.replacement]);
            const auto consider = [&](Winner& winner) {
                if (edge.score > winner.value || (edge.score == winner.value
                        && std::tie(action.time, action.sequence) < std::tie(winner.action.time, winner.action.sequence)))
                    winner = {edge.score, action, anchor};
            };
            consider(old[stock.retreats[edge.retreat].owner][factor]);
            consider(next[edge.replacement][factor]);
        }
    }
    std::array<std::array<std::vector<double>, 2>, 2> contributions;
    for (std::size_t slot = 0; slot < stock.orders.size(); ++slot) {
        const auto& order = stock.orders[slot];
        if (!order.life->count_eligible) continue;
        const auto side = side_index(order.side);
        ++factors.denominator;
        ++factors.orders[side];
        for (std::size_t factor = 0; factor < options.size(); ++factor) {
            const auto& a = old[slot][factor];
            const auto& b = next[slot][factor];
            const auto anchor = b.anchor != absent ? b.anchor : a.anchor != absent ? a.anchor : order.life->submit_ts;
            const bool observed = stock.window.evidence(anchor) && anchor <= stock.window.end - options[factor].pair.horizon_ns;
            const auto score = observed ? std::max(a.value, b.value) : 0.0;
            factors.observed[side][factor] += observed;
            contributions[side][factor].push_back(score);
            if (sink) sink(order.life->order_id, factor, score, observed);
        }
    }
    for (std::size_t side = 0; side < 2; ++side) {
        for (std::size_t factor = 0; factor < options.size(); ++factor) {
            const auto sum = 0.0 + numpy_pairwise_sum(contributions[side][factor]);
            factors.numerators[side][factor] = sum;
            factors.values[side][factor] = factors.denominator ? sum / static_cast<double>(factors.denominator) : opening_missing;
        }
    }
    return result;
}

OpeningBboMatches opening_bbo_matches(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, Integer graph_budget_bytes,
    OpeningWorkerSlots* idle_slots, const OpeningOrderScoreSink& sink, const OpeningBboEvidenceSink& evidence,
    StreamTimings* timings, OpeningBboDiagnostics* diagnostics, OpeningBboReplacementStats* replacement_stats) {
    OpeningGraphBudget budget(graph_budget_bytes);
    BboGraphBudget local(budget, nullptr);
    return match_opening_bbo(stock, moves, options, local, idle_slots, sink, evidence, timings,
        diagnostics, replacement_stats, false);
}

OpeningBboMatches opening_bbo_matches_shared(const OpeningCandidateStock& stock, std::span<const OpeningBboMove> moves,
    const std::array<OpeningBboOptions, opening_bbo_ids.size()>& options, OpeningGraphBudget& budget,
    OpeningWorkerSlots* idle_slots, const OpeningOrderScoreSink& sink, StreamTimings* timings,
    OpeningBboDiagnostics* diagnostics, OpeningBboMemoryGate* gate, bool stream_lanes,
    const std::atomic_bool* f40_finished, bool batch_after_f40) {
    BboGraphBudget local(budget, gate);
    auto matches = match_opening_bbo(stock, moves, options, local, idle_slots, sink, {}, timings, diagnostics,
        nullptr, true, stream_lanes, f40_finished, batch_after_f40);
    if (diagnostics && gate) diagnostics->shared_budget_waits = gate->waits();
    return matches;
}
#endif

}  // namespace sse340
