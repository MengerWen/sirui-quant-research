#include "opening_impacts.hpp"
#include "opening_math.hpp"
#include "opening_prestate.hpp"

#include <deque>
#include <limits>
#include <numeric>
#include <stdexcept>

extern "C" int pair_response_time(std::int64_t rows, const std::int64_t* const* input,
    double wall_scale, double event_scale, double power, std::int64_t boundary_start,
    std::int64_t boundary_end, double* output) noexcept;

namespace szse344 {
namespace {
constexpr std::int64_t second = 1000000000;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

using Level = OpeningImpactLevel;
using Snapshot = OpeningImpactSnapshot;

double microprice(const Level& bid, const Level& ask) {
    if (bid.price <= 0 || ask.price <= 0) return missing;
    if (bid.quantity > INT64_MAX / ask.price || ask.quantity > INT64_MAX / bid.price
            || ask.price * bid.quantity > INT64_MAX - bid.price * ask.quantity
            || bid.quantity > INT64_MAX - ask.quantity) {
        throw std::overflow_error("impact microprice numerator overflow");
    }
    return static_cast<double>(ask.price * bid.quantity + bid.price * ask.quantity)
        / static_cast<double>(bid.quantity + ask.quantity);
}

template <class Book>
Level top_levels(const Book& book) {
    if (book.empty()) return {};
    Level result{book.begin()->first, book.begin()->second, 0};
    auto level = book.begin();
    for (std::size_t i = 0; i < 5 && level != book.end(); ++i, ++level) {
        if (level->second > INT64_MAX-result.top_quantity) throw std::overflow_error("impact top-of-book overflow");
        result.top_quantity += level->second;
    }
    return result;
}

struct Submission {
    std::size_t last_related = 0;
    bool marketable = false;
};

std::vector<Snapshot> prestate(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
        OpeningPrestate* shared = nullptr) {
    const auto start = day + (9 * 3600 + 30 * 60) * second;
    const bool fifo = shared && shared->has_fifo;
    const bool context = shared && shared->has_context_levels;
    OpeningReplay replay(events, plan, day, fifo);
    std::vector<Snapshot> result;
    result.reserve(events.size());
    if (shared) {
        shared->best_prices.reserve(events.size() + 1);
        shared->best_quantities.reserve(events.size() + 1);
        shared->second_opposite.resize(plan.orders.size());
        shared->opposite_top_quantity.resize(plan.orders.size());
        if (fifo) shared->fifo_ahead.resize(events.size(), -1);
        if (context) shared->context_levels.reserve(plan.orders.size());
    }
    std::vector<Submission> submissions(plan.orders.size());
    std::deque<std::size_t> recent;
    std::int64_t recent_quantity = 0;
    int direction = 0;
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        const auto [first, second_slot] = plan.slots[i];
        const auto& order = plan.orders[first];
        const auto& b = replay.depth();
        const bool visible = event.timestamp >= start && is_observable_opening_event(event, order);
        if (shared) {
            shared->append_quotes(best_quotes(b));
            if (event.kind == Kind::order) {
                const auto& opposite = order.side == Side::buy ? b.asks : b.bids;
                shared->second_opposite[first] = opposite.size() > 1 ? opposite[1] : DepthLevel{};
                if (context && visible) {
                    auto& levels = shared->context_levels.emplace_back();
                    const auto copy = [](const auto& side, OpeningTopLevels& top) {
                        top.count = std::min(side.size(), top.levels.size());
                        std::copy_n(side.begin(), top.count, top.levels.begin());
                    };
                    copy(b.bids, levels[0]);
                    copy(b.asks, levels[1]);
                }
            }
            if (fifo && event.kind != Kind::trade && is_observable_opening_event(event, order)) {
                shared->fifo_ahead[i] = replay.quantity_ahead_of_next().value_or(-1);
            }
        }
        if (event.timestamp >= start) {
            while (!recent.empty() && events[recent.front()].timestamp < event.timestamp-second) {
                recent_quantity -= events[recent.front()].quantity;
                recent.pop_front();
            }
            if (visible) {
                const auto bid = top_levels(b.bids), ask = top_levels(b.asks);
                if (shared && event.kind == Kind::order) {
                    shared->opposite_top_quantity[first] = (order.side == Side::buy ? ask : bid).top_quantity;
                }
                const auto bid_size = static_cast<double>(bid.top_quantity), ask_size = static_cast<double>(ask.top_quantity);
                const auto depth = bid_size+ask_size;
                result.push_back({bid, ask, bid.price && ask.price ? static_cast<double>(ask.price-bid.price) : missing,
                    depth > 0 ? (bid_size-ask_size)/depth : missing, microprice(bid, ask), recent_quantity,
                    static_cast<std::int64_t>(recent.size()), direction, i});
            }
        }
        if (event.kind == Kind::order) {
            const bool buy = order.side == Side::buy;
            const auto opposite = b.best(buy ? Side::sell : Side::buy);
            const auto crosses = buy ? event.price >= opposite : event.price <= opposite;
            submissions[first] = {i, opposite > 0 && (order.type == OrderType::market
                || (order.type == OrderType::limit && event.price > 0 && crosses))};
            if (shared) shared->marketable_orders[first] = submissions[first].marketable;
        } else if (event.kind == Kind::trade) {
            if (event.timestamp >= start) {
                const auto selected = plan.orders[first].event > plan.orders[second_slot].event ? first : second_slot;
                const auto expected = selected == first ? Side::buy : Side::sell;
                const auto& submit = submissions[selected];
                direction = submit.marketable && submit.last_related+1 == i && plan.orders[selected].side == expected
                    ? static_cast<int>(expected) : 0;
                if (event.quantity > INT64_MAX-recent_quantity) throw std::overflow_error("impact recent quantity overflow");
                recent.push_back(i);
                recent_quantity += event.quantity;
            }
            submissions[first].last_related = submissions[second_slot].last_related = i;
        } else {
            submissions[first].last_related = i;
        }
        replay.apply_next();
    }
    if (shared) shared->append_quotes(best_quotes(replay.depth()));
    return result;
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

void visit_impacts(std::span<const Event> events, const ReplayPlan& plan,
    std::span<const Snapshot> states, const ImpactVisitor& visitor) {
    std::vector<double> prefix(states.size());
    for (std::size_t i = 0; i+1 < states.size(); ++i) {
        const auto& before = states[i];
        const auto& after = states[i+1];
        const auto& event = events[before.event];
        const auto& info = plan.orders[plan.slots[before.event].first];
        const auto spread = impact_spread(before);
        const auto bid = price_difference(after.bid.price, before.bid.price);
        const auto ask = price_difference(after.ask.price, before.ask.price);
        const auto change = std::isfinite(before.spread) && std::isfinite(after.spread) ? after.spread-before.spread : 0.0;
        const auto [volatility_exponent, short_vol, normal_vol] =
            advance_impact_volatility(before, after, spread, prefix, i);
        const bool valid_trade = event.kind == Kind::trade && after.trade_direction != 0;
        const auto& other = after.trade_direction > 0 ? before.ask : before.bid;
        const auto& later_other = after.trade_direction > 0 ? after.ask : after.bid;
        const auto visible = static_cast<double>(other.top_quantity);
        const auto normal_trade = !valid_trade ? 0.0 : before.recent_count > 0 && before.recent_quantity > 0
            ? static_cast<double>(before.recent_quantity)/static_cast<double>(before.recent_count)
            : std::max(static_cast<double>(other.quantity), 1.0);
        std::array<double, 8> strength{};
        // A zero exponent gives exactly zero strength. Lane 7 is used only for a valid trade.
        if (bid != 0.0 || ask != 0.0 || change != 0.0 || volatility_exponent != 0.0 || valid_trade) {
            if (bid != 0.0) strength[bid < 0.0 ? 1 : 0] = -std::abs(bid)/spread;
            if (ask != 0.0) strength[ask < 0.0 ? 3 : 2] = -std::abs(ask)/spread;
            if (change != 0.0) strength[change < 0.0 ? 4 : 5] = -std::abs(change)/spread;
            strength[6] = volatility_exponent;
            if (valid_trade) strength[7] = -static_cast<double>(event.quantity)/std::max(normal_trade, 1.0);
            opening_math::phase_exp(strength);
            for (auto& value : strength) value = std::clamp(1.0-value, 0.0, 1.0);
        }
        const auto pressure = valid_trade ? std::max(strength[7], visible > 0.0
            ? std::clamp((visible-later_other.top_quantity)/visible, 0.0, 1.0) : 0.0) : 0.0;
        const bool flip = before.imbalance*after.imbalance < 0.0;
        const auto flip_strength = flip ? std::clamp(std::abs(after.imbalance-before.imbalance)/2.0, 0.0, 1.0) : 0.0;
        const auto own = info.side == Side::buy ? before.bid : before.ask;
        const auto quantity = projects_opening_quantity(info) ? info.initial_quantity : event.quantity;
        const auto remaining = std::max<std::int64_t>(quantity-info.initial_quantity, 0);
        const bool dilution = event.kind == Kind::order && info.type == OrderType::limit && info.published_remainder > 0
            && own.price > 0 && remaining > 0 && (info.side == Side::buy ? event.price > own.price : event.price < own.price);
        const auto queue = dilution ? static_cast<double>(remaining)
            / (static_cast<double>(own.top_quantity)+static_cast<double>(remaining)) : 0.0;
        for (const auto side : {Side::buy, Side::sell}) {
            const bool buy = side == Side::buy;
            const bool trade_aggresses = after.trade_direction == static_cast<int>(side);
            const bool flip_same = buy ? after.imbalance > 0.0 : after.imbalance < 0.0;
            const auto trigger_first = event.kind == Kind::trade ? event.bid : event.id;
            const auto trigger_second = event.kind == Kind::trade ? event.ask : 0;
            visitor({event.sequence, event.timestamp, static_cast<std::int64_t>(before.event), trigger_first, trigger_second,
                event.kind, side, {strength[buy ? 0 : 3], strength[buy ? 1 : 2], strength[buy ? 3 : 0],
                strength[buy ? 2 : 1], info.side == side ? queue : 0.0, trade_aggresses ? pressure : 0.0,
                trade_aggresses ? 0.0 : pressure, strength[4], strength[5], flip_same ? flip_strength : 0.0,
                flip_same ? 0.0 : flip_strength, strength[6], normal_trade, valid_trade ? visible : 0.0, short_vol, normal_vol}});
        }
    }
}
}  // namespace

std::shared_ptr<const OpeningPrestate> prepare_opening_prestate(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, bool capture_fifo, bool capture_context_levels) {
    auto shared = std::make_shared<OpeningPrestate>();
    shared->has_fifo = capture_fifo || capture_context_levels;
    shared->has_context_levels = capture_context_levels;
    shared->marketable_orders.resize(plan.orders.size());
    shared->snapshots = prestate(events, plan, day, shared.get());
    return shared;
}

std::span<const std::uint8_t> opening_marketable_orders(const OpeningPrestate& state) {
    return state.marketable_orders;
}

void visit_opening_impacts(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const ImpactVisitor& visitor, const OpeningPrestate* shared) {
    opening_math::require_frozen_svml();
    if (shared) visit_impacts(events, plan, shared->snapshots, visitor);
    else visit_impacts(events, plan, prestate(events, plan, day), visitor);
}

std::vector<OpeningBboMove> opening_bbo_moves(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, const OpeningPrestate* shared) {
    opening_math::require_frozen_svml();
    const auto owned = shared ? std::vector<Snapshot>{} : prestate(events, plan, day);
    const auto& states = shared ? shared->snapshots : owned;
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
        const auto& event = events[before.event];
        output.push_back({event.timestamp, event.sequence, bid, ask, delta, db != 0, 0.0});
        strengths.push_back(-std::abs(static_cast<double>(delta)) / static_cast<double>(ask - bid));
    }
    opening_math::numpy_expm1(strengths);
    for (std::size_t i = 0; i < output.size(); ++i) output[i].strength = -strengths[i];
    return output;
}

