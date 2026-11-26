#include "opening_response_templates.hpp"
#include "../../native/opening_cpp/opening_response_templates.hpp"

#include "../../native/opening_cpp/opening_math.hpp"
#include "../../native/kernels/response_pruning/causal_window.hpp"

#include <bit>
#include <numeric>
#include <tuple>

namespace sse340 {
namespace {

using Profile = TemplateProfile;
constexpr auto factor_count = opening_template_ids.size();
constexpr std::array new_only{false, false, true, false, true, false, false, false, true, false, true,
    false, true, false, true, false, true, false, false, true, true};
static_assert(new_only.size() == factor_count);
constexpr double tick = 100.0;

constexpr unsigned profile_bit(Profile profile) { return 1U << (static_cast<unsigned>(profile) - 1); }
constexpr auto constant_profiles = profile_bit(Profile::chase) | profile_bit(Profile::active_priority)
    | profile_bit(Profile::retreat);
constexpr auto replacement_profiles = profile_bit(Profile::priority) | profile_bit(Profile::repair_own)
    | profile_bit(Profile::repair_opposite);

std::size_t side_index(Side side) { return side == Side::buy ? 0 : 1; }

double saturation(double value, double scale) {
    return 1.0 - std::exp(-std::max(value, 0.0) / scale);
}

double action_strength(const TemplateAction& action, const TemplateEvent& event, Profile profile) {
    return opening_cpp::template_action_strength<true>(action, event, profile, false);
}

bool passive(const TemplateAction& action, const TemplateEvent& event) {
    const auto sign = static_cast<int>(action.side);
    const auto opponent = action.side == Side::buy ? event.before_ask : event.before_bid;
    return sign * (opponent - action.old_price) > 0.0
        && event.first_trigger != action.old_id && event.second_trigger != action.old_id
        && event.first_trigger != action.order_id && event.second_trigger != action.order_id;
}

struct Choice {
    const TemplateAction* action = nullptr;
    const TemplateEvent* event = nullptr;
    Profile profile{};
    double strength = 0.0, score = 0.0;
};

bool better(const Choice& candidate, const Choice& previous) {
    if (candidate.score != previous.score) return candidate.score > previous.score;
    return candidate.score > 0.0
        && std::tuple(-candidate.event->sequence, candidate.action->sequence, candidate.action->old_id)
         < std::tuple(-previous.event->sequence, previous.action->sequence, previous.action->old_id);
}

struct Decay {
    static constexpr Integer step = 10'000'000;
    std::array<double, opening_pair_window_ns / step + 1> wall{};
    std::array<double, 8192> events{};
    double wall_scale{}, event_scale{};

