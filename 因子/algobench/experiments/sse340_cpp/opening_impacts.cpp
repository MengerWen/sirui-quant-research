#include "opening_impacts.hpp"
#include "../../native/opening_cpp/opening_impacts.hpp"
#include "../../native/opening_cpp/opening_math.hpp"

#include <bit>
#include <deque>
#include <numeric>
#include <stdexcept>

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <immintrin.h>
#endif

namespace sse340 {
namespace {
namespace opening_math = opening_cpp::opening_math;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
constexpr std::size_t volatility_batch = 16;

[[gnu::target("avx2")]]
unsigned template_volatility_jumps(const double* first) {
    const auto* short_moves = first + 29;
    auto activity = _mm256_loadu_pd(short_moves);
    for (int offset : {4, 8, 12, 15})
        activity = _mm256_or_pd(activity, _mm256_loadu_pd(short_moves + offset));
    const auto bits = _mm256_castpd_si256(activity);
    // 所有短窗都为 +0 时，标准差不可能超过非负的长窗。
    if (_mm256_testz_si256(bits, bits)) return 0;

    __m256d normal[volatility_batch / 4]{};
    // 每个 lane 对应一个窗口，按标量顺序累加。短窗比长窗晚一笔结束。
    for (std::size_t i = 0; i < 29; ++i) {
        for (std::size_t group = 0; group < std::size(normal); ++group)
            normal[group] = _mm256_add_pd(normal[group], _mm256_loadu_pd(first + i + 4 * group));
    }
    unsigned mask = 0;
    for (std::size_t group = 0; group < std::size(normal); ++group) {
        const auto* moves = first + 4 * group;
        auto recent = _mm256_setzero_pd();
        for (std::size_t i = 29; i < 32; ++i) {
            const auto move = _mm256_loadu_pd(moves + i);
            normal[group] = _mm256_add_pd(normal[group], move);
            recent = _mm256_add_pd(recent, move);
        }
        recent = _mm256_add_pd(recent, _mm256_loadu_pd(moves + 32));
        const auto short_sigma = _mm256_sqrt_pd(_mm256_mul_pd(recent, _mm256_set1_pd(1.0 / 4.0)));
        const auto normal_sigma = _mm256_sqrt_pd(_mm256_mul_pd(normal[group], _mm256_set1_pd(1.0 / 32.0)));
        mask |= unsigned(_mm256_movemask_pd(_mm256_cmp_pd(short_sigma, normal_sigma, _CMP_GT_OQ))) << (4 * group);
    }
    return mask;
}
#endif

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

using opening_cpp::impact::price_difference;
using opening_cpp::impact::impact_spread;
using opening_cpp::impact::advance_impact_volatility;
using opening_cpp::impact::opening_volatility_jumps;
using opening_cpp::impact::impact_strengths;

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
        const auto strength = impact_strengths(bid, ask, change, spread, volatility_exponent,
            valid_trade, event.qty, normal_trade);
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
    struct FlowWindow {
        double sum = 0.0;
        unsigned fallback = 0;

