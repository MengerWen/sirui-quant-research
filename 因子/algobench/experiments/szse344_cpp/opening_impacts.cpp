#include "opening_impacts.hpp"
#include "../../native/opening_cpp/opening_impacts.hpp"
#include "opening_math.hpp"
#include "opening_prestate.hpp"

#include <deque>
#include <limits>
#include <numeric>
#include <stdexcept>

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <immintrin.h>
#endif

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

using opening_cpp::impact::price_difference;
using opening_cpp::impact::impact_spread;
using opening_cpp::impact::advance_impact_volatility;
using opening_cpp::impact::opening_volatility_jumps;
using opening_cpp::impact::impact_strengths;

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
        const auto strength = impact_strengths(bid, ask, change, spread, volatility_exponent,
            valid_trade, event.quantity, normal_trade);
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

namespace {

struct TemplateOfiBatch {
    std::array<double, 8> ofi8, ofi32;
};

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
[[gnu::target("avx512f")]]
__m512d sum_template_window_lanes(const __m512d* sums) {
    const auto left = _mm512_add_pd(_mm512_add_pd(sums[0], sums[1]), _mm512_add_pd(sums[2], sums[3]));
    const auto right = _mm512_add_pd(_mm512_add_pd(sums[4], sums[5]), _mm512_add_pd(sums[6], sums[7]));
    return _mm512_add_pd(left, right);
}

[[gnu::target("avx512f")]]
TemplateOfiBatch template_ofi_batch(const double* ofi) {
    __m512d short_ofi[8], long_ofi[8];
    for (std::size_t lane = 0; lane < 8; ++lane) {
        short_ofi[lane] = _mm512_loadu_pd(ofi + 24 + lane);
        auto sum = _mm512_loadu_pd(ofi + lane);
        sum = _mm512_add_pd(sum, _mm512_loadu_pd(ofi + 8 + lane));
        sum = _mm512_add_pd(sum, _mm512_loadu_pd(ofi + 16 + lane));
        long_ofi[lane] = _mm512_add_pd(sum, short_ofi[lane]);
    }
    // 每个 SIMD 通道对应一个窗口，保持 NumPy 八路部分和的加法树。
    TemplateOfiBatch result;
    _mm512_storeu_pd(result.ofi8.data(), sum_template_window_lanes(short_ofi));
    _mm512_storeu_pd(result.ofi32.data(), sum_template_window_lanes(long_ofi));
    return result;
}

[[gnu::target("avx512f")]]
unsigned template_volatility_mask(const double* squared_moves) {
    auto normal = _mm512_setzero_pd();
    auto recent = _mm512_setzero_pd();
    // 每个通道从旧到新累加，与对应的标量窗口逐项相同。
    for (std::size_t i = 0; i < 29; ++i) {
        normal = _mm512_add_pd(normal, _mm512_loadu_pd(squared_moves + i));
    }
    for (std::size_t i = 29; i < 32; ++i) {
        const auto move = _mm512_loadu_pd(squared_moves + i);
        normal = _mm512_add_pd(normal, move);
        recent = _mm512_add_pd(recent, move);
    }
    recent = _mm512_add_pd(recent, _mm512_loadu_pd(squared_moves + 32));
    return _mm512_cmp_pd_mask(
        _mm512_sqrt_pd(_mm512_mul_pd(recent, _mm512_set1_pd(1.0 / 4.0))),
        _mm512_sqrt_pd(_mm512_mul_pd(normal, _mm512_set1_pd(1.0 / 32.0))), _CMP_GT_OQ);
}
#endif

}  // namespace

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
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
    const bool vector_windows = tape.size() < 65'536 && __builtin_cpu_supports("avx512f");
#endif
    TemplateOfiBatch batch{};
    bool use_batch = false;
    for (std::size_t i = 8; i < tape.size(); ++i) {
        const auto& now = tape[i];
        const auto lane = i % 8;
        if (lane == 0) {
            use_batch = false;
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
            use_batch = vector_windows && i >= 32 && tape.size() - i >= 8;
            if (use_batch) batch = template_ofi_batch(ofi.data() + i - 31);
#endif
        }
        auto& values = states[i].response;
        const auto depth = static_cast<double>(now.bid.top_quantity) + now.ask.top_quantity;
        for (std::size_t group = 0; group < 2; ++group) {
            const std::size_t horizon = group == 0 ? 8 : 32;
            if (i < horizon) continue;
            const auto sum = use_batch ? (group == 0 ? batch.ofi8[lane] : batch.ofi32[lane])
                : opening_math::numpy_pairwise_sum(std::span(ofi).subspan(i - horizon + 1, horizon));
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
    [[maybe_unused]] unsigned volatility_mask = 0;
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
        bool sigma_jump = false;
        if (i >= 32) {
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
            const auto lane = i % 8;
            if (vector_windows && tape.size() - (i - lane) > 8) {
                if (lane == 0) volatility_mask = template_volatility_mask(squared_moves.data() + i - 31);
                sigma_jump = ((volatility_mask >> lane) & 1U) != 0;
            } else
#endif
            {
                // Keep the original addition order. Prefix subtraction can move the volatility threshold.
                const auto end = squared_moves.begin() + i + 1;
                const auto normal = std::accumulate(end - 32, end, 0.0);
                const auto short_run = std::accumulate(end - 3, end + 1, 0.0);
                sigma_jump = std::sqrt(short_run / 4.0) > std::sqrt(normal / 32.0);
            }
        }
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

using opening_cpp::impact::EventHistory;
using opening_cpp::impact::ExecutionDiagnostic;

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
    return opening_cpp::impact::score_context<false, OpeningOrderContext>(
        {event.id, event.timestamp, event.price, info.side == Side::buy, info.type == OrderType::market,
         info.type == OrderType::own_best, false},
        order, tape, history, jumps, execution, latest_submit, options);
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
    return opening_cpp::impact::reduce_purpose_market<PurposeMarketEvidence>(tape, observations, orders,
        day + (9 * 3600 + 35 * 60) * second, tick, wall, event_scale, depletion_scale, jumps,
        [&](const Snapshot& state) { return std::pair(events[state.event].timestamp, events[state.event].sequence); },
        [&](const auto& accept) { visit_impacts(events, plan, tape, accept); },
        [&](auto i) { return plan.orders[plan.slots[tape[observations.order_offsets[i]].event].first].side == Side::buy ? 0 : 1; },
        [&](const auto& first_cancel, auto offset, auto) { return first_cancel[plan.slots[tape[offset].event].first]; });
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
    const auto history = opening_cpp::impact::context_history(std::span<const Snapshot>(tape), options.tick, [&](const Snapshot& quote) {
        const auto& event = events[quote.event];
        if (event.kind != Kind::trade) return std::pair(event.timestamp, 0.0);
        const auto [bid, ask] = plan.slots[quote.event];
        return std::pair(event.timestamp, plan.orders[bid].event > plan.orders[ask].event ? 1.0 : -1.0);
    });
    OpeningOrderMarket result;
    std::vector<double> jumps;
    if (observe_purposes) {
        jumps.resize(tape.size());
        result.purposes = reduce_opening_purpose_market(events, plan, day, tape, purpose_state, purposes,
            options.tick, options.wall_scale, options.event_scale, depletion_scale, jumps);
    } else {
        jumps = opening_volatility_jumps(std::span<const Snapshot>(tape));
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
