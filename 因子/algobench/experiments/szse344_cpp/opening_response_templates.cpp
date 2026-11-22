#include "opening_response_templates.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdlib>
#include <future>
#include <iostream>
#include <limits>
#include <memory>
#include <stdexcept>
#include <syncstream>
#include <tuple>

namespace szse344 {
namespace {
using Profile = TemplateProfile;
constexpr auto factor_count = opening_template_columns.size();
constexpr auto second = 1000000000LL;
constexpr auto opening = (9 * 3600 + 30 * 60) * second;
constexpr auto event_wall = 3110000000LL;
constexpr std::array new_only{false, false, true, false, true, false, false, false, true, false, true,
    false, true, false, true, false, true, false, false, true, true};
static_assert(new_only.size() == factor_count);

std::size_t side_index(Side side) { return side == Side::buy ? 0 : 1; }

double action_strength(const TemplateAction& action, const TemplateEvent& event, Profile profile) {
    constexpr auto missing = std::numeric_limits<double>::quiet_NaN();
    if (profile == Profile::chase) return action.chase;
    if (profile == Profile::active_priority) return action.active_priority;
    if (profile == Profile::retreat) return action.retreat;
    if (profile == Profile::priority) {
        if (!action.replacement || !std::isfinite(action.chase) || action.new_ahead < 0
                || !std::isfinite(event.trigger_price) || event.trigger_quantity < 0
                || action.side != event.trigger_side) return missing;
        const auto sign = static_cast<int>(action.side);
        if (sign * (event.trigger_price - action.old_price) <= 0) return 0.0;
        const auto old_ahead = action.new_ahead + event.trigger_quantity;
        const auto queue = (old_ahead - action.new_ahead) / std::max(old_ahead, 1.0);
        return std::max(action.chase, std::clamp(queue, 0.0, 1.0));
    }
    if (!action.replacement || action.market || !std::isfinite(action.new_price)) return missing;
    const bool own = profile == Profile::repair_own;
    const bool bid = own == (action.side == Side::buy);
    const auto before = bid ? event.before_bid : event.before_ask;
    const auto after = bid ? event.after_bid : event.after_ask;
    const auto target = after + (action.old_price - before);
    const auto old_error = std::abs(action.old_price - target);
    if (old_error < 1.0) return 0.0;
    return std::clamp((old_error - std::abs(action.new_price - target)) / std::max(old_error, 1.0), 0.0, 1.0);
}

bool passive_match(const TemplateAction& action, const TemplateEvent& event) {
    const auto sign = static_cast<int>(action.side);
    const auto opponent = action.side == Side::buy ? event.before_ask : event.before_bid;
    return event.sequence > action.old_submit_sequence
        && event.sequence < action.sequence
        && (action.old_terminal_sequence < 0 || event.sequence < action.old_terminal_sequence)
        && sign * (opponent - action.old_price) > 0
        && event.first_trigger != action.old_id && event.second_trigger != action.old_id
        && event.first_trigger != action.id && event.second_trigger != action.id;
}

bool better(const TemplateEvidence& evidence, const TemplateEvidence& previous) {
    return evidence.score > previous.score || (evidence.score > 0.0 && evidence.score == previous.score
        && std::tuple(-evidence.event_sequence, evidence.action_sequence, evidence.old_id)
         < std::tuple(-previous.event_sequence, previous.action_sequence, previous.old_id));
}

struct EventGroup {
    std::vector<std::uint32_t> positions;
    bool monotone = true;
};

using Groups = std::array<std::array<std::array<EventGroup, 6>, factor_count>, 2>;
using Scores = std::array<TemplateEvidence, factor_count>;

struct TemplateDecay {
    static constexpr std::int64_t clock_tick = 10'000'000;
    std::array<double, event_wall / clock_tick + 1> wall{};
    std::array<double, 8192> events{};
    double wall_scale = 0.0, event_scale = 0.0;

    static double by_wall(std::int64_t elapsed, double scale) {
        return std::exp(-(static_cast<double>(elapsed) / 1e9) / scale);
    }

    static double by_event(std::int64_t gap, double scale) {
        return std::exp(-static_cast<double>(gap) / scale);
    }