        void add(double value) {
            if (std::abs(value) <= 0x1p48) sum += value;
            else ++fallback;
        }
        void remove(double value) {
            if (std::abs(value) <= 0x1p48) sum -= value;
            else --fallback;
        }
    };
    std::array<FlowWindow, 2> flows;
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
    double signed_trade = 0.0, trade_count = 0.0;
    for (std::size_t i = 0; i < std::min(tape.size(), std::size_t{8}); ++i) {
        signed_trade += states[i].trade_sign;
        trade_count += std::abs(states[i].trade_sign);
    }
    for (std::size_t i = 1; i < tape.size(); ++i) {
        const auto& now = tape[i];
        auto& values = states[i].response;
        const auto depth = static_cast<double>(now.bid.top_quantity) + now.ask.top_quantity;
        const auto spread = std::max(now.spread, 1.0);
        for (std::size_t group = 0; group < 2; ++group) {
            const std::size_t horizon = group == 0 ? 8 : 32;
            auto& flow = flows[group];
            if (i > horizon) flow.remove(ofi[i - horizon]);
            flow.add(ofi[i]);
            if (i < horizon) continue;
            // OFI 来自整数股数。至多 32 项、每项不超过 2^48 时，所有部分和恰好可表示。
            const auto sum = flow.fallback == 0 ? flow.sum
                : opening_math::numpy_pairwise_sum(std::span(ofi).subspan(i - horizon + 1, horizon));
            values[group] = sum / (std::abs(sum) + depth + 1e-12);
            const auto& earlier = tape[i - horizon];
            if (std::isfinite(now.spread)) {
                const auto change = now.microprice - earlier.microprice;
                values[3 + group] = change == 0.0 ? change : std::tanh(change / spread);
            }
        }
        if (i < 8) continue;
        values[2] = signed_trade / (trade_count + 1e-12);
        // 买卖方向为 -1、0、1，八笔窗可精确地删旧添新。
        signed_trade += states[i].trade_sign - states[i - 8].trade_sign;
        trade_count += std::abs(states[i].trade_sign) - std::abs(states[i - 8].trade_sign);
    }
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
    const bool vector_volatility = __builtin_cpu_supports("avx2");
    unsigned volatility_mask = 0;
#endif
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
        bool sigma_jump = false;
        if (i >= 32) {
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
            const auto lane = i % volatility_batch;
            if (vector_volatility && i - lane + volatility_batch < tape.size()) {
                if (lane == 0) volatility_mask = template_volatility_jumps(squared_moves.data() + i - 31);
                sigma_jump = ((volatility_mask >> lane) & 1U) != 0;
            } else
#endif
            {
                const auto end = squared_moves.begin() + i + 1;
                const auto normal = std::accumulate(end - 32, end, 0.0);
                const auto short_run = std::accumulate(end - 3, end + 1, 0.0);
                sigma_jump = std::sqrt(short_run / 4.0) > std::sqrt(normal / 32.0);
            }
        }
        unsigned changed = 0, increased = 0;
        for (std::size_t j = 0; j < states[i].response.size(); ++j) {
            const auto from = states[i].response[j];
            const auto change = states[i + 1].response[j] - from;
            if (std::abs(change) > 1e-12 * std::max(1.0, std::abs(from))) {
                changed |= 1U << j;
                increased |= unsigned(change > 0.0) << j;
            }
        }
        const auto move = after.microprice - before.microprice;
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
            for (auto bits = changed; bits; bits &= bits - 1) {
                const auto j = std::countr_zero(bits);
                const bool aligned = ((increased >> j) & 1U) == (side == Side::buy);
                emit(8 + 2 * j + !aligned, !aligned ? Profile::retreat : j < 3 ? Profile::active_priority : Profile::chase);
            }
            if (std::abs(move) >= 1.0) emit(18, direction * move > 0.0 ? Profile::chase : Profile::retreat);
        }
    }
}

namespace {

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

using opening_cpp::impact::EventHistory;
using opening_cpp::impact::ExecutionDiagnostic;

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
    return opening_cpp::impact::score_context<true, OpeningOrderContext>(
        {event.order, event.ts, event.price, info.side == Side::buy, !info.has_add(), false, info.initial_quantity > 0},
        order, tape, history, jumps, execution, latest_submit, options);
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
    return opening_cpp::impact::reduce_purpose_market<PurposeMarketEvidence>(tape, observations, orders,
        window.end, tick, wall, event_scale, depletion_scale, jumps,
        [](const Snapshot& state) { return std::pair(state.row.event->event.ts, state.row.event->event.seq); },
        [&](const auto& accept) { visit_impacts(tape, accept); },
        [&](auto i) { return tape[observations.order_offsets[i]].row.order->side == Side::buy ? 0 : 1; },
        [](const auto& first_cancel, auto, auto i) { return first_cancel[i]; });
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
    const auto history = opening_cpp::impact::context_history(std::span<const Snapshot>(tape), options.tick,
        [](const Snapshot& quote) { return std::pair(quote.row.event->event.ts, static_cast<int>(quote.row.trade_direction)); });
    std::vector<double> jumps;
    OpeningOrderMarket result;
    if (purposes.empty()) {
        jumps = opening_volatility_jumps(std::span<const Snapshot>(tape));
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
