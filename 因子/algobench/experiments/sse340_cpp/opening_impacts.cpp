#include "opening_impacts.hpp"
#include "../szse344_cpp/opening_math.hpp"

#include <deque>
#include <numeric>
#include <stdexcept>

namespace sse340 {
namespace {
namespace opening_math = szse344::opening_math;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

struct QuoteLevel {
    Integer price, quantity, top_quantity;
};

struct Snapshot {
    QuoteLevel bid, ask;
    double spread, imbalance, microprice;
    OpeningEventState row;
};

QuoteLevel top(const BookSide& side) {
    return {side.levels[0].price, side.levels[0].quantity, opening_top_quantity(side)};
}

double microprice(const QuoteLevel& bid, const QuoteLevel& ask) {
    if (bid.price <= 0 || ask.price <= 0) return missing;
    // The public prestate uses the opposite-share weighted quote.
    const auto bq = static_cast<double>(bid.quantity), aq = static_cast<double>(ask.quantity);
    return (static_cast<double>(ask.price) * bq + static_cast<double>(bid.price) * aq) / (bq + aq);
}

double price_difference(std::int64_t after, std::int64_t before) {
    return after > 0 && before > 0 ? static_cast<double>(after)-static_cast<double>(before) : 0.0;
}

double impact_spread(const Snapshot& state) {
    return std::isfinite(state.spread) && state.spread > 0.0 ? state.spread : 1.0;
}

struct ImpactVolatility {
    double exponent, short_vol, normal_vol;
};

ImpactVolatility advance_impact_volatility(const Snapshot& before, const Snapshot& after,
    double spread, std::span<double> prefix, std::size_t i) {
    const auto move = std::isfinite(before.microprice) && std::isfinite(after.microprice)
        ? std::abs(after.microprice-before.microprice)/std::max(spread, 1.0) : 0.0;
    prefix[i+1] = prefix[i]+move*move;
    const auto normal_count = std::min<std::size_t>(i, 32);
    const auto short_count = std::min<std::size_t>(i+1, 4);
    const auto normal_vol = normal_count ? std::sqrt((prefix[i]-prefix[i-normal_count])/normal_count) : 0.0;
    const auto short_vol = std::sqrt((prefix[i+1]-prefix[i+1-short_count])/short_count);
    return {-std::max(short_vol-normal_vol, 0.0)/std::max(normal_vol, 1.0/32.0), short_vol, normal_vol};
}

std::vector<double> opening_volatility_jumps(std::span<const Snapshot> states) {
    std::vector<double> jumps(states.size());
    if (states.size() < 2) return jumps;
    std::vector<double> prefix(states.size());
    auto interior = std::span(jumps).first(jumps.size() - 1);
    for (std::size_t i = 0; i < interior.size(); ++i) {
        interior[i] = advance_impact_volatility(states[i], states[i+1], impact_spread(states[i]), prefix, i).exponent;
    }
    opening_math::phase_exp(interior);
    for (auto& value : interior) value = std::clamp(1.0-value, 0.0, 1.0);
    return jumps;
}

void visit_impacts(std::span<const Snapshot> states, const ImpactVisitor& visitor) {
    std::vector<double> prefix(states.size());
    for (std::size_t i = 0; i+1 < states.size(); ++i) {
        const auto& before = states[i];
        const auto& after = states[i+1];
        const auto& event = before.row.event->event;
        const auto* info = before.row.order;
        const auto direction = before.row.trade_direction;
        const auto spread = impact_spread(before);
        const auto bid = price_difference(after.bid.price, before.bid.price);
        const auto ask = price_difference(after.ask.price, before.ask.price);
        const auto change = std::isfinite(before.spread) && std::isfinite(after.spread) ? after.spread-before.spread : 0.0;
        const auto [volatility_exponent, short_vol, normal_vol] =
            advance_impact_volatility(before, after, spread, prefix, i);
        const bool valid_trade = event.kind == Kind::trade && direction != Side::unknown;
        const auto& other = direction == Side::buy ? before.ask : before.bid;
        const auto& later_other = direction == Side::buy ? after.ask : after.bid;
        const auto visible = static_cast<double>(other.top_quantity);
        const auto normal_trade = !valid_trade ? 0.0 : before.row.recent_count > 0 && before.row.recent_quantity > 0
            ? static_cast<double>(before.row.recent_quantity)/static_cast<double>(before.row.recent_count)
            : std::max(static_cast<double>(other.quantity), 1.0);
        std::array<double, 8> strength{};
        // A zero exponent gives exactly zero strength. Lane 7 is used only for a valid trade.
        if (bid != 0.0 || ask != 0.0 || change != 0.0 || volatility_exponent != 0.0 || valid_trade) {
            if (bid != 0.0) strength[bid < 0.0 ? 1 : 0] = -std::abs(bid)/spread;
            if (ask != 0.0) strength[ask < 0.0 ? 3 : 2] = -std::abs(ask)/spread;
            if (change != 0.0) strength[change < 0.0 ? 4 : 5] = -std::abs(change)/spread;
            strength[6] = volatility_exponent;
            if (valid_trade) strength[7] = -static_cast<double>(event.qty)/std::max(normal_trade, 1.0);
            opening_math::phase_exp(strength);
            for (auto& value : strength) value = std::clamp(1.0-value, 0.0, 1.0);
        }
        const auto pressure = valid_trade ? std::max(strength[7], visible > 0.0
            ? std::clamp((visible-later_other.top_quantity)/visible, 0.0, 1.0) : 0.0) : 0.0;
        const bool flip = before.imbalance*after.imbalance < 0.0;
        const auto flip_strength = flip ? std::clamp(std::abs(after.imbalance-before.imbalance)/2.0, 0.0, 1.0) : 0.0;
        const auto side_of_order = info ? info->side : Side::unknown;
        const auto own = side_of_order == Side::buy ? before.bid : before.ask;
        const auto remaining = info ? event.qty - info->initial_quantity : 0;
        const bool dilution = info && info->has_add() && own.price > 0 && remaining > 0
            && (info->side == Side::buy ? event.price > own.price : event.price < own.price);
        const auto queue = dilution ? static_cast<double>(remaining)
            / (static_cast<double>(own.top_quantity)+static_cast<double>(remaining)) : 0.0;
        for (const auto side : {Side::buy, Side::sell}) {
            const bool buy = side == Side::buy;
            const bool trade_aggresses = direction == side;
            const bool flip_same = buy ? after.imbalance > 0.0 : after.imbalance < 0.0;
            const auto trigger_first = event.kind == Kind::trade ? event.bid : event.order;
            const auto trigger_second = event.kind == Kind::trade ? event.ask : 0;
            visitor({event.seq, event.ts, static_cast<std::int64_t>(before.row.action->event_pos), trigger_first, trigger_second,
                event.kind, side, {strength[buy ? 0 : 3], strength[buy ? 1 : 2], strength[buy ? 3 : 0],
                strength[buy ? 2 : 1], side_of_order == side ? queue : 0.0, trade_aggresses ? pressure : 0.0,
                trade_aggresses ? 0.0 : pressure, strength[4], strength[5], flip_same ? flip_strength : 0.0,
                flip_same ? 0.0 : flip_strength, strength[6], normal_trade, valid_trade ? visible : 0.0, short_vol, normal_vol}});
        }
    }
}
}  // namespace

struct OpeningPrestate {
    std::vector<Snapshot> snapshots;
    std::vector<OpeningEventState> events;
    std::vector<const OpeningEventState*> submits;
    std::vector<std::uint8_t> marketable_orders;
};

Integer opening_top_quantity(const BookSide& side) {
    return std::accumulate(side.levels.begin(), side.levels.end(), Integer{0},
        [](Integer sum, const Level& level) { return sum + level.quantity; });
}

std::span<const OpeningEventState> opening_event_states(const OpeningPrestate& state) { return state.events; }
std::span<const OpeningEventState* const> opening_submit_states(const OpeningPrestate& state) { return state.submits; }
std::span<const std::uint8_t> opening_marketable_orders(const OpeningPrestate& state) { return state.marketable_orders; }

std::shared_ptr<const OpeningPrestate> prepare_opening_prestate(const OpeningReplay& replay, const Window& window) {
    auto result = std::make_shared<OpeningPrestate>();
    result->events.reserve(replay.events.size());
    result->marketable_orders.reserve(replay.lifecycle.size());
    std::deque<const Event*> recent;
    Integer recent_quantity = 0;
    std::size_t action = 0, order = 0;
    for (std::size_t i = 0; i < replay.events.size(); ++i) {
        const auto& item = replay.events[i];
        const auto& e = item.event;
        const auto* fact = e.kind == Kind::order ? &replay.orders.at(order++) : nullptr;
        if (!window.evidence(e.ts)) continue;
        if (action == replay.states.size() || replay.states[action].event_pos != static_cast<Integer>(i))
            throw std::invalid_argument("opening prestate requires a replay with captured states");
        const auto& a = replay.states[action++];
        if (e.kind == Kind::trade) ++action;
        while (!recent.empty() && recent.front()->ts < e.ts - second) {
            recent_quantity -= recent.front()->qty;
            recent.pop_front();
        }
        const auto direction = e.kind == Kind::trade ? item.vendor_side : Side::unknown;
        result->events.push_back({&item, &a, fact, recent_quantity, static_cast<Integer>(recent.size()), direction});
        if (fact) {
            const auto opposite = a.before.sides[fact->side == Side::buy ? 1 : 0].levels[0].price;
            const auto crosses = opposite > 0 && (fact->side == Side::buy ? fact->price() >= opposite : fact->price() <= opposite);
            result->marketable_orders.push_back(fact->initial_quantity > 0 || crosses);
            result->submits.push_back(&result->events.back());
        }
        if (e.kind == Kind::trade) {
            if (e.qty > INT64_MAX - recent_quantity) throw std::overflow_error("opening recent trade quantity overflow");
            recent.push_back(&e);
            recent_quantity += e.qty;
        }
    }
    if (result->submits.size() != replay.lifecycle.size())
        throw std::logic_error("opening submit states and lifecycle differ");
    result->snapshots.reserve(result->events.size());
    for (const auto& row : result->events) {
        const auto bid = top(row.action->before.sides[0]), ask = top(row.action->before.sides[1]);
        const auto depth = static_cast<double>(bid.top_quantity) + ask.top_quantity;
        result->snapshots.push_back({bid, ask, bid.price && ask.price ? static_cast<double>(ask.price - bid.price) : missing,
            depth > 0.0 ? (static_cast<double>(bid.top_quantity) - ask.top_quantity) / depth : missing,
            microprice(bid, ask), row});
    }
    return result;
}

void visit_opening_impacts(const OpeningReplay& replay, const Window& window,
    const ImpactVisitor& visitor, const OpeningPrestate* shared) {
    const auto owned = shared ? nullptr : prepare_opening_prestate(replay, window);
    visit_impacts((shared ? *shared : *owned).snapshots, visitor);
}

std::vector<OpeningBboMove> opening_bbo_moves(const OpeningReplay& replay,
    const Window& window, const OpeningPrestate* shared) {
    opening_math::require_frozen_svml();
    const auto owned = shared ? nullptr : prepare_opening_prestate(replay, window);
    const auto& states = (shared ? *shared : *owned).snapshots;
    std::vector<OpeningBboMove> output;
    std::vector<double> strengths;
    for (std::size_t i = 0; i + 1 < states.size(); ++i) {
        const auto& before = states[i];
        const auto& after = states[i + 1];
        const auto bid = before.bid.price, ask = before.ask.price;
        if (bid <= 0 || ask <= bid || after.bid.price <= 0 || after.ask.price <= after.bid.price) continue;
        const auto db = after.bid.price - bid, da = after.ask.price - ask;
        if ((db != 0) == (da != 0)) continue;
        const auto delta = db != 0 ? db : da;
        const auto& event = before.row.event->event;
        output.push_back({event.ts, event.seq, bid, ask, delta, db != 0, 0.0});
        strengths.push_back(-std::abs(static_cast<double>(delta)) / static_cast<double>(ask - bid));
    }
    opening_math::phase_exp(strengths);
    for (std::size_t i = 0; i < output.size(); ++i) output[i].strength = 1.0 - strengths[i];
    return output;
}

void visit_opening_template_events(const OpeningReplay& replay, const Window& window, const TemplateEventVisitor& visitor, const OpeningPrestate* shared) {
    using Profile = TemplateProfile;
    const auto owned = shared ? nullptr : prepare_opening_prestate(replay, window);
    const auto& tape = (shared ? *shared : *owned).snapshots;
    struct State {
        std::array<double, 5> response{missing, missing, missing, missing, missing};
        double trade_sign = 0.0;
    };
    const auto complete_quote = [](const Snapshot& state) { return state.bid.price > 0 && state.ask.price > 0; };
    const auto signed_price = [](std::int64_t value) { return value > 0 ? static_cast<double>(value) : missing; };
    std::vector<State> states(tape.size());
    std::vector<double> ofi(tape.size(), missing), squared_moves(tape.size(), missing);
    for (std::size_t i = 1; i < tape.size(); ++i) {
        const auto& before = tape[i - 1];
        const auto& after = tape[i];
        if (complete_quote(before) && complete_quote(after)) {
            const double bp = before.bid.quantity, ap = before.ask.quantity;
            const double bq = after.bid.quantity, aq = after.ask.quantity;
            ofi[i] = (after.bid.price >= before.bid.price ? bq : 0.0)
                - (after.bid.price <= before.bid.price ? bp : 0.0)
                - (after.ask.price <= before.ask.price ? aq : 0.0)
                + (after.ask.price >= before.ask.price ? ap : 0.0);
            const auto move = std::abs(after.microprice - before.microprice) / std::max(before.spread, 1.0);
            squared_moves[i] = move * move;
        }
        if (before.row.event->event.kind == Kind::trade) states[i - 1].trade_sign = static_cast<int>(before.row.trade_direction);
    }
    for (std::size_t i = 8; i < tape.size(); ++i) {
        const auto& now = tape[i];
        auto& values = states[i].response;
        const auto depth = static_cast<double>(now.bid.top_quantity) + now.ask.top_quantity;
        for (std::size_t group = 0; group < 2; ++group) {
            const std::size_t horizon = group == 0 ? 8 : 32;
            if (i < horizon) continue;
            const auto sum = opening_math::numpy_pairwise_sum(std::span(ofi).subspan(i - horizon + 1, horizon));
            values[group] = sum / (std::abs(sum) + depth + 1e-12);
            const auto& earlier = tape[i - horizon];
            if (std::isfinite(now.spread)) {
                values[3 + group] = std::tanh((now.microprice - earlier.microprice) / std::max(now.spread, 1.0));
            }
        }
        double signed_trade = 0.0, trade_count = 0.0;
        for (auto j = i - 8; j < i; ++j) {
            signed_trade += states[j].trade_sign;
            trade_count += std::abs(states[j].trade_sign);
        }
        values[2] = signed_trade / (trade_count + 1e-12);
    }
    for (std::size_t i = 0; i + 1 < tape.size(); ++i) {
        const auto& before = tape[i];
        const auto& after = tape[i + 1];
        const auto& event = before.row.event->event;
        const auto* order = before.row.order;
        const auto projected_quantity = event.qty;
        const bool is_trade = event.kind == Kind::trade;
        // The template contract sorts trade_ask before trade_bid. The impact
        // contract above preserves the source leg order.
        const TemplateEvent evidence{event.ts, event.seq, is_trade ? event.ask : event.order,
            is_trade ? event.bid : 0, signed_price(before.bid.price), signed_price(before.ask.price),
            signed_price(after.bid.price), signed_price(after.ask.price),
            static_cast<double>(before.row.action->action_price),
            static_cast<double>(projected_quantity), is_trade ? Side::sell : before.row.action->side, event.kind};
        const auto db = evidence.after_bid - evidence.before_bid;
        const auto da = evidence.after_ask - evidence.before_ask;
        const bool only_bid = (db < 0.0 || db > 0.0) && da == 0.0;
        const bool only_ask = (da < 0.0 || da > 0.0) && db == 0.0;
        const auto spread_delta = after.spread - before.spread;
        const bool flip = before.imbalance * after.imbalance < 0.0;
        const auto sign = states[i].trade_sign;
        const auto consumed = sign > 0 ? before.ask : before.bid;
        const auto remaining = sign > 0 ? after.ask : after.bid;
        const auto normal_quantity = before.row.recent_count && before.row.recent_quantity > 0
            ? static_cast<double>(before.row.recent_quantity) / before.row.recent_count
            : std::max<double>(consumed.quantity, 1.0);
        const bool trade = event.kind == Kind::trade && sign != 0.0
            && (event.qty >= normal_quantity || consumed.top_quantity - remaining.top_quantity >= 1);
        double normal = missing, short_run = missing;
        if (i >= 32) {
            // Keep the original addition order. Prefix subtraction can move the volatility threshold.
            const auto end = squared_moves.begin() + i + 1;
            normal = std::accumulate(end - 32, end, 0.0);
            short_run = std::accumulate(end - 3, end + 1, 0.0);
        }
        const bool sigma_jump = std::sqrt(short_run / 4.0) > std::sqrt(normal / 32.0);
        for (auto side : {Side::buy, Side::sell}) {
            const auto direction = static_cast<int>(side);
            const auto emit = [&](std::size_t factor, Profile profile) { visitor(factor, side, profile, evidence); };
            if (only_bid || only_ask) {
                const bool own = (side == Side::buy) == only_bid;
                const auto delta = only_bid ? db : da;
                emit(own ? 0 : 1, direction * delta > 0.0 ? Profile::chase : Profile::retreat);
                emit(own ? 19 : 20, own ? Profile::repair_own : Profile::repair_opposite);
            }
            if (order && event.price > 0 && projected_quantity > 0 && order->side == side) {
                emit(2, Profile::priority);
            }
            if (trade) emit(3, sign == direction ? Profile::active_priority : Profile::retreat);
            if (spread_delta < 0.0) emit(4, Profile::active_priority);
            if (spread_delta > 0.0) emit(5, Profile::retreat);
            if (flip) emit(6, direction * after.imbalance > 0.0 ? Profile::chase : Profile::retreat);
            if (sigma_jump) emit(7, Profile::retreat);
            for (std::size_t j = 0; j < states[i].response.size(); ++j) {
                const auto from = states[i].response[j], to = states[i + 1].response[j];
                const auto change = to - from;
                if (std::abs(change) > 1e-12 * std::max(1.0, std::abs(from))) {
                    const bool aligned = direction * change > 0.0;
                    emit(8 + 2 * j + !aligned, !aligned ? Profile::retreat : j < 3 ? Profile::active_priority : Profile::chase);
                }
            }
            const auto move = after.microprice - before.microprice;
            if (std::abs(move) >= 1.0) emit(18, direction * move > 0.0 ? Profile::chase : Profile::retreat);
        }
    }
}

namespace {
constexpr double epsilon = 1e-12;

struct OrderObservation {
    std::size_t offset, slot;
    double quantity;
    double own_front, opposite_front;
    std::int64_t ahead;
};

double frontload(const BookSide& book, double tick, double scale) {
    const auto best = book.levels.front().price;
    if (!best) return missing;
    std::array<double, top_levels> weights{}, exponents{};
    std::size_t size = 0;
    for (const auto& level : book.levels) {
        if (!level.price) break;
        weights[size] = static_cast<double>(level.quantity);
        exponents[size] = -(static_cast<double>(std::abs(level.price - best)) / tick) / scale;
        ++size;
    }
    opening_math::phase_exp(std::span(exponents).first(size));
    double total = 0.0, weighted = 0.0;
    for (std::size_t i = 0; i < size; ++i) {
        total += weights[i];
        weighted += weights[i] * exponents[i];
    }
    return std::clamp(weighted / total, 0.0, 1.0);
}

struct EventHistory {
    double ofi = 0., signed_trade = 0., absolute_trade = 0., squared_move = 0.;
    std::int64_t observed_moves = 0, bid_change_time = 0, ask_change_time = 0;
};

std::vector<EventHistory> context_history(std::span<const Snapshot> states, double tick) {
    std::vector<EventHistory> history(states.size() + 1);
    for (std::size_t i = 0; i < states.size(); ++i) {
        const auto& quote = states[i];
        const auto& event = quote.row.event->event;
        auto& prefix = history[i + 1];
        prefix = history[i];
        if (quote.row.trade_direction != Side::unknown) {
            prefix.signed_trade += static_cast<int>(quote.row.trade_direction);
            prefix.absolute_trade += 1.0;
        }
        const auto& previous = states[i ? i - 1 : 0];
        if (i && quote.bid.price && quote.ask.price && previous.bid.price && previous.ask.price) {
            const auto ofi = ((quote.bid.price >= previous.bid.price ? static_cast<double>(quote.bid.quantity) : 0.0)
                - (quote.bid.price <= previous.bid.price ? static_cast<double>(previous.bid.quantity) : 0.0))
                - (quote.ask.price <= previous.ask.price ? static_cast<double>(quote.ask.quantity) : 0.0)
                + (quote.ask.price >= previous.ask.price ? static_cast<double>(previous.ask.quantity) : 0.0);
            prefix.ofi += ofi;
            const auto move = (quote.microprice - previous.microprice) / std::max(quote.spread, tick);
            if (std::isfinite(move)) {
                prefix.squared_move += move * move;
                ++prefix.observed_moves;
            }
        }
        if (!i || !quote.bid.price || quote.bid.price != previous.bid.price) prefix.bid_change_time = event.ts;
        if (!i || !quote.ask.price || quote.ask.price != previous.ask.price) prefix.ask_change_time = event.ts;
    }
    return history;
}

void set_context(OpeningOrderContext& result, std::size_t position, double value) {
    result.values[position] = value;
    result.observed[position] = true;
}

void directional_context(OpeningOrderContext& result, std::size_t position, double signed_value) {
    set_context(result, position, signed_value > 0.0 ? signed_value : 0.0);
    set_context(result, position + 1, signed_value < 0.0 ? -signed_value : 0.0);
}

struct ExecutionDiagnostic {
    double shares = 0.0, weighted = 0.0;
    std::vector<std::int64_t> prices;
};

ExecutionDiagnostic execution_diagnostic(const OpeningReplay& replay, const Lifecycle& life,
    const OpeningContextOptions& options) {
    ExecutionDiagnostic result;
    for (Integer i = life.child_begin; i < life.child_end; ++i) {
        const auto& child = replay.children[i];
        if (child.leg == Leg::cancel) continue;
        const auto& trade = replay.events[child.event_pos].event;
        const auto delta = trade.ts - life.submit_ts;
        const auto dt = static_cast<double>(delta / second) + static_cast<double>((delta % second) / 1'000) / 1e6;
        const auto gap = static_cast<double>(std::max<Integer>(trade.seq - life.submit_seq - 1, 0));
        const auto wall_weight = std::exp(-std::pow(dt / options.wall_scale, options.power));
        const auto event_weight = std::exp(-std::pow(gap / options.event_scale, options.power));
        const auto weight = std::sqrt(wall_weight * event_weight);
        result.shares += trade.qty;
        result.weighted += trade.qty * weight;
        result.prices.push_back(trade.price);
    }
    return result;
}

OpeningOrderContext score_context(const Event& event, const PublicOrder& info, const OrderObservation& order,
    std::span<const Snapshot> tape, std::span<const EventHistory> history, std::span<const double> jumps,
    ExecutionDiagnostic& execution, std::int64_t latest_submit, const OpeningContextOptions& options) {
    OpeningOrderContext result{event.order, {}, {}};
    const auto& quote = tape[order.offset];
    const bool buy = info.side == Side::buy;
    const auto sign = buy ? 1.0 : -1.0;
    const auto& own = buy ? quote.bid : quote.ask;
    const auto& other = buy ? quote.ask : quote.bid;
    const auto spread = quote.spread / options.tick;
    if (spread > 0.0) set_context(result, 0, std::max(spread - 1.0, 0.0) / std::max(spread, 1.0));
    if (order.ahead >= 0) set_context(result, 1, order.ahead / (order.ahead + order.quantity + epsilon));
    set_context(result, 2, order.quantity / (order.quantity + other.top_quantity + epsilon));
    const auto bid_depth = static_cast<double>(quote.bid.top_quantity), ask_depth = static_cast<double>(quote.ask.top_quantity);
    const auto depth = bid_depth + ask_depth;
    if (depth > 0.0) {
        const auto signed_book = (sign * (bid_depth - ask_depth)) / depth;
        set_context(result, 3, signed_book);
        set_context(result, 4, std::abs(signed_book));
    }

    const auto effective = event.price;
    const bool market = !info.has_add();
    const bool marketability_known = info.initial_quantity > 0 || (effective > 0 && other.price > 0);
    const auto gap = market ? 0.0 : std::max(sign * (static_cast<double>(other.price) - static_cast<double>(effective)), 0.0);
    const auto& age = history[order.offset + 1];
    const auto since = std::max(static_cast<double>(event.ts - (buy ? age.bid_change_time : age.ask_change_time)) / 1e9, 0.0);
    const bool execution_known = event.ts <= latest_submit && execution.shares <= order.quantity;
    const auto speed = execution_known ? execution.weighted / order.quantity : 0.0;
    std::array exp{-gap / (options.tick * options.marketability_scale), -since / 0.25, -since,
        -(order.quantity * speed / (static_cast<double>(other.top_quantity) + epsilon)) / options.depth_consumption_scale};
    opening_math::phase_exp(exp);
    const auto marketability = std::max(exp[0], std::numeric_limits<double>::denorm_min());
    if (marketability_known) {
        set_context(result, 14, info.initial_quantity > 0 ? 1.0 : marketability);
    }
    if (market) set_context(result, 5, 0.0);
    if (!market && own.price > 0 && marketability_known) {
        const auto display_marketability = info.initial_quantity > 0 ? 1.0 : exp[0];
        set_context(result, 5, std::abs(static_cast<double>(effective) - own.price) <= options.tick + epsilon
            ? 1.0 - display_marketability : 0.0);
    }
    set_context(result, 6, 1.0 - exp[1]);
    set_context(result, 7, 1.0 - exp[2]);

    std::array<double, 2> trend{};
    std::array<bool, 2> trend_valid{};
    for (std::size_t i = 0; i < 2; ++i) {
        const std::size_t horizon = i ? 32 : 8;
        if (order.offset < horizon) continue;
        const auto& before = history[order.offset];
        const auto& prior = history[order.offset - horizon];
        const auto raw = before.ofi - prior.ofi;
        directional_context(result, 8 + 2 * i, sign * (raw / (std::abs(raw) + depth + epsilon)));
        const auto& old_quote = tape[order.offset - horizon];
        if (std::isfinite(quote.microprice) && std::isfinite(old_quote.microprice) && std::isfinite(quote.spread)) {
            trend[i] = (quote.microprice - old_quote.microprice) / std::max(quote.spread, options.tick);
            trend_valid[i] = true;
        }
    }
    for (std::size_t i = 0; i < trend.size(); ++i) {
        if (trend_valid[i]) directional_context(result, 18 + 2 * i, sign * opening_math::numpy_tanh(trend[i]));
    }
    if (order.offset >= 8) {
        const auto& before = history[order.offset];
        const auto& prior = history[order.offset - 8];
        directional_context(result, 12, sign * ((before.signed_trade - prior.signed_trade)
            / (before.absolute_trade - prior.absolute_trade + epsilon)));
        const auto& earlier = history[order.offset - 7];
        if (age.observed_moves - earlier.observed_moves == 8) {
            const auto rms = std::sqrt((age.squared_move - earlier.squared_move) / 8.0);
            set_context(result, 22, rms / (1.0 + rms));
        }
        const auto values = jumps.subspan(order.offset - 8, 8);
        set_context(result, 23, *std::max_element(values.begin(), values.end()));
    }
    // Dedicated scorer contributions are masked before the context matrix consumes them.
    const auto diagnostic_marketability = info.initial_quantity > 0 ? 1.0 : std::max(std::exp(-(gap / options.tick) / options.marketability_scale),
        std::numeric_limits<double>::denorm_min());
    set_context(result, 15, execution_known && marketability_known && other.top_quantity > 0
        ? diagnostic_marketability * (1.0 - exp[3]) : 0.0);
    double sweep = 0.0;
    if (execution_known && marketability_known && execution.prices.size() > 1) {
        std::sort(execution.prices.begin(), execution.prices.end());
        const auto levels = std::unique(execution.prices.begin(), execution.prices.end()) - execution.prices.begin();
        const auto evidence = 1.0 - std::exp(-static_cast<double>(levels - 1) / options.sweep_scale);
        sweep = diagnostic_marketability * std::min(1.0, speed) * evidence;
    }
    set_context(result, 16, sweep);
    set_context(result, 17, speed);
    if (std::isfinite(order.own_front) && std::isfinite(order.opposite_front)) {
        set_context(result, 24, (order.own_front + order.opposite_front) / 2.0);
        set_context(result, 25, order.own_front - order.opposite_front);
    }
    const auto top_sum = static_cast<double>(own.quantity) + static_cast<double>(other.quantity);
    if (top_sum > 0.0) {
        set_context(result, 26, (static_cast<double>(own.quantity) - static_cast<double>(other.quantity)) / top_sum);
        double thickness = -top_sum / options.best_depth_scale;
        opening_math::numpy_expm1({&thickness, 1});
        set_context(result, 27, -thickness);
    }
    for (std::size_t i = 0; i < result.values.size(); ++i) {
        const auto lower = i == 3 || i == 25 || i == 26 ? -1.0 : 0.0;
        result.values[i] = std::clamp(result.values[i], lower, 1.0);
    }
    return result;
}
}  // namespace

namespace {
struct PurposeObservations {
    static constexpr auto absent = std::numeric_limits<std::size_t>::max();
    std::vector<std::size_t> order_offsets, first_cancel;
    std::vector<double> visible_qty, endpoint;
};

std::vector<PurposeMarketEvidence> reduce_opening_purpose_market(const Window& window, std::span<const Snapshot> tape, const PurposeObservations& observations,
    std::span<const PurposeMarketInput> orders, double tick, double wall, double event_scale,
    double depletion_scale, std::span<double> jumps) {
    using Strength = std::array<double, 5>;
    constexpr std::size_t liquidity = 0, widening = 1, volatility = 2, imbalance = 3, directional = 4;
    constexpr auto absent = PurposeObservations::absent;
    std::vector<PurposeMarketEvidence> output(orders.size());
    const auto& [order_offsets, first_cancel, visible_qty, endpoint] = observations;
    if (order_offsets.size() != orders.size() || endpoint.size() != tape.size()) {
        throw std::logic_error("opening purpose scope differs from order or event axis");
    }
    if (tape.empty()) return output;
    std::vector<std::int64_t> timestamps, sequence;
    timestamps.reserve(tape.size());
    sequence.reserve(tape.size());
    for (const auto& state : tape) {
        timestamps.push_back(state.row.event->event.ts);
        sequence.push_back(state.row.event->event.seq);
    }
    if (!std::is_sorted(timestamps.begin(), timestamps.end())) {
        throw std::invalid_argument("opening purpose recovery requires ordered event times");
    }
    std::array<std::vector<Strength>, 2> strengths;
    for (auto& side : strengths) side.reserve(tape.size());
    visit_impacts(tape, [&](const OpeningImpact& at) {
        const auto& x = at.values;
        const auto side = at.response_side == Side::buy ? 0 : 1;
        if (side == 0) jumps[strengths[side].size()] = x[11];
        strengths[side].push_back({std::max({x[4], x[5], x[1], x[8]}), x[8], x[11], x[10],
            std::max({x[5], x[9], x[10]})});
    });
    const auto count = strengths[0].size();
    if (count + 1 != tape.size() || count != strengths[1].size()) throw std::logic_error("opening purpose shock axis differs");
    const auto own_side = [&](auto i) {
        return tape[order_offsets[i]].row.order->side == Side::buy ? 0 : 1;
    };
    std::vector<std::size_t> queries(orders.size()), action_queries(orders.size());
    std::iota(queries.begin(), queries.end(), 0);
    std::iota(action_queries.begin(), action_queries.end(), 0);
    std::stable_sort(action_queries.begin(), action_queries.end(),
        [&](auto lhs, auto rhs) { return orders[lhs].action_time < orders[rhs].action_time; });
    const auto strongest = [&](std::size_t side, std::size_t column, std::int64_t width, bool use_action, bool both,
                                const auto& apply) {
        const auto& axis = use_action ? action_queries : queries;
        const auto& values = strengths[side];
        std::deque<std::size_t> candidates;
        std::size_t scan = 0;
        for (auto index : axis) {
            const auto stamp = use_action ? orders[index].action_time : timestamps[order_offsets[index]];
            if (!both && own_side(index) != static_cast<int>(side)) continue;
            while (scan < values.size() && timestamps[scan] < stamp) {
                const auto strength = values[scan][column];
                while (!candidates.empty() && values[candidates.back()][column] <= strength) candidates.pop_back();
                if (strength > 0.0) candidates.push_back(scan);
                ++scan;
            }
            while (!candidates.empty() && timestamps[candidates.front()] < stamp - width) candidates.pop_front();
            const auto score = candidates.empty() ? 0.0 : values[candidates.front()][column];
            apply(output[index], score);
        }
    };
    for (std::size_t side = 0; side < strengths.size(); ++side) {
        constexpr std::array<std::int64_t, 3> widths{100000000, 500000000, 1000000000};
        for (std::size_t j = 0; j < widths.size(); ++j) {
            strongest(side, liquidity, widths[j], false, false,
                [j](auto& row, auto score) { row.submission_liquidity[j] = score; });
        }
        for (std::size_t col : {widening, volatility, imbalance}) {
            strongest(side, col, second, true, false, [col](auto& row, auto score) { row.withdrawal_strength[col - 1] = score; });
        }
        strongest(side, liquidity, second, true, false, [](auto& row, auto score) { row.action_liquidity = score; });
        strongest(side, directional, 250000000, false, true, [side](auto& row, auto score) {
            if (score > row.directional_strength) {
                row.directional_strength = score;
                row.directional_sign = side == 0 ? 1 : -1;
            }
        });
    }
    std::vector<std::size_t> previous(tape.size(), absent);
    for (std::size_t i = 0; i < endpoint.size(); ++i) {
        previous[i] = std::isfinite(endpoint[i]) ? i : i > 0 ? previous[i - 1] : absent;
    }
    const auto cutoff = window.end;
    for (std::size_t i = 0; i < orders.size(); ++i) {
        auto& row = output[i];
        row.order_id = orders[i].order_id;
        row.shock_feed_known = count != 0;
        const auto cancel = first_cancel[i];
        if (cancel == absent) continue;
        row.cancel_impact_truncated = timestamps[cancel] >= cutoff - 250000000;
        if (row.cancel_impact_truncated) continue;
        const auto end = std::upper_bound(timestamps.begin(), timestamps.end(), timestamps[cancel] + 250000000) - timestamps.begin();
        if (!end) continue;
        const auto stop = previous[end - 1];
        if (stop == absent || stop < cancel || !std::isfinite(tape[cancel].microprice) || !std::isfinite(tape[cancel].spread)) continue;
        row.cancel_impact = std::tanh((endpoint[stop] - tape[cancel].microprice) / std::max(tape[cancel].spread, tick));
        row.cancel_impact_observed = true;
    }
    if (!count) return output;
    std::size_t width = 1;
    while (width < tape.size()) width *= 2;
    for (std::size_t side = 0; side < strengths.size(); ++side) {
        const auto depth = [&](std::size_t i) { return static_cast<double>(side ? tape[i].ask.top_quantity : tape[i].bid.top_quantity); };
        std::vector<double> tree(2 * width, std::numeric_limits<double>::infinity());
        std::vector<double> priority(count, -std::numeric_limits<double>::infinity());
        for (std::size_t i = 0; i < tape.size(); ++i) tree[width + i] = depth(i);
        for (std::size_t i = width - 1; i > 0; --i) tree[i] = std::min(tree[2 * i], tree[2 * i + 1]);
        for (std::size_t i = 0; i < count; ++i) {
            const auto score = strengths[side][i][liquidity];
            if (score > 0.0) priority[i] = std::log(score) + .5 *
                (static_cast<double>(timestamps[i] - timestamps[0]) / 1e9 / wall +
                    static_cast<double>(sequence[i] - sequence[0]) / event_scale);
        }
        std::size_t scan = 0;
        std::deque<std::size_t> candidates;
        std::vector<std::tuple<std::size_t, double, double, double>> active;
        std::vector<double> weights, saturation;
        for (std::size_t i = 0; i < orders.size(); ++i) {
            if (own_side(i) != static_cast<int>(side)) continue;
            const auto position = order_offsets[i];
            while (scan < std::min(count, position) && timestamps[scan] < timestamps[position] && sequence[scan] < sequence[position]) {
                if (std::isfinite(priority[scan])) {
                    while (!candidates.empty() && priority[candidates.back()] <= priority[scan]) candidates.pop_back();
                    candidates.push_back(scan);
                }
                ++scan;
            }
            while (!candidates.empty() && timestamps[candidates.front()] < timestamps[position] - 3110000000LL) candidates.pop_front();
            if (!std::isfinite(visible_qty[i]) || position + 1 >= tape.size()) continue;
            output[i].recovery_observed = true;
            if (candidates.empty()) continue;
            const auto shock = candidates.front();
            auto low = shock + 1 + width, high = position + 1 + width;
            double minimum = std::numeric_limits<double>::infinity();
            while (low < high) {
                if (low & 1U) minimum = std::min(minimum, tree[low++]);
                if (high & 1U) minimum = std::min(minimum, tree[--high]);
                low /= 2;
                high /= 2;
            }
            const auto depletion = std::max(depth(shock) - minimum, 0.0);
            if (depletion <= 0.0) continue;
            const auto added = std::min(visible_qty[i], std::max(depth(position + 1) - depth(position), 0.0));
            active.emplace_back(i, strengths[side][shock][liquidity], depletion, added);
            weights.push_back(-.5 * (static_cast<double>(timestamps[position] - timestamps[shock]) / 1e9 / wall
                + static_cast<double>(sequence[position] - sequence[shock]) / event_scale));
            saturation.push_back(-depletion / depletion_scale);
        }
        opening_math::phase_exp(weights);
        opening_math::numpy_expm1(saturation);
        for (std::size_t i = 0; i < active.size(); ++i) {
            const auto [order, strength, depletion, added] = active[i];
            output[order].refill = (strength * weights[i]) * -saturation[i] * std::clamp(added / depletion, 0.0, 1.0);
        }
    }
    return output;
}
}  // namespace

OpeningOrderMarket build_opening_order_market(const OpeningReplay& replay, const Window& window,
    const OpeningContextOptions& options, std::span<const PurposeMarketInput> purposes,
    double depletion_scale, const OpeningPrestate* shared) {
    opening_math::require_frozen_svml();
    for (const auto value : {options.tick, options.best_depth_scale, options.marketability_scale,
        options.book_decay_scale, options.wall_scale, options.event_scale, options.power,
        options.depth_consumption_scale, options.sweep_scale}) {
        if (!std::isfinite(value) || !(value > 0.0)) throw std::invalid_argument("order context scales must be positive");
    }
    const auto owned = shared ? nullptr : prepare_opening_prestate(replay, window);
    const auto& prestate = shared ? *shared : *owned;
    const auto& tape = prestate.snapshots;
    const auto history = context_history(tape, options.tick);
    std::vector<double> jumps;
    OpeningOrderMarket result;
    if (purposes.empty()) {
        jumps = opening_volatility_jumps(tape);
    } else {
        if (purposes.size() != replay.lifecycle.size() || !std::isfinite(depletion_scale) || depletion_scale <= 0.0)
            throw std::invalid_argument("opening purpose inputs differ from the lifecycle or depletion scale");
        PurposeObservations input;
        input.endpoint.reserve(tape.size());
        for (const auto& row : tape) {
            const auto& after = row.row.action->after;
            input.endpoint.push_back(microprice(top(after.sides[0]), top(after.sides[1])));
        }
        for (std::size_t i = 0; i < purposes.size(); ++i) {
            const auto& life = replay.lifecycle[i];
            const auto& submit = *prestate.submits[i];
            if (purposes[i].order_id != life.order_id) throw std::invalid_argument("opening purpose order differs");
            input.order_offsets.push_back(&submit - prestate.events.data());
            const auto cancel = std::lower_bound(prestate.events.begin(), prestate.events.end(), life.first_cancel,
                [](const OpeningEventState& row, Integer position) { return row.action->event_pos < position; });
            input.first_cancel.push_back(life.first_cancel == absent ? PurposeObservations::absent
                : static_cast<std::size_t>(cancel - prestate.events.begin()));
            const auto& fact = *submit.order;
            const auto& book = submit.action->before.sides[fact.side == Side::buy ? 0 : 1];
            const auto boundary = book.levels.back().price;
            const bool outside = boundary > 0 && (fact.side == Side::buy
                ? fact.display_price < boundary : fact.display_price > boundary);
            input.visible_qty.push_back(!book.levels[0].price ? missing : outside ? 0.0
                : static_cast<double>(fact.quantity));
        }
        jumps.resize(tape.size());
        result.purposes = reduce_opening_purpose_market(window, tape, input, purposes, options.tick,
            options.wall_scale, options.event_scale, depletion_scale, jumps);
    }
    const auto horizon = options.wall_scale * std::pow(-std::log(0.01), 1.0 / options.power);
    const auto latest = window.end - (horizon > 300.0 ? 300 * second + 1 : static_cast<Integer>(horizon * 1e9));
    result.contexts.reserve(replay.lifecycle.size());
    for (std::size_t i = 0; i < replay.lifecycle.size(); ++i) {
        const auto& life = replay.lifecycle[i];
        const auto& submit = *prestate.submits[i];
        const auto& book = submit.action->before;
        const auto side = submit.order->side == Side::buy ? 0 : 1;
        const OrderObservation input{static_cast<std::size_t>(&submit - prestate.events.data()), i,
            static_cast<double>(life.quantity), frontload(book.sides[side], options.tick, options.book_decay_scale),
            frontload(book.sides[1 - side], options.tick, options.book_decay_scale), submit.action->qty_ahead};
        auto execution = execution_diagnostic(replay, life, options);
        result.contexts.push_back(score_context(submit.event->event, *submit.order, input,
            tape, history, jumps, execution, latest, options));
    }
    return result;
}

std::vector<OpeningOrderContext> build_opening_order_contexts(const OpeningReplay& replay, const Window& window,
    const OpeningContextOptions& options, const OpeningPrestate* shared) {
    return build_opening_order_market(replay, window, options, {}, 0.0, shared).contexts;
}

}  // namespace sse340
