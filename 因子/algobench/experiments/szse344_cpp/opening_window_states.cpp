#include "opening_window_states.hpp"
#include "opening_prestate.hpp"
#include "../../native/opening_cpp/opening_window_states.hpp"

namespace szse344 {
namespace {
using opening_cpp::window_states::Observation;
using opening_cpp::window_states::Quote;
using opening_cpp::window_states::best_quote;
using opening_cpp::window_states::reduce_window_states;
using opening_cpp::window_states::require_scales;
using opening_cpp::window_states::second;

constexpr auto open = (9 * 3600 + 30 * 60) * second;

Quote quote(const OpeningBestQuotes& book) {
    const auto [bid, bid_qty] = book.bid;
    const auto [ask, ask_qty] = book.ask;
    return best_quote(bid, bid_qty, ask, ask_qty);
}

std::vector<Observation> observations(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
        const OpeningPrestate* tape) {
    std::optional<OpeningReplay> replay;
    if (!tape) replay.emplace(events, plan, day);
    std::vector<Observation> result;
    result.reserve(events.size());
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        const auto [first, other] = plan.slots[i];
        if (event.timestamp < day + open || !is_observable_opening_event(event, plan.orders[first])) {
            if (replay) replay->apply_next();
            continue;
        }
        const auto before = quote(tape ? tape->quotes(i) : best_quotes(replay->depth()));
        if (replay) replay->apply_next();
        const auto trade = event.kind == Kind::trade;
        const auto direction = trade ? (plan.orders[first].event > plan.orders[other].event ? 1 : -1) : 0;
        const auto after = quote(tape ? tape->quotes(i + 1) : best_quotes(replay->depth()));
        result.push_back({event.timestamp, trade ? event.price : 0, before, after, direction});
    }
    const auto earlier = [](const auto& lhs, const auto& rhs) { return lhs.timestamp < rhs.timestamp; };
    if (!std::is_sorted(result.begin(), result.end(), earlier)) std::stable_sort(result.begin(), result.end(), earlier);
    return result;
}
}  // namespace

OpeningWindowStates opening_window_states(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, double tick, double lambda, const OpeningPrestate* tape) {
    require_scales(tick, lambda);
    const auto rows = observations(events, plan, day, tape);
    if (rows.empty()) return {};
    const auto start = day + open;
    return reduce_window_states<OpeningWindowStates>(rows, start, start + 300 * second, tick, lambda);
}

}  // namespace szse344