    double wall_value(Integer elapsed) const {
        return std::exp(-(static_cast<double>(elapsed) / 1e9) / wall_scale);
    }
    double event_value(Integer gap) const { return std::exp(-static_cast<double>(gap) / event_scale); }
    void prepare(const TemplateOptions& options) {
        if (wall_scale != options.wall_scale) {
            wall_scale = options.wall_scale;
            for (std::size_t i = 0; i < wall.size(); ++i) wall[i] = wall_value(static_cast<Integer>(i) * step);
        }
        if (event_scale != options.event_scale) {
            event_scale = options.event_scale;
            for (std::size_t i = 0; i < events.size(); ++i) events[i] = event_value(static_cast<Integer>(i));
        }
    }
    double value(Integer elapsed, Integer gap) const {
        const auto w = elapsed % step == 0 ? wall[elapsed / step] : wall_value(elapsed);
        const auto e = gap < static_cast<Integer>(events.size()) ? events[gap] : event_value(gap);
        return std::sqrt(w * e);
    }
};

std::vector<TemplateAction> make_template_actions(const OpeningCandidateStock& stock,
    const OpeningPairOptions* pair, std::span<const OpeningPairWinner> residual_winners, const TemplateOptions& options) {
    for (auto scale : {options.wall_scale, options.event_scale, options.quantity_scale,
            options.price_scale, options.marketability_scale})
        if (!(scale > 0.0) || !std::isfinite(scale)) throw std::invalid_argument("invalid opening template scale");
    const auto terminal = [&](const Lifecycle& life) {
        return life.terminal_pos == absent ? absent : stock.events[life.terminal_pos].event.seq;
    };
    std::vector<TemplateAction> actions;
    actions.reserve(2 * stock.retreats.size());
    for (const auto& cancel : stock.retreats) {
        const auto& order = stock.orders[cancel.owner];
        const auto& life = *order.life;
        actions.push_back({cancel.owner, life.order_id, life.order_id, cancel.timestamp, cancel.sequence,
            life.submit_seq, terminal(life), order.side, false, 1.0, static_cast<double>(life.price),
            opening_missing, opening_missing, opening_missing, opening_missing, opening_missing,
            static_cast<double>(cancel.quantity) / static_cast<double>(cancel.remaining),
            opening_missing, opening_missing, opening_missing, opening_missing, opening_missing});
    }
    std::vector<OpeningPairWinner> local_winners;
    if (pair) {
        const OpeningMatchOptions match{OpeningPairSequence::both, OpeningPairQuantity::residual, false, false, true};
        local_winners = match_opening_candidates(stock, *pair, match);
        residual_winners = local_winners;
    }
    for (const auto& winner : residual_winners) {
        const auto& edge = winner.candidate;
        const auto& cancel = stock.retreats[edge.retreat];
        const auto& old = *stock.orders[cancel.owner].life;
        const auto& next = stock.orders[edge.replacement];
        const auto& life = *next.life;
        const auto q = static_cast<double>(life.quantity), r = static_cast<double>(cancel.remaining);
        const auto residual = std::abs(std::log(q / r));
        const auto quality = std::max(q, r) / std::min(q, r) - 1.0 > 0.1 ? 0.0
            : std::sqrt(std::exp(-edge.seconds / options.wall_scale) * std::exp(-edge.events / options.event_scale))
                * std::exp(-residual / options.quantity_scale);
        const auto pure = !next.order->has_add();
        const auto sign = static_cast<int>(next.side);
        const auto bbo = next.prestate->before.sides[1 - side_index(next.side)].levels[0].price;
        const auto marketability = [&](Integer price) {
            return std::exp(-std::max(sign * static_cast<double>(bbo - price), 0.0) / (tick * options.marketability_scale));
        };
        const auto active = bbo > 0 ? std::clamp((life.visible_initial_quantity > 0 ? 1.0 : marketability(life.price))
                    - marketability(old.price), 0.0, 1.0) : opening_missing;
        auto chase = saturation(edge.directed, options.price_scale);
        if (pure && options.active_priority_only) chase = active;
        const auto priority = std::isfinite(active) ? std::max(chase, active) : opening_missing;
        actions.push_back({edge.replacement, life.order_id, old.order_id, life.submit_ts, life.submit_seq,
            old.submit_seq, terminal(old), next.side, true, quality, static_cast<double>(old.price),
            static_cast<double>(life.price), pure ? 0.0 : static_cast<double>(next.prestate->qty_ahead),
            chase, active, priority, pure ? 0.0 : saturation(-edge.directed, options.price_scale),
            edge.seconds, edge.events, q, r, edge.residual_distance});
    }
    return actions;
}

TemplateTelemetry score_response_templates(const OpeningReplay& replay, const OpeningCandidateStock& stock,
    const OpeningPairOptions* pair, std::span<const OpeningPairWinner> residual_winners, const TemplateOptions& options,
    const OpeningOrderScoreSink& scores, const TemplateEvidenceSink& evidence, const OpeningPrestate* shared) {
    if (options.horizon_ns < 0) throw std::invalid_argument("invalid opening template horizon");
    auto actions = make_template_actions(stock, pair, residual_winners, options);
    // Local-best actions arrive in old order ID order. Preserve that order within ties.
    std::stable_sort(actions.begin(), actions.end(), [](const auto& a, const auto& b) { return a.owner < b.owner; });
    TemplateTelemetry telemetry;
    telemetry.actions = static_cast<Integer>(actions.size());
    std::vector<TemplateEvent> axis;
    std::array<std::array<std::array<std::vector<std::uint32_t>, 6>, factor_count>, 2> groups;
    visit_opening_template_events(replay, stock.window,
        [&](std::size_t factor, Side side, Profile profile, const TemplateEvent& event) {
            if (axis.empty() || event.sequence != axis.back().sequence) {
                if (!axis.empty() && (event.sequence < axis.back().sequence || event.timestamp < axis.back().timestamp))
                    throw std::logic_error("opening template events are not monotone");
                if (axis.size() == UINT32_MAX) throw std::length_error("opening template event axis is too large");
                axis.push_back(event);
            }
            groups[side_index(side)][factor][static_cast<std::size_t>(profile) - 1]
                .push_back(static_cast<std::uint32_t>(axis.size() - 1));
            ++telemetry.event_assignments;
        }, shared ? shared : stock.owned_prestate.get());
    std::array<std::array<unsigned, factor_count>, 2> populated{};
    for (std::size_t side = 0; side < groups.size(); ++side)
        for (std::size_t factor = 0; factor < factor_count; ++factor)
            for (std::size_t p = 0; p < groups[side][factor].size(); ++p)
                if (!groups[side][factor][p].empty()) populated[side][factor] |= 1U << p;

    thread_local Decay decay;
    decay.prepare(options);
    std::array<std::array<std::vector<double>, factor_count>, 2> contributions;
    auto next = actions.begin();
    for (std::size_t i = 0; i < stock.orders.size(); ++i) {
        const auto& order = stock.orders[i];
        const auto side = side_index(order.side);
        auto after = next;
        while (after != actions.end() && after->owner == i) ++after;
        if (!order.life->count_eligible) {
            next = after;
            continue;
        }
        std::array<Choice, factor_count> winners{};
        for (; next != after; ++next) {
            const auto& action = *next;
            if (!(action.quality > 0.0) || !std::isfinite(action.old_price)) continue;
            const auto terminal = action.old_terminal_sequence == absent ? action.sequence
                : std::min(action.sequence, action.old_terminal_sequence);
            const auto [left, right] = algobench::response_pruning::causal_window_v1(axis.begin(), axis.end(),
                action.timestamp - opening_pair_window_ns, action.timestamp, action.old_submit_sequence, terminal,
                [](const TemplateEvent& e) { return e.timestamp; }, [](const TemplateEvent& e) { return e.sequence; });
            if (left == right) continue;
            const auto first = static_cast<std::uint32_t>(left - axis.begin());
            const auto last = static_cast<std::uint32_t>(right - axis.begin());
            // 仅追价、主动优先和退让的强度与触发事件无关。
            const std::array strength_limit{action.chase, 1.0, action.active_priority, action.retreat, 1.0, 1.0};
            unsigned possible = action.replacement ? replacement_profiles : 0;
            for (auto bits = constant_profiles; bits; bits &= bits - 1) {
                const auto p = std::countr_zero(bits);
                if (strength_limit[p] > 0.0) possible |= 1U << p;
            }
            for (std::size_t factor = 0; factor < factor_count; ++factor) {
                auto& winner = winners[factor];
                if ((new_only[factor] && !action.replacement) || action.quality < winner.score) continue;
                for (auto bits = populated[side][factor] & possible; bits; bits &= bits - 1) {
                    const auto p = std::countr_zero(bits);
                    const auto fixed = strength_limit[p];
                    if (action.quality * fixed < winner.score) continue;
                    const auto& group = groups[side][factor][p];
                    const auto profile = static_cast<Profile>(p + 1);
                    const bool constant = (constant_profiles & (1U << p)) != 0;
                    auto it = std::lower_bound(group.begin(), group.end(), last);
                    while (it != group.begin()) {
                        const auto position = *--it;
                        if (position < first) break;
                        const auto& event = axis[position];
                        if (!passive(action, event)) continue;
                        const auto bound = decay.value(action.timestamp - event.timestamp, action.sequence - event.sequence)
                            * action.quality;
                        if (bound * fixed < winner.score) break;
                        const auto strength = constant ? fixed : action_strength(action, event, profile);
                        if (!(strength > 0.0)) continue;
                        const Choice current{&action, &event, profile, strength, std::clamp(bound * strength, 0.0, 1.0)};
                        if (better(current, winner)) winner = current;
                        if (constant) break;
                    }
                }
            }
        }
        ++telemetry.factors.denominator;
        ++telemetry.factors.orders[side];
        const auto observed = stock.window.evidence(order.life->submit_ts)
            && order.life->submit_ts <= stock.window.end - options.horizon_ns;
        for (std::size_t j = 0; j < factor_count; ++j) {
            const auto& winner = winners[j];
            if (winner.score > 0.0) {
                ++telemetry.nonzero[j];
                if (evidence) evidence(order.life->order_id, j,
                    {*winner.event, *winner.action, winner.profile, winner.strength, winner.score});
            }
            if (observed) {
                ++telemetry.factors.observed[side][j];
                contributions[side][j].push_back(winner.score);
            }
            if (scores) scores(order.life->order_id, j, observed ? winner.score : 0.0, observed);
        }
    }
    for (std::size_t side = 0; side < 2; ++side) {
        for (std::size_t j = 0; j < factor_count; ++j) {
            const auto sum = 0.0 + opening_cpp::opening_math::numpy_pairwise_sum(contributions[side][j]);
            telemetry.factors.numerators[side][j] = sum;
            telemetry.factors.values[side][j] = telemetry.factors.denominator
                ? sum / static_cast<double>(telemetry.factors.denominator) : opening_missing;
        }
    }
    return telemetry;
}

}  // namespace

std::vector<TemplateAction> opening_template_actions(const OpeningCandidateStock& stock,
    const OpeningPairOptions& pair, const TemplateOptions& options) {
    return make_template_actions(stock, &pair, {}, options);
}

TemplateTelemetry opening_response_templates(const OpeningReplay& replay, const OpeningCandidateStock& stock,
    const OpeningPairOptions& pair, const TemplateOptions& options, const OpeningOrderScoreSink& scores,
    const TemplateEvidenceSink& evidence, const OpeningPrestate* shared) {
    return score_response_templates(replay, stock, &pair, {}, options, scores, evidence, shared);
}

TemplateTelemetry opening_response_templates_from_pairs(const OpeningReplay& replay, const OpeningCandidateStock& stock,
    std::span<const OpeningPairWinner> residual_winners, const TemplateOptions& options,
    const OpeningOrderScoreSink& scores, const TemplateEvidenceSink& evidence, const OpeningPrestate* shared) {
    return score_response_templates(replay, stock, nullptr, residual_winners, options, scores, evidence, shared);
}

}  // namespace sse340