void visit_opening_template_events(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const TemplateEventVisitor& visitor, const OpeningPrestate* shared) {
    using Profile = TemplateProfile;
    const auto owned = shared ? std::vector<Snapshot>{} : prestate(events, plan, day);
    const auto& tape = shared ? shared->snapshots : owned;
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
        if (events[before.event].kind == Kind::trade) states[i - 1].trade_sign = after.trade_direction;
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
        const auto& event = events[before.event];
        const auto& order = plan.orders[plan.slots[before.event].first];
        const auto projected_quantity = event.kind == Kind::order && projects_opening_quantity(order)
            ? order.initial_quantity : event.quantity;
        const TemplateEvent evidence{event.timestamp, event.sequence, event.kind == Kind::trade ? event.bid : event.id,
            event.kind == Kind::trade ? event.ask : 0, signed_price(before.bid.price), signed_price(before.ask.price),
            signed_price(after.bid.price), signed_price(after.ask.price), static_cast<double>(event.price),
            static_cast<double>(projected_quantity), order.side};
        const auto db = evidence.after_bid - evidence.before_bid;
        const auto da = evidence.after_ask - evidence.before_ask;
        const bool only_bid = (db < 0.0 || db > 0.0) && da == 0.0;
        const bool only_ask = (da < 0.0 || da > 0.0) && db == 0.0;
        const auto spread_delta = after.spread - before.spread;
        const bool flip = before.imbalance * after.imbalance < 0.0;
        const auto sign = states[i].trade_sign;
        const auto consumed = sign > 0 ? before.ask : before.bid;
        const auto remaining = sign > 0 ? after.ask : after.bid;
        const auto normal_quantity = before.recent_count && before.recent_quantity > 0
            ? static_cast<double>(before.recent_quantity) / before.recent_count
            : std::max<double>(consumed.quantity, 1.0);
        const bool trade = event.kind == Kind::trade && sign != 0.0
            && (event.quantity >= normal_quantity || consumed.top_quantity - remaining.top_quantity >= 1);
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
            if (event.kind == Kind::order && order.type == OrderType::limit && projected_quantity > 0 && order.side == side) {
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
constexpr auto open = (9 * 3600 + 30 * 60) * second;
constexpr std::size_t missing_order = std::numeric_limits<std::size_t>::max();

struct OrderObservation {
    std::size_t offset, slot;
    double quantity;
    double own_front, opposite_front;
    std::int64_t ahead;
};

struct TradeObservations {
    std::array<std::vector<std::int64_t>, 4> keys;
    std::vector<std::size_t> owners;
    std::vector<std::int64_t> quantities, prices;

    void add(std::size_t slot, const Event& order, const Event& trade) {
        const auto exact_projection = [](std::int64_t value) {
            const auto rounded = static_cast<double>(value);
            return rounded < 0x1p63 ? static_cast<std::int64_t>(rounded) : INT64_MIN;
        };
        keys[0].push_back(order.timestamp);
        keys[1].push_back(trade.timestamp);
        keys[2].push_back(exact_projection(order.sequence));
        keys[3].push_back(exact_projection(trade.sequence));
        owners.push_back(slot);
        quantities.push_back(trade.quantity);
        prices.push_back(trade.price);
    }
};

template<class Book>
double frontload(const Book& book, double tick, double scale) {
    if (book.empty()) return missing;
    std::array<double, 5> weights{}, exponents{};
    const auto best = book.begin()->first;
    std::size_t size = 0;
    for (auto quote = book.begin(); quote != book.end() && size < weights.size(); ++quote, ++size) {
        weights[size] = static_cast<double>(quote->second);
        exponents[size] = -(static_cast<double>(std::abs(quote->first - best)) / tick) / scale;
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

std::vector<EventHistory> context_history(std::span<const Event> events, const ReplayPlan& plan,
    std::span<const Snapshot> states, double tick) {
    std::vector<EventHistory> history(states.size() + 1);
    for (std::size_t i = 0; i < states.size(); ++i) {
        const auto& quote = states[i];
        const auto& event = events[quote.event];
        auto& prefix = history[i + 1];
        prefix = history[i];
        if (event.kind == Kind::trade) {
            const auto [bid, ask] = plan.slots[quote.event];
            prefix.signed_trade += plan.orders[bid].event > plan.orders[ask].event ? 1.0 : -1.0;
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
        if (!i || !quote.bid.price || quote.bid.price != previous.bid.price) prefix.bid_change_time = event.timestamp;
        if (!i || !quote.ask.price || quote.ask.price != previous.ask.price) prefix.ask_change_time = event.timestamp;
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

std::vector<ExecutionDiagnostic> execution_diagnostics(const TradeObservations& trades, std::size_t orders,
    std::int64_t start, const OpeningContextOptions& options) {
    std::vector<ExecutionDiagnostic> result(orders);
    std::array<const std::int64_t*, 4> input;
    for (std::size_t i = 0; i < input.size(); ++i) input[i] = trades.keys[i].data();
    std::vector<double> weights(trades.owners.size());
    if (pair_response_time(weights.size(), input.data(), options.wall_scale, options.event_scale,
        options.power, start, start + 300 * second, weights.data())) {
        throw std::runtime_error("native order context execution kernel failed");
    }
    for (std::size_t i = 0; i < weights.size(); ++i) {
        auto& order = result[trades.owners[i]];
        const auto quantity = static_cast<double>(trades.quantities[i]);
        order.shares += quantity;
        order.weighted += quantity * weights[i];
        order.prices.push_back(trades.prices[i]);
    }
    return result;
}

OpeningOrderContext score_context(const Event& event, const Order& info, const OrderObservation& order,
    std::span<const Snapshot> tape, std::span<const EventHistory> history, std::span<const double> jumps,
    ExecutionDiagnostic& execution, std::int64_t latest_submit, const OpeningContextOptions& options) {
    OpeningOrderContext result{event.id, {}, {}};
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

    const auto effective = info.type == OrderType::own_best ? own.price : event.price;
    const bool market = info.type == OrderType::market;
    const bool marketability_known = market || (effective > 0 && other.price > 0);
    const auto gap = market ? 0.0 : std::max(sign * (static_cast<double>(other.price) - static_cast<double>(effective)), 0.0);
    const auto& age = history[order.offset + 1];
    const auto since = std::max(static_cast<double>(event.timestamp - (buy ? age.bid_change_time : age.ask_change_time)) / 1e9, 0.0);
    const bool execution_known = event.timestamp <= latest_submit && execution.shares <= order.quantity;
    const auto speed = execution_known ? execution.weighted / order.quantity : 0.0;
    std::array exp{-gap / (options.tick * options.marketability_scale), -since / 0.25, -since,
        -(order.quantity * speed / (static_cast<double>(other.top_quantity) + epsilon)) / options.depth_consumption_scale};
    opening_math::phase_exp(exp);
    const auto marketability = std::max(exp[0], std::numeric_limits<double>::denorm_min());
    if (marketability_known) {
        set_context(result, 14, marketability);
        if (market || own.price > 0) {
            const bool near = !market && std::abs(static_cast<double>(effective) - static_cast<double>(own.price)) <= options.tick + epsilon;
            set_context(result, 5, near ? 1.0 - marketability : 0.0);
        }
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
    const auto diagnostic_marketability = std::max(std::exp(-(gap / options.tick) / options.marketability_scale),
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

    explicit PurposeObservations(std::size_t order_slots) : first_cancel(order_slots, absent) {}

    template<class Book>
    static double visible(const Book& book, const Event& event, const Order& order) {
        if (order.type == OrderType::market) return 0.0;
        if (book.empty()) return missing;
        const auto price = order.type == OrderType::own_best ? book.begin()->first : event.price;
        if (price <= 0) return missing;
        if (book.size() >= 5) {
            const auto boundary = std::next(book.begin(), 4)->first;
            if (order.side == Side::buy ? price < boundary : price > boundary) return 0.0;
        }
        return static_cast<double>(projects_opening_quantity(order) ? order.initial_quantity : event.quantity);
    }

    void observe(const Event& event, const Order& order, std::span<const DepthLevel> own, std::size_t owner,
        std::size_t offset, std::span<const PurposeMarketInput> requests) {
        if (event.kind == Kind::order) {
            if (order_offsets.size() >= requests.size() || requests[order_offsets.size()].order_id != event.id) {
                throw std::logic_error("opening purpose market order identity differs");
            }
            order_offsets.push_back(offset);
            visible_qty.push_back(visible(own, event, order));
        } else if (event.kind == Kind::cancel && first_cancel[owner] == absent) {
            first_cancel[owner] = offset;
        }
    }

    void observe_after(const OpeningBestQuotes& quotes) {
        const auto [bid, bid_qty] = quotes.bid;
        const auto [ask, ask_qty] = quotes.ask;
        endpoint.push_back(microprice({bid, bid_qty, 0}, {ask, ask_qty, 0}));
    }
};

std::vector<PurposeMarketEvidence> reduce_opening_purpose_market(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, std::span<const Snapshot> tape, const PurposeObservations& observations,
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
        timestamps.push_back(events[state.event].timestamp);
        sequence.push_back(events[state.event].sequence);
    }
    if (!std::is_sorted(timestamps.begin(), timestamps.end())) {
        throw std::invalid_argument("opening purpose recovery requires ordered event times");
    }
    std::array<std::vector<Strength>, 2> strengths;
    for (auto& side : strengths) side.reserve(tape.size());
    visit_impacts(events, plan, tape, [&](const OpeningImpact& at) {
        const auto& x = at.values;
        const auto side = at.response_side == Side::buy ? 0 : 1;
        if (side == 0) jumps[strengths[side].size()] = x[11];
        strengths[side].push_back({std::max({x[4], x[5], x[1], x[8]}), x[8], x[11], x[10],
            std::max({x[5], x[9], x[10]})});
    });
    const auto count = strengths[0].size();
    if (count + 1 != tape.size() || count != strengths[1].size()) throw std::logic_error("opening purpose shock axis differs");
    const auto own_side = [&](auto i) {
        return plan.orders[plan.slots[tape[order_offsets[i]].event].first].side == Side::buy ? 0 : 1;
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
    const auto cutoff = day + (9 * 3600 + 35 * 60) * second;
    for (std::size_t i = 0; i < orders.size(); ++i) {
        auto& row = output[i];
        row.order_id = orders[i].order_id;
        row.shock_feed_known = count != 0;
        const auto slot = plan.slots[tape[order_offsets[i]].event].first;
        const auto cancel = first_cancel[slot];
        if (cancel == absent || timestamps[cancel] >= cutoff - 250000000) continue;
        const auto end = std::upper_bound(timestamps.begin(), timestamps.end(), timestamps[cancel] + 250000000) - timestamps.begin();
        if (!end) continue;
        const auto stop = previous[end - 1];
        if (stop == absent || stop < cancel || !std::isfinite(tape[cancel].microprice) || !std::isfinite(tape[cancel].spread)) continue;
        row.cancel_impact = std::tanh((endpoint[stop] - tape[cancel].microprice) / std::max(tape[cancel].spread, tick));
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

OpeningOrderMarket build_opening_order_market(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, const OpeningContextOptions& options,
    std::span<const PurposeMarketInput> purposes, double depletion_scale, const OpeningPrestate* shared) {
    opening_math::require_frozen_svml();
    for (const auto value : {options.tick, options.best_depth_scale, options.marketability_scale,
        options.book_decay_scale, options.wall_scale, options.event_scale, options.power,
        options.depth_consumption_scale, options.sweep_scale}) {
        if (!std::isfinite(value) || !(value > 0.0)) throw std::invalid_argument("order context scales must be positive");
    }
    std::vector<OrderObservation> orders;
    std::vector<std::size_t> position(plan.orders.size(), missing_order);
    TradeObservations trades;
    const bool observe_purposes = !purposes.empty();
    if (observe_purposes && (!std::isfinite(depletion_scale) || depletion_scale <= 0.0)) {
        throw std::invalid_argument("opening purpose depletion scale must be positive");
    }
    PurposeObservations purpose_state(observe_purposes ? plan.orders.size() : 0);
    const auto owned = shared && shared->has_context_levels ? nullptr
        : prepare_opening_prestate(events, plan, day, true, true);
    const auto& book = owned ? *owned : *shared;
    const auto& tape = book.snapshots;
    for (std::size_t offset = 0; offset < tape.size(); ++offset) {
        const auto event_no = tape[offset].event;
        const auto& event = events[event_no];
        const auto [first, other] = plan.slots[event_no];
        if (event.kind == Kind::order) {
            const auto& info = plan.orders[first];
            const auto& levels = book.context_levels[orders.size()];
            const bool buy = info.side == Side::buy;
            if (observe_purposes) purpose_state.observe(event, info, levels[buy ? 0 : 1].view(), first, offset, purposes);
            const auto bid = frontload(levels[0].view(), options.tick, options.book_decay_scale);
            const auto ask = frontload(levels[1].view(), options.tick, options.book_decay_scale);
            const auto quantity = projects_opening_quantity(info) ? info.initial_quantity : event.quantity;
            position[first] = orders.size();
            orders.push_back({offset, first, static_cast<double>(quantity), buy ? bid : ask, buy ? ask : bid,
                book.fifo_ahead[event_no]});
        } else if (event.kind == Kind::trade) {
            for (auto order : {first, other}) {
                if (position[order] != missing_order) trades.add(position[order], events[plan.orders[order].event], event);
            }
        } else if (observe_purposes) {
            purpose_state.observe(event, plan.orders[first], {}, first, offset, purposes);
        }
        if (observe_purposes) purpose_state.observe_after(book.quotes(event_no + 1));
    }
    const auto start = day + open;
    auto execution = execution_diagnostics(trades, orders.size(), start, options);
    const auto history = context_history(events, plan, tape, options.tick);
    OpeningOrderMarket result;
    std::vector<double> jumps;
    if (observe_purposes) {
        jumps.resize(tape.size());
        result.purposes = reduce_opening_purpose_market(events, plan, day, tape, purpose_state, purposes,
            options.tick, options.wall_scale, options.event_scale, depletion_scale, jumps);
    } else {
        jumps = opening_volatility_jumps(tape);
    }
    const auto horizon = options.wall_scale * std::pow(-std::log(0.01), 1.0 / options.power);
    const auto latest = start + 300 * second - (horizon > 300.0 ? 300 * second + 1 : static_cast<std::int64_t>(horizon * 1e9));
    result.contexts.reserve(orders.size());
    for (std::size_t i = 0; i < orders.size(); ++i) {
        const auto& order = orders[i];
        const auto& info = plan.orders[order.slot];
        result.contexts.push_back(score_context(events[info.event], info, order, tape, history, jumps, execution[i], latest, options));
    }
    return result;
}

std::vector<OpeningOrderContext> build_opening_order_contexts(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, const OpeningContextOptions& options) {
    return build_opening_order_market(events, plan, day, options, {}, 0.0).contexts;
}

}  // namespace szse344
