#include "opening_candidates.hpp"

#include "../szse344_cpp/opening_math.hpp"
#include "../../native/kernels/response_pruning/causal_window.hpp"
#include "../../native/kernels/response_pruning/impact_query_v1.hpp"

#include <mutex>
#include <optional>
#include <tuple>

namespace sse340 {
namespace {

using szse344::opening_math::depth_log;
using szse344::opening_math::phase_exp;
constexpr double tick = 100.0;

std::size_t side_index(Side side) { return side == Side::buy ? 0 : 1; }

double saturation(double distance, double scale) {
    if (!std::isfinite(distance)) return opening_missing;
    return 1.0 - std::exp(-std::max(distance, 0.0) / scale);
}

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

bool better(const OpeningCandidateStock& stock, const OpeningPairWinner& candidate,
    const OpeningPairWinner& previous) {
    if (candidate.score != previous.score) return candidate.score > previous.score;
    const auto& lhs = *stock.orders[candidate.candidate.replacement].life;
    const auto& rhs = *stock.orders[previous.candidate.replacement].life;
    return std::tie(candidate.candidate.seconds, lhs.submit_seq, lhs.order_id)
         < std::tie(previous.candidate.seconds, rhs.submit_seq, rhs.order_id);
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
            const auto sum = 0.0 + szse344::opening_math::numpy_pairwise_sum(contributions[side][j]);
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

OpeningCandidateCounts visit_opening_candidates(const OpeningCandidateStock& stock, const OpeningPairOptions& options,
    const OpeningCandidateVisitor& visitor) {
    validate(options);
    OpeningCandidateCounts counts;
    for (std::size_t c = 0; c < stock.retreats.size(); ++c) {
        const auto& retreat = stock.retreats[c];
        const auto& old = stock.orders[retreat.owner];
        const auto& axis = stock.replacement_axes[side_index(old.side)];
        const auto first = std::partition_point(axis.begin(), axis.end(), [&](std::size_t i) {
            const auto& life = *stock.orders[i].life;
            return life.submit_ts < retreat.timestamp - options.candidate_window_ns
                || life.submit_seq <= old.life->submit_seq;
        });
        const auto last = std::upper_bound(first, axis.end(), retreat.timestamp + options.candidate_window_ns,
            [&](Integer ts, std::size_t i) { return ts < stock.orders[i].life->submit_ts; });
        counts.window += last - first;
        for (auto it = first; it != last; ++it) {
            const auto& replacement = stock.orders[*it];
            const auto& life = *replacement.life;
            const bool cancel_first = life.submit_seq > retreat.sequence;
            if (life.submit_seq == retreat.sequence) continue;
            if (!cancel_first && life.terminal_pos != absent
                    && stock.events[life.terminal_pos].event.seq <= retreat.sequence
                    && (life.first_trade == absent || stock.events[life.first_trade].event.seq > retreat.sequence)) continue;
            const auto size = static_cast<double>(life.quantity);
            const auto cancelled = static_cast<double>(retreat.quantity);
            const auto remaining = static_cast<double>(retreat.remaining);
            const auto reference = ratio_distance(size, cancelled) <= ratio_distance(size, remaining) ? cancelled : remaining;
            if (std::max(size, reference) > std::min(size, reference) * (1.0 + options.quantity_gate)) continue;
            const auto directed = static_cast<int>(old.side) * (static_cast<double>(life.price)
                - static_cast<double>(old.life->price)) / tick;
            const auto opponent = replacement.prestate->before.sides[1 - side_index(old.side)].levels[0].price;
            if (replacement.order->has_add() && opponent <= 0) continue;
            const bool special = !replacement.order->has_add()
                || (opponent > 0 && static_cast<int>(old.side) * (opponent - life.price) <= 0);
            if (!special && std::abs(directed) > options.limit_price_gate) continue;
            std::array<double, 3> quantities{(size + 1e-12) / (cancelled + 1e-12),
                (size + 1e-12) / (remaining + 1e-12), size / reference};
            depth_log(quantities);
            const auto seq_gap = std::abs(life.submit_seq - retreat.sequence);
            const OpeningCandidate candidate{c, *it, pair_seconds(life.submit_ts - retreat.timestamp),
                static_cast<double>(seq_gap - 1), directed, special ? opening_missing : std::abs(directed),
                special ? 0.0 : opening_missing,
                std::abs(quantities[0]), std::abs(quantities[1]), std::abs(quantities[2])};
            ++counts.admitted;
            if (cancel_first) ++counts.cancel_first;
            else ++counts.replacement_first;
            if (visitor) visitor(candidate);
        }
    }
    return counts;
}

std::vector<OpeningPairWinner> match_opening_candidates(const OpeningCandidateStock& stock,
    const OpeningPairOptions& options, const OpeningMatchOptions& match, const OpeningPairTransform& transform) {
    std::vector<OpeningPairWinner> best(stock.retreats.size());
    for (auto& value : best) value.score = -1.0;
    visit_opening_candidates(stock, options, [&](const OpeningCandidate& candidate) {
        auto score = score_pair(stock, candidate, options, match);
        if (!std::isfinite(score.score)) return;
        if (transform) score.score = transform(candidate, score.score);
        if (std::isfinite(score.score) && better(stock, score, best[candidate.retreat]))
            best[candidate.retreat] = score;
    });
    std::erase_if(best, [](const auto& row) { return row.score < 0.0; });
    std::sort(best.begin(), best.end(), [&](const auto& a, const auto& b) {
        const auto& left = stock.retreats[a.candidate.retreat];
        const auto& right = stock.retreats[b.candidate.retreat];
        return std::tie(stock.orders[left.owner].life->order_id, left.sequence)
             < std::tie(stock.orders[right.owner].life->order_id, right.sequence);
    });
    return best;
}

OpeningFactorReduction<opening_repost_ids.size()> opening_repost_factors(const OpeningCandidateStock& stock,
    const OpeningRepostOptions& options, const OpeningOrderScoreSink& sink, const OpeningPairEvidenceSink& evidence) {
    constexpr auto n = opening_repost_ids.size();
    using Sequence = OpeningPairSequence;
    using Quantity = OpeningPairQuantity;
    std::vector<std::array<AttributedScore, n>> output(stock.orders.size());
    const auto& pair = options.pair;
    for (double scale : {options.same_level_scale, options.price_scale, options.queue_scale}) {
        if (!(scale > 0.0) || !std::isfinite(scale)) throw std::invalid_argument("invalid opening repost scale");
    }
    std::vector<std::optional<std::pair<double, double>>> execution(stock.orders.size());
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

    // A cancellation owns its local-best reduction. Keep only one set of
    // winners live and reuse the two quantity kernels across all reposts.
    std::array<OpeningPairWinner, n> winners{};
    const auto reset = [&] { for (auto& winner : winners) winner.score = -1.0; };
    reset();
    std::size_t current = stock.retreats.size();
    double urgency = 0.0;
    const auto output_winner = [&](std::size_t factor, const OpeningPairWinner& winner) {
        const auto& cancel = stock.retreats[winner.candidate.retreat];
        for (auto i : {cancel.owner, winner.candidate.replacement})
            output[i][factor].consider(winner.score, cancel.timestamp);
        if (evidence) evidence(factor, winner);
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
    const auto consider = [&](std::size_t j, OpeningPairWinner row, double weight = 1.0) {
        row.score *= weight;
        if (std::isfinite(row.score) && better(stock, row, winners[j])) winners[j] = row;
    };
    const OpeningMatchOptions soft{Sequence::both, Quantity::cancelled, true, false, true};
    const OpeningMatchOptions residual{Sequence::both, Quantity::residual, false, false, true};
    visit_opening_candidates(stock, pair, [&](const OpeningCandidate& edge) {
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
        const auto cancelled = score_pair(stock, edge, pair, soft);
        if (std::isfinite(cancelled.score)) {
            consider(cancel_first ? 0 : 1, cancelled);
            consider(2, cancelled);
            consider(3, cancelled, urgency);
        }
        const auto plain = score_pair(stock, edge, pair, residual);
        if (!std::isfinite(plain.score)) return;
        // Keep the price multiplication last, as in score_candidate_components.
        auto priced = plain;
        std::array<double, 1> price{std::isfinite(edge.adverse_gap)
            ? -edge.adverse_gap / pair.marketability_scale : -edge.price_distance / pair.price_scale};
        phase_exp(price);
        priced.price = price[0];
        consider(4, priced, power(priced.price, pair.price_weight));
        consider(5, plain, std::exp(-std::abs(edge.directed) / options.same_level_scale));
        consider(6, plain, saturation(-edge.directed, options.price_scale));
        consider(7, plain, saturation(edge.directed, options.price_scale));
        consider(8, plain);
        if (cancel_first) {
            const auto [marketability, speed] = execution_features(edge.replacement);
            auto active = plain;
            active.score *= marketability;
            consider(12, active, speed);
        }
    });
    flush();
    return summarize<n>(stock, output, pair.horizon_ns, sink);
}

class OpeningResponseIndex {
public:
    std::vector<Integer> time, sequence, offsets{0}, trigger_ids;
    std::array<std::array<std::vector<double>, 12>, 2> strengths;

    algobench::response_pruning::TriggerAxis triggers() const { return {offsets, trigger_ids}; }

    const algobench::response_pruning::ExclusionIndexV1& exclusions(std::size_t side, std::size_t rule) const {
        auto& lane = lanes_[side][rule];
        std::call_once(lane.initialized, [&] { lane.index.emplace(triggers(), strengths[side][rule]); });
        return *lane.index;
    }

private:
    struct Lane {
        std::once_flag initialized;
        std::optional<algobench::response_pruning::ExclusionIndexV1> index;
    };
    mutable std::array<std::array<Lane, 12>, 2> lanes_;
};

std::shared_ptr<const OpeningResponseIndex> prepare_opening_response_index(
    const OpeningReplay& replay, const Window& window, const OpeningPrestate* shared) {
    auto index = std::make_shared<OpeningResponseIndex>();
    visit_opening_impacts(replay, window, [&](const OpeningImpact& impact) {
        if (impact.response_side == Side::buy) {
            index->time.push_back(impact.timestamp);
            index->sequence.push_back(impact.sequence);
            index->trigger_ids.push_back(impact.trigger_first);
            if (impact.trigger_second > 0 && impact.trigger_second != impact.trigger_first)
                index->trigger_ids.push_back(impact.trigger_second);
            index->offsets.push_back(static_cast<Integer>(index->trigger_ids.size()));
        }
        for (std::size_t j = 0; j < 12; ++j)
            index->strengths[side_index(impact.response_side)][j].push_back(impact.values[j]);
    }, shared);
    if (index->time.size() >= INT32_MAX || !std::is_sorted(index->time.begin(), index->time.end())
            || !std::is_sorted(index->sequence.begin(), index->sequence.end()))
        throw std::logic_error("opening response requires a monotone 32-bit event axis");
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

double scalar_decay(Integer time_gap, Integer sequence_gap, const OpeningResponseOptions& options) {
    return hybrid_decay(time_gap, sequence_gap, options.wall_scale, options.event_scale, options.power);
}

std::array<double, 3> response_profile(const OpeningCandidateStock& stock, const OpeningCandidate& candidate,
    const OpeningResponseOptions& options) {
    const auto& cancel = stock.retreats[candidate.retreat];
    const auto& old = stock.orders[cancel.owner];
    const auto& next = stock.orders[candidate.replacement];
    auto chase = saturation(candidate.directed, options.price_scale);
    const auto shrink = saturation(static_cast<double>(std::max<Integer>(cancel.remaining - next.life->quantity, 0))
        / static_cast<double>(cancel.remaining), options.quantity_reduction_scale);
    const auto retreat = next.order->has_add()
        ? std::max(saturation(-candidate.directed, options.price_scale), shrink)
        : numpy_saturation(static_cast<double>(std::max<Integer>(cancel.remaining - next.life->quantity, 0))
            / static_cast<double>(cancel.remaining), options.quantity_reduction_scale);
    if (!next.order->has_add() && options.active_priority_only) {
        const auto opponent = next.prestate->before.sides[1 - side_index(old.side)].levels[0].price;
        chase = opponent > 0 ? numpy_saturation(static_cast<int>(old.side) * static_cast<double>(opponent - old.life->price),
            tick * options.marketability_scale) : opening_missing;
    }
    const auto before = cancel.prestate->qty_ahead, after = next.prestate->qty_ahead;
    const auto queue = before > 0 && after >= 0
        ? saturation(static_cast<double>(std::max<Integer>(before - after, 0)) / static_cast<double>(before),
            options.queue_improvement_scale) : 0.0;
    return {chase, retreat, queue};
}

OpeningChainLink score_responses(const OpeningCandidateStock& stock, const OpeningPairWinner& edge,
    const OpeningResponseIndex& index, const OpeningResponseOptions& options, bool unified) {
    OpeningChainLink output{edge, {}, options.no_shock_score};
    const auto& cancel = stock.retreats[edge.candidate.retreat];
    const auto& old = stock.orders[cancel.owner];
    const auto& next = stock.orders[edge.candidate.replacement];
    const auto time = std::min(cancel.timestamp, next.life->submit_ts);
    const auto sequence = std::min(cancel.sequence, next.life->submit_seq);
    const auto [first, last] = query::causal_window_v1(index.time.begin(), index.time.end(),
        std::max(stock.window.start, time - options.lookback_ns), time, std::numeric_limits<Integer>::min(), sequence,
        [](Integer ts) { return ts; }, [&](const Integer& ts) { return index.sequence[&ts - index.time.data()]; });
    const auto left = static_cast<std::int32_t>(first - index.time.begin());
    const auto right = static_cast<std::int32_t>(last - index.time.begin());
    if (left == right) return output;
    const auto action = response_profile(stock, edge.candidate, options);
    const auto side = side_index(old.side);
    const auto triggers = index.triggers();
    const query::ExcludedTriggers excluded{old.life->order_id, next.life->order_id, true};
    const auto decay = [&](auto i) { return scalar_decay(time - index.time[i], sequence - index.sequence[i], options); };
    std::array<query::ImpactChoiceV1, 6> best{};
    for (std::size_t rule = unified ? 0 : 4; rule < profile_for_rule.size(); ++rule) {
        const auto weight = std::clamp(edge.score * action[profile_for_rule[rule]], 0.0, 1.0);
        if (!(weight > 0.0)) continue;
        const auto& strength = index.strengths[side][rule];
        query::ImpactChoiceV1 hit;
        const auto score_at = [&](auto i) {
            if (i >= 0 && strength[i] > 0.0)
                hit.consider(std::clamp(strength[i] * decay(i) * weight, 0.0, 1.0),
                    index.sequence[i], rule_precedence[rule]);
        };
        constexpr std::int32_t block = 128;
        for (auto end = right; end > left;) {
            const auto start = std::max(left, end - block);
            if (right - left > block) {
                const auto max = index.exclusions(side, rule).query(start, end, excluded);
                if (max < 0) {
                    end = start;
                    continue;
                }
                const auto upper = std::clamp(strength[max] * decay(end - 1) * weight, 0.0, 1.0);
                if (upper < hit.value) {
                    end = start;
                    continue;
                }
                score_at(max);
            }
            for (auto i = end; i > start;) {
                --i;
                if (!triggers.contains(i, excluded.first) && !triggers.contains(i, excluded.second)) score_at(i);
            }
            end = start;
        }
        if (hit.kind < 0) continue;
        if (unified) output.unified_response = std::max(output.unified_response, hit.value);
        if (rule < 4) continue;
        const auto factor = factor_for_rule[rule];
        best[factor].consider(hit.value, hit.sequence, hit.kind);
        if (best[factor].kind == hit.kind && best[factor].sequence == hit.sequence)
            output.responses[factor] = {hit.sequence, static_cast<std::int32_t>(rule), hit.value};
    }
    return output;
}

}  // namespace

std::vector<OpeningChainLink> complete_opening_chain_links(const OpeningCandidateStock& stock,
    std::span<const OpeningPairWinner> winners, const OpeningResponseIndex& index, const OpeningResponseOptions& options) {
    validate_response(options);
    std::vector<OpeningChainLink> links;
    links.reserve(winners.size());
    for (const auto& winner : winners) links.push_back(score_responses(stock, winner, index, options, true));
    return links;
}

OpeningFactorReduction<opening_impact_response_ids.size()> opening_impact_responses(const OpeningCandidateStock& stock,
    const OpeningPairOptions& pair, const OpeningResponseIndex& index, const OpeningResponseOptions& options,
    const OpeningOrderScoreSink& sink, const OpeningImpactEvidenceSink& evidence) {
    validate_response(options);
    constexpr auto n = opening_impact_response_ids.size();
    std::array<OpeningPairWinner, n> selected{};
    std::array<OpeningResponseEvidence, n> hits{};
    std::vector<std::array<AttributedScore, n>> output(stock.orders.size());
    const auto reset = [&] { for (auto& winner : selected) winner.score = -1.0; };
    reset();
    std::size_t current = stock.retreats.size();
    const auto flush = [&] {
        for (std::size_t j = 0; j < n; ++j) {
            const auto& winner = selected[j];
            if (winner.score < 0.0) continue;
            const auto& cancel = stock.retreats[winner.candidate.retreat];
            const auto& order = *stock.orders[winner.candidate.replacement].life;
            const auto time = std::min(cancel.timestamp, order.submit_ts);
            output[cancel.owner][j].consider(winner.score, time);
            output[winner.candidate.replacement][j].consider(winner.score, time);
            if (evidence) evidence(j, winner, hits[j]);
        }
    };
    const OpeningMatchOptions match{OpeningPairSequence::both, OpeningPairQuantity::either, false, false, false};
    visit_opening_candidates(stock, pair, [&](const auto& candidate) {
        if (current != candidate.retreat) {
            flush();
            reset();
            current = candidate.retreat;
        }
        const auto quality = score_pair(stock, candidate, pair, match);
        // Every response multiplies the link quality by factors in [0, 1].
        if (std::all_of(selected.begin(), selected.end(), [&](const auto& prior) { return prior.score > quality.score; }))
            return;
        const auto response = score_responses(stock, quality, index, options, false);
        for (std::size_t j = 0; j < n; ++j) {
            auto edge = quality;
            edge.score = response.responses[j].score;
            if (better(stock, edge, selected[j])) {
                selected[j] = edge;
                hits[j] = response.responses[j];
            }
        }
    });
    flush();
    return summarize<n>(stock, output, options.horizon_ns, sink);
}

}  // namespace sse340