    void prepare(double wall_seconds, double event_count) {
        if (wall_scale != wall_seconds) {
            wall_scale = wall_seconds;
            for (std::size_t i = 0; i < wall.size(); ++i) wall[i] = by_wall(i * clock_tick, wall_scale);
        }
        if (event_scale != event_count) {
            event_scale = event_count;
            for (std::size_t i = 0; i < events.size(); ++i) events[i] = by_event(i, event_scale);
        }
    }

    double wall_at(std::int64_t elapsed) const {
        if (0 <= elapsed && elapsed <= event_wall && elapsed % clock_tick == 0) return wall[elapsed / clock_tick];
        return by_wall(elapsed, wall_scale);
    }

    double event_at(std::int64_t gap) const {
        if (0 <= gap && gap < static_cast<std::int64_t>(events.size())) return events[gap];
        return by_event(gap, event_scale);
    }
};
}  // namespace

TemplateTelemetry opening_response_templates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions candidates, std::span<const std::byte> signature, const TemplateOptions& options,
    const OpeningOrderScoreSink& sink, const TemplateEvidenceSink& evidence,
    const OpeningCandidateStock* prepared, const OpeningPrestate* tape, std::counting_semaphore<16>* idle_slots) {
    for (double scale : {options.wall, options.events, options.price, options.marketability}) {
        if (!std::isfinite(scale) || scale <= 0) throw std::invalid_argument("opening response template scales must be positive");
    }
    if (!sink || options.memory_limit <= 0 || options.horizon_ns < 0 || options.horizon_ns > 300 * second + 1) {
        throw std::invalid_argument("invalid opening response template configuration");
    }
    using Clock = std::chrono::steady_clock;
    const auto started = Clock::now();
    auto actions = opening_template_actions(events, plan, day, candidates, signature, options, prepared, idle_slots);
    const auto actions_ready = Clock::now();
    TemplateTelemetry telemetry{0, static_cast<std::int64_t>(actions.actions.size()), {}};
    if (static_cast<__int128>(actions.orders.size()) * sizeof(Scores) > options.memory_limit / 3) {
        throw std::length_error("opening response scores exceed the recorded byte budget");
    }
    std::vector<TemplateEvent> axis;
    Groups groups;
    visit_opening_template_events(events, plan, day,
        [&](std::size_t factor, Side side, Profile profile, const TemplateEvent& event) {
            if (axis.empty() || axis.back().sequence != event.sequence) axis.push_back(event);
            if (axis.size() > std::numeric_limits<std::uint32_t>::max()
                    || (static_cast<__int128>(axis.capacity()) * sizeof(TemplateEvent)
                        + static_cast<__int128>(++telemetry.event_assignments) * 2 * sizeof(std::uint32_t)) > options.memory_limit / 3) {
                throw std::length_error("opening response events exceed the recorded byte budget");
            }
            auto& group = groups[side_index(side)][factor][static_cast<int>(profile) - 1];
            group.positions.push_back(axis.size() - 1);
        }, tape);
    const auto time_order = [&](auto a, auto b) {
        return std::tie(axis[a].timestamp, axis[a].sequence) < std::tie(axis[b].timestamp, axis[b].sequence);
    };
    for (auto& side : groups) {
        for (auto& factor : side) {
            for (auto& group : factor) {
                if (!std::is_sorted(group.positions.begin(), group.positions.end(), time_order)) {
                    std::sort(group.positions.begin(), group.positions.end(), time_order);
                    group.monotone = std::is_sorted(group.positions.begin(), group.positions.end(),
                        [&](auto a, auto b) { return axis[a].sequence < axis[b].sequence; });
                }
            }
        }
    }
    const auto events_ready = Clock::now();
    thread_local TemplateDecay local_decay;
    local_decay.prepare(options.wall, options.events);
    const auto& decay = local_decay;
    std::vector<Scores> output(actions.orders.size());
    const auto score_action = [&](const TemplateAction& action) {
        if (!std::isfinite(action.quality) || action.quality <= 0.0 || !std::isfinite(action.old_price)) return;
        const auto& side = groups[side_index(action.side)];
        auto& scores = output[action.position];
        for (std::size_t factor = 0; factor < side.size(); ++factor) {
            if (new_only[factor] && !action.replacement) continue;
            for (std::size_t k = 0; k < side[factor].size(); ++k) {
                const auto profile = static_cast<Profile>(k + 1);
                const auto& group = side[factor][k];
                if (group.positions.empty()) continue;
                const bool constant = profile == Profile::chase || profile == Profile::active_priority || profile == Profile::retreat;
                if (constant && !(action_strength(action, axis[group.positions.front()], profile) > 0.0)) continue;
                auto first = std::lower_bound(group.positions.begin(), group.positions.end(), action.timestamp - event_wall,
                    [&](auto index, auto time) { return axis[index].timestamp < time; });
                auto last = std::upper_bound(first, group.positions.end(), action.timestamp,
                    [&](auto time, auto index) { return time < axis[index].timestamp; });
                if (group.monotone) {
                    first = std::upper_bound(first, last, action.old_submit_sequence,
                        [&](auto seq, auto index) { return seq < axis[index].sequence; });
                    const auto limit = action.old_terminal_sequence < 0 ? action.sequence
                        : std::min(action.sequence, action.old_terminal_sequence);
                    last = std::lower_bound(first, last, limit,
                        [&](auto index, auto seq) { return axis[index].sequence < seq; });
                }
                while (last > first) {
                    const auto& event = axis[*--last];
                    if (!passive_match(action, event)) continue;
                    const auto strength = action_strength(action, event, profile);
                    if (!(strength > 0.0) || !std::isfinite(strength)) continue;
                    const auto wall = decay.wall_at(action.timestamp - event.timestamp);
                    const auto event_decay = decay.event_at(action.sequence - event.sequence);
                    const auto value = std::clamp(std::sqrt(wall * event_decay) * action.quality * strength, 0.0, 1.0);
                    const TemplateEvidence current{event.sequence, action.sequence, action.old_id, strength, value, profile};
                    if (better(current, scores[factor])) scores[factor] = current;
                    if (constant && group.monotone) break;
                }
            }
        }
    };
    std::ptrdiff_t borrowed = 0;
    const auto return_slots = [&](auto* slots) { if (borrowed) slots->release(borrowed); };
    std::unique_ptr<std::counting_semaphore<16>, decltype(return_slots)> permits(idle_slots, return_slots);
    if (idle_slots && telemetry.event_assignments >= 1'000'000 && actions.actions.size() >= 8192) {
        while (borrowed < 7 && idle_slots->try_acquire()) ++borrowed;
    }
    const auto workers = static_cast<std::size_t>(borrowed + 1);
    if (borrowed) {
        // An order's actions all reach the same worker in their original order.
        const auto score_orders = [&](std::size_t worker) {
            for (const auto& action : actions.actions) {
                if (action.position % workers == worker) score_action(action);
            }
        };
        std::vector<std::future<void>> tasks;
        tasks.reserve(borrowed);
        for (std::size_t worker = 1; worker < workers; ++worker) {
            tasks.push_back(std::async(std::launch::async, score_orders, worker));
        }
        score_orders(0);
        for (auto& task : tasks) task.get();
        permits.reset();
    } else {
        for (const auto& action : actions.actions) score_action(action);
    }
    if (std::getenv("SIRUI_SZSE344_TRACE_STAGES")) {
        const auto ns = [](auto elapsed) { return std::chrono::duration_cast<std::chrono::nanoseconds>(elapsed).count(); };
        std::osyncstream(std::clog) << "SZSE344_TEMPLATE_WORK " << ns(actions_ready - started) << ' '
            << ns(events_ready - actions_ready) << ' ' << ns(Clock::now() - events_ready) << ' ' << workers << std::endl;
    }
    const auto start = day + opening, end = start + 300 * second;
    for (std::size_t i = 0; i < actions.orders.size(); ++i) {
        const auto& order = actions.orders[i];
        const bool observed = start <= order.timestamp && order.timestamp < end && order.timestamp <= end - options.horizon_ns;
        for (std::size_t factor = 0; factor < factor_count; ++factor) {
            const auto& winner = output[i][factor];
            telemetry.nonzero[factor] += winner.score > 0.0;
            if (evidence && winner.score > 0.0) evidence(order.id, factor, winner);
            sink(order.id, factor, observed ? winner.score : 0.0, observed);
        }
    }
    return telemetry;
}

}  // namespace szse344
