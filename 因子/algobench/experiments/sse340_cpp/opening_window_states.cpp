#include "opening_window_states.hpp"
#include "../../native/opening_cpp/opening_window_states.hpp"

namespace sse340 {
namespace {
using opening_cpp::window_states::Observation;
using opening_cpp::window_states::Quote;
using opening_cpp::window_states::best_quote;
using opening_cpp::window_states::reduce_window_states;
using opening_cpp::window_states::require_scales;

Quote quote(const BookState& book) {
    const auto [bid, bid_qty] = book.sides[0].levels[0];
    const auto [ask, ask_qty] = book.sides[1].levels[0];
    return best_quote(bid, bid_qty, ask, ask_qty);
}

std::vector<Observation> observations(const OpeningReplay& replay, const Window& window) {
    std::vector<Observation> result;
    Integer previous = absent;
    for (const auto& row : replay.states) {
        if (row.event_pos == previous) continue;
        previous = row.event_pos;
        if (!window.evidence(row.ts)) continue;
        const auto& item = replay.events[row.event_pos];
        const bool trade = item.event.kind == Kind::trade;
        auto direction = trade ? item.vendor_side : Side::unknown;
        result.push_back({row.ts, trade ? item.event.price : 0, quote(row.before), quote(row.after), static_cast<int>(direction)});
    }
    return result;
}
}  // namespace

OpeningWindowStates opening_window_states(const OpeningReplay& replay, const Window& window,
    double tick, double lambda, OpeningPricePath* path) {
    require_scales(tick, lambda);
    return reduce_window_states<OpeningWindowStates>(observations(replay, window), window.start, window.end,
        tick, lambda, path);
}

}  // namespace sse340
