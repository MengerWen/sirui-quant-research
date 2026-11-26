#include "opening_candidates.hpp"
#include "opening_prestate.hpp"
#include "opening_impacts.hpp"
#include "opening_math.hpp"
#include "../../native/opening_cpp/opening_matching_resources.hpp"
#include "opening_response_templates.hpp"
#include "score_probe.hpp"
#include "../../native/kernels/response_pruning/impact_query_v1.hpp"
#ifdef SZSE344_F40_MATCHING
#include "../../native/opening_cpp/opening_assignment.hpp"
#include "../../native/opening_cpp/opening_bbo.hpp"
#include "../../native/kernels/bbo_sweep/bbo_replacement_outer_v1.hpp"
#endif

#include <algorithm>
#include <array>
#include <atomic>
#include <bit>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <functional>
#include <future>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <numeric>
#include <optional>
#include <stdexcept>
#include <syncstream>
#include <thread>
#include <tuple>
#include <type_traits>

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <immintrin.h>
#endif

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wsubobject-linkage"
#include "../../native/pair_engine.cpp"
#pragma GCC diagnostic pop
#ifdef SZSE344_DEPTH_SVML
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wmaybe-uninitialized"
#endif
#include "../../native/pair_svml_math.hpp"
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic pop
#endif
#endif

namespace szse344 {
namespace {
constexpr std::int64_t opening_time = (9 * 3600 + 30 * 60) * 1000000000LL;
constexpr std::int64_t nanoseconds_per_day = 86400 * 1000000000LL;

struct DirectionalContribution {
    double value = 0;
    std::int64_t anchor = -1;
};

class QuantityBuckets {
    using Positions = std::vector<std::int64_t>;
    using Iterator = Positions::const_iterator;

    static int key(double value) { return static_cast<int>(std::bit_cast<std::uint64_t>(value) >> 49); }

public:
    bool empty() const { return positions_.empty(); }

    void build(std::span<const std::int64_t> axis, std::span<const double> quantities) {
        for (std::size_t i = 0; i < axis.size(); ++i) {
            const auto qty = quantities[axis[i]];
            if (qty > 0.0 && std::isfinite(qty)) positions_[key(qty)].push_back(i);
        }
    }

    bool select(std::span<const std::int64_t> axis, std::int64_t begin, std::int64_t end,
        double cancelled, double residual, double fraction, std::int64_t workspace, bool canonical_axis,
        Positions& candidates) const {
        if (end - begin < 64) return false;
        const auto band = 1.000001 + fraction;
        const auto keys = [&](double quantity) -> std::pair<int, int> {
            if (!(quantity > 0.0) || !std::isfinite(quantity)) return {0, -1};
            return {key(quantity / band), key(quantity * band)};
        };
        auto first = keys(cancelled), second = keys(residual);
        if (first.first > second.first) std::swap(first, second);
        second.first = std::max(second.first, first.second + 1);
        std::array<std::pair<Iterator, Iterator>, 24> ranges{};
        std::size_t n = 0;
        std::int64_t count = 0;
        const auto limit = std::min((end - begin) / 2, workspace / static_cast<std::int64_t>(sizeof(std::int64_t)));
        for (const auto& bounds : {first, second}) {
            auto bucket = positions_.lower_bound(bounds.first);
            while (bucket != positions_.end() && bucket->first <= bounds.second) {
                const auto& positions = bucket->second;
                const auto low = std::lower_bound(positions.begin(), positions.end(), begin);
                const auto high = std::lower_bound(low, positions.end(), end);
                count += high - low;
                if (count > limit || n == ranges.size()) return false;
                ranges[n++] = {low, high};
                ++bucket;
            }
        }
        candidates.clear();
        candidates.reserve(count);
        constexpr std::int64_t max_words = 1024;
        const auto words = (end - begin + 63) / 64;
        if (canonical_axis && n > 1 && count >= 128 && words <= max_words && words <= count / 4) {
            // 同侧时间窗内，轴位置按原始订单行递增。用位图归并数量桶，保留候选遍历顺序。
            std::array<std::uint64_t, max_words> selected;
            std::fill_n(selected.begin(), words, std::uint64_t{0});
            for (std::size_t i = 0; i < n; ++i) {
                for (auto at = ranges[i].first; at != ranges[i].second; ++at) {
                    const auto offset = *at - begin;
                    selected[offset / 64] |= UINT64_C(1) << (offset % 64);
                }
            }
            for (std::int64_t word = 0; word < words; ++word) {
                for (auto bits = selected[word]; bits; bits &= bits - 1) {
                    candidates.push_back(axis[begin + 64 * word + std::countr_zero(bits)]);
                }
            }
            return true;
        }
        for (std::size_t i = 0; i < n; ++i) {
            for (auto at = ranges[i].first; at != ranges[i].second; ++at) candidates.push_back(axis[*at]);
        }
        if (!canonical_axis || n > 1) std::sort(candidates.begin(), candidates.end());
        return true;
    }

private:
    std::map<int, Positions> positions_;
};

class StockColumns {
public:
    enum Integer { order_id, submit_seq, submit_time, channel, cancel_owner, cancel_seq, cancel_time,
        child_offsets, child_seq, child_trade_count, axis, window_start, window_end, submit_segment, cancel_segment };
    enum Floating { submit_qty, submit_price, submit_ticks, bid_price, bid_ticks, ask_price, ask_ticks,
        effective_price, effective_ticks, cancel_qty, remaining_before, cancel_spread, spread_ticks, child_qty };

    void append_order(const Event& event, const Order& order, std::int64_t bid, std::int64_t ask,
                      std::int64_t units, std::int64_t quantity) {
        auto effective = event.price;
        if (order.type == OrderType::market) effective = order.side == Side::buy ? ask : bid;
        if (order.type == OrderType::own_best) effective = order.side == Side::buy ? bid : ask;
        integer[order_id].push_back(event.id);
        integer[submit_seq].push_back(event.sequence);
        integer[submit_time].push_back(event.timestamp);
        integer[channel].push_back(event.channel);
        side.push_back(static_cast<std::int8_t>(order.side));
        kind.push_back(static_cast<std::int8_t>(order.type) + 1);
        floating[submit_qty].push_back(static_cast<double>(quantity));
        floating[submit_price].push_back(static_cast<double>(event.price));
        floating[submit_ticks].push_back(ticks(event.price, units, false));
        floating[bid_price].push_back(price_or_missing(bid));
        floating[bid_ticks].push_back(ticks(bid, units, false));
        floating[ask_price].push_back(price_or_missing(ask));
        floating[ask_ticks].push_back(ticks(ask, units, false));
        floating[effective_price].push_back(price_or_missing(effective));
        floating[effective_ticks].push_back(ticks(effective, units, false));
    }

    void append_cancel(std::int64_t owner, const Event& event, double cumulative,
                       std::int64_t spread, std::int64_t units) {
        const double quantity = static_cast<double>(event.quantity);
        const auto before = floating[submit_qty][owner] - cumulative + quantity;
        if (before < quantity) throw std::logic_error("visible cancellation exceeds projected order quantity");
        integer[cancel_owner].push_back(owner);
        integer[cancel_seq].push_back(event.sequence);
        integer[cancel_time].push_back(event.timestamp);
        floating[cancel_qty].push_back(quantity);
        floating[remaining_before].push_back(before);
        floating[cancel_spread].push_back(spread >= 0 ? static_cast<double>(spread) : missing);
        floating[spread_ticks].push_back(ticks(spread, units, true));
    }

    bool add_windows(const CandidateOptions& options) {
        auto& positions = integer[axis];
        const auto& times = integer[submit_time];
        const auto& cancel_times = integer[cancel_time];
        auto& lower = integer[window_start];
        auto& upper = integer[window_end];
        positions.clear();
        lower.resize(cancel_times.size());
        upper.resize(cancel_times.size());
        const std::int64_t order_count = times.size();
        positions.reserve(order_count);
        const auto make_group = [&](std::int8_t group) {
            const auto begin = positions.size();
            for (std::int64_t order = 0; order < order_count; ++order) {
                if (!group || side[order] == group) positions.push_back(order);
            }
            const auto first = positions.begin() + begin;
            std::stable_sort(first, positions.end(), [&](auto lhs, auto rhs) { return times[lhs] < times[rhs]; });
            for (std::size_t cancel = 0; cancel < cancel_times.size(); ++cancel) {
                if (group && side[integer[cancel_owner][cancel]] != group) continue;
                const auto stamp = cancel_times[cancel], wall = options.wall_limit_ns;
                const auto early = stamp < INT64_MIN + wall ? INT64_MIN : stamp - wall;
                const auto late = stamp > INT64_MAX - wall ? INT64_MAX : stamp + wall;
                lower[cancel] = std::lower_bound(first, positions.end(), early,
                    [&](auto order, auto value) { return times[order] < value; }) - positions.begin();
                upper[cancel] = std::upper_bound(first, positions.end(), late,
                    [&](auto value, auto order) { return value < times[order]; }) - positions.begin();
            }
            return std::is_sorted(first, positions.end());
        };
        if (options.full_enumeration_audit) return make_group(0);
        const bool buy_sorted = make_group(1);
        const bool sell_sorted = make_group(-1);
        return buy_sorted && sell_sorted;
    }

    std::array<std::vector<std::int64_t>, 15> integer;
    std::array<std::vector<double>, 14> floating;
    std::vector<std::int8_t> side, kind;
    std::vector<std::int64_t> order_ahead, cancel_ahead, cancel_best;
    std::vector<std::int64_t> terminal_time, terminal_sequence;
    std::vector<double> marketability, execution_speed;
    bool off_tick_axis = false;
    bool canonical_axis = false;
    bool monotone_identity = false;
    bool aligned_clock = false;
    QuantityBuckets quantity_buckets;
    struct QuantityWindow {
        static constexpr std::uint32_t unknown = UINT32_MAX, use_full_window = UINT32_MAX - 1;
        std::uint32_t offset = unknown, size = 0;
    };
    std::vector<QuantityWindow> quantity_windows;
    std::vector<std::int64_t> quantity_window_positions;
    std::int64_t quantity_window_workspace = 0;
    double quantity_window_fraction = 0;

private:
    static double price_or_missing(std::int64_t value) {
        return value > 0 ? static_cast<double>(value) : missing;
    }

    double ticks(std::int64_t raw, std::int64_t units, bool allow_zero) {
        if (raw < 0 || (!allow_zero && raw == 0)) return missing;
        if (raw > (1LL << 53)) {
            throw std::runtime_error("candidate raw quote exceeds the exact float64 integer range");
        }
        off_tick_axis |= raw % units != 0;
        return static_cast<double>(raw) / static_cast<double>(units);
    }
};

struct ChildEvent {
    std::size_t event;
    std::int64_t spread, ahead, best;
};

std::int64_t execution_sequence(std::int64_t sequence) {
    // The formal execution-speed projection converts these sequences through float64.
    const double value = static_cast<double>(sequence);
    return value < 0x1p63 ? static_cast<std::int64_t>(value) : INT64_MIN;
}

double order_marketability(const StockColumns& stock, std::size_t order, double scale) {
    const bool buy = stock.side[order] == static_cast<int>(Side::buy);
    const auto effective = stock.floating[StockColumns::effective_ticks][order];
    const auto opponent = stock.floating[buy ? StockColumns::ask_ticks : StockColumns::bid_ticks][order];
    if (stock.kind[order] == static_cast<int>(OrderType::market) + 1) return 1.0;
    if (!std::isfinite(effective) || !std::isfinite(opponent)) return missing;
    const auto gap = std::max(buy ? opponent - effective : effective - opponent, 0.0);
    return std::max(std::exp(-(gap / scale)), std::numeric_limits<double>::denorm_min());
}

StockColumns prepare(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
                     const CandidateOptions& options, const Signature* scoring = nullptr,
                     bool compute_execution = true, bool capture_cancel_best = false, bool capture_terminal = false,
                     const OpeningPrestate* tape = nullptr) {
    StockColumns stock;
    std::optional<OpeningReplay> replay;
    if (!tape || (options.capture_fifo && !tape->has_fifo)) {
        tape = nullptr;
        replay.emplace(events, plan, day, options.capture_fifo);
    }
    std::vector<std::int64_t> positions(plan.orders.size(), -1);
    std::vector<std::int64_t> counts;
    const auto start = day + opening_time;
    const auto end = start + 300 * 1000000000LL;
    const bool reordered_views = std::any_of(plan.orders.begin(), plan.orders.end(), projects_opening_quantity);
    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        if (event.kind != Kind::order || event.timestamp < start) continue;
        const auto slot = plan.slots[index].first;
        const auto& order = plan.orders[slot];
        if (!is_observable_opening_event(event, order)) continue;
        positions[slot] = counts.size();
        counts.push_back(0);
    }

    const auto children = [&](std::size_t index, auto visit) {
        const auto& event = events[index];
        if (event.kind == Kind::order) return;
        const auto [first, second] = plan.slots[index];
        const auto& order = plan.orders[first];
        if (!is_observable_opening_event(event, order)) return;
        // Observable windows preserve native identity but put all context before evidence.
        const auto child = [&](std::size_t slot) {
            if (positions[slot] >= 0 && (!reordered_views || event.timestamp >= start)
                && index > plan.orders[slot].event) {
                visit(positions[slot]);
            }
        };
        child(first);
        if (event.kind == Kind::trade) child(second);
    };
    for (std::size_t index = 0; index < events.size(); ++index) {
        children(index, [&](auto owner) { ++counts[owner]; });
    }
    auto& offsets = stock.integer[StockColumns::child_offsets];
    offsets.resize(counts.size() + 1);
    for (auto column : {StockColumns::order_id, StockColumns::submit_seq, StockColumns::submit_time, StockColumns::channel}) {
        stock.integer[column].reserve(counts.size());
    }
    for (auto column : {StockColumns::submit_qty, StockColumns::submit_price, StockColumns::submit_ticks,
            StockColumns::bid_price, StockColumns::bid_ticks, StockColumns::ask_price, StockColumns::ask_ticks,
            StockColumns::effective_price, StockColumns::effective_ticks}) {
        stock.floating[column].reserve(counts.size());
    }
    stock.side.reserve(counts.size());
    stock.kind.reserve(counts.size());
    if (options.capture_fifo) stock.order_ahead.reserve(counts.size());
    std::partial_sum(counts.begin(), counts.end(), offsets.begin() + 1);
    std::vector<ChildEvent> by_order(offsets.back());
    std::copy_n(offsets.begin(), counts.size(), counts.begin());

    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        const auto best = [&] () -> OpeningPrestate::Sides {
            if (tape) return tape->best_prices[index];
            return {replay->depth().best(Side::buy), replay->depth().best(Side::sell)};
        };
        const auto ahead = [&] {
            return tape ? tape->fifo_ahead[index] : replay->quantity_ahead_of_next().value_or(-1);
        };
        if (event.kind == Kind::order) {
            const auto slot = plan.slots[index].first;
            const auto& order = plan.orders[slot];
            if (positions[slot] >= 0) {
                const auto [bid, ask] = best();
                stock.append_order(event, order, bid, ask, options.raw_units_per_tick,
                    projects_opening_quantity(order) ? order.initial_quantity : event.quantity);
                if (options.capture_fifo) stock.order_ahead.push_back(ahead());
            }
        } else if (event.kind == Kind::cancel) {
            const auto [bid, ask] = best();
            const auto spread = bid > 0 && ask >= bid ? ask - bid : -1;
            const auto fifo = options.capture_fifo ? ahead() : -1;
            children(index, [&](auto owner) {
                const auto quote = capture_cancel_best ? (stock.side[owner] == 1 ? bid : ask) : 0;
                by_order[counts[owner]++] = {index, spread, fifo, quote};
            });
        } else {
            children(index, [&](auto owner) { by_order[counts[owner]++] = {index, -1, -1, 0}; });
        }
        if (replay) replay->apply_next();
    }

    auto& consumed = stock.floating[StockColumns::child_qty];
    auto& count = stock.integer[StockColumns::child_trade_count];
    auto& sequences = stock.integer[StockColumns::child_seq];
    // Keep a valid pointer for cursor searches even if every child slice is empty.
    consumed.resize(by_order.size() + 1);
    count.resize(by_order.size() + 1);
    sequences.resize(by_order.size() + 1);
    if (scoring) {
        stock.marketability.resize(counts.size(), missing);
    }
    if (scoring && compute_execution) {
        stock.execution_speed.resize(counts.size(), 0.0);
    }
    if (capture_terminal) {
        stock.terminal_time.resize(counts.size(), end);
        stock.terminal_sequence.resize(counts.size(), -1);
    }
    for (std::size_t owner = 0; owner + 1 < offsets.size(); ++owner) {
        double quantity = 0;
        double filled = 0, fast = 0;
        std::int64_t trades = 0;
        for (auto child = offsets[owner]; child < offsets[owner + 1]; ++child) {
            const auto& item = by_order[child];
            const auto& event = events[item.event];
            quantity += static_cast<double>(event.quantity);
            trades += event.kind == Kind::trade;
            consumed[child] = quantity;
            count[child] = trades;
            sequences[child] = event.sequence;
            if (event.kind == Kind::cancel) {
                stock.append_cancel(owner, event, quantity, item.spread, options.raw_units_per_tick);
                if (options.capture_fifo) stock.cancel_ahead.push_back(item.ahead);
                if (capture_cancel_best) stock.cancel_best.push_back(item.best);
            } else if (scoring && compute_execution) {
                const auto size = static_cast<double>(event.quantity);
                filled += size;
                const auto time = stock.integer[StockColumns::submit_time][owner];
                const auto sequence = stock.integer[StockColumns::submit_seq][owner];
                fast += size * response_time_value(time, event.timestamp,
                    execution_sequence(sequence), execution_sequence(event.sequence),
                    scoring->wall, scoring->events, scoring->power, start, end);
            }
        }
        if (capture_terminal && offsets[owner] < offsets[owner + 1] && quantity == stock.floating[StockColumns::submit_qty][owner]) {
            const auto& terminal = events[by_order[offsets[owner + 1] - 1].event];
            stock.terminal_time[owner] = terminal.timestamp;
            stock.terminal_sequence[owner] = terminal.sequence;
        }
        if (scoring && compute_execution) {
            const auto submitted = stock.floating[StockColumns::submit_qty][owner];
            stock.execution_speed[owner] = filled <= submitted ? fast / submitted : missing;
        }
        if (scoring) stock.marketability[owner] = order_marketability(stock, owner, scoring->marketability);
    }
    return stock;
}
void validate_candidate_options(const CandidateOptions& options) {
    if (options.wall_limit_ns < 0 || options.wall_limit_ns > nanoseconds_per_day
        || options.event_limit < -1 || options.raw_units_per_tick <= 0 || options.workspace_limit <= 0
        || !std::isfinite(options.quantity_fraction) || !std::isfinite(options.price_limit)) {
        throw std::invalid_argument("invalid opening candidate configuration");
    }
}

void validate_candidate_ticks(const CandidateStock& stock) {
    const auto integral = [](double value) { return !std::isfinite(value) || value == std::trunc(value); };
    const auto require = [&](double value) {
        if (!integral(value)) throw std::runtime_error("consumed candidate quote differs from the verified tick lattice");
    };
    const auto& i = stock.integer;
    const auto& f = stock.floating;
    // The production projector checks the selected operands after the identity and sequence gates.
    CandidateCursor probe(stock);
    for (std::int64_t cancel = 0; cancel < stock.cancels; ++cancel) {
        probe.cancel = cancel;
        const auto old = i[StockColumns::cancel_owner][cancel];
        for (auto at = i[StockColumns::window_start][cancel]; at < i[StockColumns::window_end][cancel]; ++at) {
            const auto next = i[StockColumns::axis][at];
            if (!probe.event_eligible(next) || stock.side[old] != stock.side[next] || i[StockColumns::order_id][old] == i[StockColumns::order_id][next]
                    || i[StockColumns::submit_seq][next] <= i[StockColumns::submit_seq][old]
                    || i[StockColumns::submit_time][next] < i[StockColumns::submit_time][old]) continue;
            const auto kind = stock.kind[next];
            if (kind == static_cast<int>(OrderType::market) + 1) continue;
            if (kind == static_cast<int>(OrderType::limit) + 1) {
                require(f[StockColumns::submit_ticks][next]);
                if (stock.kind[old] == 1) require(f[StockColumns::submit_ticks][old]);
            }
            require(f[stock.side[old] == 1 ? StockColumns::ask_ticks : StockColumns::bid_ticks][next]);
            require(f[kind == 1 ? StockColumns::submit_ticks : StockColumns::effective_ticks][next]);
        }
    }
    CandidateCursor validation(stock);
    CandidateCounts counts{};
    validation.advance(INT64_MAX, counts.data(), [&](const CandidateRow& row, std::int64_t) {
        const auto old = i[StockColumns::cancel_owner][row.cancel];
        if (stock.kind[old] == 1) require(f[StockColumns::submit_ticks][old]);
        require(f[StockColumns::spread_ticks][row.cancel]);
    });
}

void prepare_candidate_windows(StockColumns& stock, const CandidateOptions& options) {
    stock.canonical_axis = stock.add_windows(options);
    const auto& axis = stock.integer[StockColumns::axis];
    const auto& sequences = stock.integer[StockColumns::submit_seq];
    stock.monotone_identity = stock.canonical_axis && !options.full_enumeration_audit && options.event_limit < 0
        && std::is_sorted(axis.begin(), axis.end(), [&](auto a, auto b) {
            if (stock.side[a] != stock.side[b]) return stock.side[a] > stock.side[b];
            return sequences[a] < sequences[b];
        });
    stock.integer[StockColumns::submit_segment].resize(stock.side.size(), 0);
    stock.integer[StockColumns::cancel_segment].resize(stock.integer[StockColumns::cancel_owner].size(), 0);
    const auto aligned = [](std::int64_t time) { return time % CandidateCursor::clock_tick_ns == 0; };
    const auto& submits = stock.integer[StockColumns::submit_time];
    const auto& cancels = stock.integer[StockColumns::cancel_time];
    stock.aligned_clock = options.wall_limit_ns <= CandidateCursor::clock_tick_ns * CandidateCursor::max_clock_tick
        && std::all_of(submits.begin(), submits.end(), aligned) && std::all_of(cancels.begin(), cancels.end(), aligned);
}

void retain_quantity_windows(StockColumns& stock, const CandidateOptions& options) {
    const auto budget = static_cast<std::size_t>(std::min<std::int64_t>(4 * 1024 * 1024, options.workspace_limit / 16));
    const auto& lower = stock.integer[StockColumns::window_start];
    const auto& upper = stock.integer[StockColumns::window_end];
    const auto& axis = stock.integer[StockColumns::axis];
    const auto directory_bytes = lower.size() * sizeof(StockColumns::QuantityWindow);
    if (directory_bytes >= budget) return;
    const auto maximum_positions = (budget - directory_bytes) / sizeof(std::int64_t);
    stock.quantity_windows.resize(lower.size());
    stock.quantity_window_positions.reserve(maximum_positions);
    stock.quantity_window_workspace = options.workspace_limit;
    stock.quantity_window_fraction = options.quantity_fraction;
    std::vector<std::int64_t> selected;
    for (std::size_t cancel = 0; cancel < lower.size(); ++cancel) {
        auto& saved = stock.quantity_windows[cancel];
        if (!stock.quantity_buckets.select(axis, lower[cancel], upper[cancel],
                stock.floating[StockColumns::cancel_qty][cancel], stock.floating[StockColumns::remaining_before][cancel],
                options.quantity_fraction, options.workspace_limit, stock.canonical_axis, selected)) {
            saved.offset = StockColumns::QuantityWindow::use_full_window;
            continue;
        }
        if (selected.size() > maximum_positions - stock.quantity_window_positions.size()) break;
        saved = {static_cast<std::uint32_t>(stock.quantity_window_positions.size()),
                 static_cast<std::uint32_t>(selected.size())};
        stock.quantity_window_positions.insert(stock.quantity_window_positions.end(), selected.begin(), selected.end());
    }
}

template<class Consumer>
auto with_prepared_candidate_cursor(const StockColumns& stock, const CandidateOptions& options, const Consumer& consume) {
    const auto orders = static_cast<std::int64_t>(stock.side.size());
    const auto cancels = static_cast<std::int64_t>(stock.integer[StockColumns::cancel_owner].size());
    std::array<const std::int64_t*, 15> integer{};
    std::array<const double*, 14> floating{};
    for (std::size_t column = 0; column < integer.size(); ++column) integer[column] = stock.integer[column].data();
    for (std::size_t column = 0; column < floating.size(); ++column) floating[column] = stock.floating[column].data();
    const CandidateStock input{orders, cancels, stock.integer[StockColumns::child_offsets].back(), orders,
        options.event_limit, options.wall_limit_ns, stock.canonical_axis, options.workspace_limit,
        options.quantity_fraction, options.price_limit, integer.data(), floating.data(),
        stock.side.data(), stock.kind.data()};
    if (stock.off_tick_axis) validate_candidate_ticks(input);
    CandidateCursor cursor(input, stock.aligned_clock ? CandidateCursor::aligned_clock_seconds() : nullptr);
    cursor.monotone_identity = stock.monotone_identity;
    if (!stock.quantity_buckets.empty()) {
        const bool reuse_windows = !stock.quantity_windows.empty() && options.workspace_limit == stock.quantity_window_workspace
            && options.quantity_fraction == stock.quantity_window_fraction;
        cursor.select_window = [&, reuse_windows](auto cancel, auto begin, auto end, auto& candidates)
                -> std::optional<std::span<const std::int64_t>> {
            if (reuse_windows) {
                const auto& saved = stock.quantity_windows[cancel];
                if (saved.offset == StockColumns::QuantityWindow::use_full_window) return std::nullopt;
                if (saved.offset != StockColumns::QuantityWindow::unknown) {
                    return std::span(stock.quantity_window_positions).subspan(saved.offset, saved.size);
                }
            }
            if (!stock.quantity_buckets.select(stock.integer[StockColumns::axis], begin, end,
                stock.floating[StockColumns::cancel_qty][cancel], stock.floating[StockColumns::remaining_before][cancel],
                options.quantity_fraction, options.workspace_limit, stock.canonical_axis, candidates)) return std::nullopt;
            return std::span<const std::int64_t>(candidates);
        };
    }
    return consume(cursor);
}

template<class Consumer>
auto with_candidate_cursor(StockColumns& stock, const CandidateOptions& options, const Consumer& consume) {
    prepare_candidate_windows(stock, options);
    return with_prepared_candidate_cursor(stock, options, consume);
}

template<class Score>
auto score_cancel_shards(const CandidateStock& stock, std::counting_semaphore<16>* idle_slots,
    std::int64_t worker_limit, std::string_view trace_name, const Score& score) {
    worker_limit = std::max<std::int64_t>(worker_limit, 1);
    std::vector<std::int64_t> bounds{0};
    std::int64_t desired = 1;
    if (idle_slots && worker_limit > 1 && stock.cancels > 1) {
        std::vector<std::int64_t> work(stock.cancels + 1);
        for (std::int64_t c = 0; c < stock.cancels; ++c) {
            work[c + 1] = work[c] + stock.integer[12][c] - stock.integer[11][c];
        }
        desired = std::min({worker_limit, stock.cancels, work.back() / 4000000});
        if (desired > 1) {
            const auto chunk_count = std::min<std::int64_t>(stock.cancels,
                std::max<std::int64_t>(worker_limit * 4, 32));
            bounds.reserve(static_cast<std::size_t>(chunk_count) + 1);
            for (std::int64_t part = 1; part < chunk_count; ++part) {
                const auto target = (work.back() / chunk_count) * part;
                const auto boundary = std::lower_bound(work.begin() + bounds.back() + 1, work.end(), target)
                    - work.begin();
                bounds.push_back(std::min(boundary, stock.cancels - (chunk_count - part)));
            }
        }
    }
    bounds.push_back(stock.cancels);
    const auto chunk_count = static_cast<std::int64_t>(bounds.size() - 1);
    const auto max_workers = std::min<std::int64_t>(std::max<std::int64_t>(desired, 1), chunk_count);
    using Part = decltype(score(bounds[0], bounds[1], max_workers, std::size_t{0}));
    std::vector<Part> parts(static_cast<std::size_t>(chunk_count));
    if (max_workers <= 1 || !idle_slots) {
        if (idle_slots && std::getenv("SIRUI_SZSE344_TRACE_STAGES")) {
            std::osyncstream(std::clog) << "SZSE344_STAGE " << trace_name << " 1" << std::endl;
        }
        parts[0] = score(bounds[0], bounds[1], 1, 0);
        return std::pair{std::move(bounds), std::move(parts)};
    }
    struct DynamicPool {
        const std::vector<std::int64_t>& bounds;
        std::vector<Part>& parts;
        std::counting_semaphore<16>* idle_slots;
        const Score& score;
        std::int64_t max_workers;
        opening_cpp::OpeningBlockQueue next_chunk;
        std::atomic<std::int64_t> spawned{1};
        std::atomic<bool> failed{false};
        std::mutex state_mutex{};
        bool closing = false;
        std::vector<std::thread> helpers{};
        std::exception_ptr first_exception{};

        DynamicPool(const std::vector<std::int64_t>& b, std::vector<Part>& p,
            std::counting_semaphore<16>* s, const Score& fn, std::int64_t mw)
            : bounds(b), parts(p), idle_slots(s), score(fn), max_workers(mw) {}

        void try_scale_up(bool blocking) {
            if (failed.load(std::memory_order_relaxed)
                    || spawned.load(std::memory_order_relaxed) >= max_workers
                    || next_chunk.claimed() + 1 >= parts.size()) {
                return;
            }
            std::unique_lock lock(state_mutex, std::defer_lock);
            if (blocking) lock.lock();
            else if (!lock.try_lock()) return;
            if (closing || failed.load(std::memory_order_relaxed)) return;
            const auto release_one = [](std::counting_semaphore<16>* s) { s->release(); };
            while (spawned.load(std::memory_order_relaxed) < max_workers
                    && next_chunk.claimed() + 1 < parts.size()
                    && idle_slots->try_acquire()) {
                std::unique_ptr<std::counting_semaphore<16>, decltype(release_one)> slot(idle_slots, release_one);
                const auto worker_id = static_cast<std::size_t>(spawned.load(std::memory_order_relaxed));
                spawned.store(static_cast<std::int64_t>(worker_id + 1), std::memory_order_relaxed);
                try {
                    helpers.emplace_back([this, worker_id, permit = std::move(slot)]() mutable {
                        const auto held = std::move(permit);
                        run_worker(worker_id);
                    });
                } catch (...) {
                    spawned.store(static_cast<std::int64_t>(worker_id), std::memory_order_relaxed);
                    throw;
                }
            }
        }

        void run_worker(std::size_t worker_id) {
            try {
                while (!failed.load(std::memory_order_relaxed)) {
                    try_scale_up(false);
                    const auto chunk = next_chunk.claim();
                    if (chunk >= parts.size()) break;
                    parts[chunk] = score(bounds[chunk], bounds[chunk + 1], max_workers, worker_id);
                }
            } catch (...) {
                failed.store(true, std::memory_order_relaxed);
                std::lock_guard lock(state_mutex);
                if (!first_exception) first_exception = std::current_exception();
            }
        }

        void join_all() {
            std::vector<std::thread> to_join;
            {
                std::lock_guard lock(state_mutex);
                closing = true;
                to_join = std::move(helpers);
            }
            for (auto& thread : to_join) {
                if (thread.joinable()) thread.join();
            }
        }
    };
    DynamicPool pool{bounds, parts, idle_slots, score, max_workers};
    const auto finish_pool = [](DynamicPool* p) { p->join_all(); };
    {
        std::unique_ptr<DynamicPool, decltype(finish_pool)> guard(&pool, finish_pool);
        pool.try_scale_up(true);
        pool.run_worker(0);
    }
    if (std::getenv("SIRUI_SZSE344_TRACE_STAGES")) {
        std::osyncstream(std::clog) << "SZSE344_STAGE " << trace_name << " "
            << pool.spawned.load(std::memory_order_relaxed) << std::endl;
    }
    if (pool.first_exception) std::rethrow_exception(pool.first_exception);
    return std::pair{std::move(bounds), std::move(parts)};
}

struct OpeningScoreCandidate {
    PairResponseInput response;
    bool special_positive_gap, cancel_first;
};

template<bool MaterializeQuantity, class Visit>
void advance_opening_scores(CandidateCursor& cursor, CandidateCounts& counts, const Visit& visit) {
    if (!cursor.monotone_identity || cursor.p.event_limit >= 0) {
        cursor.advance<false, MaterializeQuantity>(INT64_MAX, counts.data(), visit);
        return;
    }
    // The production axis groups one side at a time with increasing submit
    // sequence. Keep cancellation operands and the selected span outside the
    // replacement loop. The generic cursor still handles uncertified axes.
    const auto& p = cursor.p;
    const auto* sequence = p.integer[StockColumns::submit_seq];
    const auto* time = p.integer[StockColumns::submit_time];
    const auto* quantities = p.floating[StockColumns::submit_qty];
    const auto* prices = p.floating[StockColumns::submit_ticks];
    const auto* child_offsets = p.integer[StockColumns::child_offsets];
    const auto* child_seq = p.integer[StockColumns::child_seq];
    const auto* child_qty = p.floating[StockColumns::child_qty];
    const auto* child_trades = p.integer[StockColumns::child_trade_count];
    const auto quantity_band = 1.0 + p.quantity_fraction;
    counts.fill(0);
    for (; cursor.cancel < cursor.stop; ++cursor.cancel) {
        const auto cancel = cursor.cancel;
        cursor.prepare();
        const auto width = p.integer[StockColumns::window_end][cancel] - p.integer[StockColumns::window_start][cancel];
        counts[14] += width;
        auto window = cursor.filtered ? cursor.selected_window
            : std::span(p.integer[StockColumns::axis] + cursor.offset, static_cast<std::size_t>(width));
        counts[0] += window.size();
        cursor.prepared = false;
        const auto old = p.integer[StockColumns::cancel_owner][cancel];
        const auto old_seq = sequence[old];
        const auto cancel_seq = p.integer[StockColumns::cancel_seq][cancel];
        const auto cancel_time = p.integer[StockColumns::cancel_time][cancel];
        const auto cancelled = p.floating[StockColumns::cancel_qty][cancel];
        const auto remaining = p.floating[StockColumns::remaining_before][cancel];
        const auto side = p.side[old], old_kind = p.kind[old];
        const auto old_price = prices[old];
        const auto* opponents = p.floating[side == 1 ? StockColumns::ask_ticks : StockColumns::bid_ticks];
        const auto* effective = p.floating[StockColumns::effective_ticks];
        // Positions after this prefix are also at or after the old submit
        // time. Replay validates unique order IDs and the axis is time sorted.
        if (window.empty()) continue;
        const auto prefix = sequence[window.front()] > old_seq ? 0
            : std::upper_bound(window.begin(), window.end(), old_seq,
                [&](auto value, auto position) { return value < sequence[position]; }) - window.begin();
        counts[1] += prefix;
        cursor.identity_prefix_skips += prefix;
        window = window.subspan(prefix);
        const auto max_cancelled = cancelled * quantity_band;
        const auto max_remaining = remaining * quantity_band;
        const bool full_limit_cancel = cancelled == remaining && cancelled >= 1.0
            && old_kind == 1 && old_price > 0.0;
        auto last_time = cancel_time;
        double wall_seconds = 0.0; // seconds_abs(cancel_time, cancel_time)
        for (const auto replacement : window) {
            const auto qty = quantities[replacement];
            if (p.quantity_fraction >= 0.0 && qty > 0.0 && cancelled > 0.0 && remaining > 0.0
                    && (qty >= cancelled ? qty > max_cancelled : cancelled > qty * quantity_band)
                    && (qty >= remaining ? qty > max_remaining : remaining > qty * quantity_band)) {
                ++counts[5];
                continue;
            }
            const auto new_kind = p.kind[replacement];
            const bool market = new_kind == 2 || new_kind == 4;
            const auto new_price = new_kind == 1 ? prices[replacement] : missing;
            CandidateRow row;
            const auto opponent = market ? missing : opponents[replacement];
            const auto directed = old_kind == 1 && new_kind == 1 ? (side == 1 ? 1 : -1) * (new_price - old_price) : missing;
            if (full_limit_cancel && qty >= 1.0 && new_price > 0.0 && opponent > 0.0) {
                // Equal positive integer references have already passed the
                // quantity gate. Positive quotes are finite on the native axis.
                const bool marketable = side == 1 ? new_price >= opponent : new_price <= opponent;
                row.values[2] = marketable ? missing : std::abs(directed);
                row.values[4] = marketable ? 0.0 : missing;
                row.flags = (marketable ? 1U << 5 : 1U << 6) | 1U;
                if (!marketable && p.price_limit >= 0.0 && row.values[2] > p.price_limit) {
                    ++counts[7];
                    continue;
                }
            } else {
                const double gate_input[] = {qty, cancelled, remaining, old_price, new_price,
                    opponent, market ? missing : new_kind == 1 ? new_price : effective[replacement]};
                const auto gate = gate_one(gate_input, side, old_kind, new_kind, p.quantity_fraction, p.price_limit,
                    false, false);
                counts[4] += !(gate.flags & (1U << 1));
                counts[5] += (gate.flags & (1U << 1)) && !(gate.flags & (1U << 2));
                counts[6] += bool(gate.flags & (1U << 12));
                counts[7] += bool(gate.flags & (1U << 13));
                counts[8] += bool(gate.flags & (1U << 14));
                if (!(gate.flags & (1U << 11))) continue;
                row.flags = gate.flags;
                row.values[2] = gate.values[2];
                row.values[4] = market && (gate.flags & (1U << 3)) ? 0.0
                    : (gate.flags & (1U << 9)) ? gate.values[4] : missing;
            }
            ++counts[9];
            ++counts[10];
            const auto new_seq = sequence[replacement], new_time = time[replacement];
            const bool cancel_first = new_seq > cancel_seq && new_time >= cancel_time;
            bool live = false, traded = false;
            if (!cancel_first) {
                if (new_seq >= cancel_seq || new_time > cancel_time) continue;
                const auto begin = child_offsets[replacement], end = child_offsets[replacement + 1];
                if (begin == end || child_seq[begin] >= cancel_seq) live = qty > 0;
                else {
                    // Most earlier orders have one terminal event. Avoid searching
                    // when the child at either end already determines the answer.
                    const auto last = child_seq[end - 1] < cancel_seq ? end - 1
                        : std::lower_bound(child_seq + begin + 1, child_seq + end, cancel_seq) - child_seq - 1;
                    live = qty - child_qty[last] > 0;
                    traded = child_trades[last] > 0;
                }
                if (!live && !traded) continue;
            }
            counts[11] += live;
            counts[12] += traded;
            ++counts[13];
            row.cancel = cancel;
            row.replacement = replacement;
            row.mode = static_cast<std::uint8_t>(cancel_first);
            if constexpr (MaterializeQuantity) row.values[1] = qty / (row.flags & 1 ? cancelled : remaining);
            if (cursor.clock_seconds) {
                row.clock_delta = static_cast<std::int16_t>((new_time - cancel_time) / CandidateCursor::clock_tick_ns);
                row.values[5] = cursor.clock_seconds[row.clock_delta];
            } else {
                if (new_time != last_time) {
                    last_time = new_time;
                    wall_seconds = CandidateCursor::seconds_abs(new_time, cancel_time);
                }
                row.values[5] = wall_seconds;
            }
            const auto gap = CandidateCursor::absolute_gap(new_seq, cancel_seq);
            row.values[6] = static_cast<double>(gap - 1);
            row.values[9] = directed;
            visit(row, counts[13] - 1);
        }
    }
}

template<class Consume>
void scan_opening_pair_rows(CandidateCursor& cursor, std::span<const Signature> signatures,
    CandidateCounts& counts, const Consume& consume, double bbo_price = 0.0, const Side* partition = nullptr,
    std::span<const std::int64_t> earliest_bbo = {}, OpeningBboLinkScan* bbo_links = nullptr,
    std::span<const std::int32_t> active_cancels = {}, bool seed_templates = false) {
#ifdef SZSE344_DEPTH_SVML
    const auto* loops = algobench::svml::matching_math_loops();
    if (!loops) throw std::runtime_error("opening pair scores require the frozen NumPy SVML backend");
    constexpr std::size_t tile_rows = 16384;
    ProductionScoreWorkspace score_workspace(signatures.size(), signatures.data());
    const double* wall_terms = nullptr;
    if (cursor.clock_seconds && cursor.p.cancels >= 128 && score_workspace.unit_weights()
            && std::all_of(signatures.begin(), signatures.end(),
                [&](const Signature& spec) { return spec.wall == signatures.front().wall; })) {
        constexpr auto radius = CandidateCursor::max_clock_tick;
        const auto scale = signatures.front().wall;
        struct WallDecay {
            double scale = -1.0;
            std::array<double, 2 * radius + 1> terms;
        };
        thread_local WallDecay wall_decay;
        if (wall_decay.scale != scale) {
            std::transform(cursor.clock_seconds - radius, cursor.clock_seconds + radius + 1, wall_decay.terms.begin(),
                [scale](double seconds) { return -(seconds / scale); });
            numpy_unary(*loops[0], wall_decay.terms);
            wall_decay.scale = scale;
        }
        wall_terms = wall_decay.terms.data() + radius;
    }
    std::vector<OpeningScoreCandidate> rows;
    rows.reserve(tile_rows);
    std::array<std::vector<double>, 8> input;
    std::array<const double*, 8> columns;
    std::vector<std::int8_t> lanes, sequences;
    std::unique_ptr<double[]> scores;
    std::vector<double> chase;
    std::vector<std::int32_t> bbo_rows;
    std::vector<ProductionComponentColumns> score_columns(signatures.size());
    std::array<bool, 3> quantity_sources{};
    for (const auto& spec : signatures) quantity_sources[spec.quantity_source] = true;
    const auto* cancelled = cursor.p.floating[StockColumns::cancel_qty];
    const auto* remaining = cursor.p.floating[StockColumns::remaining_before];
    const bool one_quantity_column = active_cancels.empty() && quantity_sources[0] && quantity_sources[1]
        && cursor.cancel < cursor.stop
        && std::equal(cancelled + cursor.cancel, cancelled + cursor.stop, remaining + cursor.cancel,
            [](double a, double b) { return std::bit_cast<std::uint64_t>(a) == std::bit_cast<std::uint64_t>(b); });
    const bool needs_price = std::any_of(signatures.begin(), signatures.end(),
        [](const Signature& spec) { return spec.include_price != 0; });
    const bool needs_sequence = std::any_of(signatures.begin(), signatures.end(),
        [](const Signature& spec) { return spec.sequence != 0; });
    input[0].reserve(tile_rows);
    input[1].reserve(tile_rows);
    for (std::size_t lane = 0; lane < quantity_sources.size(); ++lane) {
        if (quantity_sources[lane] && (lane != 1 || !one_quantity_column)) input[2 + lane].reserve(tile_rows);
    }
    if (needs_price) {
        input[5].reserve(tile_rows);
        input[7].reserve(tile_rows);
        lanes.reserve(tile_rows);
    }
    if (needs_sequence) sequences.reserve(tile_rows);
    const bool trace_quantities = std::getenv("SIRUI_SZSE344_TRACE_QUANTITY_REUSE") != nullptr;
    std::int64_t shared_quantity_rows = 0, scored_rows = 0;
    const auto flush = [&] {
        if (rows.empty()) return;
        for (std::size_t j = 0; j < input.size(); ++j) columns[j] = input[j].data();
        const auto n = rows.size();
        const bool share_quantity = one_quantity_column || (quantity_sources[0] && quantity_sources[1]
            && std::memcmp(input[2].data(), input[3].data(), n * sizeof(double)) == 0);
        if (share_quantity) columns[3] = columns[2];
        if (trace_quantities && quantity_sources[0] && quantity_sources[1]) {
            scored_rows += n;
            if (share_quantity) shared_quantity_rows += n;
        }
        for (std::size_t lane = 0; lane < quantity_sources.size(); ++lane) {
            if (!quantity_sources[lane] || (lane == 1 && share_quantity)) continue;
            auto& distance = input[2 + lane];
            opening_math::depth_log(distance);
            for (auto& value : distance) value = std::abs(value);
        }
        // All consumed component columns are written by the scorer. A partial
        // first tile is also the last tile, so this allocation covers the scan.
        if (!scores) scores = std::make_unique_for_overwrite<double[]>(score_output_columns * n * signatures.size());
        score_workspace.score(n, columns.data(), lanes.data(), sequences.data(), scores.get(), loops,
            wall_terms != nullptr, score_columns);
        if (!chase.empty()) opening_math::numpy_expm1(chase);
        const auto visit = [&](std::size_t i, double chase_value) {
            consume(rows[i], score_columns, i, chase_value, input[1][i], seed_templates ? columns[3][i] : missing);
        };
        if (bbo_links) {
            for (std::size_t i = 0; i < n; ++i) visit(i, missing);
            constexpr std::size_t residual_variant = 2;
            for (std::size_t j = 0; j < bbo_rows.size(); ++j) {
                const auto i = bbo_rows[j];
                const auto& pair = rows[i].response;
                bbo_links->consume(pair.cancel, pair.replacement, pair.directed_price,
                    score_columns[residual_variant][3][i], -chase[j]);
            }
        } else {
            for (std::size_t i = 0; i < n; ++i) {
                visit(i, chase.empty() ? missing : -chase[i]);
            }
        }
        rows.clear();
        for (auto& column : input) column.clear();
        lanes.clear();
        sequences.clear();
        chase.clear();
        bbo_rows.clear();
    };
    const double quote_price = bbo_links ? bbo_links->price : bbo_price;
    const auto quote_gate = signatures[bbo_links ? 2 : 0].quantity_gate;
    const auto bbo_quantity_band = quote_price > 0.0 && (bbo_links || signatures.size() == 1)
            && signatures[bbo_links ? 2 : 0].quantity_source == 1 && quote_gate >= 0.0
        ? 1.000001 + 2.0 * quote_gate : 0.0;
    const auto quote_admissible = [&](const CandidateRow& row, std::span<const std::int64_t> first_quote) {
        if (!first_quote.empty() && cursor.p.integer[StockColumns::submit_time][row.replacement] < first_quote[row.cancel]) {
            return false;
        }
        if (quote_price > 0.0) {
            const auto remaining = cursor.p.floating[StockColumns::remaining_before][row.cancel];
            const auto replacement = cursor.p.floating[StockColumns::submit_qty][row.replacement];
            if ((row.values[9] == 0.0 || std::isnan(row.values[9])) && (!(remaining > 0.0) || replacement >= remaining)) {
                return false;
            }
            // The formal log gate still decides every candidate inside the wider ratio band.
            if (bbo_quantity_band > 0.0 && std::isfinite(replacement) && std::isfinite(remaining)
                    && replacement >= 0.0 && remaining >= 0.0) {
                const auto new_qty = replacement + 1e-12;
                const auto old_qty = remaining + 1e-12;
                if (new_qty > bbo_quantity_band * old_qty || old_qty > bbo_quantity_band * new_qty) return false;
            }
        }
        return true;
    };
    const auto collect = [&](const CandidateRow& row, std::int64_t) {
        if (bbo_links) {
            const auto first_quote = bbo_links->first_quote;
            if (first_quote[row.cancel] <= cursor.p.integer[StockColumns::cancel_time][row.cancel]) {
                ++bbo_links->enumerated;
                if (quote_admissible(row, first_quote)) {
                    bbo_rows.push_back(static_cast<std::int32_t>(rows.size()));
                    chase.push_back(-std::max(row.values[9], 0.0) / quote_price);
                }
            }
        } else if ((bbo_price > 0.0 || !earliest_bbo.empty()) && !quote_admissible(row, earliest_bbo)) {
            return;
        }
        input[0].push_back(wall_terms ? wall_terms[row.clock_delta] : row.values[5]);
        input[1].push_back(row.values[6]);
        if (quantity_sources[0] || quantity_sources[1]) {
            const auto quantity = cursor.p.floating[StockColumns::submit_qty][row.replacement] + 1e-12;
            if (quantity_sources[0]) input[2].push_back(quantity / (cancelled[row.cancel] + 1e-12));
            if (quantity_sources[1] && !one_quantity_column) input[3].push_back(quantity / (remaining[row.cancel] + 1e-12));
        }
        if (quantity_sources[2]) input[4].push_back(row.values[1]);
        if (needs_price) {
            input[5].push_back(row.values[2]);
            input[7].push_back(row.values[4]);
            lanes.push_back(row.flags & (1U << 6) ? 1 : 2);
        }
        if (needs_sequence) sequences.push_back(row.mode & 1 ? 1 : 2);
        if (bbo_price > 0.0) chase.push_back(-std::max(row.values[9], 0.0) / bbo_price);
        rows.push_back({response_input(row), (row.flags & (1U << 5)) && row.values[4] > 0.0, bool(row.mode & 1)});
        if (rows.size() == tile_rows) flush();
    };
    const auto advance = [&](CandidateCounts& totals) {
        if (quantity_sources[2]) advance_opening_scores<true>(cursor, totals, collect);
        else advance_opening_scores<false>(cursor, totals, collect);
    };
    if (!active_cancels.empty()) {
        for (std::size_t idx = 0; idx < active_cancels.size();) {
            const auto run_begin = static_cast<std::int64_t>(active_cancels[idx]);
            auto run_end = run_begin + 1;
            ++idx;
            while (idx < active_cancels.size() && static_cast<std::int64_t>(active_cancels[idx]) == run_end) {
                ++run_end;
                ++idx;
            }
            cursor.cancel = run_begin;
            cursor.stop = run_end;
            cursor.prepared = false;
            CandidateCounts part{};
            advance(part);
            for (std::size_t i = 0; i < counts.size(); ++i) counts[i] += part[i];
        }
    } else if (partition || !earliest_bbo.empty()) {
        const auto belongs = [&](auto cancel) {
            return (!partition || cursor.p.side[cursor.p.integer[4][cancel]] == static_cast<std::int8_t>(*partition))
                && (earliest_bbo.empty() || earliest_bbo[cancel] <= cursor.p.integer[StockColumns::cancel_time][cancel]);
        };
        // Restrict enumeration to whole cancellations so tiles keep their original pair order.
        for (std::int64_t begin = cursor.cancel, limit = cursor.stop; begin < limit;) {
            if (!belongs(begin)) { ++begin; continue; }
            auto end = begin + 1;
            while (end < limit && belongs(end)) ++end;
            cursor.cancel = begin;
            cursor.stop = end;
            CandidateCounts part{};
            advance(part);
            for (std::size_t i = 0; i < counts.size(); ++i) counts[i] += part[i];
            begin = end;
        }
    } else {
        advance(counts);
    }
    flush();
    if (trace_quantities && scored_rows) {
        std::osyncstream(std::clog) << "SZSE344_QUANTITY_REUSE " << shared_quantity_rows << " " << scored_rows << std::endl;
        if (one_quantity_column) std::osyncstream(std::clog) << "SZSE344_SINGLE_QUANTITY " << scored_rows << std::endl;
    }
    if (trace_quantities && cursor.identity_prefix_skips) {
        std::osyncstream(std::clog) << "SZSE344_IDENTITY_PREFIX " << cursor.identity_prefix_skips << std::endl;
    }
#else
    static_cast<void>(cursor);
    static_cast<void>(signatures);
    static_cast<void>(counts);
    static_cast<void>(consume);
    static_cast<void>(bbo_price);
    static_cast<void>(partition);
    static_cast<void>(earliest_bbo);
    static_cast<void>(bbo_links);
    static_cast<void>(active_cancels);
    static_cast<void>(seed_templates);
    throw std::runtime_error("opening pair scores require the frozen NumPy SVML backend");
#endif
}

ScoreComponents score_at_row(const ProductionComponentColumns& columns, std::size_t row) {
    return {columns[0][row], columns[1][row], columns[2] ? columns[2][row] : missing, columns[3][row]};
}

template<class Consume>
void scan_opening_pair_components(CandidateCursor& cursor, const Signature& signature,
    CandidateCounts& counts, const Consume& consume, double bbo_price = 0.0, const Side* partition = nullptr,
    std::span<const std::int64_t> earliest_bbo = {}, std::span<const std::int32_t> active_cancels = {}) {
    scan_opening_pair_rows(cursor, {&signature, 1}, counts,
        [&](const auto& row, const auto& scores, auto i, double chase, double, double) {
            consume(row, score_at_row(scores[0], i), chase);
        }, bbo_price, partition, earliest_bbo, nullptr, active_cancels);
}

CandidateScan scan_stock(StockColumns& stock, const CandidateOptions& options, const CandidateVisitor& visitor) {
    return with_candidate_cursor(stock, options, [&](CandidateCursor& cursor) {
        CandidateScan result{};
        bool halt = false;
        cursor.pause_after_row = [&] { return halt; };
        while (cursor.cancel < cursor.stop && !halt) {
            CandidateCounts counts{};
            cursor.advance(65536, counts.data(), [&](const CandidateRow& row, std::int64_t) {
                const auto& integer = cursor.p.integer;
                const auto& floating = cursor.p.floating;
                const auto old = integer[StockColumns::cancel_owner][row.cancel];
                CandidateEdge edge{integer[StockColumns::order_id][old], integer[StockColumns::cancel_seq][row.cancel],
                    integer[StockColumns::order_id][row.replacement], integer[StockColumns::submit_seq][row.replacement],
                    integer[StockColumns::cancel_time][row.cancel], integer[StockColumns::submit_seq][old],
                    integer[StockColumns::submit_time][old],
                    options.capture_fifo ? stock.cancel_ahead[row.cancel] : -1,
                    options.capture_fifo ? stock.order_ahead[row.replacement] : -1,
                    row.replacement,
                    {}, {}, row.flags, row.mode, floating[StockColumns::remaining_before][row.cancel],
                    floating[StockColumns::submit_qty][row.replacement]};
                std::copy_n(row.values, edge.values.size(), edge.values.begin());
                if (options.prepare_score_log_inputs) {
                    const auto quantity = floating[StockColumns::submit_qty][row.replacement];
                    const auto cancelled = floating[StockColumns::cancel_qty][row.cancel];
                    const auto residual = floating[StockColumns::remaining_before][row.cancel];
                    edge.quantity_log_inputs = {(quantity + 1e-12) / (cancelled + 1e-12),
                        (quantity + 1e-12) / (residual + 1e-12), quantity / (row.flags & 1U ? cancelled : residual)};
                }
                halt = !visitor(edge);
            });
            for (std::size_t i = 0; i < result.counts.size(); ++i) result.counts[i] += counts[i];
        }
        result.exhausted = cursor.cancel == cursor.stop;
        return result;
    });
}

void score_winner_responses(std::span<OpeningPairWinner> winners, const StockColumns& stock,
    std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    const Signature& signature, const ImpactResponseOptions& response, const CandidateOptions& options,
    const OpeningPrestate* tape, const OpeningResponseIndex* shared);
}  // namespace

CandidateScan visit_opening_candidates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const CandidateOptions& options, const CandidateVisitor& visitor) {
    validate_candidate_options(options);
    auto stock = prepare(events, plan, day, options);
    return scan_stock(stock, options, visitor);
}

namespace {

Signature opening_score_signature(std::span<const std::byte> signature) {
    if (signature.size() != signature_bytes) {
        throw std::invalid_argument("opening scoring requires a typed signature");
    }
    Signature spec;
    std::memcpy(&spec, signature.data(), sizeof(spec));
    for (const auto scale : {spec.wall, spec.events, spec.quantity, spec.price, spec.power, spec.marketability}) {
        if (!std::isfinite(scale) || scale <= 0) throw std::invalid_argument("invalid opening score scale");
    }
    for (const auto weight : {spec.wt, spec.wq, spec.wp}) {
        if (!std::isfinite(weight) || weight < 0) throw std::invalid_argument("invalid opening score weight");
    }
    if (spec.sequence < 0 || spec.sequence > 2 || spec.quantity_source < 0 || spec.quantity_source > 2
        || spec.include_price < 0 || spec.include_price > 1) {
        throw std::invalid_argument("opening scoring signature selectors are invalid");
    }
    return spec;
}

std::vector<double> score_opening_batch(std::span<const CandidateEdge> edges,
                                        std::span<const Signature> signatures) {
    if (edges.size() > max_probe_rows) throw std::invalid_argument("opening scoring requires a bounded batch");
#ifdef SZSE344_DEPTH_SVML
    const auto* loops = algobench::svml::matching_math_loops();
    if (!loops) throw std::runtime_error("opening scoring requires the frozen NumPy SVML backend");
    const auto count = static_cast<std::int64_t>(edges.size());
    if (!count) return {};
    std::array<std::vector<double>, score_input_columns> input;
    constexpr std::array<std::size_t, score_input_columns> indices{5, 6, 7, 8, 1, 2, 3, 4};
    std::vector<std::int8_t> sequence_lanes(count), price_lanes(count);
    for (auto& column : input) column.resize(count);
    for (std::int64_t row = 0; row < count; ++row) {
        const auto& edge = edges[row];
        sequence_lanes[row] = edge.mode & 1 ? 1 : 2;
        price_lanes[row] = edge.flags & (1U << 6) ? 1 : 2;
        for (std::size_t column = 0; column < indices.size(); ++column) {
            input[column][row] = edge.values[indices[column]];
        }
        for (std::size_t lane = 0; lane < edge.quantity_log_inputs.size(); ++lane) {
            input[lane + 2][row] = edge.quantity_log_inputs[lane];
        }
    }
    std::array<bool, 3> quantity_sources{};
    for (const auto& spec : signatures) quantity_sources[spec.quantity_source] = true;
    for (std::size_t lane = 0; lane < quantity_sources.size(); ++lane) {
        if (!quantity_sources[lane]) continue;
        auto& distance = input[lane + 2];
        opening_math::depth_log(distance);
        for (auto& value : distance) value = std::abs(value);
    }
    std::array<const double*, score_input_columns> columns;
    for (std::size_t column = 0; column < columns.size(); ++column) columns[column] = input[column].data();
    std::vector<double> result(count * score_output_columns * signatures.size());
    if (pair_score_many_production(count, signatures.size(), signatures.data(), columns.data(),
            price_lanes.data(), sequence_lanes.data(), result.data(), loops)) {
        throw std::runtime_error(pair_engine_error());
    }
    return result;
#else
    static_cast<void>(signatures);
    throw std::runtime_error("opening scoring requires the frozen NumPy SVML backend");
#endif
}

}  // namespace

struct OpeningCandidateStock {
    StockColumns columns;
    std::int64_t window_pairs;
};

namespace {

std::int64_t count_window_pairs(const StockColumns& stock) {
    const auto& lower = stock.integer[StockColumns::window_start];
    const auto& upper = stock.integer[StockColumns::window_end];
    return std::inner_product(upper.begin(), upper.end(), lower.begin(), INT64_C(0), std::plus{}, std::minus{});
}

template<class Build>
const StockColumns& scoring_columns(const OpeningCandidateStock* shared, StockColumns& owned,
    const CandidateOptions& options, const Build& build) {
    if (shared) return shared->columns;
    owned = build();
    prepare_candidate_windows(owned, options);
    return owned;
}

}  // namespace

std::shared_ptr<const OpeningCandidateStock> prepare_opening_candidate_stock(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, CandidateOptions options, std::span<const std::byte> execution_signature,
    const OpeningPrestate* tape) {
    validate_candidate_options(options);
    const auto spec = opening_score_signature(execution_signature);
    options.capture_fifo = true;
    auto stock = prepare(events, plan, day, options, &spec, true, true, true, tape);
    prepare_candidate_windows(stock, options);
    const auto windows = count_window_pairs(stock);
    if (!options.full_enumeration_audit && options.event_limit < 0 &&
            options.quantity_fraction >= 0.0 && options.quantity_fraction <= .25) {
        if (windows >= 250000) {
            stock.quantity_buckets.build(stock.integer[StockColumns::axis], stock.floating[StockColumns::submit_qty]);
            if (windows < 8'000'000 && !stock.quantity_buckets.empty()) retain_quantity_windows(stock, options);
        }
    }
    return std::make_shared<OpeningCandidateStock>(OpeningCandidateStock{std::move(stock), windows});
}

bool shares_opening_bbo_scan(const OpeningCandidateStock& prepared) {
    return prepared.window_pairs >= 8'192 && prepared.window_pairs < 8'000'000;
}

OpeningScores score_opening_edges(std::span<const CandidateEdge> edges, std::span<const std::byte> signature) {
    const auto spec = opening_score_signature(signature);
    const auto result = score_opening_batch(edges, {&spec, 1});
    const auto count = static_cast<std::int64_t>(edges.size());
    OpeningScores output{std::vector<std::array<double, 4>>(count), std::vector<bool>(count)};
    if (!count) return output;
    std::vector<std::int64_t> anchors(count), sequence(count), ids(count);
    std::vector<double> delta(count);
    std::int64_t groups = 0;
    for (std::int64_t row = 0; row < count; ++row) {
        const auto& edge = edges[row];
        if (row == 0 || edges[row - 1].cancel_sequence != edge.cancel_sequence) ++groups;
        anchors[row] = groups - 1;
        sequence[row] = edge.new_order_sequence;
        ids[row] = edge.new_order_id;
        delta[row] = edge.values[5];
    }
    std::vector<std::int64_t> winner(groups);
    if (pair_local_best(count, groups, anchors.data(), result.data() + 3 * count,
            delta.data(), sequence.data(), ids.data(), winner.data(), 0)) {
        throw std::runtime_error(pair_engine_error());
    }
    for (std::int64_t row = 0; row < count; ++row) {
        for (std::int64_t column = 0; column < score_output_columns; ++column) {
            output.components[row][column] = result[column * count + row];
        }
    }
    for (auto row : winner) {
        if (row >= 0) output.winner[row] = true;
    }
    return output;
}

namespace {

void consume_chain_link(OpeningPairWinners& result, const StockColumns& stock, const OpeningScoreCandidate& candidate,
    const ScoreComponents& score, bool fifo) {
    if (candidate.special_positive_gap) ++result.special_positive_gap_edges;
    if (!std::isfinite(score.score)) return;
    const auto& row = candidate.response;
    const auto& integer = stock.integer;
    const auto cancel = integer[StockColumns::cancel_seq][row.cancel];
    const auto replacement = integer[StockColumns::order_id][row.replacement];
    const auto sequence = integer[StockColumns::submit_seq][row.replacement];
    const auto delta = row.delta_time;
    const bool same_cancel = !result.rows.empty() && result.rows.back().cancel_sequence == cancel;
    if (same_cancel) {
        const auto& previous = result.rows.back();
        if (score.score < previous.scores[3] || (score.score == previous.scores[3] &&
                std::tie(delta, sequence, replacement) >=
                std::tie(previous.delta_seconds, previous.new_order_sequence, previous.new_order_id))) return;
    }
    const auto old = integer[StockColumns::cancel_owner][row.cancel];
    const OpeningPairWinner winner{integer[StockColumns::order_id][old], cancel, replacement, sequence,
        integer[StockColumns::cancel_time][row.cancel], delta, {score.time, score.quantity, score.price, score.score},
        row.directed_price, fifo ? stock.cancel_ahead[row.cancel] : -1, fifo ? stock.order_ahead[row.replacement] : -1};
    if (same_cancel) result.rows.back() = winner;
    else result.rows.push_back(winner);
}

void complete_chain_links(OpeningPairWinners& links, const StockColumns& stock, std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, const CandidateOptions& options, const Signature& spec,
    const ImpactResponseOptions& response, const OpeningPrestate* tape, const OpeningResponseIndex* shared) {
    links.order_prestate.reserve(stock.side.size());
    for (std::size_t i = 0; i < stock.side.size(); ++i) {
        const bool buy = stock.side[i] == 1;
        links.order_prestate.push_back({stock.integer[StockColumns::order_id][i],
            stock.floating[StockColumns::submit_price][i],
            stock.floating[buy ? StockColumns::bid_price : StockColumns::ask_price][i],
            order_marketability(stock, i, spec.marketability)});
    }
    if (!links.rows.empty()) score_winner_responses(links.rows, stock, events, plan, day, spec, response, options, tape, shared);
}

}  // namespace

OpeningPairWinners match_opening_candidates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions options, std::span<const std::byte> signature,
    const ImpactResponseOptions* chain_response) {
    OpeningPairWinners result{};
    validate_candidate_options(options);
    const auto spec = opening_score_signature(signature);
    options.capture_fifo |= chain_response != nullptr;
    auto stock = prepare(events, plan, day, options, nullptr, false, chain_response && chain_response->revision_bbo_scale > 0.0);
    with_candidate_cursor(stock, options, [&](CandidateCursor& cursor) {
        scan_opening_pair_components(cursor, spec, result.counts, [&](const auto& row, const auto& score, double) {
            consume_chain_link(result, stock, row, score, options.capture_fifo);
        });
    });
    if (chain_response) complete_chain_links(result, stock, events, plan, day, options, spec, *chain_response, nullptr, nullptr);
    return result;
}

void complete_opening_chain_links(const OpeningChainLinkScan& links, const OpeningCandidateStock& prepared,
    std::span<const Event> events, const ReplayPlan& plan, std::int64_t day, const CandidateOptions& options,
    const ImpactResponseOptions& response, const OpeningPrestate* tape, const OpeningResponseIndex* shared) {
    complete_chain_links(links.winners, prepared.columns, events, plan, day, options,
        opening_score_signature(links.signature), response, tape, shared);
}


namespace {
constexpr auto impact_rules = 12;
constexpr std::int64_t response_block = 32;
constexpr std::int64_t response_subblock = 8;

constexpr std::array response_sources{"imbalance_flip_aggressive", "imbalance_flip_retreat", "no_shock",
    "queue_dilution", "spread_narrowing", "spread_widening", "trade_pressure_aggressive",
    "trade_pressure_retreat", "volatility_jump"};
constexpr std::int64_t response_descriptors[6][6] = {
    {4, 2, 3}, {5, 0, 6, 6, 1, 7}, {7, 0, 4}, {8, 1, 5}, {9, 0, 0, 10, 1, 1}, {11, 1, 8}};
constexpr std::array<std::int64_t, 6> response_rule_counts{1, 2, 1, 1, 2, 1};
constexpr auto first_impact_rule = 4;
constexpr auto impact_rule_lanes = impact_rules - first_impact_rule;
namespace impact_query = algobench::response_pruning;

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
[[gnu::target("avx512f")]]
std::int64_t weight_response_blocks(const double* strength, const double* weight,
    double* scores, std::int32_t* winners, std::int64_t count) {
    static_assert(response_block == 32);
    const auto complete = count - count % response_block;
    for (std::int64_t offset = 0; offset < complete; offset += response_block) {
        __m512d lanes[4];
        unsigned unordered = 0;
        for (std::size_t group = 0; group < 4; ++group) {
            const auto first = offset + group * 8;
            lanes[group] = _mm512_mul_pd(_mm512_loadu_pd(strength + first), _mm512_loadu_pd(weight + first));
            _mm512_storeu_pd(scores + first, lanes[group]);
            unordered |= _mm512_cmp_pd_mask(lanes[group], lanes[group], _CMP_UNORD_Q);
        }
        auto& winner = winners[offset / response_block];
        if (unordered) {
            // 非有限比较沿用逐行规则，包括后出现的 NaN 重置比较。
            winner = static_cast<std::int32_t>(offset);
            for (auto i = offset + 1; i < offset + response_block; ++i) {
                if (!(scores[winner] > scores[i])) winner = static_cast<std::int32_t>(i);
            }
        } else {
            const auto maximum = _mm512_set1_pd(_mm512_reduce_max_pd(_mm512_max_pd(
                _mm512_max_pd(lanes[0], lanes[1]), _mm512_max_pd(lanes[2], lanes[3]))));
            unsigned matches = 0;
            for (std::size_t group = 0; group < 4; ++group) {
                matches |= static_cast<unsigned>(_mm512_cmp_pd_mask(lanes[group], maximum, _CMP_EQ_OQ)) << (group * 8);
            }
            // 平分时仍取序列中最后一条。每个加权分只执行原来的单次乘法。
            winner = static_cast<std::int32_t>(offset + std::bit_width(matches) - 1);
        }
    }
    return complete;
}
#endif

}  // namespace

class OpeningResponseIndex {
public:
    OpeningResponseIndex(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
        const Signature& signature, const ImpactResponseOptions& response, const OpeningPrestate* tape)
        : OpeningResponseIndex(events, plan, day, signature, response, tape, nullptr) {}

    OpeningResponseIndex(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
        const Signature& signature, const ImpactResponseOptions& response, const OpeningPrestate* tape,
        std::counting_semaphore<16>* idle_slots)
        : events_(events), plan_(&plan), day_(day), lookback_(response.lookback_ns), budget_(response.memory_limit),
          wall_(signature.wall), event_scale_(signature.events), power_(signature.power) {
        const auto start = day + opening_time;
        const auto end = start + 300000000000LL;
        std::int64_t observations = 0;
        for (std::size_t i = 0; i < events.size(); ++i) {
            if (events[i].timestamp >= start && is_observable_opening_event(events[i], plan.orders[plan.slots[i].first])) {
                ++observations;
            }
        }
        const auto count = std::max<std::int64_t>(observations - 1, 0);
        if (!count) return;
        if (count >= INT32_MAX) throw std::length_error("opening response index exceeds event capacity");
        const auto blocks = (count + response_block - 1) / response_block;
        const auto levels = static_cast<std::int64_t>(std::bit_width(static_cast<std::uint64_t>(blocks)));
        const auto required = count * (52 + 4 * impact_rules * sizeof(double))
            + 2 * impact_rules * blocks * levels * sizeof(std::int32_t);
        if (required + 160 * observations > static_cast<std::uint64_t>(response.memory_limit / 2)) {
            throw std::length_error("opening response index exceeds its memory budget");
        }
        time_.reserve(count);
        sequence_.reserve(count);
        trigger_offsets_.reserve(count + 1);
        trigger_ids_.reserve(2 * count);
        trigger_offsets_.push_back(0);
        for (auto& strengths : strengths_) strengths.resize(2 * count);
        visit_opening_impacts(events, plan, day, [&](const auto& row) {
            if (row.response_side == Side::buy) {
                time_.push_back(row.timestamp);
                sequence_.push_back(row.sequence);
                trigger_ids_.push_back(row.trigger_first);
                if (row.trigger_second != 0 && row.trigger_second != row.trigger_first) trigger_ids_.push_back(row.trigger_second);
                trigger_offsets_.push_back(trigger_ids_.size());
            }
            const auto at = (row.response_side == Side::buy ? 0 : count) + time_.size() - 1;
            if (time_.size() > static_cast<std::size_t>(count)) throw std::logic_error("response stream exceeds observable event count");
            for (std::size_t i = 0; i < strengths_.size(); ++i) strengths_[i][at] = row.values[i];
        }, tape);
        if (time_.size() != static_cast<std::size_t>(count) || !std::is_sorted(time_.begin(), time_.end())) {
            throw std::runtime_error("opening response requires a time-ordered shock axis");
        }
        sequence_sorted = std::is_sorted(sequence_.begin(), sequence_.end());
        for (std::size_t i = 0; i < columns_.size(); ++i) columns_[i] = {strengths_[i].data(), nullptr, nullptr, 2 * count, 4};
        // All lanes consume the same read-only weight axis and write disjoint index slices.
        opening_cpp::OpeningWorkerLease workers(idle_slots, count >= 65'536 ? 15 : 0);
        if (signature.power == 1.0 && std::all_of(time_.begin(), time_.end(), [](auto stamp) { return stamp % 1000 == 0; })) {
            prepare_weighted(count, blocks, levels, signature, workers);
        }
        // ResponseIndex stops inserting at half capacity. Size for one action per event and rule.
        const auto cache_slots = std::bit_ceil(2 * static_cast<std::uint64_t>(observations) * impact_rules);
        const auto cache_bytes = std::min<std::int64_t>({64 * 1024 * 1024, response.memory_limit / 16,
            static_cast<std::int64_t>(cache_slots * sizeof(ResponseCacheSlot))});
        const auto spare = response.memory_limit / 2 - static_cast<std::int64_t>(required) - 160 * observations;
        indexed_exclusions_ = weighted_ && spare >= cache_bytes
            && 2 * impact_rule_lanes * impact_query::ExclusionIndexV1::storage_bytes(count)
                <= static_cast<std::uint64_t>(spare - cache_bytes);
        const auto exclusion_bytes = indexed_exclusions_
            ? 2 * impact_rule_lanes * impact_query::ExclusionIndexV1::storage_bytes(count) : 0;
        const auto edge_bytes = 2 * impact_rule_lanes * blocks * sizeof(BlockEdges);
        if (weighted_ && count >= 65'536 && spare >= cache_bytes
                && edge_bytes + exclusion_bytes <= static_cast<std::uint64_t>(spare - cache_bytes)) {
            prepare_block_edges(count, blocks, workers);
        }
        workers.release();
        const ResponseIndexConfig config{count, impact_rules, blocks, levels, response_block, 4, start, end,
            start, response.lookback_ns, cache_bytes,
            signature.wall, signature.events, signature.power, time_.data(), sequence_.data(),
            trigger_offsets_.data(), trigger_ids_.data(), tree_.data(),
            weighted_.get(), columns_.data()};
        handle = std::make_unique<ResponseIndex>(config);
    }

    bool describes(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
        const Signature& signature, const ImpactResponseOptions& response) const {
        return events.data() == events_.data() && events.size() == events_.size() && &plan == plan_ && day == day_
            && response.lookback_ns == lookback_ && response.memory_limit == budget_
            && signature.wall == wall_ && signature.events == event_scale_ && signature.power == power_;
    }

    std::unique_ptr<ResponseIndex> handle;
    bool sequence_sorted = false;

    impact_query::TriggerAxis triggers() const { return {trigger_offsets_, trigger_ids_}; }

    const impact_query::ExclusionIndexV1* exclusions(std::int64_t side, std::int64_t rule) const {
        if (!indexed_exclusions_) return nullptr;
        const auto lane = side * impact_rule_lanes + rule - first_impact_rule;
        std::call_once(exclusions_once_[lane], [&] {
            exclusions_[lane].emplace(triggers(), std::span(weighted_.get() + (side * impact_rules + rule) * time_.size(),
                time_.size()));
        });
        return &*exclusions_[lane];
    }

    double minimum_weight(std::int64_t left) const {
        return weight_sorted_ ? weights_[left] : 0.0;
    }

    std::int32_t weighted_range(std::int64_t left, std::int64_t right, std::int64_t side, std::int64_t rule) const {
        if (block_edges_.empty() || right - left < 2 * response_subblock || rule < first_impact_rule) {
            return static_cast<std::int32_t>(handle->range(left, right, side, rule));
        }
        const auto& config = handle->p;
        const auto lane = side * impact_rules + rule;
        const auto* scores = weighted_.get() + lane * config.events;
        const auto* edges = block_edges_.data() + (side * impact_rule_lanes + rule - first_impact_rule) * config.blocks;
        const auto full_left = (left + response_block - 1) / response_block;
        const auto full_right = right / response_block;
        std::int32_t best = -1;
        double maximum = -std::numeric_limits<double>::infinity();
        const auto consider = [&](std::int64_t event) {
            if (event < 0) return;
            const auto score = scores[event];
            if (score > maximum || (score == maximum && event > best)) {
                maximum = score;
                best = static_cast<std::int32_t>(event);
            }
        };
        if (full_right > full_left) {
            const auto level = std::bit_width(static_cast<std::uint64_t>(full_right - full_left)) - 1;
            const auto* indexes = tree_.data() + (level * 2 * impact_rules + lane) * config.blocks;
            best = indexes[full_left];
            if (best >= 0) maximum = scores[best];
            consider(indexes[full_right - (INT64_C(1) << level)]);
        }
        const auto left_block = left / response_block;
        const auto right_block = (right - 1) / response_block;
        if (left_block == right_block) {
            for (auto event = left; event < right; ++event) consider(event);
        } else {
            const auto cover_left = (left + response_subblock - 1) / response_subblock * response_subblock;
            const auto cover_right = right / response_subblock * response_subblock;
            for (auto event = left; event < cover_left; ++event) consider(event);
            for (auto event = cover_right; event < right; ++event) consider(event);
            const auto left_offset = cover_left % response_block;
            if (left_offset) {
                consider(left_block * response_block + edges[left_block].suffix[left_offset / response_subblock - 1]);
            }
            const auto right_offset = cover_right % response_block;
            if (right_offset) {
                consider(right_block * response_block + edges[right_block].prefix[right_offset / response_subblock - 1]);
            }
        }
        return maximum > 0.0 ? best : -1;
    }

private:
    struct BlockEdges {
        std::array<std::uint8_t, response_block / response_subblock - 1> prefix, suffix;
    };

    void prepare_block_edges(std::int64_t count, std::int64_t blocks, opening_cpp::OpeningWorkerLease& workers) {
        // 只索引完整的 8 行前缀和后缀，区间两端各最多逐行检查 7 行。
        block_edges_.resize(2 * impact_rule_lanes * blocks);
        opening_cpp::score_opening_blocks(2 * impact_rule_lanes, workers, 1, [&](int, std::size_t index) {
            const auto side = index / impact_rule_lanes;
            const auto rule = first_impact_rule + index % impact_rule_lanes;
            const auto* scores = weighted_.get() + (side * impact_rules + rule) * count;
            auto* lane = block_edges_.data() + index * blocks;
            for (std::int64_t block = 0; block < blocks; ++block) {
                const auto offset = block * response_block;
                const auto width = std::min(response_block, count - offset);
                const auto* values = scores + offset;
                std::int32_t prefix = 0, suffix = static_cast<std::int32_t>(width - 1);
                for (std::int32_t i = 0; i < width; ++i) {
                    if (values[i] >= values[prefix] || std::isnan(values[prefix])) prefix = i;
                    const auto opposite = static_cast<std::int32_t>(width - i - 1);
                    if (values[opposite] > values[suffix] || std::isnan(values[suffix])) suffix = opposite;
                    if ((i + 1) % response_subblock == 0 && i + 1 < response_block) {
                        lane[block].prefix[i / response_subblock] = static_cast<std::uint8_t>(prefix);
                    }
                    if (opposite && opposite % response_subblock == 0) {
                        lane[block].suffix[opposite / response_subblock - 1] = static_cast<std::uint8_t>(suffix);
                    }
                }
            }
        });
    }

    void prepare_weighted(std::int64_t count, std::int64_t blocks, std::int64_t levels, const Signature& signature,
        opening_cpp::OpeningWorkerLease& workers) {
        std::vector<double> weight(count);
        for (std::int64_t i = 0; i < count; ++i) {
            weight[i] = 0.5 * (static_cast<double>(time_[i] / 1000 - time_.front() / 1000) * 1e-6 / signature.wall
                + static_cast<double>(sequence_[i] - sequence_.front()) / signature.events);
        }
        opening_math::phase_exp(weight);
        if (std::any_of(weight.begin(), weight.end(), [](auto value) { return !std::isfinite(value); })) return;
        weight_sorted_ = std::is_sorted(weight.begin(), weight.end()) && weight.front() > 0.0;
        weighted_ = std::make_unique_for_overwrite<double[]>(2 * impact_rules * count);
        tree_.resize(levels * 2 * impact_rules * blocks, -1);
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
        const bool vector_blocks = count >= 65'536 && __builtin_cpu_supports("avx512f");
#endif
        opening_cpp::score_opening_blocks(2 * impact_rules, workers, 1, [&](int, std::size_t lane) {
            auto* scores = weighted_.get() + lane * count;
            const auto& strengths = strengths_[lane % impact_rules];
            const auto* source = strengths.data() + lane / impact_rules * count;
            auto* base = tree_.data() + lane * blocks;
            std::int64_t start = 0;
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
            if (vector_blocks) start = weight_response_blocks(source, weight.data(), scores, base, count);
#endif
            for (auto i = start; i < count; ++i) scores[i] = source[i] * weight[i];
            const auto better = [&](std::int32_t first, std::int32_t second) {
                if (second < 0 || (first >= 0 && scores[first] > scores[second])) return first;
                return second;
            };
            for (auto i = start; i < count; ++i) {
                auto& best = base[i / response_block];
                best = better(best, static_cast<std::int32_t>(i));
            }
            for (std::int64_t level = 1, width = 1; level < levels; ++level, width *= 2) {
                auto* next = base + level * 2 * impact_rules * blocks;
                const auto* previous = next - 2 * impact_rules * blocks;
                for (std::int64_t block = 0; block + 2 * width <= blocks; ++block) {
                    next[block] = better(previous[block], previous[block + width]);
                }
            }
        });
        weights_ = std::move(weight);
    }

    const std::span<const Event> events_;
    const ReplayPlan* const plan_;
    const std::int64_t day_, lookback_, budget_;
    const double wall_, event_scale_, power_;
    std::vector<std::int64_t> time_, sequence_, trigger_offsets_, trigger_ids_;
    std::array<std::vector<double>, impact_rules> strengths_;
    std::array<StrengthColumn, impact_rules> columns_{};
    std::unique_ptr<double[]> weighted_;
    std::vector<double> weights_;
    std::vector<std::int32_t> tree_;
    std::vector<BlockEdges> block_edges_;
    bool weight_sorted_ = false, indexed_exclusions_ = false;
    mutable std::array<std::once_flag, 2 * impact_rule_lanes> exclusions_once_;
    mutable std::array<std::optional<impact_query::ExclusionIndexV1>, 2 * impact_rule_lanes> exclusions_;
};

std::shared_ptr<const OpeningResponseIndex> prepare_opening_response_index(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, std::span<const std::byte> signature,
    const ImpactResponseOptions& response, const OpeningPrestate* tape) {
    return std::make_shared<OpeningResponseIndex>(events, plan, day, opening_score_signature(signature), response, tape);
}

std::shared_ptr<const OpeningResponseIndex> prepare_opening_response_index(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day, std::span<const std::byte> signature,
    const ImpactResponseOptions& response, const OpeningPrestate* tape, std::counting_semaphore<16>* idle_slots) {
    return std::make_shared<OpeningResponseIndex>(events, plan, day, opening_score_signature(signature), response, tape,
        idle_slots);
}

namespace {

void score_winner_responses(std::span<OpeningPairWinner> winners, const StockColumns& stock,
    std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    const Signature& signature, const ImpactResponseOptions& response, const CandidateOptions& options,
    const OpeningPrestate* tape, const OpeningResponseIndex* shared) {
    if (response.lookback_ns <= 0 || response.memory_limit <= 0 || !std::isfinite(response.price)
        || response.price <= 0.0 || !std::isfinite(response.quantity_reduction) || response.quantity_reduction <= 0.0
        || !std::isfinite(response.queue_improvement) || response.queue_improvement <= 0.0) {
        throw std::invalid_argument("invalid opening unified response configuration");
    }
    std::optional<OpeningResponseIndex> owned;
    const auto& index = shared && shared->describes(events, plan, day, signature, response) ? *shared
        : owned.emplace(events, plan, day, signature, response, tape);
    if (!index.handle) return;
    const auto& cancel_sequences = stock.integer[StockColumns::cancel_seq];
    const auto& submit_sequences = stock.integer[StockColumns::submit_seq];
    const auto& submit_times = stock.integer[StockColumns::submit_time];
    const auto& owners = stock.integer[StockColumns::cancel_owner];
    std::size_t next_cancel = 0;
    std::vector<std::size_t> sorted_cancels;
    const auto locate_cancel = [&](std::int64_t sequence) {
        // Native chain winners retain the cancellation cursor's order.
        if (sorted_cancels.empty()) {
            const auto found = std::find(cancel_sequences.begin() + next_cancel, cancel_sequences.end(), sequence);
            if (found != cancel_sequences.end()) {
                next_cancel = found - cancel_sequences.begin();
                return next_cancel;
            }
            sorted_cancels.resize(cancel_sequences.size());
            std::iota(sorted_cancels.begin(), sorted_cancels.end(), 0);
            std::stable_sort(sorted_cancels.begin(), sorted_cancels.end(), [&](auto a, auto b) {
                return cancel_sequences[a] < cancel_sequences[b];
            });
        }
        const auto found = std::lower_bound(sorted_cancels.begin(), sorted_cancels.end(), sequence,
            [&](auto rank, auto key) { return cancel_sequences[rank] < key; });
        if (found == sorted_cancels.end() || cancel_sequences[*found] != sequence) {
            throw std::out_of_range("unified response winner has no cancellation on the stock axis");
        }
        return *found;
    };
    std::vector<std::size_t> winner_cancels;
    winner_cancels.reserve(winners.size());
    for (const auto& winner : winners) winner_cancels.push_back(locate_cancel(winner.cancel_sequence));
    std::vector<double> old_ahead(stock.cancel_ahead.begin(), stock.cancel_ahead.end());
    std::vector<double> new_ahead(stock.order_ahead.begin(), stock.order_ahead.end());
    const ResponseProfile profile{response.price, response.quantity_reduction, response.queue_improvement,
        1., static_cast<double>(options.raw_units_per_tick), 0, old_ahead.data(), new_ahead.data(),
        nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr};
    constexpr std::array profiles{0, 1, 1, 0, 2, 0, 1, 0, 1, 0, 1, 1};
    std::vector<double> cancelled;
    if (response.revision_bbo_scale > 0.0) {
        cancelled.resize(stock.side.size());
        for (std::size_t i = 0; i < owners.size(); ++i) cancelled[owners[i]] += stock.floating[StockColumns::cancel_qty][i];
    }
    with_prepared_candidate_cursor(stock, options, [&](const CandidateCursor& cursor) {
        for (std::size_t rank = 0; rank < winners.size(); ++rank) {
            auto& winner = winners[rank];
            const auto cancel = static_cast<std::int64_t>(winner_cancels[rank]);
            const auto position = std::lower_bound(submit_sequences.begin(), submit_sequences.end(), winner.new_order_sequence);
            if (position == submit_sequences.end() || *position != winner.new_order_sequence) {
                throw std::logic_error("unified response winner has no replacement on the stock axis");
            }
            const auto replacement = position - submit_sequences.begin();
            const auto time = std::min<std::int64_t>(winner.cancel_timestamp, submit_times[replacement]);
            const auto sequence = std::min<std::int64_t>(winner.cancel_sequence, winner.new_order_sequence);
            const auto side = stock.side[owners[cancel]] == 1 ? 0 : 1;
            const auto [left, right] = index.handle->bounds(time, sequence);
            const PairResponseInput row{cancel, replacement, 0.0, winner.directed_price_ticks};
            const auto action = response_profile(profile, row, cursor.p);
            for (std::size_t rule = 0; rule < profiles.size(); ++rule) {
                const auto consistency = std::clamp(winner.scores[3] * action.values[profiles[rule]], 0.0, 1.0);
                if (consistency == 0.0) continue;
                const auto hit = index.handle->query_rule(left, right, time, sequence, side, rule,
                    winner.old_order_id, winner.new_order_id);
                winner.unified_response = std::max(winner.unified_response,
                    std::clamp(hit.second * consistency, 0.0, 1.0));
            }
            if (cancelled.empty()) continue;
            const auto old = owners[cancel];
            const auto own_price = stock.floating[side == 0 ? StockColumns::bid_price : StockColumns::ask_price][replacement];
            const auto proximity = [&](std::int64_t order, double best) {
                if (!(best > 0.0) || stock.kind[order] == static_cast<int>(OrderType::market) + 1) return missing;
                if (stock.kind[order] == static_cast<int>(OrderType::own_best) + 1) return 1.0;
                const auto distance = std::abs(stock.floating[StockColumns::submit_price][order] - best) / options.raw_units_per_tick;
                return std::exp(-distance / response.revision_bbo_scale);
            };
            const auto quotes = opening_math::geometric_mean({proximity(old, stock.cancel_best[cancel]),
                proximity(replacement, own_price)});
            const auto urgency = response_time_value(submit_times[old], winner.cancel_timestamp,
                submit_sequences[old], winner.cancel_sequence, signature.wall, signature.events, signature.power,
                day + opening_time, day + opening_time + 300000000000LL);
            const auto cancel_strength = opening_math::geometric_mean(
                {cancelled[old] / stock.floating[StockColumns::submit_qty][old], urgency});
            const auto directed = winner.directed_price_ticks;
            const bool cost_known = std::isfinite(directed);
            const bool fifo_known = winner.old_queue_ahead >= 0 && winner.new_queue_ahead >= 0;
            const auto cost = cost_known ? response_saturation(std::abs(directed), response.price) : 0.0;
            const auto queue_or_cost = cost_known || fifo_known ? 1.0 - (1.0 - cost) * (1.0 - action.values[2]) : missing;
            winner.revision_cycle = opening_math::geometric_mean(
                {quotes, cancel_strength, winner.scores[3], queue_or_cost, winner.unified_response});
        }
    });
}
}  // namespace

namespace {
struct ImpactPart {
    CandidateCounts counts{};
    std::vector<ResponseWinner> winners;
};

template<std::size_t Size>
class SaturationCache {
public:
    double get(double value, double scale) {
        if (value == 0.0) return response_saturation(value, scale);
        auto& entry = entries_[mix_key(std::bit_cast<std::uint64_t>(value)) & (Size - 1)];
        if (entry.input != value) entry = {value, response_saturation(value, scale)};
        return entry.value;
    }

private:
    struct Entry { double input = -1.0, value = 0.0; };
    std::array<Entry, Size> entries_{};
};

class ImpactReducer {
    struct Hit {
        double raw = 0.0;
        std::int32_t position = -1;
    };
    struct Action {
        std::int64_t row = -1;
        std::int64_t time, sequence, primary;
        std::int64_t left, right;
        std::int32_t side;
        unsigned known = 0;
        std::int32_t last_event;
        double decay_upper, last_decay;
        bool weighted;
        std::array<Hit, impact_rule_lanes> hits;
    };

public:
    struct Scratch {
        std::vector<Action> submit_actions;
    };

    ImpactReducer(const CandidateStock& stock, const OpeningResponseIndex& opening_index,
        const ResponseProfile& profile, std::int64_t first, std::int64_t last, std::int64_t budget, Scratch& scratch)
        : stock_(stock), index_(opening_index), source_(*opening_index.handle),
          triggers_(opening_index.triggers()), profile_(profile), first_(first), count_(last - first),
          submit_cache_(scratch.submit_actions) {
        const auto required = count_ * impact_response_factors * sizeof(ResponseWinner) + sizeof(ImpactReducer);
        if (budget < 0 || required > static_cast<std::uint64_t>(budget)) {
            throw std::length_error("opening impact reducer state exceeds configured budget");
        }
        const auto slots = std::min({static_cast<std::uint64_t>(stock_.orders),
            (budget - required) / 8 / sizeof(Action), std::uint64_t{32768}});
        submit_cache_.resize(std::bit_floor(slots));
        winners.resize(impact_response_factors * count_);
    }

    void consume(const PairResponseInput& row, ScoreComponents score) {
        if (!std::isfinite(score.score)) return;
        // The cursor emits consecutive candidates for the same cancellation.
        // Winners only improve, so the minimum need only be refreshed when
        // moving to another cancellation or raising a winner at the minimum.
        if (row.cancel != threshold_cancel_) {
            threshold_cancel_ = row.cancel;
            const auto& c = stock_.integer;
            const auto old = c[StockColumns::cancel_owner][row.cancel];
            side_ = stock_.side[old] == 1 ? 0 : 1;
            old_id_ = c[StockColumns::order_id][old];
            cancel_time_ = c[StockColumns::cancel_time][row.cancel];
            cancel_seq_ = c[StockColumns::cancel_seq][row.cancel];
            remaining_ = stock_.floating[StockColumns::remaining_before][row.cancel];
            ahead_ = profile_.cancel_ahead[row.cancel];
            refresh_threshold();
        }
        if (score.score < threshold_) return;

        const auto& c = stock_.integer;
        const auto new_id = c[StockColumns::order_id][row.replacement];
        const auto submit_time = c[StockColumns::submit_time][row.replacement];
        const auto submit_seq = c[StockColumns::submit_seq][row.replacement];
        const auto time = std::min(cancel_time_, submit_time);
        const auto sequence = std::min(cancel_seq_, submit_seq);
        auto* action = &mixed_;
        auto other = new_id;
        if (time == cancel_time_ && sequence == cancel_seq_) {
            action = &cancel_;
            if (action->row != row.cancel) prepare(*action, row.cancel, time, sequence, side_, old_id_);
        } else if (time == submit_time && sequence == submit_seq && !submit_cache_.empty()) {
            action = &submit_cache_[row.replacement & (submit_cache_.size() - 1)];
            if (action->row != row.replacement || action->side != side_) {
                prepare(*action, row.replacement, time, sequence, side_, new_id);
            }
            other = old_id_;
        } else if (action->row != row.cancel || action->time != time || action->sequence != sequence) {
            prepare(*action, row.cancel, time, sequence, side_, old_id_);
        }
        // With empty evidence, a zero score can still win the order tie-break.
        const auto upper = std::min(1.0, score.score * action->decay_upper);
        if (upper < threshold_) return;

        std::array<double, 3> consistency{};
        if (score.score != 0.0 && action->left < action->right) {
            const auto profile = evidence_profile(row);
            for (std::size_t i = 0; i < consistency.size(); ++i) {
                consistency[i] = std::clamp(score.score * profile.values[i], 0.0, 1.0);
            }
        }
        // Each factor has one or two fixed rules. Dispatch them with constant
        // descriptor offsets while preserving rule and candidate order.
        const bool minimum_changed = [&]<std::size_t... Factors>(std::index_sequence<Factors...>) {
            bool changed = false;
            ((changed |= update_factor<Factors>(*action, other, row, score, consistency, upper)), ...);
            return changed;
        }(std::make_index_sequence<impact_response_factors>{});
        if (minimum_changed) refresh_threshold();
    }

    std::vector<ResponseWinner> winners;

private:
    template<std::size_t Factor>
    bool update_factor(Action& action, std::int64_t other, const PairResponseInput& row,
        ScoreComponents score, const std::array<double, 3>& consistency, double upper) {
        auto& winner = winner_at(row.cancel, Factor);
        const auto incumbent = winner.local.values[3];
        if (upper < incumbent) return false;
        impact_query::ImpactChoiceV1 best;
        const auto consider = [&]<std::size_t Rule>() {
            constexpr const auto* rule = response_descriptors[Factor] + Rule * 3;
            const auto weight = consistency[rule[1]];
            const auto cutoff = std::max(best.value, incumbent);
            if (weight == 0.0 || weight * action.decay_upper < cutoff) return;
            const auto hit = query(action, rule[0], other, weight, cutoff);
            if (hit.position >= 0) {
                best.consider(std::clamp(hit.raw * weight, 0.0, 1.0), source_.p.sequences[hit.position], rule[2]);
            }
        };
        consider.template operator()<0>();
        if constexpr (response_rule_counts[Factor] == 2) consider.template operator()<1>();
        if (best.kind < 0) { best.value = 0.0; best.kind = 2; }
        if (best.value < incumbent) return false;
        score.score = best.value;
        if (!update_local_winner(winner.local, row, score, stock_)) return false;
        winner.kind = best.kind;
        winner.shock_sequence = best.sequence;
        winner.action_timestamp = action.time;
        return incumbent == threshold_ && best.value > incumbent;
    }

    ResponseWinner& winner_at(std::int64_t cancel, std::size_t factor) {
        return winners[factor * count_ + cancel - first_];
    }

    void refresh_threshold() {
        threshold_ = std::numeric_limits<double>::infinity();
        for (std::size_t factor = 0; factor < impact_response_factors; ++factor) {
            threshold_ = std::min(threshold_, winner_at(threshold_cancel_, factor).local.values[3]);
        }
    }

    ActionProfile evidence_profile(const PairResponseInput& row) {
        // Formal mode uses the three base profile values. Reuse the original
        // saturation and memoize its exact input independently for each scale.
        const auto quantity_evidence = [](double a, double b) {
            return std::isfinite(a) && a > b && std::isfinite(b) && b >= 0 ? (a - b) / a : 0.0;
        };
        const auto directed = std::isfinite(row.directed_price) ? row.directed_price : 0.0;
        const auto price = price_.get(std::abs(directed), profile_.price);
        const auto shrink = quantity_.get(quantity_evidence(remaining_,
            stock_.floating[StockColumns::submit_qty][row.replacement]), profile_.quantity);
        const auto advance = queue_.get(quantity_evidence(ahead_, profile_.new_ahead[row.replacement]), profile_.queue);
        return {{directed > 0.0 ? price : 0.0, std::max(directed < 0.0 ? price : 0.0, shrink), advance}};
    }

    double exact_decay(const Action& action, std::int32_t position) const {
        const auto& p = source_.p;
        return response_time_value(p.timestamps[position], action.time, p.sequences[position], action.sequence,
            p.wall_scale, p.event_scale, p.power, p.boundary_start, p.boundary_end);
    }

    double exact_score(Action& action, std::int64_t rule, std::int32_t position) const {
        if (position < 0) return 0.0;
        if (action.last_event != position) {
            action.last_decay = exact_decay(action, position);
            action.last_event = position;
        }
        return source_.strengths[rule].at(action.side * source_.p.events + position) * action.last_decay;
    }

    void prepare(Action& action, std::int64_t row, std::int64_t time, std::int64_t sequence,
        std::int32_t side, std::int64_t primary) const {
        const auto [left, right] = source_.bounds(time, sequence);
        action.row = row;
        action.time = time;
        action.sequence = sequence;
        action.primary = primary;
        action.left = left;
        action.right = right;
        action.side = side;
        action.known = 0;
        action.last_event = -1;
        action.weighted = source_.p.weighted_values && source_.p.power == 1.0 && time % 1000 == 0;
        action.decay_upper = 1.0;
        if (right <= left) {
            action.decay_upper = 0.0;
        } else if (index_.sequence_sorted) {
            action.last_event = static_cast<std::int32_t>(right - 1);
            action.last_decay = exact_decay(action, action.last_event);
            // The final event is nearest in both causal coordinates. Round the common
            // bound outward, including slack for the scalar exp/pow/sqrt evaluation.
            action.decay_upper = std::min(1.0, action.last_decay + 8 * std::numeric_limits<double>::epsilon());
        }
    }

    std::int32_t excluding(const Action& action, std::int64_t rule, std::int64_t other, bool two) const {
        if (!action.weighted) {
            // The compatibility scan has a two-ID interface. Repeating the primary ID
            // implements one exclusion without reserving a sentinel order ID.
            return source_.generic_range(action.left, action.right, action.time, action.sequence,
                action.side, rule, true, action.primary, two ? other : action.primary);
        }
        // A short scan has a fixed cost and avoids building sparse tables for
        // stocks whose entire evidence window fits in a few blocks.
        if (action.right - action.left > 4 * response_block) {
            if (const auto* index = index_.exclusions(action.side, rule)) {
                return index->query(action.left, action.right, {action.primary, other, two});
            }
        }
        return source_.excluding_range(action.left, action.right, action.side, rule,
            action.primary, two ? other : action.primary);
    }

    Hit query(Action& action, std::int64_t rule, std::int64_t other, double weight, double cutoff) const {
        const auto bit = 1U << (rule - first_impact_rule);
        auto& hit = action.hits[rule - first_impact_rule];
        if ((action.known & bit) == 0) {
            auto pos = static_cast<std::int32_t>(action.weighted
                ? index_.weighted_range(action.left, action.right, action.side, rule)
                : source_.generic_range(action.left, action.right, action.time, action.sequence,
                    action.side, rule, false, 0, 0));
            if (triggers_.contains(pos, action.primary)) pos = excluding(action, rule, 0, false);
            hit = {exact_score(action, rule, pos), pos};
            action.known |= bit;
        }
        if (!triggers_.contains(hit.position, other)) return hit;
        const auto pos = excluding(action, rule, other, true);
        if (pos < 0) return {};
        if (action.weighted && cutoff > 0.0) {
            const auto minimum = index_.minimum_weight(action.left);
            if (minimum > 0.0 && impact_query::weighted_decay_upper_v1(
                    source_.value(action.side, rule, pos), minimum, action.decay_upper) * weight < cutoff) return {};
        }
        return {exact_score(action, rule, pos), pos};
    }

    const CandidateStock& stock_;
    const OpeningResponseIndex& index_;
    const ResponseIndex& source_;
    impact_query::TriggerAxis triggers_;
    const ResponseProfile& profile_;
    std::int64_t first_, count_;
    std::int64_t threshold_cancel_ = -1;
    std::int64_t old_id_ = 0, cancel_time_ = 0, cancel_seq_ = 0;
    std::int32_t side_ = 0;
    double remaining_ = 0.0, ahead_ = 0.0;
    double threshold_ = -std::numeric_limits<double>::infinity();
    Action cancel_{}, mixed_{};
    SaturationCache<64> price_;
    SaturationCache<256> quantity_, queue_;
    std::vector<Action>& submit_cache_;
};

class ImpactInputs {
public:
    ImpactInputs(const StockColumns& stock, const CandidateOptions& options,
        const ImpactResponseOptions& response, const OpeningResponseIndex& index)
        : index_(index),
          old_ahead_(stock.cancel_ahead.begin(), stock.cancel_ahead.end()),
          new_ahead_(stock.order_ahead.begin(), stock.order_ahead.end()),
          old_valid_(old_ahead_.size(), 1), new_valid_(new_ahead_.size(), 1),
          profile_{response.price, response.quantity_reduction, response.queue_improvement,
              1., static_cast<double>(options.raw_units_per_tick), 0, old_ahead_.data(), new_ahead_.data(),
              nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, old_valid_.data(), new_valid_.data()} {
        if (!(std::isfinite(profile_.price) && profile_.price > 0 && std::isfinite(profile_.quantity)
                && profile_.quantity > 0 && std::isfinite(profile_.queue) && profile_.queue > 0)) {
            throw std::invalid_argument("invalid native response profile");
        }
        for (std::size_t i = 0; i < groups_.size(); ++i) {
            groups_[i] = {index.handle.get(), 0, 0, response_rule_counts[i], 2, response_descriptors[i]};
        }
    }

    ImpactReducer production(const CandidateStock& stock, const ImpactResponseOptions& options,
        std::int64_t first, std::int64_t last, std::int64_t shards, ImpactReducer::Scratch& scratch) const {
        return {stock, index_, profile_, first, last, part_budget(stock, options, first, last, shards), scratch};
    }

    std::unique_ptr<NativePairPlan> compatibility(CandidateCursor& shard, const Signature& spec,
        const ImpactResponseOptions& options, std::int64_t first, std::int64_t last, std::int64_t shards) const {
        const auto per_part = part_budget(shard.p, options, first, last, shards);
        const std::uint8_t display = 0;
        const TransformSpec empty{};
        auto reducer = std::make_unique<NativePairPlan>(shard, 1, &spec, &display, nullptr, 0, nullptr, 0, nullptr, 0,
            &empty, per_part, true);
        reducer->bind_response({1, static_cast<std::int64_t>(groups_.size()), &profile_, groups_.data()}, per_part,
            false, first, last);
        return reducer;
    }

private:
    static std::int64_t part_budget(const CandidateStock& stock, const ImpactResponseOptions& options,
        std::int64_t first, std::int64_t last, std::int64_t shards) {
        constexpr auto bytes_per_cancel = static_cast<std::int64_t>(sizeof(ResponseWinner) * impact_response_factors);
        return (options.memory_limit / 2 - bytes_per_cancel * stock.cancels) / shards + bytes_per_cancel * (last - first);
    }

    const OpeningResponseIndex& index_;
    std::vector<double> old_ahead_, new_ahead_;
    std::vector<std::uint8_t> old_valid_, new_valid_;
    ResponseProfile profile_;
    std::array<ResponseSpec, impact_response_factors> groups_;
};

OpeningImpactResponses finish_impact_responses(const StockColumns& stock, std::int64_t day, const Signature& spec,
    std::span<const std::int64_t> bounds, std::span<const ImpactPart> parts,
    const std::function<void(ImpactResponseWinner)>& audit, const OpeningOrderScoreSink& scores) {
    const auto& ids = stock.integer[StockColumns::order_id];
    const auto& cancel_owner = stock.integer[StockColumns::cancel_owner];
    const auto& cancel_time = stock.integer[StockColumns::cancel_time];
    const auto& cancel_seq = stock.integer[StockColumns::cancel_seq];
    const auto& submit_seq = stock.integer[StockColumns::submit_seq];
    using Scores = std::array<DirectionalContribution, impact_response_factors>;
    OpeningImpactResponses result{{}, static_cast<std::int64_t>(ids.size()), {}};
    std::vector<Scores> order_scores(ids.size());
    for (std::size_t c = 0; c < cancel_owner.size(); ++c) {
        for (auto& score : order_scores[cancel_owner[c]]) score.anchor = cancel_time[c];
    }
    if (!parts.empty()) {
        for (const auto& part : parts) {
            for (std::size_t i = 0; i < result.counts.size(); ++i) result.counts[i] += part.counts[i];
        }
        const bool native_order = std::adjacent_find(cancel_seq.begin(), cancel_seq.end(), std::greater_equal<>())
            == cancel_seq.end();
        std::vector<std::size_t> cancel_axis;
        if (!native_order) {
            cancel_axis.resize(cancel_owner.size());
            std::iota(cancel_axis.begin(), cancel_axis.end(), 0);
            std::sort(cancel_axis.begin(), cancel_axis.end(), [&](auto first, auto second) {
                return cancel_seq[first] < cancel_seq[second];
            });
        }
        for (std::size_t factor = 0; factor < impact_response_factors; ++factor) {
            const auto consume = [&](std::size_t cancel, const ResponseWinner& winner) {
                const auto replacement = winner.local.replacement;
                if (replacement < 0) return;
                const auto old = cancel_owner[cancel];
                const auto value = winner.local.values[3];
                for (auto order : {old, replacement}) {
                    auto& score = order_scores[order][factor];
                    if (value > score.value || (value == score.value && winner.action_timestamp > score.anchor)) {
                        score = {value, winner.action_timestamp};
                    }
                }
                if (audit) audit({static_cast<std::int64_t>(factor), ids[old], cancel_seq[cancel],
                    ids[replacement], submit_seq[replacement], winner.action_timestamp, winner.shock_sequence,
                    response_sources.at(winner.kind), value});
            };
            if (native_order) {
                // Each shard is already contiguous in cancellation sequence order.
                for (std::size_t part = 0; part < parts.size(); ++part) {
                    const auto size = bounds[part + 1] - bounds[part];
                    const auto& winners = parts[part].winners;
                    for (std::int64_t row = 0; row < size; ++row) {
                        consume(bounds[part] + row, winners[factor * size + row]);
                    }
                }
            } else {
                for (auto cancel : cancel_axis) {
                    const auto part = std::upper_bound(bounds.begin(), bounds.end(), static_cast<std::int64_t>(cancel))
                        - bounds.begin() - 1;
                    const auto size = bounds[part + 1] - bounds[part];
                    consume(cancel, parts[part].winners[factor * size + cancel - bounds[part]]);
                }
            }
        }
    }
    const auto start = day + opening_time;
    const auto end = start + 300000000000LL;
    const auto horizon = spec.wall * std::pow(-std::log(0.01), 1.0 / spec.power);
    const auto latest = end - (horizon > 300.0 ? 300000000001LL : static_cast<std::int64_t>(horizon * 1e9));
    for (std::size_t order = 0; order < ids.size(); ++order) {
        auto& direction = result.directions[stock.side[order] == 1 ? 0 : 1];
        ++direction.orders;
        for (std::size_t factor = 0; factor < impact_response_factors; ++factor) {
            const auto& score = order_scores[order][factor];
            const bool observed = score.anchor >= start && score.anchor < end && score.anchor <= latest;
            if (scores) scores(ids[order], factor, observed ? score.value : 0.0, observed);
            if (observed) {
                ++direction.observable[factor];
                direction.numerator[factor] += score.value;
            }
        }
    }
    for (auto& direction : result.directions) {
        for (std::size_t factor = 0; factor < impact_response_factors; ++factor) {
            direction.value[factor] = result.denominator ? direction.numerator[factor] / result.denominator : missing;
        }
    }
    return result;
}
}  // namespace

OpeningImpactResponses opening_impact_responses(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions options, std::span<const std::byte> signature,
    const ImpactResponseOptions& response, const std::function<void(ImpactResponseWinner)>& audit,
    const OpeningOrderScoreSink& scores, std::counting_semaphore<16>* idle_slots, const OpeningCandidateStock* prepared,
    const OpeningPrestate* tape, const OpeningResponseIndex* shared) {
    if (signature.size() != signature_bytes || response.lookback_ns <= 0 || response.memory_limit <= 0) {
        throw std::invalid_argument("invalid opening impact response configuration");
    }
    Signature spec;
    std::memcpy(&spec, signature.data(), signature.size());
    score_opening_edges({}, signature);
    if (spec.include_price || spec.sequence || spec.quantity_source != 2) {
        throw std::invalid_argument("opening impact responses require the formal price-free link signature");
    }
    options.capture_fifo = true;
    validate_candidate_options(options);
    StockColumns owned;
    const auto& stock = scoring_columns(prepared, owned, options, [&] { return prepare(events, plan, day, options); });
    std::optional<OpeningResponseIndex> owned_index;
    const auto& index = shared && shared->describes(events, plan, day, spec, response) ? *shared
        : owned_index.emplace(events, plan, day, spec, response, tape);
    if (!index.handle || stock.integer[StockColumns::cancel_owner].empty()) {
        return finish_impact_responses(stock, day, spec, {}, {}, audit, scores);
    }
    const ImpactInputs inputs(stock, options, response, index);
    return with_prepared_candidate_cursor(stock, options, [&](const CandidateCursor& cursor) {
        // A submit action is independent of the cancellation chunk. Give each
        // worker one cache for all of its chunks in this stock.
        std::array<ImpactReducer::Scratch, 16> scratch;
        const auto run_part = [&](std::int64_t first, std::int64_t last, std::int64_t shards, std::size_t worker) {
            ImpactPart output;
            CandidateCursor shard(cursor.p, cursor.clock_seconds);
            shard.select_window = cursor.select_window;
            shard.monotone_identity = cursor.monotone_identity;
            if (response.production_math) {
                auto reducer = inputs.production(shard.p, response, first, last, shards, scratch[worker]);
                shard.cancel = first;
                shard.stop = last;
                scan_opening_pair_components(shard, spec, output.counts, [&](const auto& row, const auto& score, double) {
                    reducer.consume(row.response, score);
                });
                output.winners = std::move(reducer.winners);
            } else {
                auto reducer = inputs.compatibility(shard, spec, response, first, last, shards);
                shard.cancel = first;
                shard.stop = last;
                shard.advance(INT64_MAX, output.counts.data(), [&](const CandidateRow& row, std::int64_t) {
                    reducer->local.consume(row);
                    reducer->consume_responses(row);
                });
                output.winners = std::move(reducer->response_winners);
            }
            return output;
        };
        const auto [bounds, parts] = score_cancel_shards(cursor.p, idle_slots, response.production_math ? 8 : 1,
            "impact_workers", run_part);
        for (auto& worker : scratch) worker = {};
        return finish_impact_responses(stock, day, spec, bounds, parts, audit, scores);
    });
}

namespace {

bool template_time_bounds_score(const Signature& spec) {
    return spec.power == 1.0 && spec.wt == 1.0 && spec.wq == 1.0;
}

double template_quantity_limit(const Signature& spec) {
    return spec.quantity_gate < 0.0 ? std::numeric_limits<double>::infinity() : std::log1p(spec.quantity_gate);
}

// Cache the original scalar operations by their exact inputs. The SVML margin
// is a review trigger. Only agreement with the scalar reducer certifies a seed.
class RepostTemplateSelection {
public:
    RepostTemplateSelection(const CandidateStock& stock, const Signature& spec,
        std::span<OpeningTemplateActionSeed::Selection> output)
        : stock_(stock), spec_(spec), output_(output), limit_(template_quantity_limit(spec)) {
        if (event_cache_.scale != spec.events) {
            event_cache_.scale = spec.events;
            event_cache_.terms.fill(-1.0);
        }
    }

    void consume(const PairResponseInput& row, double event_gap, double svml_distance, double pure) {
        if (row.cancel != cancel_) {
            finish();
            cancel_ = row.cancel;
            scalar_ = {};
            svml_ = {};
            second_ = -std::numeric_limits<double>::infinity();
            review_ = 0;
        }
        const auto ratio = (stock_.floating[StockColumns::submit_qty][row.replacement] + 1e-12)
            / (stock_.floating[StockColumns::remaining_before][row.cancel] + 1e-12);
        const auto& quantity = quantities_.get(ratio, [&] {
            const auto distance = std::abs(std::log(ratio));
            return Quantity{distance, std::exp(-distance / spec_.quantity)};
        });
        if (std::abs(quantity.distance - limit_) <= review_margin || std::abs(svml_distance - limit_) <= review_margin) {
            review_ |= OpeningTemplateActionSeed::quantity_boundary;
        }
        if (std::isfinite(pure)) {
            const auto previous = svml_.values[3];
            if (update_local_winner(svml_, row, {missing, missing, missing, pure}, stock_)) {
                second_ = std::max(second_, previous);
            } else {
                second_ = std::max(second_, pure);
            }
        }
        if (!(quantity.distance <= limit_)) return;
        const auto wall = walls_.get(row.delta_time, [&] { return std::exp(-(row.delta_time / spec_.wall)); });
        const auto event = event_term(event_gap);
        const auto time = std::sqrt(wall * event);
        if (time < scalar_.values[3]) return;
        update_local_winner(scalar_, row, {time, quantity.weight, missing, time * quantity.weight}, stock_);
    }

    void finish() {
        if (cancel_ < 0) return;
        if (svml_.values[3] - second_ <= review_margin) review_ |= OpeningTemplateActionSeed::close_scores;
        if (scalar_.replacement != svml_.replacement) review_ |= OpeningTemplateActionSeed::scalar_disagreement;
        output_[cancel_] = {svml_.replacement, svml_.delta_time, review_};
    }

private:
    template<class Value, std::size_t Size>
    class CachedTerms {
    public:
        template<class Compute>
        const Value& get(double key, const Compute& compute) {
            const auto bits = std::bit_cast<std::uint64_t>(key);
            auto& entry = entries_[mix_key(bits) & (Size - 1)];
            if (entry.bits != bits) entry = {bits, compute()};
            return entry.value;
        }
    private:
        struct Entry {
            std::uint64_t bits = UINT64_MAX;
            Value value{};
        };
        std::array<Entry, Size> entries_{};
    };
    struct Quantity { double distance, weight; };
    struct EventCache {
        double scale;
        std::array<double, 16'384> terms;
    };
    inline static thread_local EventCache event_cache_{};

    double event_term(double gap) const {
        if (gap >= static_cast<double>(event_cache_.terms.size())) return std::exp(-(gap / spec_.events));
        auto& term = event_cache_.terms[static_cast<std::size_t>(gap)];
        if (term < 0.0) term = std::exp(-(gap / spec_.events));
        return term;
    }
    static constexpr double review_margin = 1e-10;
    const CandidateStock& stock_;
    const Signature& spec_;
    std::span<OpeningTemplateActionSeed::Selection> output_;
    double limit_, second_ = -std::numeric_limits<double>::infinity();
    std::int64_t cancel_ = -1;
    std::uint8_t review_ = 0;
    LocalWinner scalar_, svml_;
    CachedTerms<double, 256> walls_;
    CachedTerms<Quantity, 256> quantities_;
};

}  // namespace

OpeningRepostFactors opening_repost_factors(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions options, std::span<const std::byte> signatures,
    double refresh_ticks, double price_ticks, double priority_price_ticks, double priority_queue_scale,
    const OpeningOrderScoreSink& scores, std::vector<OpeningRetreat>* retreat, double retreat_quantity_scale,
    const OpeningCandidateStock* prepared, OpeningChainLinkScan* chain_links, std::counting_semaphore<16>* idle_slots,
    OpeningImpactLinkScan* impact_links, OpeningBboLinkScan* bbo_links, OpeningTemplateActionSeed* template_seed) {
    if (template_seed) template_seed->stock = nullptr;
    if (signatures.size() != 3 * signature_bytes || !(refresh_ticks > 0) || !std::isfinite(refresh_ticks)
        || !(price_ticks > 0) || !std::isfinite(price_ticks) || !(priority_price_ticks > 0)
        || !std::isfinite(priority_price_ticks) || !(priority_queue_scale > 0) || !std::isfinite(priority_queue_scale)
        || (retreat && (!(retreat_quantity_scale > 0) || !std::isfinite(retreat_quantity_scale)))) {
        throw std::invalid_argument("invalid opening repost factor parameters");
    }
    constexpr std::size_t repost_variants = 3;
    std::array<Signature, repost_variants + 2> params;
    for (std::size_t i = 0; i < repost_variants; ++i) {
        params[i] = opening_score_signature(signatures.subspan(i * signature_bytes, signature_bytes));
        if (params[i].sequence || params[i].quantity_source != (i == 0 ? 0 : 1)
            || params[i].include_price != (i != 2)) {
            throw std::invalid_argument("repost scoring selectors differ from the registered variants");
        }
    }
    std::size_t signature_count = repost_variants;
    if (chain_links) params[signature_count++] = opening_score_signature(chain_links->signature);
    const auto start = day + opening_time;
    const auto end = start + 300 * 1000000000LL;
    struct RepostOrder {
        std::int64_t id, submitted;
        Side side;
        std::int64_t last_cancel = -1;
        std::array<DirectionalContribution, 13> factors;
    };
    std::vector<RepostOrder> orders;
    std::vector<std::int64_t> order_at_slot(plan.orders.size(), -1);
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        if (event.timestamp < start) continue;
        const auto slot = plan.slots[i].first;
        const auto& source = plan.orders[slot];
        if (event.kind == Kind::order && is_observable_opening_event(event, source)) {
            order_at_slot[slot] = orders.size();
            orders.push_back({event.id, event.timestamp, source.side, -1, {}});
        } else if (event.kind == Kind::cancel && is_observable_opening_event(event, source)) {
            const auto order = order_at_slot[slot];
            if (order >= 0) orders[order].last_cancel = event.timestamp;
        }
    }
    for (auto& order : orders) {
        for (auto& factor : order.factors) factor.anchor = order.last_cancel;
    }

    options.capture_fifo = true;
    validate_candidate_options(options);
    StockColumns owned;
    const auto& stock = scoring_columns(prepared, owned, options, [&] { return prepare(events, plan, day, options, &params[2]); });
    const auto& integer = stock.integer;
    const auto& floating = stock.floating;
    const auto cancel_count = integer[StockColumns::cancel_owner].size();
    const bool fuse_template = template_seed && prepared && template_time_bounds_score(params[2])
        && static_cast<__int128>(cancel_count) * sizeof(OpeningTemplateActionSeed::Selection) <= template_seed->memory_limit / 6;
    if (fuse_template) template_seed->selections.assign(cancel_count, {});
    const bool fuse_impact = impact_links && impact_links->options.production_math;
    Signature impact_signature{};
    std::optional<ImpactInputs> impact_inputs;
    const auto impact_index = signature_count;
    if (fuse_impact) {
        impact_signature = opening_score_signature(impact_links->signature);
        if (impact_signature.include_price || impact_signature.sequence || impact_signature.quantity_source != 2
                || !impact_links->index.describes(events, plan, day, impact_signature, impact_links->options)) {
            throw std::logic_error("opening impact link does not describe the shared candidate scan");
        }
        if (impact_links->index.handle && !integer[StockColumns::cancel_owner].empty()) {
            impact_inputs.emplace(stock, options, impact_links->options, impact_links->index);
            params[signature_count++] = impact_signature;
        }
    }
    // A single ordered scan can share the time-grid and residual score with the two BBO graphs.
    const bool fuse_bbo = bbo_links && prepared && shares_opening_bbo_scan(*prepared)
        && bbo_links->price > 0.0 && bbo_links->first_quote.size() == integer[StockColumns::cancel_owner].size()
        && std::all_of(params.begin(), params.begin() + signature_count, [&](const Signature& p) {
            return p.wall == params[2].wall && p.sequence == 0 && p.power == 1.0 && p.wt == 1.0 && p.wq == 1.0
                && (!p.include_price || p.wp == 1.0);
        });
    struct Part {
        std::vector<OpeningRetreat> retreats;
        OpeningPairWinners links{};
        std::vector<ResponseWinner> impacts;
        CandidateCounts counts{};
    };
    const auto repost_budget = std::max(512LL * 1024 * 1024,
        fuse_impact ? impact_links->options.memory_limit / 16 : 0LL);
    const auto reserved_rows = repost_budget / static_cast<std::int64_t>(sizeof(RepostOrder));
    const auto max_workers = fuse_impact && impact_links->options.memory_limit > 2LL * 1024 * 1024 * 1024
        ? std::int64_t{16} : std::int64_t{8};
    const auto copy_worker_limit = std::max<std::int64_t>(1, std::min<std::int64_t>(max_workers,
        reserved_rows / std::max<std::int64_t>(orders.size(), 1) - 1));
    struct CancelCredits {
        std::array<double, 13> values{};
        std::array<std::int32_t, 13> replacements{};
    };
    // 每个撤单的评分槽只归一个分片写入。大股按撤单保留胜出值，
    // 归并时再给原单和替代单记分，避免每个工位复制整只股票。
    const bool compact_credits = idle_slots && !fuse_bbo && cancel_count >= 65'536
        && orders.size() < INT32_MAX && cancel_count > 0
        && orders.size() * sizeof(RepostOrder) + cancel_count * sizeof(CancelCredits)
            <= static_cast<std::uint64_t>(repost_budget);
    std::vector<CancelCredits> credits(compact_credits ? cancel_count : 0);
    const auto worker_limit = compact_credits ? max_workers : copy_worker_limit;
    const auto assign_credit = [](RepostOrder& order, std::size_t factor, double value, std::int64_t time) {
        auto& assigned = order.factors[factor];
        if (value > assigned.value || (value == assigned.value && time > assigned.anchor)) {
            assigned = {value, time};
        }
    };
    std::array<std::vector<RepostOrder>, 16> worker_orders;
    std::array<ImpactReducer::Scratch, 16> impact_scratch;
    const auto score = [&](const CandidateCursor& input, std::int64_t first, std::int64_t last,
            std::int64_t shards, std::size_t worker_id) {
        Part part;
        auto& local_orders = shards == 1 || compact_credits ? orders : worker_orders[worker_id];
        if (!compact_credits && shards > 1 && local_orders.empty()) local_orders = orders;
        CandidateCursor cursor(input.p, input.clock_seconds);
        cursor.select_window = input.select_window;
        cursor.monotone_identity = input.monotone_identity;
        std::optional<ImpactReducer> impacts;
        if (impact_inputs) {
            impacts.emplace(impact_inputs->production(cursor.p, impact_links->options, first, last, shards,
                impact_scratch[worker_id]));
        }
        std::optional<RepostTemplateSelection> templates;
        if (fuse_template) templates.emplace(cursor.p, params[2], template_seed->selections);
        cursor.cancel = first;
        cursor.stop = last;
        struct Winner {
            double value = missing;
            std::int64_t replacement = -1, replacement_sequence = 0, cancel = -1;
            double delta = 0;
            double directed = missing;
        };
        struct PriceDecay {
            double magnitude = -1.0, refresh = 0.0, change = 0.0;
        };
        std::array<PriceDecay, 128> price_decay{};
        std::array<Winner, 10> winners{};
        constexpr std::size_t priority_column = 8, execution_column = 9;
        std::int64_t active_cancel = -1, cancel_rank = -1, cancel_owner = -1, cancel_time = 0;
        const auto& order_ids = integer[StockColumns::order_id];
        const auto credit = [&](std::int64_t replacement, std::size_t factor, double value) {
            if (compact_credits) {
                auto& group = credits[cancel_rank];
                group.values[factor] = value;
                group.replacements[factor] = static_cast<std::int32_t>(replacement + 1);
                return;
            }
            assign_credit(local_orders[cancel_owner], factor, value, cancel_time);
            assign_credit(local_orders[replacement], factor, value, cancel_time);
        };
        const auto close_group = [&] {
            for (std::size_t column = 0; column < priority_column; ++column) {
                const auto& winner = winners[column];
                if (!std::isfinite(winner.value)) continue;
                credit(winner.replacement, column, winner.value);
            }
            const auto& execution = winners[execution_column];
            if (std::isfinite(execution.value)) {
                credit(execution.replacement, 12, execution.value);
            }
            const auto& picked = winners[0];
            if (retreat && std::isfinite(picked.value)) {
                const auto remaining = floating[StockColumns::remaining_before][picked.cancel];
                const auto replacement_qty = floating[StockColumns::submit_qty][picked.replacement];
                const auto reduction = std::max(remaining - replacement_qty, 0.0) / remaining;
                const auto retreat_ticks = std::isfinite(picked.directed) ? std::max(-picked.directed, 0.0) : 0.0;
                const auto ts = local_orders[picked.replacement].submitted;
                part.retreats.push_back({order_ids[cancel_owner], std::min(ts, cancel_time),
                    std::max(1.0 - std::exp(-retreat_ticks / price_ticks), 1.0 - std::exp(-reduction / retreat_quantity_scale))});
            }
            const auto& priority = winners[priority_column];
            if (std::isfinite(priority.value) && stock.cancel_ahead[priority.cancel] >= 0
                && stock.order_ahead[priority.replacement] >= 0
                && std::isfinite(priority.directed)) {
                const auto old = static_cast<double>(stock.cancel_ahead[priority.cancel]);
                const auto next = static_cast<double>(stock.order_ahead[priority.replacement]);
                const auto change = priority.directed;
                const auto improvement = change == 0.0 && old > next ? (old - next) / old : 0.0;
                const auto worse = change == 0.0 && next > old ? (next - old) / next : 0.0;
                std::array decay{-improvement / priority_queue_scale, -std::max(change, 0.0) / priority_price_ticks,
                    change < 0.0 ? change / priority_price_ticks : -worse / priority_queue_scale};
                opening_math::phase_exp(decay);
                const std::array multiplier{1.0 - decay[0], 1.0 - decay[1],
                    static_cast<double>(change == 0.0 && old == 0.0 && next == 0.0), 1.0 - decay[2]};
                for (std::size_t i = 0; i < multiplier.size(); ++i) {
                    const auto value = std::clamp(priority.value * multiplier[i], 0.0, 1.0);
                    credit(priority.replacement, i + 8, value);
                }
            }
            winners.fill({});
        };
        const auto save = [&](std::size_t column, const PairResponseInput& row, double score) {
            if (!std::isfinite(score)) return;
            auto& current = winners[column];
            const auto sequence = integer[StockColumns::submit_seq][row.replacement];
            const auto id = order_ids[row.replacement];
            if (!std::isfinite(current.value) || score > current.value || (score == current.value
                && std::tie(row.delta_time, sequence, id)
                 < std::tie(current.delta, current.replacement_sequence, order_ids[current.replacement]))) {
                current = {score, row.replacement, sequence, row.cancel, row.delta_time, row.directed_price};
            }
        };
        double urgency = 0.;
        scan_opening_pair_rows(cursor, {params.data(), signature_count}, part.counts,
            [&](const auto& candidate, const auto& scored, auto i, double, double event_gap, double residual_distance) {
            const auto& row = candidate.response;
            if (impacts) {
                impacts->consume(row, score_at_row(scored[impact_index], i));
            }
            if (chain_links) {
                consume_chain_link(part.links, stock, candidate, score_at_row(scored[repost_variants], i), true);
            }
            const auto sequence = integer[StockColumns::cancel_seq][row.cancel];
            if (sequence != active_cancel || i == 0) {
                const auto old = integer[StockColumns::cancel_owner][row.cancel];
                const auto stamp = integer[StockColumns::cancel_time][row.cancel];
                if (sequence != active_cancel) {
                    close_group();
                    active_cancel = sequence;
                    cancel_rank = row.cancel;
                    cancel_owner = old;
                    cancel_time = stamp;
                }
                urgency = response_time_value(integer[StockColumns::submit_time][old], stamp,
                    integer[StockColumns::submit_seq][old], sequence,
                    params[0].wall, params[0].events, params[0].power, start, end);
            }
            const auto score_at = [&](std::size_t variant) {
                return scored[variant][3][i];
            };
            const double base = score_at(0);
            save(0, row, base);
            save(candidate.cancel_first ? 1 : 2, row, base);
            save(3, row, base * urgency);
            save(4, row, score_at(1));
            const auto directed = row.directed_price;
            const auto pure = score_at(2);
            if (templates) templates->consume(row, event_gap, residual_distance, pure);
            save(priority_column, row, pure);
            if (candidate.cancel_first) {
                const auto replacement = row.replacement;
                save(execution_column, row, (pure * stock.marketability[replacement]) * stock.execution_speed[replacement]);
            }
            if (std::isfinite(directed) && std::isfinite(pure)) {
                // These multipliers cannot improve on the unweighted score. Equality retains the original tie test.
                const bool refresh = !(pure < winners[5].value);
                const bool retreat_price = !(pure < winners[6].value);
                const bool chase_price = !(pure < winners[7].value);
                if (refresh || retreat_price || chase_price) {
                    const auto magnitude = std::abs(directed);
                    const auto hash = mix_key(std::bit_cast<std::uint64_t>(magnitude));
                    auto& decay = price_decay[hash & (price_decay.size() - 1)];
                    if (decay.magnitude != magnitude) {
                        decay = {magnitude, std::exp(-magnitude / refresh_ticks),
                            1.0 - std::exp(-magnitude / price_ticks)};
                    }
                    if (refresh) save(5, row, pure * decay.refresh);
                    if (retreat_price) save(6, row, pure * (directed < 0.0 ? decay.change : 0.0));
                    if (chase_price) save(7, row, pure * (directed > 0.0 ? decay.change : 0.0));
                }
            }
        }, 0.0, nullptr, {}, fuse_bbo ? bbo_links : nullptr, {}, fuse_template);
        if (templates) templates->finish();
        close_group();
        if (impacts) part.impacts = std::move(impacts->winners);
        return part;
    };
    auto shards = with_prepared_candidate_cursor(stock, options, [&](const CandidateCursor& cursor) {
        return score_cancel_shards(cursor.p, fuse_bbo ? nullptr : idle_slots, worker_limit, "repost_workers",
            [&](auto first, auto last, auto count, auto worker_id) { return score(cursor, first, last, count, worker_id); });
    });
    for (auto& scratch : impact_scratch) scratch = {};
    for (std::size_t i = 0; i < credits.size(); ++i) {
        const auto& group = credits[i];
        const auto owner = integer[StockColumns::cancel_owner][i];
        const auto time = integer[StockColumns::cancel_time][i];
        for (std::size_t factor = 0; factor < group.replacements.size(); ++factor) {
            const auto replacement = group.replacements[factor];
            if (!replacement) continue;
            assign_credit(orders[owner], factor, group.values[factor], time);
            assign_credit(orders[replacement - 1], factor, group.values[factor], time);
        }
    }
    std::vector<CancelCredits>().swap(credits);
    if (fuse_bbo) bbo_links->consumed = true;
    auto& parts = shards.second;
    bool have_orders = false;
    for (auto& local : worker_orders) {
        if (local.empty()) continue;
        if (!have_orders) {
            orders = std::move(local);
            have_orders = true;
            continue;
        }
        for (std::size_t i = 0; i < local.size(); ++i) {
            for (std::size_t j = 0; j < local[i].factors.size(); ++j) {
                const auto& source = local[i].factors[j];
                auto& merged = orders[i].factors[j];
                if (source.value > merged.value || (source.value == merged.value && source.anchor > merged.anchor)) {
                    merged = source;
                }
            }
        }
        std::vector<RepostOrder>().swap(local);
    }
    CandidateCounts counts{};
    for (auto& part : parts) {
        for (std::size_t i = 0; i < counts.size(); ++i) counts[i] += part.counts[i];
        if (chain_links) {
            auto& links = chain_links->winners;
            links.special_positive_gap_edges += part.links.special_positive_gap_edges;
            if (links.rows.empty()) links.rows = std::move(part.links.rows);
            else links.rows.insert(links.rows.end(), part.links.rows.begin(), part.links.rows.end());
        }
        if (retreat) {
            if (retreat->empty()) *retreat = std::move(part.retreats);
            else retreat->insert(retreat->end(), part.retreats.begin(), part.retreats.end());
        }
    }
    if (chain_links) chain_links->winners.counts = counts;
    if (fuse_impact) {
        std::vector<ImpactPart> impact_parts;
        if (impact_inputs) {
            impact_parts.reserve(parts.size());
            for (auto& part : parts) impact_parts.push_back({part.counts, std::move(part.impacts)});
        }
        finish_impact_responses(stock, day, impact_signature, shards.first, impact_parts,
            impact_links->audit, impact_links->scores);
        impact_links->consumed = true;
    }
    OpeningRepostFactors result{counts, static_cast<std::int64_t>(orders.size()), {}};
    std::array<std::int64_t, 3> horizons;
    for (std::size_t i = 0; i < horizons.size(); ++i) {
        const auto span = params[i].wall * std::pow(-std::log(0.01), 1.0 / params[i].power);
        horizons[i] = span > 300.0 ? 300000000001LL : static_cast<std::int64_t>(span * 1000000000.0);
    }
    for (const auto& order : orders) {
        auto& side = result.directions[order.side == Side::buy ? 0 : 1];
        ++side.orders;
        for (std::size_t col = 0; col < order.factors.size(); ++col) {
            const auto& value = order.factors[col];
            const auto horizon = horizons[col < 4 ? 0 : col == 4 ? 1 : 2];
            const bool observed = value.anchor >= start && value.anchor < end && value.anchor <= end - horizon;
            if (scores) scores(order.id, col, observed ? value.value : 0.0, observed);
            if (observed) {
                side.numerator[col] += value.value;
                ++side.observable[col];
            }
        }
    }
    for (auto& side : result.directions) {
        for (std::size_t col = 0; col < side.value.size(); ++col) {
            side.value[col] = result.denominator ? side.numerator[col] / static_cast<double>(result.denominator) : missing;
        }
    }
    if (fuse_template) {
        const auto bytes = signatures.last(signature_bytes);
        template_seed->signature.assign(bytes.begin(), bytes.end());
        template_seed->candidates = options;
        template_seed->stock = prepared;
    }
    return result;
}

#ifdef SZSE344_F40_MATCHING
namespace {
namespace bbo_sweep = algobench::bbo_sweep;

constexpr std::int64_t bbo_lookback_ns = 3'110'000'000;
constexpr std::int64_t bbo_parallel_csr_edges = 262'144;

struct BboQuoteAxis {
    std::vector<std::int64_t> timestamps, ranks;
    bool monotone_sequence = true;
};

class BboQuoteWindows {
public:
    BboQuoteWindows(std::span<const std::uint8_t> bid_changes, std::span<const std::int64_t> quotes,
        std::span<const std::int64_t> submissions, std::span<const std::int64_t> cancels, std::int64_t wall)
        : bid_prefix_(quotes.size() + 1), submitted_(submissions.size()), cancelled_(cancels.size()),
          replacement_(submissions.size()) {
        for (std::size_t event = 0; event < quotes.size(); ++event) {
            bid_prefix_[event + 1] = bid_prefix_[event] + bid_changes[event];
        }
        const auto fill = [&](auto actions, std::int64_t lookback, auto& output) {
            bbo_sweep::linear_windows_v1(quotes, actions, lookback, [&](auto rank, auto window) {
                output[rank] = window;
            });
        };
        fill(submissions, bbo_lookback_ns, submitted_);
        fill(cancels, bbo_lookback_ns, cancelled_);
        fill(submissions, wall + bbo_lookback_ns, replacement_);
    }

    bbo_sweep::QuoteWindow action(bool quote_side, bool cancel, std::size_t rank) const {
        return on_side(quote_side, (cancel ? cancelled_ : submitted_)[rank]);
    }
    bbo_sweep::QuoteWindow replacement(bool quote_side, std::size_t rank) const {
        return on_side(quote_side, replacement_[rank]);
    }
    std::size_t retained() const {
        return bid_prefix_.capacity() * sizeof(std::int32_t)
            + (submitted_.capacity() + cancelled_.capacity() + replacement_.capacity()) * sizeof(bbo_sweep::QuoteWindow);
    }

private:
    bbo_sweep::QuoteWindow on_side(bool bid, bbo_sweep::QuoteWindow window) const {
        const auto first_bid = static_cast<std::size_t>(bid_prefix_[window.first]);
        const auto last_bid = static_cast<std::size_t>(bid_prefix_[window.last]);
        if (bid) return {first_bid, last_bid};
        return {window.first - first_bid, window.last - last_bid};
    }

    std::vector<std::int32_t> bid_prefix_;
    std::vector<bbo_sweep::QuoteWindow> submitted_, cancelled_, replacement_;
};

bool eligible_bbo_quote(const BboSpec& spec, std::int64_t event, std::int64_t old, std::int64_t action_seq, bool buy) {
    const auto shock = spec.sequences[event];
    return (buy ? spec.old_price[old] < spec.ask[event] : spec.old_price[old] > spec.bid[event])
        && spec.submit_sequences[old] < shock && shock < action_seq
        && (!std::isfinite(spec.terminal_sequences[old]) || shock <= spec.terminal_sequences[old]);
}

struct BboActionRange {
    std::int64_t first_time = INT64_MAX, last_time = INT64_MIN;
    std::int64_t first_sequence = INT64_MAX, last_sequence = INT64_MIN;
    double lowest_ask = std::numeric_limits<double>::infinity();
    double highest_bid = -std::numeric_limits<double>::infinity();
};

std::optional<std::span<const std::int64_t>> covered_bbo_quote_slice(const BboSpec& spec, const BboQuoteAxis& axis,
        const BboActionRange& range, std::size_t first, std::size_t last, std::int64_t old, std::int64_t sequence,
        bool buy) {
    if (!axis.monotone_sequence || range.first_time > axis.timestamps[first] || range.last_time < axis.timestamps[last - 1]
        || !(buy ? spec.old_price[old] < range.lowest_ask : spec.old_price[old] > range.highest_bid)) {
        return std::nullopt;
    }
    const auto quotes = std::span(axis.ranks).subspan(first, last - first);
    const auto seq = [&](auto event) { return spec.sequences[event]; };
    const auto opened = spec.submit_sequences[old];
    const auto closed = spec.terminal_sequences[old];
    auto begin = quotes.begin();
    auto end = quotes.end();
    if (!(opened < seq(*begin))) {
        begin = std::upper_bound(begin, end, opened, [&](double value, auto event) { return value < seq(event); });
    }
    if (begin != end && seq(*(end - 1)) >= sequence) {
        end = std::lower_bound(begin, end, sequence, [&](auto event, auto value) { return seq(event) < value; });
    }
    if (begin != end && std::isfinite(closed) && seq(*(end - 1)) > closed) {
        end = std::upper_bound(begin, end, closed, [&](double value, auto event) { return value < seq(event); });
    }
    return quotes.subspan(begin - quotes.begin(), end - begin);
}

std::vector<BboActionRange> bbo_action_ranges(const BboSpec& quotes, std::span<const std::int64_t> submissions) {
    std::vector<BboActionRange> ranges(submissions.size());
    const auto count = static_cast<std::size_t>(quotes.events);
    const auto timestamps = std::span(quotes.timestamps, count);
    const auto sequences = std::span(quotes.sequences, count);
    bbo_sweep::WindowExtremum first_sequence(sequences, std::less<>{});
    bbo_sweep::WindowExtremum last_sequence(sequences, std::greater<>{});
    bbo_sweep::WindowExtremum lowest_ask(std::span(quotes.ask, count), std::less<>{});
    bbo_sweep::WindowExtremum highest_bid(std::span(quotes.bid, count), std::greater<>{});
    bbo_sweep::linear_windows_v1(timestamps, submissions, bbo_lookback_ns, [&](auto rank, auto window) {
        if (window.first == window.last) return;
        ranges[rank] = {timestamps[window.first], timestamps[window.last - 1],
            first_sequence.advance(window), last_sequence.advance(window),
            lowest_ask.advance(window), highest_bid.advance(window)};
    });
    return ranges;
}

struct BboActionCandidate {
    std::int64_t old = -1;
    std::array<double, 2> amplitude{};
    unsigned quote_sides = 0;

    unsigned covered_amplitudes(const BboActionCandidate& other, const BboSpec& spec,
                const std::int64_t* ids, std::int64_t time, double sequence, bool buy,
                const BboActionRange* quotes) const {
        if (old < 0 || (quote_sides & other.quote_sides) != other.quote_sides) return 0;
        const bool earlier = ids[old] <= ids[other.old];
        const auto covers = [&](std::size_t kind) {
            if (earlier) return amplitude[kind] >= other.amplitude[kind];
            // A gap of eight unit roundoffs survives both product roundings.
            // The penalty excludes subnormal products and quote weights are finite.
            return spec.penalty >= std::numeric_limits<double>::min()
                && amplitude[kind] - other.amplitude[kind] > amplitude[kind] * 0x1p-50;
        };
        const auto covered = static_cast<unsigned>(covers(0)) | (static_cast<unsigned>(covers(1)) << 1);
        if (!covered) return 0;
        const auto last = spec.terminal_sequences[old], other_last = spec.terminal_sequences[other.old];
        const bool same_or_wider_window =
            (spec.submit_timestamps[old] <= spec.submit_timestamps[other.old]
                || (quotes && spec.submit_timestamps[old] < quotes->first_time))
            && (spec.submit_sequences[old] <= spec.submit_sequences[other.old]
                || (quotes && spec.submit_sequences[old] < quotes->first_sequence))
            && (spec.terminal_timestamps[old] >= std::min(time, spec.terminal_timestamps[other.old])
                || (quotes && spec.terminal_timestamps[old] >= quotes->last_time))
            && (!std::isfinite(last) || last >= (std::isfinite(other_last) ? std::min(sequence, other_last) : sequence)
                || (quotes && last >= quotes->last_sequence))
            && (buy ? (spec.old_price[old] <= spec.old_price[other.old] || (quotes && spec.old_price[old] < quotes->lowest_ask))
                    : (spec.old_price[old] >= spec.old_price[other.old] || (quotes && spec.old_price[old] > quotes->highest_bid)));
        return same_or_wider_window ? covered : 0;
    }
};

std::vector<std::int64_t> earliest_bbo_quotes(const BboSpec& spec, const StockColumns& stock,
    std::int64_t candidate_wall_ns, const std::array<BboQuoteAxis, 2>& axes) {
    const auto& owner = stock.integer[StockColumns::cancel_owner];
    const auto& time = stock.integer[StockColumns::cancel_time];
    const auto& sequence = stock.integer[StockColumns::cancel_seq];
    std::vector<std::int64_t> earliest(owner.size(), INT64_MAX);
    for (std::size_t cancel = 0; cancel < owner.size(); ++cancel) {
        const auto old = owner[cancel];
        if (!spec.is_limit[old] || !(spec.old_price[old] > 0.0)) continue;
        const bool buy = stock.side[old] == static_cast<int>(Side::buy);
        const auto& axis = axes[buy == spec.own];
        // 动作不晚于撤单，最早可提前到候选时间窗的左端。
        const auto span = candidate_wall_ns + bbo_lookback_ns;
        const auto lower = time[cancel] < INT64_MIN + span ? INT64_MIN : time[cancel] - span;
        const auto begin = std::max(std::lower_bound(axis.timestamps.begin(), axis.timestamps.end(), lower),
            std::upper_bound(axis.timestamps.begin(), axis.timestamps.end(), spec.submit_timestamps[old]));
        const auto end = std::min(time[cancel], spec.terminal_timestamps[old]);
        for (auto at = begin; at != axis.timestamps.end() && *at <= end; ++at) {
            if (eligible_bbo_quote(spec, axis.ranks[at - axis.timestamps.begin()], old, sequence[cancel], buy)) {
                earliest[cancel] = *at;
                break;
            }
        }
    }
    return earliest;
}

class OpeningBboWindow {
    struct QuoteBlock {
        bbo_sweep::AmplitudeBounds bounds;
        std::size_t begin, end, tile;
        std::uint32_t retreat_mask = 0;
    };

public:
    static constexpr std::int64_t cached_actions = 4096, default_cached_actions = 1024, maximum_quotes = 4096;
    static std::int64_t workspace(std::int64_t quotes, std::int64_t action_slots) {
        const auto action_bytes = action_slots > 0
            ? action_slots * (std::min(quotes, maximum_quotes) * static_cast<std::int64_t>(sizeof(double)) + 64) : 0;
        return action_bytes + 48 * quotes;
    }
    static std::int64_t workspace(std::int64_t quotes, bool cache_actions) {
        return workspace(quotes, cache_actions ? default_cached_actions : 0);
    }
    static std::int64_t choose_action_cache(std::int64_t quotes, std::int64_t worker_count,
            std::int64_t factor_count, std::int64_t budget) {
        if (worker_count <= 0 || factor_count <= 0 || budget <= 0) return 0;
        for (const std::int64_t slots : {std::int64_t{4096}, std::int64_t{2048}, std::int64_t{1024},
                std::int64_t{512}, std::int64_t{256}}) {
            if (worker_count * factor_count * workspace(quotes, slots) <= budget) return slots;
        }
        return 0;
    }
    OpeningBboWindow(const std::array<BboQuoteAxis, 2>& axes, std::span<const std::int32_t> quote_positions,
        std::int64_t action_slots)
        : axes_(axes), quote_positions_(quote_positions),
          actions_(action_slots > 0 ? static_cast<std::size_t>(action_slots) : 0) {}
    OpeningBboWindow(const std::array<BboQuoteAxis, 2>& axes, std::span<const std::int32_t> quote_positions,
        bool cache_actions)
        : OpeningBboWindow(axes, quote_positions, cache_actions ? default_cached_actions : 0) {}

    void reset_active() { old_ = -1; }
    void reset_action_cache(std::int64_t slots) {
        reset_active();
        std::vector<ActionWeights>().swap(actions_);
        actions_.resize(slots);
    }
    std::int64_t action_hits() const { return action_hits_; }

    static double decay_argument(const BboSpec& p, std::int64_t time, std::int64_t sequence, std::int64_t event) {
        return opening_cpp::OpeningBboWindow::decay_argument(time - p.timestamps[event],
            sequence - p.sequences[event] - 1, p.wall, p.event_scale, p.power, weighted);
    }

    template<class LowerBound, class Emit>
    void consume(const BboSpec& p, const PairResponseInput& row, std::int64_t old, std::int64_t ts,
        std::int64_t seq, bool buy, const std::array<double, 2>& amplitude, const BboActionRange* range,
        const bbo_sweep::QuoteWindow* quote_window, bool use_bounds, const LowerBound& lower_bound, const Emit& emit) {
        const bool repeated = std::tie(old, ts, seq) == std::tie(old_, time_, sequence_);
        // Strength and decay are both at most one on an eligible quote. A
        // proof over the full time slice also covers every eligible subset.
        if (!repeated && use_bounds && quote_window
                && opening_cpp::OpeningBboWindow::covered(*quote_window, amplitude, lower_bound)) {
            return;
        }
        if (!repeated) prepare(p, old, ts, seq, buy, range, quote_window);
        const auto kind_at = [&](std::size_t position) {
            return (buy ? 1 : -1) * p.delta[events_[position]] > 0.0 ? 0 : 1;
        };
        const auto visit = [&](std::size_t i, std::size_t kind) {
            const auto event = events_[i];
            const auto value = weights_[i] * amplitude[kind];
            if (value > p.penalty) emit(event, row, value, ts, seq);
        };
        if ((!repeated && !use_bounds) || events_.size() < bbo_sweep::tile_width) {
            for (std::size_t i = 0; i < events_.size(); ++i) visit(i, kind_at(i));
            return;
        }
        if (blocks_.empty()) {
            for (std::size_t i = 0; i < events_.size(); ++i) {
                const auto quote_position = static_cast<std::size_t>(quote_positions_[events_[i]]);
                const auto tile = quote_position / bbo_sweep::tile_width;
                if (blocks_.empty() || blocks_.back().tile != tile) blocks_.push_back({{}, i, i, tile});
                const auto kind = kind_at(i);
                auto& block = blocks_.back();
                block.end = i + 1;
                block.retreat_mask |= static_cast<std::uint32_t>(kind) << (i - block.begin);
                block.bounds.add(quote_position % bbo_sweep::tile_width, kind, weights_[i]);
            }
        }
        const auto passes = [&](const QuoteBlock& block) {
            const auto& bounds = block.bounds;
            const auto chase = opening_cpp::OpeningBboWindow::upper_bound(bounds, amplitude, 0);
            const auto retreat = opening_cpp::OpeningBboWindow::upper_bound(bounds, amplitude, 1);
            const auto* existing = use_bounds ? lower_bound(block.tile) : nullptr;
            return (!(chase <= p.penalty) && !(existing && existing->defeats(bounds.positions[0], chase)))
                || (!(retreat <= p.penalty) && !(existing && existing->defeats(bounds.positions[1], retreat)));
        };
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
        if (__builtin_cpu_supports("avx512f")) {
            consume_blocks_avx512(amplitude, p.penalty, passes, [&](std::size_t i, double value) {
                emit(events_[i], row, value, ts, seq);
            });
            return;
        }
#endif
        for (const auto& block : blocks_) {
            if (!passes(block)) continue;
            for (auto i = block.begin; i < block.end; ++i) visit(i, (block.retreat_mask >> (i - block.begin)) & 1U);
        }
    }

private:
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
    template<class Passes, class Emit>
    __attribute__((target("avx512f")))
    void consume_blocks_avx512(const std::array<double, 2>& amplitude, double penalty, const Passes& passes,
        const Emit& emit) const {
        const auto chase = _mm512_set1_pd(amplitude[0]);
        const auto retreat = _mm512_set1_pd(amplitude[1]);
        const auto threshold = _mm512_set1_pd(penalty);
        for (const auto& data : blocks_) {
            if (!passes(data)) continue;
            const auto [begin, end] = std::pair(data.begin, data.end);
            auto i = begin;
            for (; i + 8 <= end; i += 8) {
                const auto kinds = static_cast<__mmask8>(data.retreat_mask >> (i - begin));
                const auto scales = _mm512_mask_blend_pd(kinds, chase, retreat);
                const auto values = _mm512_mul_pd(_mm512_loadu_pd(weights_.data() + i), scales);
                auto selected = static_cast<unsigned>(_mm512_cmp_pd_mask(values, threshold, _CMP_GT_OQ));
                if (!selected) continue;
                alignas(64) double products[8];
                _mm512_store_pd(products, values);
                while (selected) {
                    const auto lane = std::countr_zero(selected);
                    emit(i + lane, products[lane]);
                    selected &= selected - 1;
                }
            }
            for (; i < end; ++i) {
                const auto kind = (data.retreat_mask >> (i - begin)) & 1U;
                const auto value = weights_[i] * amplitude[kind];
                if (value > penalty) emit(i, value);
            }
        }
    }
#endif

    struct ActionWeights {
        std::int64_t time = INT64_MIN, sequence = INT64_MIN, first = -1;
        bool quote_side = false, prepared = false;
        std::vector<double> values;
    };

    const ActionWeights* cached_action(const BboSpec& p, std::int64_t ts, std::int64_t seq, bool quote_side,
        bbo_sweep::QuoteWindow window) {
        if (actions_.empty()) return nullptr;
        const auto key = mix_key(static_cast<std::uint64_t>(ts)) ^ mix_key(static_cast<std::uint64_t>(seq))
            ^ (quote_side ? 0x9e3779b97f4a7c15ULL : 0);
        auto& action = actions_[key & (actions_.size() - 1)];
        if (action.time != ts || action.sequence != seq || action.quote_side != quote_side) {
            action.time = ts;
            action.sequence = seq;
            action.quote_side = quote_side;
            action.prepared = false;
            action.values.clear();
            return nullptr;
        }
        if (!action.prepared) {
            action.prepared = true;
            const auto& axis = axes_[quote_side];
            const auto [first, last] = window;
            if (last == first || last - first > maximum_quotes) return nullptr;
            action.first = first;
            if (action.values.capacity() < static_cast<std::size_t>(last - first)) {
                std::vector<double>(last - first).swap(action.values);
            } else {
                action.values.resize(last - first);
            }
            for (auto position = first; position < last; ++position) {
                const auto event = axis.ranks[position];
                action.values[position - first] = p.sequences[event] < seq ? decay_argument(p, ts, seq, event) : 0.0;
            }
            opening_math::phase_exp(action.values);
            for (auto position = first; position < last; ++position) {
                action.values[position - first] = p.strength[axis.ranks[position]] * action.values[position - first];
            }
        }
        if (action.values.empty()) return nullptr;
        ++action_hits_;
        return &action;
    }

    void prepare(const BboSpec& p, std::int64_t old, std::int64_t ts, std::int64_t seq, bool buy,
        const BboActionRange* range, const bbo_sweep::QuoteWindow* quote_window) {
        event_buffer_.clear();
        weight_buffer_.clear();
        blocks_.clear();
        old_ = old;
        time_ = ts;
        sequence_ = seq;
        const bool quote_side = buy == p.own;
        const auto& axis = axes_[quote_side];
        const auto bounds = [&] {
            if (quote_window) return *quote_window;
            const auto begin = axis.timestamps.begin(), end = axis.timestamps.end();
            const auto first = std::lower_bound(begin, end, bbo_sweep::window_start(ts, bbo_lookback_ns));
            const auto last = std::upper_bound(first, end, ts);
            return bbo_sweep::QuoteWindow{static_cast<std::size_t>(first - begin), static_cast<std::size_t>(last - begin)};
        }();
        const auto [first, last] = opening_cpp::OpeningBboWindow::clip_times(axis.timestamps, bounds,
            p.submit_timestamps[old], p.terminal_timestamps[old]);
        if (last - first > static_cast<std::uint64_t>(p.cache_budget / 32)) {
            throw std::length_error("opening BBO action window exceeds the recorded byte budget");
        }
        const auto cached = last > first ? cached_action(p, ts, seq, quote_side, bounds) : nullptr;
        if (cached && range && last - first >= 32) {
            if (const auto quotes = covered_bbo_quote_slice(p, axis, *range, first, last, old, seq, buy)) {
                // The cached weights and certified quote slice have the same ordering and stay valid until prepare.
                events_ = *quotes;
                weights_ = std::span(cached->values).subspan(events_.data() - axis.ranks.data() - cached->first,
                    events_.size());
                return;
            }
        }
        for (auto position = first; position < last; ++position) {
            const auto event = axis.ranks[position];
            if (!eligible_bbo_quote(p, event, old, seq, buy)) continue;
            event_buffer_.push_back(event);
            weight_buffer_.push_back(cached ? cached->values[position - cached->first] : decay_argument(p, ts, seq, event));
        }
        if (!cached) {
            opening_math::phase_exp(weight_buffer_);
            for (std::size_t i = 0; i < event_buffer_.size(); ++i) {
                weight_buffer_[i] = p.strength[event_buffer_[i]] * weight_buffer_[i];
            }
        }
        events_ = event_buffer_;
        weights_ = weight_buffer_;
    }

    std::int64_t old_ = -1, time_ = 0, sequence_ = 0;
    std::int64_t action_hits_ = 0;
    std::span<const std::int64_t> events_;
    std::span<const double> weights_;
    std::vector<std::int64_t> event_buffer_;
    std::vector<QuoteBlock> blocks_;
    const std::array<BboQuoteAxis, 2>& axes_;
    std::span<const std::int32_t> quote_positions_;
    std::vector<double> weight_buffer_;
    std::vector<ActionWeights> actions_;
};

using opening_cpp::OpeningBboGraphBudget;
using opening_cpp::SharedByteBudget;

class OpeningBboEdges {
    struct Record {
        double score;
        std::int32_t event, cancel, replacement;
    };
    struct Directory {
        std::int64_t slot = 0, tile = 0;
        std::int32_t first_quote = 0;
        bool occupied = false;
    };
    struct Tile {
        double lower = std::numeric_limits<double>::infinity();
        std::uint32_t occupied = 0;
        bool dirty = false;

        void insert(std::size_t lane, double score) {
            bbo_sweep::IncumbentTile bound{lower, occupied};
            bound.insert(lane, score);
            lower = bound.lower;
            occupied = bound.occupied;
        }
        bool defeats(std::uint32_t positions, double upper) const {
            return bbo_sweep::IncumbentTile{lower, occupied}.defeats(positions, upper);
        }
    };
    static_assert(sizeof(Tile) == sizeof(bbo_sweep::IncumbentTile));
    static constexpr std::int64_t block_size = 4096;

public:
    OpeningBboEdges(const CandidateStock& stock, std::int64_t limit)
        : stock_(stock), limit_(limit), rank_mask_(std::bit_ceil(static_cast<std::uint32_t>(
              std::min<std::int64_t>(limit, INT32_MAX)) + 1) - 1) {
        if (stock_.orders > INT32_MAX || stock_.cancels > INT32_MAX) {
            throw std::length_error("opening BBO axes exceed native ranks");
        }
    }

    std::int64_t retained() const {
        return slots_.capacity() * sizeof(std::uint32_t) + blocks_.capacity() * sizeof(void*)
            + blocks_.size() * block_size * sizeof(Record) + direct_.capacity() * sizeof(std::uint32_t)
            + directory_.capacity() * sizeof(Directory) + bounds_.capacity() * sizeof(Tile);
    }

    std::int64_t index_replacement_windows(const std::array<BboQuoteAxis, 2>& axes, std::span<const std::int32_t> quote_positions,
        const BboSpec& spec, const Side* partition, std::int64_t wall, std::int64_t budget,
        const BboQuoteWindows* windows, std::span<const std::int32_t> axis_rank,
        std::int64_t axis_begin, std::int64_t axis_end, SharedByteBudget* shared_budget = nullptr) {
        const auto axis_bytes = (axis_end - axis_begin + 1) * static_cast<std::int64_t>(sizeof(Directory));
        if (axis_bytes >= budget) return 0;
        auto available = budget - axis_bytes;
        std::vector<Directory> directory(axis_end - axis_begin + 1);
        const auto span = wall + bbo_lookback_ns;
        const auto* times = stock_.integer[StockColumns::submit_time];
        for (auto pos = axis_begin; pos < axis_end; ++pos) {
            const auto order = axis_rank.empty() ? pos : stock_.integer[StockColumns::axis][pos];
            auto& current = directory[pos - axis_begin];
            auto& next = directory[pos - axis_begin + 1];
            next = current;
            if (partition && stock_.side[order] != static_cast<std::int8_t>(*partition)) continue;
            const bool quote_side = (stock_.side[order] == 1) == spec.own;
            const auto window = [&] {
                if (windows) return windows->replacement(quote_side, order);
                const auto& quotes = axes[quote_side].timestamps;
                const auto stamp = times[order];
                const auto begin = std::lower_bound(quotes.begin(), quotes.end(), bbo_sweep::window_start(stamp, span));
                const auto end = std::upper_bound(begin, quotes.end(), stamp);
                return bbo_sweep::QuoteWindow{static_cast<std::size_t>(begin - quotes.begin()),
                    static_cast<std::size_t>(end - quotes.begin())};
            }();
            const auto size = window.last - window.first;
            if (!size) continue;
            const auto tiles = size >= bbo_sweep::tile_width
                ? (window.last - 1) / bbo_sweep::tile_width + 1 - window.first / bbo_sweep::tile_width : 0;
            const auto slot_bytes = size * sizeof(std::uint32_t);
            if (slot_bytes > static_cast<std::uint64_t>(available)) continue;
            current.first_quote = static_cast<std::int32_t>(window.first);
            next.slot += size;
            available -= slot_bytes;
            const auto tile_bytes = tiles * sizeof(Tile);
            if (tile_bytes <= static_cast<std::uint64_t>(available)) {
                next.tile += tiles;
                available -= tile_bytes;
            }
        }
        if (!directory.back().slot) return 0;
        const auto needed = static_cast<std::int64_t>(directory.back().slot * sizeof(std::uint32_t)
            + directory.back().tile * sizeof(Tile) + directory.capacity() * sizeof(Directory));
        if (shared_budget && !shared_budget->try_reserve(needed)) return 0;
        direct_.resize(directory.back().slot);
        bounds_.resize(directory.back().tile);
        directory_ = std::move(directory);
        quote_positions_ = quote_positions;
        axis_rank_ = axis_rank;
        axis_begin_ = axis_begin;
        return needed;
    }

    std::size_t direct_slots() const { return direct_.size(); }

    bool has_incumbents(std::int64_t replacement) const {
        return !directory_.empty() && directory_[directory_rank(replacement)].occupied;
    }

    const Tile* lower_bound(std::int64_t replacement, std::size_t tile) {
        const auto rank = directory_rank(replacement);
        const auto& first = directory_[rank];
        const auto index = first.tile + tile - first.first_quote / bbo_sweep::tile_width;
        if (index < static_cast<std::size_t>(first.tile) || index >= static_cast<std::size_t>(directory_[rank + 1].tile)) {
            return nullptr;
        }
        auto& bound = bounds_[index];
        if (bound.dirty) {
            // Refresh once after the previous action's updates. A dirty tile has
            // all 32 slots occupied, so the entire range belongs to this order.
            const auto slot = first.slot + tile * bbo_sweep::tile_width - first.first_quote;
            auto lower = std::numeric_limits<double>::infinity();
            for (std::size_t lane = 0; lane < bbo_sweep::tile_width; ++lane) {
                lower = std::min(lower, record((direct_[slot + lane] & rank_mask_) - 1).score);
            }
            bound.lower = lower;
            bound.dirty = false;
        }
        return &bound;
    }

    struct NoopReclaim {
        void operator()(std::int64_t) const noexcept {}
    };

    template<class Admit, class Reclaim = NoopReclaim>
    void insert(std::int64_t event, const PairResponseInput& row, double score, std::int64_t ts, std::int64_t seq,
                const Admit& admit, const Reclaim& reclaim = {}) {
        const auto replacement = static_cast<std::int32_t>(row.replacement);
        const auto cancel = static_cast<std::int32_t>(row.cancel);
        const auto event_rank = static_cast<std::int32_t>(event);
        const auto rank = directory_rank(replacement);
        const bool direct = !directory_.empty() && directory_[rank].slot != directory_[rank + 1].slot;
        const auto hash = direct ? 0 : bbo_edge_hash(event_rank, 0, replacement);
        auto index = direct ? direct_slot(event_rank, rank) : find_slot(hash, event_rank, replacement);
        auto& slots = direct ? direct_ : slots_;
        const auto stored = slots[index];
        const Record edge{score, event_rank, cancel, replacement};
        if (stored) {
            auto& previous = record((stored & rank_mask_) - 1);
            // 遍历顺序即原插入序。同分且动作键相同的边保留第一次。
            if (score > previous.score || (score == previous.score
                    && std::tuple(ts, seq, old_id(edge)) < action(previous))) {
                const auto old_score = previous.score;
                previous = edge;
                if (score > old_score && direct && directory_[rank].tile != directory_[rank + 1].tile) {
                    const auto& entry = directory_[rank];
                    const auto tile = entry.tile + quote_positions_[event_rank] / bbo_sweep::tile_width
                        - entry.first_quote / bbo_sweep::tile_width;
                    auto& bound = bounds_[tile];
                    bound.dirty |= old_score == bound.lower && bound.occupied == UINT32_MAX;
                }
            }
            return;
        }
        if (!direct && (hashed_count_ + 1) * 2 >= static_cast<std::int64_t>(slots_.size())) {
            const auto old_bytes = static_cast<std::int64_t>(slots_.capacity() * sizeof(std::uint32_t));
            const auto new_bytes = static_cast<std::int64_t>(slots_.size() * 2 * sizeof(std::uint32_t));
            admit(new_bytes);
            try {
                std::vector<std::uint32_t> next(slots_.size() * 2);
                for (auto previous : slots_) {
                    if (!previous) continue;
                    const auto i = (previous & rank_mask_) - 1;
                    const auto& existing = record(i);
                    const auto key = bbo_edge_hash(existing.event, 0, existing.replacement);
                    next[empty_slot(key, next)] = slot_value(key, i);
                }
                slots_.swap(next);
            } catch (...) {
                reclaim(new_bytes);
                throw;
            }
            reclaim(old_bytes);
            index = empty_slot(hash, slots_);
        }
        append(event_rank, cancel, replacement, score, admit, reclaim);
        slots[index] = slot_value(hash, static_cast<std::uint32_t>(count - 1));
        hashed_count_ += !direct;
        if (direct && directory_[rank].tile != directory_[rank + 1].tile) {
            auto& entry = directory_[rank];
            const auto position = quote_positions_[event_rank];
            const auto tile = entry.tile + position / bbo_sweep::tile_width - entry.first_quote / bbo_sweep::tile_width;
            bounds_[tile].insert(position % bbo_sweep::tile_width, score);
            entry.occupied = true;
        }
    }

    template<class Admit, class Reclaim>
    void append(std::int32_t event, std::int32_t cancel, std::int32_t replacement, double score,
        const Admit& admit, const Reclaim& reclaim) {
        if (count == limit_ || count == INT32_MAX) {
            throw OpeningBboGraphBudget("opening BBO graph exceeds native edge ranks or workspace");
        }
        if (count % block_size == 0) {
            if (blocks_.size() == blocks_.capacity()) {
                const auto old_bytes = static_cast<std::int64_t>(blocks_.capacity() * sizeof(void*));
                const auto capacity = std::max<std::size_t>(8, blocks_.size() * 2);
                const auto new_bytes = static_cast<std::int64_t>(capacity * sizeof(void*));
                admit(new_bytes);
                try {
                    blocks_.reserve(capacity);
                } catch (...) {
                    reclaim(new_bytes);
                    throw;
                }
                reclaim(old_bytes);
            }
            const auto block_bytes = static_cast<std::int64_t>(block_size * sizeof(Record));
            admit(block_bytes);
            try {
                blocks_.push_back(std::make_unique_for_overwrite<Record[]>(block_size));
            } catch (...) {
                reclaim(block_bytes);
                throw;
            }
        }
        record(count++) = {score, event, cancel, replacement};
    }

    void finish() {
        std::vector<std::uint32_t>().swap(slots_);
        std::vector<std::uint32_t>().swap(direct_);
        std::vector<Directory>().swap(directory_);
        std::vector<Tile>().swap(bounds_);
    }

    void append_disjoint(OpeningBboEdges& other) {
        if (other.count > INT32_MAX - count) throw OpeningBboGraphBudget("combined BBO graph exceeds edge ranks");
        for (std::int64_t row = 0; row < other.count;) {
            auto& source = other.blocks_[row / block_size];
            auto remaining = std::min(other.count - row, block_size);
            if (count % block_size == 0) {
                blocks_.push_back(std::move(source));
                count += remaining;
                row += remaining;
                continue;
            }
            const auto fill = std::min(remaining, block_size - count % block_size);
            std::copy_n(source.get(), fill, &record(count));
            count += fill;
            row += fill;
            remaining -= fill;
            if (remaining) {
                // The source block is no longer used by the shard. Reuse it as
                // the next partial destination block after moving its tail down.
                static_assert(std::is_trivially_copyable_v<Record>);
                std::memmove(source.get(), source.get() + fill, remaining * sizeof(Record));
                blocks_.push_back(std::move(source));
                count += remaining;
                row += remaining;
            }
            source.reset();
        }
        other.count = 0;
    }

    double score(std::int64_t row) const { return record(row).score; }
    std::int64_t replacement_position(std::int64_t row) const { return record(row).replacement; }
    std::int64_t event_position(std::int64_t row) const { return record(row).event; }
    std::int64_t cancel_position(std::int64_t row) const { return record(row).cancel; }
    std::int64_t count = 0;

private:
    const Record& record(std::int64_t row) const { return blocks_[row / block_size][row % block_size]; }
    Record& record(std::int64_t row) { return blocks_[row / block_size][row % block_size]; }
    std::int64_t old_id(const Record& edge) const {
        return stock_.integer[StockColumns::order_id][stock_.integer[StockColumns::cancel_owner][edge.cancel]];
    }
    std::tuple<std::int64_t, std::int64_t, std::int64_t> action(const Record& edge) const {
        return std::tuple(
            std::min(stock_.integer[StockColumns::cancel_time][edge.cancel], stock_.integer[StockColumns::submit_time][edge.replacement]),
            std::min(stock_.integer[StockColumns::cancel_seq][edge.cancel], stock_.integer[StockColumns::submit_seq][edge.replacement]),
            old_id(edge));
    }
    std::uint32_t slot_value(std::uint32_t hash, std::uint32_t rank) const {
        return (hash & ~rank_mask_) | (rank + 1);
    }
    std::int64_t directory_rank(std::int64_t replacement) const {
        return axis_rank_.empty() ? replacement : axis_rank_[replacement] - axis_begin_;
    }
    std::size_t direct_slot(std::int32_t event, std::int64_t rank) const {
        const auto& entry = directory_[rank];
        const auto offset = quote_positions_[event] - entry.first_quote;
        if (offset < 0 || offset >= directory_[rank + 1].slot - entry.slot) {
            throw std::logic_error("BBO quote is outside the replacement's time window");
        }
        return entry.slot + offset;
    }
    static std::size_t empty_slot(std::uint32_t hash, std::span<const std::uint32_t> slots) {
        const auto mask = slots.size() - 1;
        std::size_t index = hash & mask;
        while (slots[index]) index = (index + 1) & mask;
        return index;
    }
    std::size_t find_slot(std::uint32_t hash, std::int32_t event, std::int32_t replacement) const {
        const auto mask = slots_.size() - 1;
        std::size_t index = hash & mask;
        for (auto slot = slots_[index]; slot; slot = slots_[index]) {
            if (((slot ^ hash) & ~rank_mask_) == 0) {
                const auto& edge = record((slot & rank_mask_) - 1);
                if (edge.event == event && edge.replacement == replacement) break;
            }
            index = (index + 1) & mask;
        }
        return index;
    }

    const CandidateStock& stock_;
    std::int64_t limit_;
    const std::uint32_t rank_mask_;
    std::int64_t hashed_count_ = 0;
    std::vector<std::uint32_t> slots_ = std::vector<std::uint32_t>(128);
    std::vector<std::uint32_t> direct_;
    std::vector<Directory> directory_;
    std::vector<Tile> bounds_;
    std::span<const std::int32_t> quote_positions_;
    std::span<const std::int32_t> axis_rank_;
    std::int64_t axis_begin_ = 0;
    std::vector<std::unique_ptr<Record[]>> blocks_;
};

struct BboReplacementStats {
    std::int64_t candidates = 0, pruned = 0;
};

class BboCancelQuoteCache {
public:
    struct Weights {
        std::vector<double> values;
        std::vector<std::uint32_t> retreat;
        std::vector<std::array<double, 2>> maximum;
        std::array<double, 2> max_all{};
    };

    BboCancelQuoteCache(std::int64_t cancels, std::int64_t bytes, SharedByteBudget& shared)
        : entries_(std::make_unique<Entry[]>(2 * cancels)), budget_(bytes), shared_(shared) {}

    ~BboCancelQuoteCache() {
        entries_.reset();
        shared_.release(reserved_.load(std::memory_order_relaxed));
    }

    static std::int64_t directory_bytes(std::int64_t cancels) { return 2 * cancels * sizeof(Entry); }

    const Weights* get(const BboSpec& spec, const BboQuoteAxis& axis, bbo_sweep::QuoteWindow window,
        const bbo_sweep::ReplacementActionKey& action, std::int64_t old, bool buy, std::size_t factor) {
        auto& entry = entries_[2 * action.cancel + factor];
        std::call_once(entry.once, [&] {
            const auto width = window.last - window.first;
            const auto tiles = (width + bbo_sweep::tile_width - 1) / bbo_sweep::tile_width;
            const auto bytes = static_cast<std::int64_t>(width * sizeof(double)
                + tiles * (sizeof(std::uint32_t) + sizeof(std::array<double, 2>)));
            if (!budget_.try_reserve(bytes)) return;
            if (!shared_.try_reserve(bytes)) {
                budget_.release(bytes);
                return;
            }
            try {
                auto& data = entry.data;
                data.values.resize(width);
                data.retreat.assign(tiles, 0);
                data.maximum.assign(tiles, {});
                for (std::size_t i = 0; i < width; ++i) {
                    const auto event = axis.ranks[window.first + i];
                    if (eligible_bbo_quote(spec, event, old, action.sequence, buy)) {
                        data.values[i] = OpeningBboWindow::decay_argument(spec, action.time, action.sequence, event);
                    }
                }
                opening_math::phase_exp(data.values);
                for (std::size_t i = 0; i < width; ++i) {
                    const auto event = axis.ranks[window.first + i];
                    const auto kind = (buy ? 1 : -1) * spec.delta[event] > 0.0 ? 0U : 1U;
                    const auto tile = i / bbo_sweep::tile_width;
                    auto& weight = data.values[i];
                    weight = eligible_bbo_quote(spec, event, old, action.sequence, buy) ? spec.strength[event] * weight : 0.0;
                    data.retreat[tile] |= kind << (i % bbo_sweep::tile_width);
                    data.maximum[tile][kind] = std::max(data.maximum[tile][kind], weight);
                    data.max_all[kind] = std::max(data.max_all[kind], weight);
                }
            } catch (...) {
                entry.data = {};
                shared_.release(bytes);
                budget_.release(bytes);
                throw;
            }
            reserved_.fetch_add(bytes, std::memory_order_relaxed);
        });
        return entry.data.values.empty() ? nullptr : &entry.data;
    }

private:
    struct Entry {
        std::once_flag once;
        Weights data;
    };

    std::unique_ptr<Entry[]> entries_;
    SharedByteBudget budget_;
    SharedByteBudget& shared_;
    std::atomic<std::int64_t> reserved_{0};
};

class BboReplacementBatch {
    struct Candidate {
        std::array<double, 2> amplitude;
        std::int32_t cancel, next, old;
        unsigned quote_sides;
    };

    struct Bucket {
        std::int32_t first = -1;
        std::array<std::int32_t, 2> seed{-1, -1};
        std::array<double, 2> maximum{};
        std::array<std::int32_t, 2> prior{-1, -1};
    };

    struct QuoteScratch {
        bbo_sweep::ReplacementWinnersV1 winners;
        std::vector<double> weights;
        std::vector<std::uint32_t> retreat;
        std::vector<std::array<double, 2>> maximum;
    };

public:
    static constexpr std::int64_t maximum_pairs = 4'000'000;
    static std::int64_t workspace(std::int64_t orders, std::int64_t pairs, std::int64_t quotes, std::size_t factors) {
        constexpr auto quote_bytes = bbo_sweep::ReplacementWinnersV1::bytes_per_quote + sizeof(double)
            + (sizeof(std::uint32_t) + sizeof(std::array<double, 2>) + bbo_sweep::tile_width - 1) / bbo_sweep::tile_width;
        return orders * sizeof(Bucket) + pairs * sizeof(Candidate)
            + factors * (quotes + bbo_sweep::tile_width) * quote_bytes;
    }
    static std::int64_t pairs_for_workspace(std::int64_t bytes, std::int64_t quotes, std::size_t factors) {
        return std::clamp<std::int64_t>((bytes - workspace(0, 0, quotes, factors))
            / static_cast<std::int64_t>(sizeof(Candidate)), 1, maximum_pairs);
    }

    BboReplacementBatch(const CandidateStock& stock, std::span<const std::int32_t> axis_rank,
        std::int64_t first, std::int64_t last, std::int64_t pairs, const BboSpec& settings,
        std::span<const BboActionRange> ranges, const BboQuoteWindows& windows,
        const std::array<BboQuoteAxis, 2>& axes, std::span<const std::int32_t> positions,
        const std::array<std::vector<std::int64_t>, 2>& earliest, std::size_t first_factor, std::size_t factor_count,
        BboCancelQuoteCache* cancel_quotes)
        : stock_(stock), axis_rank_(axis_rank), first_(first), buckets_(last - first), settings_(settings),
          ranges_(ranges), windows_(windows), axes_(axes), positions_(positions), earliest_(earliest),
          first_factor_(first_factor), factor_count_(factor_count), cancel_quotes_(cancel_quotes) {
        candidates_.reserve(pairs);
    }

    void collect(const PairResponseInput& row, double score, double chase) {
        const auto* const* columns = stock_.integer;
        const auto old = columns[StockColumns::cancel_owner][row.cancel];
        if (!settings_.is_limit[old] || !(settings_.old_price[old] > 0.0)
                || !std::isfinite(score) || !(score > settings_.penalty)) return;
        const auto submit = columns[StockColumns::submit_time][row.replacement];
        const auto time = std::min(columns[StockColumns::cancel_time][row.cancel], submit);
        auto quote_sides = static_cast<unsigned>(earliest_[first_factor_][row.cancel] <= time);
        if (factor_count_ == 2) quote_sides |= static_cast<unsigned>(earliest_[1][row.cancel] <= time) << 1;
        if (!quote_sides) return;
        const auto directed = std::isfinite(row.directed_price) ? row.directed_price : 0.0;
        const auto quantity = stock_.floating[StockColumns::remaining_before][row.cancel];
        const auto submitted = stock_.floating[StockColumns::submit_qty][row.replacement];
        const auto reduction = quantity > 0.0 ? std::max(quantity - submitted, 0.0) / quantity : 0.0;
        const auto retreat = std::max(price_retreat_.get(std::max(-directed, 0.0), settings_.profile->price),
            quantity_retreat_.get(reduction, settings_.profile->quantity));
        std::array amplitude{std::isfinite(chase) ? std::clamp(score * chase, 0.0, 1.0) : 0.0,
                              std::clamp(score * retreat, 0.0, 1.0)};
        if (!(std::max(amplitude[0], amplitude[1]) > settings_.penalty)) return;
        const auto rank = axis_rank_.empty() ? row.replacement : axis_rank_[row.replacement];
        auto& bucket = buckets_[rank - first_];
        const auto next = static_cast<std::int32_t>(candidates_.size());
        const auto submit_seq = columns[StockColumns::submit_seq][row.replacement];
        if (time == submit && columns[StockColumns::cancel_seq][row.cancel] >= submit_seq) {
            const auto* range = ranges_.empty() ? nullptr : &ranges_[row.replacement];
            const auto* ids = columns[StockColumns::order_id];
            const auto* owners = columns[StockColumns::cancel_owner];
            const bool buy = stock_.side[old] == 1;
            const BboActionCandidate candidate{old, amplitude, quote_sides};
            unsigned covered = 0;
            for (const auto index : bucket.prior) {
                if (index < 0) continue;
                const auto& previous = candidates_[index];
                covered |= BboActionCandidate{owners[previous.cancel], previous.amplitude, previous.quote_sides}
                    .covered_amplitudes(candidate, settings_, ids, time, submit_seq, buy, range);
            }
            for (std::size_t k = 0; k < amplitude.size(); ++k) {
                if (covered & (1U << k)) amplitude[k] = 0.0;
            }
            if (!(std::max(amplitude[0], amplitude[1]) > settings_.penalty)) {
                prefiltered_ += std::popcount(quote_sides);
                return;
            }
            for (std::size_t k = 0; k < amplitude.size(); ++k) {
                if (!(amplitude[k] > settings_.penalty)) continue;
                const auto index = bucket.prior[k];
                if (index < 0 || amplitude[k] > candidates_[index].amplitude[k]
                        || (amplitude[k] == candidates_[index].amplitude[k] && ids[old] < ids[owners[candidates_[index].cancel]])) {
                    bucket.prior[k] = next;
                }
            }
        }
        if (candidates_.size() == candidates_.capacity()) {
            throw std::logic_error("BBO candidate count exceeds replacement batch bound");
        }
        candidates_.push_back({amplitude, static_cast<std::int32_t>(row.cancel), bucket.first,
            static_cast<std::int32_t>(old), quote_sides});
        bucket.first = next;
        const auto maximum = std::max(amplitude[0], amplitude[1]);
        for (std::size_t i = 0; i < factor_count_; ++i) {
            if ((quote_sides & (1U << i)) && maximum > bucket.maximum[i]) {
                bucket.maximum[i] = maximum;
                bucket.seed[i] = next;
            }
        }
    }

    template<class Admit, class Reclaim>
    void drain(std::span<const BboSpec> specifications, std::span<OpeningBboEdges> graphs,
        std::span<OpeningBboWindow, 2> kernels, const Admit& admit, const Reclaim& reclaim, BboReplacementStats& stats) {
        stats.candidates += prefiltered_;
        stats.pruned += prefiltered_;
        const auto* const* columns = stock_.integer;
        for (std::size_t rank = 0; rank < buckets_.size(); ++rank) {
            const auto& bucket = buckets_[rank];
            if (bucket.first < 0) continue;
            const auto replacement = static_cast<std::int32_t>(axis_rank_.empty() ? first_ + rank
                : columns[StockColumns::axis][first_ + rank]);
            const auto submit = columns[StockColumns::submit_time][replacement];
            const auto submit_seq = columns[StockColumns::submit_seq][replacement];
            const bool buy = stock_.side[replacement] == 1;
            const auto key = [&](std::int32_t cancel) {
                return bbo_sweep::ReplacementActionKey{std::min(columns[StockColumns::cancel_time][cancel], submit),
                    std::min(columns[StockColumns::cancel_seq][cancel], submit_seq),
                    columns[StockColumns::order_id][columns[StockColumns::cancel_owner][cancel]], cancel};
            };
            for (std::size_t i = 0; i < specifications.size(); ++i) {
                const auto seed = bucket.seed[i];
                if (seed < 0) continue;
                const auto& spec = specifications[i];
                const bool side = buy == spec.own;
                const auto& axis = axes_[side];
                const auto support = windows_.replacement(side, replacement);
                if (support.first == support.last) continue;
                auto& scratch = quotes_[i];
                scratch.winners.reset(support.last - support.first, spec.penalty);
                kernels[i].reset_active();
                bool prepared = false;
                const auto* range = ranges_.empty() ? nullptr : &ranges_[replacement];
                const auto submitted = windows_.action(side, false, replacement);
                std::array<BboActionCandidate, 2> prior{};
                std::array<std::int32_t, 2> prior_cancel{};
                const auto consume = [&](const Candidate& candidate) {
                    if (!(candidate.quote_sides & (1U << i))) return;
                    const auto action = bbo_sweep::ReplacementActionKey{
                        std::min(columns[StockColumns::cancel_time][candidate.cancel], submit),
                        std::min(columns[StockColumns::cancel_seq][candidate.cancel], submit_seq),
                        columns[StockColumns::order_id][candidate.old], candidate.cancel};
                    ++stats.candidates;
                    const auto old = candidate.old;
                    const bool cancelled_first = action.time < submit;
                    const auto window = cancelled_first ? windows_.action(side, true, candidate.cancel) : submitted;
                    const auto [begin, end] = opening_cpp::OpeningBboWindow::clip_times(axis.timestamps, window,
                        spec.submit_timestamps[old], spec.terminal_timestamps[old]);
                    auto amplitude = candidate.amplitude;
                    if (begin == end || scratch.winners.defeats(begin - support.first, end - support.first,
                            std::max(amplitude[0], amplitude[1]))) {
                        ++stats.pruned;
                        return;
                    }
                    const bool replacement_action = !cancelled_first && action.sequence == submit_seq;
                    if (!replacement_action) {
                        if (cancel_quotes_ && cancelled_first && action.sequence == columns[StockColumns::cancel_seq][candidate.cancel]) {
                            if (const auto* data = cancel_quotes_->get(spec, axis, {begin, end}, action, old, buy, first_factor_ + i)) {
                                const auto cap = std::max(data->max_all[0] * amplitude[0], data->max_all[1] * amplitude[1]);
                                if (scratch.winners.defeats(begin - support.first, end - support.first, cap)) {
                                    ++stats.pruned;
                                } else {
                                    scratch.winners.consume(0, data->values.size(), data->values, data->retreat,
                                        data->maximum, amplitude, action, key, begin - support.first);
                                }
                                return;
                            }
                        }
                        const PairResponseInput row{candidate.cancel, replacement, 0.0, 0.0};
                        kernels[i].consume(spec, row, old, action.time, action.sequence, buy, amplitude, nullptr,
                            &window, false, [](auto) -> const bbo_sweep::IncumbentTile* { return nullptr; },
                            [&](auto event, const auto&, auto value, auto, auto) {
                                scratch.winners.consider(positions_[event] - support.first, value, action, key);
                            });
                        return;
                    }
                    const BboActionCandidate current{old, amplitude, 1U};
                    const auto active = static_cast<unsigned>(amplitude[0] > spec.penalty)
                        | (static_cast<unsigned>(amplitude[1] > spec.penalty) << 1);
                    unsigned covered = 0;
                    for (std::size_t k = 0; k < prior.size(); ++k) {
                        if (prior[k].old < 0) continue;
                        // A larger amplitude from a later cancel of the same order can round to a tie.
                        if (old == prior[k].old && candidate.cancel < prior_cancel[k]) continue;
                        covered |= prior[k].covered_amplitudes(current, spec, columns[StockColumns::order_id],
                            action.time, action.sequence, buy, range);
                    }
                    if ((covered & active) == active) {
                        ++stats.pruned;
                        return;
                    }
                    for (std::size_t k = 0; k < prior.size(); ++k) {
                        if (covered & (1U << k)) {
                            amplitude[k] = 0.0;
                            continue;
                        }
                        if (!(active & (1U << k))) continue;
                        if (prior[k].old < 0 || amplitude[k] > prior[k].amplitude[k]
                                || (amplitude[k] == prior[k].amplitude[k] && action.tie() < key(prior_cancel[k]).tie())) {
                            prior[k] = current;
                            prior_cancel[k] = candidate.cancel;
                        }
                    }
                    if (!prepared) {
                        prepare_weights(scratch, spec, axis, support, submitted, action, buy);
                        prepared = true;
                    }
                    if (range) {
                        if (const auto slice = covered_bbo_quote_slice(spec, axis, *range, begin, end,
                                old, action.sequence, buy)) {
                            const auto offset = static_cast<std::size_t>(slice->data() - axis.ranks.data()) - support.first;
                            scratch.winners.consume(offset, offset + slice->size(), scratch.weights, scratch.retreat,
                                scratch.maximum, amplitude, action, key);
                            return;
                        }
                    }
                    for (auto pos = begin; pos < end; ++pos) {
                        const auto event = axis.ranks[pos];
                        const auto offset = pos - support.first;
                        const auto kind = (scratch.retreat[offset / bbo_sweep::tile_width]
                            >> (offset % bbo_sweep::tile_width)) & 1U;
                        const auto value = scratch.weights[offset] * amplitude[kind];
                        if (value > spec.penalty && value >= scratch.winners.scores()[offset]
                                && eligible_bbo_quote(spec, event, old, action.sequence, buy)) {
                            scratch.winners.consider(offset, value, action, key);
                        }
                    }
                };
                consume(candidates_[seed]);
                for (auto index = bucket.first; index >= 0; index = candidates_[index].next) {
                    if (index != seed) consume(candidates_[index]);
                }
                const auto cancels = scratch.winners.cancels();
                const auto scores = scratch.winners.scores();
                for (std::size_t pos = 0; pos < cancels.size(); ++pos) {
                    if (cancels[pos] >= 0) graphs[i].append(static_cast<std::int32_t>(axis.ranks[support.first + pos]),
                        cancels[pos], replacement, scores[pos], admit, reclaim);
                }
            }
        }
    }

private:
    static void prepare_weights(QuoteScratch& scratch, const BboSpec& spec, const BboQuoteAxis& axis,
        bbo_sweep::QuoteWindow support, bbo_sweep::QuoteWindow submitted,
        const bbo_sweep::ReplacementActionKey& action, bool buy) {
        const auto width = support.last - support.first;
        const auto tiles = (width + bbo_sweep::tile_width - 1) / bbo_sweep::tile_width;
        scratch.weights.resize(width);
        scratch.retreat.assign(tiles, 0);
        scratch.maximum.assign(tiles, {});
        auto weights = std::span(scratch.weights).subspan(submitted.first - support.first, submitted.last - submitted.first);
        for (std::size_t i = 0; i < weights.size(); ++i) {
            const auto event = axis.ranks[submitted.first + i];
            weights[i] = spec.sequences[event] < action.sequence
                ? OpeningBboWindow::decay_argument(spec, action.time, action.sequence, event) : 0.0;
        }
        opening_math::phase_exp(weights);
        for (auto pos = submitted.first; pos < submitted.last; ++pos) {
            const auto event = axis.ranks[pos];
            const auto offset = pos - support.first;
            const auto tile = offset / bbo_sweep::tile_width;
            const auto kind = (buy ? 1 : -1) * spec.delta[event] > 0.0 ? 0U : 1U;
            auto& weight = scratch.weights[offset];
            weight = spec.strength[event] * weight;
            scratch.retreat[tile] |= kind << (offset % bbo_sweep::tile_width);
            scratch.maximum[tile][kind] = std::max(scratch.maximum[tile][kind], weight);
        }
    }

    const CandidateStock& stock_;
    std::span<const std::int32_t> axis_rank_;
    std::int64_t first_;
    std::vector<Bucket> buckets_;
    std::vector<Candidate> candidates_;
    const BboSpec& settings_;
    std::span<const BboActionRange> ranges_;
    const BboQuoteWindows& windows_;
    const std::array<BboQuoteAxis, 2>& axes_;
    std::span<const std::int32_t> positions_;
    const std::array<std::vector<std::int64_t>, 2>& earliest_;
    std::size_t first_factor_, factor_count_;
    BboCancelQuoteCache* cancel_quotes_;
    std::int64_t prefiltered_ = 0;
    std::array<QuoteScratch, 2> quotes_;
    SaturationCache<64> price_retreat_;
    SaturationCache<1024> quantity_retreat_;
};


struct LocatedBboMatch {
    OpeningBboMatch match;
    std::array<std::int32_t, 2> orders;
};

struct LegacyBboEdges {
    OwnedBboGraph& graph;
    std::int64_t count = graph.count;
    std::int64_t event_position(std::int64_t row) const { return graph.record(row).event; }
    std::int64_t cancel_position(std::int64_t row) const { return graph.record(row).cancel; }
    std::int64_t replacement_position(std::int64_t row) const { return graph.record(row).replacement(); }
    double score(std::int64_t row) const { return graph.record(row).value; }
};

template<class Graph>
std::vector<LocatedBboMatch> solve_bbo_graph(const Graph& graph, const StockColumns& stock,
    std::span<const OpeningBboMove> moves, double penalty, std::int64_t factor, std::int64_t budget,
    OpeningBboMatches& evidence, std::counting_semaphore<16>* idle_slots = nullptr, int csr_worker_limit = 16) {
    if (!graph.count) return {};
    if (moves.size() > INT32_MAX || stock.side.size() > INT32_MAX || graph.count > INT32_MAX) {
        throw std::length_error("BBO matching axes exceed native graph ranks");
    }
    if (graph.count > budget / 128) {
        throw OpeningBboGraphBudget("BBO matching workspace exceeds the recorded byte budget");
    }
    using Clock = std::chrono::steady_clock;
    auto ordering_started = Clock::now();
    const auto& id = stock.integer[StockColumns::order_id];
    const auto& submit_time = stock.integer[StockColumns::submit_time];
    const auto& submit_seq = stock.integer[StockColumns::submit_seq];
    const auto& cancel_time = stock.integer[StockColumns::cancel_time];
    const auto& cancel_seq = stock.integer[StockColumns::cancel_seq];
    const auto& owner = stock.integer[StockColumns::cancel_owner];
    const auto action = [&](std::int64_t replacement, std::int64_t cancel) {
        return std::tuple(std::min(cancel_time[cancel], submit_time[replacement]),
            std::min(cancel_seq[cancel], submit_seq[replacement]), id[owner[cancel]]);
    };
    std::vector<std::int64_t> first(stock.side.size(), -1);
    std::array<std::vector<std::int32_t>, 2> replacements;
    for (std::int64_t row = 0; row < graph.count; ++row) {
        const auto replacement = graph.replacement_position(row);
        const auto cancel = graph.cancel_position(row);
        auto& earliest = first[replacement];
        if (earliest < 0) {
            earliest = cancel;
            replacements[stock.side[replacement] != 1].push_back(static_cast<std::int32_t>(replacement));
        } else if (cancel != earliest && action(replacement, cancel) < action(replacement, earliest)) {
            earliest = cancel;
        }
    }
    std::vector<std::int32_t> rank(stock.side.size(), -1);
    std::vector<LocatedBboMatch> output;
    for (std::size_t side = 0; side < replacements.size(); ++side) {
        auto& axis = replacements[side];
        if (axis.empty()) continue;
        std::sort(axis.begin(), axis.end(), [&](auto a, auto b) {
            return std::tuple_cat(action(a, first[a]), std::tie(id[a]))
                < std::tuple_cat(action(b, first[b]), std::tie(id[b]));
        });
        for (std::size_t i = 0; i < axis.size(); ++i) rank[axis[i]] = static_cast<std::int32_t>(i);
        const auto csr = [&] {
            int helpers = 0;
            if (idle_slots && graph.count >= bbo_parallel_csr_edges) {
                const auto left = static_cast<std::int64_t>(moves.size());
                const auto nodes = left + static_cast<std::int64_t>(axis.size());
                const auto dense_shard = left * static_cast<std::int64_t>(sizeof(bbo_sweep::detail::CsrRowSlice))
                    + nodes * static_cast<std::int64_t>(sizeof(std::int32_t));
                const auto available = budget - graph.count * 64;
                for (int workers = csr_worker_limit; workers > 1; --workers) {
                    const auto dense_workers = left <= 262'144
                        ? std::min<std::int64_t>(workers, (64LL << 20) / std::max<std::int64_t>(1, dense_shard)) : 0;
                    const auto dense_bytes = dense_workers > 1 ? dense_workers * dense_shard : 0;
                    const auto map_rows = std::min(graph.count, workers * left);
                    const auto map_nodes = std::min(2 * graph.count, workers * nodes);
                    // A sparse shard can touch at most one row key and two node
                    // keys per edge. Include allocator and hash-bucket overhead.
                    const auto sparse_bytes = dense_workers == workers ? 0 : 96 * (map_rows + map_nodes);
                    const auto scratch = std::max(dense_bytes, sparse_bytes);
                    if (scratch <= available) { helpers = workers - 1; break; }
                }
            }
            const opening_cpp::OpeningWorkerLease permits(idle_slots, helpers);
            if (permits.count() > 1 && std::getenv("SIRUI_SZSE344_TRACE_STAGES")) {
                std::osyncstream(std::clog) << "SZSE344_BBO_CSR_WORKERS " << graph.count << ' '
                    << permits.count() << std::endl;
            }
            return bbo_sweep::component_csr_parallel_v1(static_cast<std::int32_t>(moves.size()),
                static_cast<std::int32_t>(axis.size()), static_cast<std::int32_t>(graph.count), penalty,
                [&](auto row) {
                    const auto replacement = graph.replacement_position(row);
                    if ((stock.side[replacement] != 1) != (side != 0)) return bbo_sweep::Endpoint{-1, -1};
                    return bbo_sweep::Endpoint{static_cast<std::int32_t>(graph.event_position(row)), rank[replacement]};
                }, [&](auto row) { return graph.score(row); }, permits.count());
        }();
        const auto assignment_started = Clock::now();
        evidence.ordering_nanoseconds += std::chrono::duration_cast<std::chrono::nanoseconds>(
            assignment_started - ordering_started).count();
        const auto* edges = csr.edges.get();
        for (const auto& component : csr.components) {
            const auto rows = static_cast<std::int64_t>(component.left.size());
            const auto real_columns = component.right_count;
            std::vector<std::int64_t> selected(rows, -1);
            if (csr.whole_dense || std::max(rows, static_cast<std::int64_t>(real_columns)) <= 128) {
                opening_cpp::solve_opening_dense(selected, real_columns, [&](auto row, auto costs) {
                    const auto left = component.left[row];
                    for (auto edge = csr.offsets[left]; edge < csr.offsets[left + 1]; ++edge) {
                        costs[edges[edge].right] = edges[edge].score - penalty;
                    }
                }, "dense BBO assignment failed", "dense BBO assignment row axis differs");
            } else if (pair_sparse_assignment_packed(rows, real_columns, component.left.data(),
                    csr.offsets.data(), edges, penalty, selected.data())) {
                throw std::runtime_error("sparse BBO assignment failed");
            }
            for (std::int64_t i = 0; i < rows; ++i) {
                const auto column = selected[i];
                if (column < 0) throw std::logic_error("BBO assignment omitted a left node");
                if (column >= real_columns) continue;
                const auto event = component.left[i];
                const auto* end = edges + csr.offsets[event + 1];
                const auto* edge = std::lower_bound(edges + csr.offsets[event], end, column,
                    [](const auto& value, auto key) { return value.right < key; });
                if (edge == end || edge->right != column) throw std::logic_error("BBO assignment selected an absent edge");
                const auto replacement = graph.replacement_position(edge->source);
                const auto cancel = graph.cancel_position(edge->source);
                const auto [time, sequence, old_id] = action(replacement, cancel);
                output.push_back({{factor, moves[event].sequence, side == 0 ? 1 : -1, old_id, id[replacement],
                    time, sequence, submit_time[replacement], submit_seq[replacement], edge->score},
                    {static_cast<std::int32_t>(owner[cancel]), static_cast<std::int32_t>(replacement)}});
            }
        }
        ordering_started = Clock::now();
        evidence.assignment_nanoseconds += std::chrono::duration_cast<std::chrono::nanoseconds>(
            ordering_started - assignment_started).count();
    }
    std::sort(output.begin(), output.end(), [](const auto& left, const auto& right) {
        const auto& a = left.match;
        const auto& b = right.match;
        return std::tuple(-a.side, a.event_sequence, a.new_time, a.new_sequence, a.new_id)
            < std::tuple(-b.side, b.event_sequence, b.new_time, b.new_sequence, b.new_id);
    });
    return output;
}

// Weight each replacement by the number of admitted cancellation windows that cover it.
std::vector<std::int64_t> bbo_replacement_bounds(const CandidateStock& stock, Side side,
    std::span<const std::int64_t> earliest, std::ptrdiff_t workers, std::int64_t maximum_pairs = 0) {
    const auto* begin = stock.integer[StockColumns::window_start];
    const auto* end = stock.integer[StockColumns::window_end];
    const auto* owner = stock.integer[StockColumns::cancel_owner];
    const auto* time = stock.integer[StockColumns::cancel_time];
    std::vector<std::int64_t> weight(stock.axis_count + 1);
    auto first = stock.axis_count;
    std::int64_t last = 0;
    for (std::int64_t cancel = 0; cancel < stock.cancels; ++cancel) {
        if (stock.side[owner[cancel]] != static_cast<std::int8_t>(side)
                || earliest[cancel] > time[cancel] || begin[cancel] == end[cancel]) continue;
        ++weight[begin[cancel]];
        --weight[end[cancel]];
        first = std::min(first, begin[cancel]);
        last = std::max(last, end[cancel]);
    }
    if (first >= last) return {};
    std::int64_t active = 0, total = 0;
    for (auto pos = first; pos < last; ++pos) {
        active += weight[pos];
        weight[pos] = total;
        total += active;
    }
    weight[last] = total;
    workers = std::min(workers, last - first);
    std::vector<std::int64_t> bounds{first};
    const auto append_bound = [&](std::int64_t end) {
        // Refine dense quantiles before making cancel lists. A single order cannot be split.
        while (maximum_pairs && end - bounds.back() > 1 && weight[end] - weight[bounds.back()] > maximum_pairs) {
            const auto begin = bounds.back();
            const auto first_over = std::upper_bound(weight.begin() + begin + 1, weight.begin() + end,
                weight[begin] + maximum_pairs);
            bounds.push_back(std::max(begin + 1, static_cast<std::int64_t>(first_over - weight.begin() - 1)));
        }
        bounds.push_back(end);
    };
    for (std::ptrdiff_t rank = 1; rank < workers; ++rank) {
        const auto target = total / workers * rank;
        const auto next = std::lower_bound(weight.begin() + bounds.back() + 1, weight.begin() + last, target);
        append_bound(std::min<std::int64_t>(next - weight.begin(), last - (workers - rank)));
    }
    append_bound(last);
    return bounds;
}

template<class Consume>
void scan_bbo_replacement_chunk(const CandidateCursor& original, std::span<const std::int32_t> axis_rank,
    std::int64_t first, std::int64_t last, std::span<const std::int32_t> active_cancels,
    std::vector<std::int64_t>& lower, std::vector<std::int64_t>& upper, std::vector<std::int64_t>& selected,
    const Signature& spec, CandidateCounts& counts, const Consume& consume, double price, const Side* side,
    std::span<const std::int64_t> earliest) {
    if (active_cancels.empty()) return;
    const auto* begin = original.p.integer[StockColumns::window_start];
    const auto* end = original.p.integer[StockColumns::window_end];
    for (const auto cancel : active_cancels) {
        lower[cancel] = std::max(begin[cancel], first);
        upper[cancel] = std::min(end[cancel], last);
    }
    std::array<const std::int64_t*, 15> integer;
    std::copy_n(original.p.integer, integer.size(), integer.begin());
    integer[StockColumns::window_start] = lower.data();
    integer[StockColumns::window_end] = upper.data();
    auto input = original.p;
    input.integer = integer.data();
    CandidateCursor cursor(input, original.clock_seconds);
    cursor.monotone_identity = original.monotone_identity;
    const auto* axis = input.integer[StockColumns::axis];
    if (original.select_window) {
        // Filter the original selection so its density and workspace gates see the same input.
        cursor.select_window = [&, axis](auto cancel, auto low, auto high, auto& workspace)
                -> std::optional<std::span<const std::int64_t>> {
            if (low == high) return std::nullopt;
            const auto rows = original.select_window(cancel, begin[cancel], end[cancel], selected);
            if (!rows || (low == begin[cancel] && high == end[cancel])) return rows;
            if (input.canonical_axis) {
                const auto from = std::lower_bound(rows->begin(), rows->end(), axis[low]);
                const auto to = std::upper_bound(from, rows->end(), axis[high - 1]);
                return std::span(from, to);
            }
            workspace.clear();
            std::copy_if(rows->begin(), rows->end(), std::back_inserter(workspace), [&](auto order) {
                return axis_rank[order] >= low && axis_rank[order] < high;
            });
            return workspace;
        };
    }
    scan_opening_pair_components(cursor, spec, counts, consume, price, side, earliest, active_cancels);
}

template<class Consume>
void scan_bbo_replacement_shard(const CandidateCursor& original, std::span<const std::int32_t> axis_rank,
    std::int64_t first, std::int64_t last, const Signature& spec, CandidateCounts& counts,
    const Consume& consume, double price, const Side* side, std::span<const std::int64_t> earliest) {
    const auto* begin = original.p.integer[StockColumns::window_start];
    const auto* end = original.p.integer[StockColumns::window_end];
    const auto* owner = original.p.integer[StockColumns::cancel_owner];
    const auto* time = original.p.integer[StockColumns::cancel_time];
    std::vector<std::int32_t> active_cancels;
    for (std::int64_t cancel = 0; cancel < original.p.cancels; ++cancel) {
        if ((side && original.p.side[owner[cancel]] != static_cast<std::int8_t>(*side))
                || (!earliest.empty() && earliest[cancel] > time[cancel])) continue;
        if (std::max(begin[cancel], first) < std::min(end[cancel], last)) {
            active_cancels.push_back(static_cast<std::int32_t>(cancel));
        }
    }
    if (active_cancels.empty()) return;
    std::vector<std::int64_t> lower(original.p.cancels), upper(original.p.cancels), selected;
    scan_bbo_replacement_chunk(original, axis_rank, first, last, active_cancels, lower, upper, selected,
        spec, counts, consume, price, side, earliest);
}
}  // namespace

OpeningBboMatches opening_bbo_matches(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions options, std::span<const std::byte> signature,
    const ImpactResponseOptions& response, double penalty, std::int64_t horizon_ns,
    const OpeningOrderScoreSink& sink, const OpeningCandidateStock* prepared, std::counting_semaphore<16>* idle_slots,
    const OpeningPrestate* tape, const OpeningBboLinkSource& links) {
    if (signature.size() != signature_bytes || horizon_ns < 0 || horizon_ns > 300000000001LL
            || !(std::isfinite(penalty) && penalty >= 0.0) || response.memory_limit <= 0) {
        throw std::invalid_argument("invalid opening BBO matching configuration");
    }
    Signature spec;
    std::memcpy(&spec, signature.data(), signature.size());
    score_opening_edges({}, signature);
    if (spec.include_price || spec.sequence || spec.quantity_source != 1) {
        throw std::invalid_argument("opening BBO requires the formal price-free residual link");
    }
    validate_candidate_options(options);
    StockColumns owned;
    const auto& stock = scoring_columns(prepared, owned, options, [&] {
        return prepare(events, plan, day, options, nullptr, false, false, true);
    });
    const auto& ids = stock.integer[StockColumns::order_id];
    const auto& submit_time = stock.integer[StockColumns::submit_time];
    const auto moves = opening_bbo_moves(events, plan, day, tape);
    OpeningBboMatches result;
    std::array<std::vector<LocatedBboMatch>, 2> matches_by_factor;
    result.transitions = moves.size();
    const bool trace = std::getenv("SIRUI_SZSE344_TRACE_STAGES") != nullptr;
    if (!moves.empty() && !stock.integer[StockColumns::cancel_owner].empty()) {
        std::vector<std::int64_t> timestamp, sequence;
        std::vector<double> bid, ask, delta, strength;
        std::vector<std::uint8_t> changed, is_limit;
        for (const auto& move : moves) {
            timestamp.push_back(move.timestamp);
            sequence.push_back(move.sequence);
            bid.push_back(static_cast<double>(move.bid));
            ask.push_back(static_cast<double>(move.ask));
            delta.push_back(static_cast<double>(move.delta));
            strength.push_back(move.strength);
            changed.push_back(move.bid_changed);
        }
        if (!std::is_sorted(timestamp.begin(), timestamp.end())) {
            throw std::invalid_argument("opening BBO transitions must be sorted by timestamp");
        }
        for (auto kind : stock.kind) is_limit.push_back(kind == static_cast<int>(OrderType::limit) + 1);
        const auto& seq = stock.integer[StockColumns::submit_seq];
        const std::vector<double> submit_sequence(seq.begin(), seq.end());
        std::vector<double> terminal_sequence;
        terminal_sequence.reserve(stock.terminal_sequence.size());
        for (auto value : stock.terminal_sequence) terminal_sequence.push_back(value < 0 ? missing : static_cast<double>(value));
        const auto& submit_price = stock.floating[StockColumns::submit_price];
        const ResponseProfile profile{response.price, response.quantity_reduction, response.queue_improvement,
            1., static_cast<double>(options.raw_units_per_tick), 0, nullptr, nullptr,
            nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr};
        std::array<BboSpec, 2> specs;
        const auto budget = response.memory_limit / 2;
        for (std::size_t i = 0; i < specs.size(); ++i) {
            specs[i] = {0, static_cast<std::int64_t>(i), static_cast<std::int64_t>(moves.size()), i == 0, false,
                budget / 8, spec.wall, spec.events, spec.power, penalty, timestamp.data(), sequence.data(),
                submit_time.data(), stock.terminal_time.data(), bid.data(), ask.data(), delta.data(), strength.data(),
                submit_sequence.data(), terminal_sequence.data(), submit_price.data(), changed.data(), is_limit.data(),
                &profile};
        }
        std::array<std::vector<std::int64_t>, 2> first_quotes;
        std::vector<std::int64_t> first_either;
        std::array<BboQuoteAxis, 2> quote_axes;
        std::vector<std::int32_t> quote_positions;
        constexpr std::int64_t replacement_batch_min_pairs = 2'000'000;
        const auto window_pairs = response.production_math ? (prepared ? prepared->window_pairs : count_window_pairs(stock)) : 0;
        const bool check_replacement_batch = response.memory_limit > 2LL * 1024 * 1024 * 1024
            || (!links && window_pairs >= replacement_batch_min_pairs);
        std::int64_t max_action_quotes = 0, max_replacement_quotes = 0;
        if (response.production_math) {
            if (moves.size() > static_cast<std::size_t>(INT32_MAX)) {
                throw std::length_error("opening BBO moves exceed native ranks");
            }
            quote_positions.reserve(moves.size());
            for (std::size_t rank = 0; rank < moves.size(); ++rank) {
                auto& axis = quote_axes[changed[rank]];
                axis.monotone_sequence &= axis.ranks.empty() || sequence[axis.ranks.back()] <= sequence[rank];
                quote_positions.push_back(static_cast<std::int32_t>(axis.ranks.size()));
                axis.timestamps.push_back(timestamp[rank]);
                axis.ranks.push_back(rank);
            }
            for (const auto& axis : quote_axes) {
                std::size_t first = 0, support_first = 0;
                for (std::size_t last = 0; last < axis.timestamps.size(); ++last) {
                    const auto lower = bbo_sweep::window_start(axis.timestamps[last], bbo_lookback_ns);
                    while (axis.timestamps[first] < lower) ++first;
                    max_action_quotes = std::max(max_action_quotes, static_cast<std::int64_t>(last - first + 1));
                    if (check_replacement_batch) {
                        const auto support = bbo_sweep::window_start(axis.timestamps[last],
                            options.wall_limit_ns + bbo_lookback_ns);
                        while (axis.timestamps[support_first] < support) ++support_first;
                        max_replacement_quotes = std::max(max_replacement_quotes,
                            static_cast<std::int64_t>(last - support_first + 1));
                    }
                }
            }
            for (std::size_t i = 0; i < specs.size(); ++i) {
                first_quotes[i] = earliest_bbo_quotes(specs[i], stock, options.wall_limit_ns, quote_axes);
            }
            first_either.resize(first_quotes[0].size());
            std::transform(first_quotes[0].begin(), first_quotes[0].end(), first_quotes[1].begin(), first_either.begin(),
                [](auto own, auto opposite) { return std::min(own, opposite); });
        }
        struct PartitionResult {
            OpeningBboMatches evidence;
            std::array<std::vector<LocatedBboMatch>, 2> matches;
        };
        const auto& cancel_time = stock.integer[StockColumns::cancel_time];
        const auto window_workspace = (2 * submit_time.size() + cancel_time.size()) * sizeof(bbo_sweep::QuoteWindow)
            + (moves.size() + 1) * sizeof(std::int32_t)
            + std::max(submit_time.size(), cancel_time.size()) * sizeof(std::size_t);
        std::optional<BboQuoteWindows> quote_windows;
        if (response.production_math && window_workspace <= static_cast<std::uint64_t>(budget / 32)) {
            quote_windows.emplace(changed, timestamp, submit_time, cancel_time, options.wall_limit_ns);
        }
        const bool use_replacement_batch = check_replacement_batch && quote_windows
            && max_replacement_quotes <= static_cast<std::int64_t>(bbo_sweep::ReplacementWinnersV1::maximum_quotes)
            && max_action_quotes <= specs[0].cache_budget / 32;
        const bool large_graph = response.memory_limit > 2LL * 1024 * 1024 * 1024 && window_pairs >= 100'000'000;
        const bool many_actions = moves.size() >= 64 && window_pairs >= 50'000
            && window_pairs / 4 >= static_cast<std::int64_t>(submit_time.size());
        const auto range_workspace = submit_time.size() * (sizeof(BboActionRange) + sizeof(std::size_t))
            + moves.size() * 8 * sizeof(std::int64_t);
        const auto action_ranges = (large_graph || many_actions) && response.production_math
                && range_workspace <= static_cast<std::uint64_t>(budget / 32)
            ? bbo_action_ranges(specs.front(), submit_time) : std::vector<BboActionRange>{};
        constexpr std::ptrdiff_t default_graph_helpers = 3;
        const auto process = [&](std::span<const BboSpec> specifications, std::size_t first_factor, const Side* partition,
            std::int64_t memory_limit, std::ptrdiff_t graph_helpers = 0, const OpeningBboLinkSource& source = {}) {
            PartitionResult part;
            if (!action_ranges.empty()) memory_limit -= action_ranges.capacity() * sizeof(BboActionRange);
            if (quote_windows) memory_limit -= quote_windows->retained();
            const auto graph_budget = memory_limit / 2;
            with_prepared_candidate_cursor(stock, options, [&](CandidateCursor& cursor) {
                CandidateCounts counts{};
                const auto assign = [&](PartitionResult& output, auto& graph, std::size_t i, std::int64_t workspace) {
                    const auto factor = first_factor + i;
                    output.evidence.retained_edges[factor] = graph.count;
                    output.matches[factor] = solve_bbo_graph(graph, stock, moves, penalty, factor, workspace,
                        output.evidence, idle_slots);
                };
                if (response.production_math) {
                    const auto graph_started = std::chrono::steady_clock::now();
                    const bool cache_actions = partition != nullptr;
                    const auto& earliest = specifications.size() == 1 ? first_quotes[first_factor] : first_either;
                    using PriorActions = std::array<BboActionCandidate, 2>;
                    struct GraphShard {
                        std::array<OpeningBboWindow, 2> kernels;
                        std::vector<OpeningBboEdges> graphs;
                        std::vector<PriorActions> prior;
                        std::int64_t axis_begin = 0, axis_end = 0;
                        std::int64_t accounted = 0;
                        std::int64_t dominated = 0;
                        std::int64_t partially_dominated = 0;
                        std::int64_t direct_slots = 0;
                        std::int64_t peak_retained = 0;
                        SaturationCache<64> price_retreat{};
                        SaturationCache<1024> quantity_retreat{};
                    };
                    std::ptrdiff_t borrowed = 0;
                    const auto give_back = [&](auto* slots) { if (borrowed) slots->release(borrowed); };
                    std::unique_ptr<std::counting_semaphore<16>, decltype(give_back)> permits(idle_slots, give_back);
                    if (partition && idle_slots) {
                        while (borrowed < graph_helpers && idle_slots->try_acquire()) ++borrowed;
                    }
                    const auto bounds = borrowed ? bbo_replacement_bounds(cursor.p, *partition, earliest, borrowed + 1)
                        : std::vector<std::int64_t>{};
                    const bool parallel_scan = bounds.size() > 2;
                    const auto shard_count = parallel_scan ? std::ssize(bounds) - 1 : 1;
                    if (borrowed >= shard_count) {
                        idle_slots->release(borrowed - shard_count + 1);
                        borrowed = shard_count - 1;
                    }
                    constexpr std::int64_t shared_graph_budget = 64LL * 1024 * 1024;
                    const bool can_share = source && !partition;
                    std::vector<std::int32_t> axis_rank;
                    if (parallel_scan) {
                        if (cursor.p.orders > INT32_MAX || cursor.p.cancels > INT32_MAX) {
                            throw std::length_error("opening BBO axes exceed native ranks");
                        }
                        axis_rank.resize(cursor.p.orders);
                        for (std::int64_t pos = 0; pos < cursor.p.axis_count; ++pos) {
                            axis_rank[cursor.p.integer[StockColumns::axis][pos]] = static_cast<std::int32_t>(pos);
                        }
                    }
                    const auto effective_budget = can_share ? std::min(graph_budget, shared_graph_budget) : graph_budget;
                    SharedByteBudget total_retained(effective_budget);
                    const auto batch_bytes = BboReplacementBatch::workspace(cursor.p.orders,
                        std::min(window_pairs, BboReplacementBatch::maximum_pairs), max_replacement_quotes, specifications.size());
                    const bool replacement_batch = use_replacement_batch && !can_share && !parallel_scan
                        && window_pairs >= replacement_batch_min_pairs && window_pairs <= BboReplacementBatch::maximum_pairs
                        && batch_bytes <= effective_budget / 3;
                    std::optional<BboCancelQuoteCache> cancel_quotes;
                    std::unique_ptr<BboReplacementBatch> batch;
                    if (replacement_batch) {
                        total_retained.reserve(batch_bytes);
                        const auto directory_bytes = BboCancelQuoteCache::directory_bytes(cursor.p.cancels);
                        if (directory_bytes <= effective_budget / 16 && total_retained.try_reserve(directory_bytes)) {
                            cancel_quotes.emplace(cursor.p.cancels, effective_budget / 8, total_retained);
                        }
                        batch = std::make_unique<BboReplacementBatch>(cursor.p, axis_rank, 0, cursor.p.orders,
                            window_pairs, specifications.front(), action_ranges, *quote_windows, quote_axes,
                            quote_positions, first_quotes, first_factor, specifications.size(), cancel_quotes ? &*cancel_quotes : nullptr);
                    }
                    const auto scan_bytes = parallel_scan
                        ? (4LL << 20) + cursor.p.cancels * 16 + cursor.p.orders * 16 : 0;
                    const auto fixed_axis_bytes = static_cast<std::int64_t>(axis_rank.capacity() * sizeof(std::int32_t));
                    const auto action_slots = cache_actions && !batch
                        ? OpeningBboWindow::choose_action_cache(max_action_quotes, shard_count,
                            static_cast<std::int64_t>(specifications.size()),
                            std::max<std::int64_t>(0, effective_budget / 3 - fixed_axis_bytes - shard_count * scan_bytes))
                        : 0;
                    const auto cache_bytes = static_cast<std::int64_t>(sizeof(GraphShard))
                        + static_cast<std::int64_t>(specifications.size())
                            * OpeningBboWindow::workspace(max_action_quotes, action_slots);
                    total_retained.reserve(fixed_axis_bytes + shard_count * (cache_bytes + scan_bytes));
                    std::vector<GraphShard> shards;
                    shards.reserve(shard_count);
                    for (std::int64_t rank = 0; rank < shard_count; ++rank) {
                        auto& shard = shards.emplace_back(GraphShard{
                            {OpeningBboWindow(quote_axes, quote_positions, action_slots),
                             OpeningBboWindow(quote_axes, quote_positions, specifications.size() == 2 ? action_slots : 0)},
                            {}, {}, parallel_scan ? bounds[rank] : 0, parallel_scan ? bounds[rank + 1] : cursor.p.orders});
                        const auto orders = shard.axis_end - shard.axis_begin;
                        const auto prior_bytes = orders * static_cast<std::int64_t>(sizeof(PriorActions));
                        if (!batch && ((partition && large_graph) || !action_ranges.empty())
                                && prior_bytes <= effective_budget / 16
                                && total_retained.try_reserve(prior_bytes)) {
                            shard.prior.resize(orders);
                            shard.accounted += static_cast<std::int64_t>(shard.prior.capacity() * sizeof(PriorActions));
                        }
                        shard.graphs.reserve(specifications.size());
                        for (const auto& specification : specifications) {
                            auto& graph = shard.graphs.emplace_back(cursor.p, std::max<std::int64_t>(1, memory_limit / 128));
                            const auto init_bytes = graph.retained();
                            total_retained.reserve(init_bytes);
                            shard.accounted += init_bytes;
                            auto index_budget = total_retained.available()
                                / std::max<std::int64_t>(1, 4 * static_cast<std::int64_t>(specifications.size()));
                            if (!partition) index_budget = std::min(index_budget, static_cast<std::int64_t>(events.size()) * 1024);
                            if (can_share) index_budget = std::min(index_budget, shared_graph_budget / 4);
                            if (!batch) {
                                shard.accounted += graph.index_replacement_windows(quote_axes, quote_positions, specification,
                                    partition, options.wall_limit_ns, index_budget, quote_windows ? &*quote_windows : nullptr,
                                    axis_rank, shard.axis_begin, shard.axis_end, &total_retained);
                            }
                            shard.direct_slots += static_cast<std::int64_t>(graph.direct_slots());
                        }
                    }
                    if (trace && partition) {
                        std::osyncstream(std::clog) << "SZSE344_BBO_WORKERS " << static_cast<int>(*partition) << " "
                            << first_factor << " " << shard_count << std::endl;
                    }
                    const auto& settings = specifications.front();
                    const auto consume = [&](GraphShard& shard, const PairResponseInput& row, double score, double chase) {
                        if (batch) {
                            batch->collect(row, score, chase);
                            return;
                        }
                        const auto old = cursor.p.integer[StockColumns::cancel_owner][row.cancel];
                        if (!settings.is_limit[old] || !(settings.old_price[old] > 0.0)
                                || !std::isfinite(score) || !(score > settings.penalty)) return;
                        const auto submit = cursor.p.integer[StockColumns::submit_time][row.replacement];
                        const auto time = std::min(cursor.p.integer[StockColumns::cancel_time][row.cancel], submit);
                        const auto directed = std::isfinite(row.directed_price) ? row.directed_price : 0.0;
                        const auto quantity = cursor.p.floating[StockColumns::remaining_before][row.cancel];
                        const auto submitted = cursor.p.floating[StockColumns::submit_qty][row.replacement];
                        const auto reduction = quantity > 0.0 ? std::max(quantity - submitted, 0.0) / quantity : 0.0;
                        const auto retreat = std::max(shard.price_retreat.get(std::max(-directed, 0.0), settings.profile->price),
                            shard.quantity_retreat.get(reduction, settings.profile->quantity));
                        // Both quote sides use the same action and differ only in their quote windows.
                        std::array amplitude{std::isfinite(chase) ? std::clamp(score * chase, 0.0, 1.0) : 0.0,
                                                   std::clamp(score * retreat, 0.0, 1.0)};
                        const auto active = static_cast<unsigned>(amplitude[0] > settings.penalty)
                            | (static_cast<unsigned>(amplitude[1] > settings.penalty) << 1);
                        if (!active) return;
                        const auto submit_sequence = cursor.p.integer[StockColumns::submit_seq][row.replacement];
                        const auto sequence = std::min(cursor.p.integer[StockColumns::cancel_seq][row.cancel], submit_sequence);
                        const bool buy = cursor.p.side[old] == 1;
                        unsigned quote_sides = 0;
                        for (std::size_t i = 0; i < specifications.size(); ++i) {
                            quote_sides |= static_cast<unsigned>(first_quotes[first_factor + i][row.cancel] <= time) << i;
                        }
                        if (!quote_sides) return;
                        std::array<BboActionCandidate*, 2> remember{};
                        const bool replacement_action = time == submit && sequence == submit_sequence;
                        const auto* range = replacement_action && !action_ranges.empty() ? &action_ranges[row.replacement] : nullptr;
                        if (!shard.prior.empty() && replacement_action) {
                            const auto rank = parallel_scan ? axis_rank[row.replacement] - shard.axis_begin : row.replacement;
                            auto& prior = shard.prior[rank];
                            const BboActionCandidate candidate{old, amplitude, quote_sides};
                            // For this replacement the two action keys are equal. A covered quote can only
                            // offer a lower score or a later tie key to the same graph slot.
                            auto covered = active
                                & prior[0].covered_amplitudes(candidate, settings, ids.data(), time, sequence, buy, range);
                            if (covered != active) {
                                covered |= active
                                    & prior[1].covered_amplitudes(candidate, settings, ids.data(), time, sequence, buy, range);
                            }
                            if (covered == active) {
                                ++shard.dominated;
                                return;
                            }
                            shard.partially_dominated += covered != 0;
                            for (std::size_t kind = 0; kind < prior.size(); ++kind) {
                                const auto bit = 1U << kind;
                                if (covered & bit) {
                                    amplitude[kind] = 0.0;
                                    continue;
                                }
                                if (!(active & bit)) continue;
                                auto& previous = prior[kind];
                                if (previous.old < 0 || amplitude[kind] > previous.amplitude[kind]
                                        || (amplitude[kind] == previous.amplitude[kind] && ids[old] < ids[previous.old])) {
                                    remember[kind] = &previous;
                                }
                            }
                        }
                        const auto admit = [&](std::int64_t extra) {
                            total_retained.reserve(extra);
                            shard.accounted += extra;
                        };
                        const auto reclaim = [&](std::int64_t freed) {
                            total_retained.release(freed);
                            shard.accounted -= freed;
                        };
                        for (std::size_t i = 0; i < specifications.size(); ++i) {
                            if (quote_sides & (1U << i)) {
                                const auto& spec = specifications[i];
                                auto& graph = shard.graphs[i];
                                bbo_sweep::QuoteWindow window{};
                                if (quote_windows) {
                                    const bool cancelled_first = time < submit;
                                    window = quote_windows->action(buy == spec.own, cancelled_first,
                                        cancelled_first ? row.cancel : row.replacement);
                                }
                                shard.kernels[i].consume(spec, row, old, time, sequence, buy, amplitude, range,
                                    quote_windows ? &window : nullptr, graph.has_incumbents(row.replacement),
                                    [&](auto tile) { return graph.lower_bound(row.replacement, tile); },
                                    [&](auto event, const auto& edge, auto value, auto ts, auto seq) {
                                        graph.insert(event, edge, value, ts, seq, admit, reclaim);
                                    });
                            }
                        }
                        for (auto* slot : remember) if (slot) *slot = {old, amplitude, quote_sides};
                    };
                    const auto finish_shard = [&](GraphShard& shard) {
                        for (auto& graph : shard.graphs) {
                            shard.peak_retained += graph.retained();
                            graph.finish();
                        }
                        std::vector<PriorActions>().swap(shard.prior);
                        const auto remaining = std::accumulate(shard.graphs.begin(), shard.graphs.end(), INT64_C(0),
                            [](std::int64_t bytes, const auto& graph) { return bytes + graph.retained(); });
                        if (shard.accounted > remaining) {
                            total_retained.release(shard.accounted - remaining);
                            shard.accounted = remaining;
                        }
                    };
                    BboReplacementStats replacement_stats;
                    const auto drain_batch = [&](GraphShard& shard) {
                        if (!batch) return;
                        batch->drain(specifications, shard.graphs, shard.kernels, [&](auto bytes) {
                            total_retained.reserve(bytes);
                            shard.accounted += bytes;
                        }, [&](auto bytes) {
                            total_retained.release(bytes);
                            shard.accounted -= bytes;
                        }, replacement_stats);
                        batch.reset();
                        total_retained.release(batch_bytes);
                        if (cancel_quotes) {
                            cancel_quotes.reset();
                            total_retained.release(BboCancelQuoteCache::directory_bytes(cursor.p.cancels));
                        }
                    };
                    std::int64_t scored = 0;
                    bool shared_scan = false;
                    if (can_share) {
                        bool over_budget = false;
                        OpeningBboLinkScan shared{response.price, earliest,
                            [&](auto cancel, auto replacement, double directed, double score, double chase) {
                                if (over_budget) return;
                                try {
                                    ++scored;
                                    const PairResponseInput row{cancel, replacement, 0.0, directed};
                                    consume(shards.front(), row, score, chase);
                                } catch (const OpeningBboGraphBudget&) {
                                    over_budget = true;
                                }
                            }};
                        source(shared);
                        if (over_budget) {
                            throw OpeningBboGraphBudget("opening shared BBO graphs exceed the recorded byte budget");
                        }
                        shared_scan = shared.consumed;
                        counts[13] = shared.enumerated;
                        if (shared_scan) {
                            drain_batch(shards.front());
                            finish_shard(shards.front());
                        }
                        if (trace && shared_scan) {
                            std::osyncstream(std::clog) << "SZSE344_BBO_SHARED_SCAN " << counts[13] << " " << scored << std::endl;
                        }
                    }
                    if (!shared_scan) {
                        std::atomic<bool> failed{false};
                        std::mutex error_mutex;
                        std::exception_ptr first_exception;
                        std::vector<std::pair<std::int64_t, std::int64_t>> totals_by_shard(shard_count);
                        const auto scan = [&](std::size_t rank) {
                            auto& shard = shards[rank];
                            try {
                                std::int64_t scored_rows = 0;
                                CandidateCounts totals{};
                                const auto receive = [&](const auto& candidate, const auto& score, double chase) {
                                    ++scored_rows;
                                    consume(shard, candidate.response, score.score, chase);
                                };
                                if (parallel_scan) {
                                    scan_bbo_replacement_shard(cursor, axis_rank, shard.axis_begin, shard.axis_end,
                                        spec, totals, receive, response.price, partition, earliest);
                                } else {
                                    scan_opening_pair_components(cursor, spec, totals, receive, response.price, partition, earliest);
                                }
                                drain_batch(shard);
                                finish_shard(shard);
                                totals_by_shard[rank] = {totals[13], scored_rows};
                            } catch (...) {
                                finish_shard(shard);
                                failed.store(true, std::memory_order_relaxed);
                                std::lock_guard lock(error_mutex);
                                if (!first_exception) first_exception = std::current_exception();
                            }
                        };
                        std::vector<std::thread> workers;
                        workers.reserve(shard_count - 1);
                        const auto join_all = [](std::vector<std::thread>* list) {
                            for (auto& thread : *list) {
                                if (thread.joinable()) thread.join();
                            }
                        };
                        {
                            std::unique_ptr<std::vector<std::thread>, decltype(join_all)> guard(&workers, join_all);
                            for (std::int64_t rank = 1; rank < shard_count; ++rank) {
                                workers.emplace_back(scan, static_cast<std::size_t>(rank));
                            }
                            scan(0);
                        }
                        permits.reset();
                        if (first_exception) std::rethrow_exception(first_exception);
                        for (const auto& [enumerated, scored_rows] : totals_by_shard) {
                            counts[13] += enumerated;
                            scored += scored_rows;
                        }
                    }
                    permits.reset();
                    if (trace) {
                        if (replacement_batch) {
                            std::osyncstream(std::clog) << "SZSE344_BBO_REPLACEMENT_OUTER "
                                << replacement_stats.candidates << " " << replacement_stats.pruned << " 1 0" << std::endl;
                        }
                        const auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(
                            std::chrono::steady_clock::now() - graph_started).count();
                        std::osyncstream stream(std::clog);
                        stream << "SZSE344_BBO_GRAPH " << first_factor << " "
                            << (partition ? static_cast<int>(*partition) : 0) << " " << elapsed;
                        for (std::size_t i = 0; i < specifications.size(); ++i) {
                            std::int64_t edges_total = 0, retained_total = 0, hits_total = 0;
                            for (const auto& shard : shards) {
                                edges_total += shard.graphs[i].count;
                                retained_total += shard.graphs[i].retained();
                                hits_total += shard.kernels[i].action_hits();
                            }
                            stream << " " << edges_total << " " << retained_total << " " << hits_total;
                        }
                        stream << std::endl;
                    }
                    auto combined = std::move(shards.front().graphs);
                    for (std::size_t rank = 1; rank < shards.size(); ++rank) {
                        for (std::size_t i = 0; i < combined.size(); ++i) combined[i].append_disjoint(shards[rank].graphs[i]);
                    }
                    std::vector<GraphShard>().swap(shards);
                    const auto retained_bytes = std::accumulate(combined.begin(), combined.end(), INT64_C(0),
                        [](auto bytes, const auto& graph) { return bytes + graph.retained(); });
                    if (retained_bytes > memory_limit) {
                        throw OpeningBboGraphBudget("opening BBO combined edges exceed the recorded byte budget");
                    }
                    const auto workspace = memory_limit - retained_bytes;
                    if (trace && partition) {
                        std::osyncstream(std::clog) << "SZSE344_BBO_ASSIGN_BUDGET " << static_cast<int>(*partition)
                            << " " << first_factor << " " << retained_bytes << " " << workspace << std::endl;
                    }
                    // Split the existing assignment workspace only if both solvers fit concurrently.
                    const auto axis_workspace = 64 * static_cast<std::int64_t>(stock.side.size() + moves.size())
                        + (2LL << 20);
                    const auto workspace_for = [&](std::size_t factor) {
                        return 128 * combined[factor].count + axis_workspace;
                    };
                    const auto release = [](auto* slots) { slots->release(); };
                    const std::unique_ptr<std::counting_semaphore<16>, decltype(release)> assignment_slot(
                        parallel_scan && combined.size() == 2 && combined[0].count && combined[1].count
                            && workspace_for(0) + workspace_for(1) <= workspace && idle_slots && idle_slots->try_acquire()
                            ? idle_slots : nullptr, release);
                    if (assignment_slot) {
                        if (trace) std::osyncstream(std::clog) << "SZSE344_BBO_ASSIGN_WORKERS 2" << std::endl;
                        auto second = std::async(std::launch::async, [&] {
                            PartitionResult output;
                            assign(output, combined[1], 1, workspace - workspace_for(0));
                            return output;
                        });
                        assign(part, combined[0], 0, workspace_for(0));
                        auto output = second.get();
                        part.matches[first_factor + 1] = std::move(output.matches[first_factor + 1]);
                        part.evidence.retained_edges[first_factor + 1] = output.evidence.retained_edges[first_factor + 1];
                        part.evidence.ordering_nanoseconds += output.evidence.ordering_nanoseconds;
                        part.evidence.assignment_nanoseconds += output.evidence.assignment_nanoseconds;
                    } else {
                        for (std::size_t i = 0; i < combined.size(); ++i) assign(part, combined[i], i, workspace);
                    }
                    part.evidence.scored_candidates += scored;
                    part.evidence.enumerated_candidates += counts[13];
                } else {
                    const std::uint8_t display = 0;
                    const TransformSpec empty{};
                    NativePairPlan reducer(cursor, 1, &spec, &display, nullptr, 0, nullptr, 0, nullptr, 0, &empty, graph_budget);
                    reducer.bind_bbo({static_cast<std::int64_t>(specifications.size()), specifications.data()}, graph_budget);
                    cursor.advance(INT64_MAX, counts.data(), [&](const CandidateRow& row, std::int64_t) {
                        reducer.local.consume(row);
                        reducer.consume_bbo(row);
                    });
                    for (std::size_t i = 0; i < specifications.size(); ++i) {
                        auto graph = LegacyBboEdges{reducer.bbos[i]->graph};
                        assign(part, graph, i, memory_limit - graph_budget);
                    }
                }
            });
            return part;
        };
        const auto run_unified_sides = [&](std::int64_t memory_limit, const std::array<std::int64_t, 2>& side_windows) {
            PartitionResult part;
            if (!action_ranges.empty()) memory_limit -= action_ranges.capacity() * sizeof(BboActionRange);
            if (quote_windows) memory_limit -= quote_windows->retained();
            const auto graph_budget = memory_limit / 2;
            with_prepared_candidate_cursor(stock, options, [&](CandidateCursor& cursor) {
                if (cursor.p.orders > INT32_MAX || cursor.p.cancels > INT32_MAX) {
                    throw std::length_error("opening BBO axes exceed native ranks");
                }
                const auto graph_started = std::chrono::steady_clock::now();
                std::vector<std::int32_t> axis_rank(cursor.p.orders);
                for (std::int64_t pos = 0; pos < cursor.p.axis_count; ++pos) {
                    axis_rank[cursor.p.integer[StockColumns::axis][pos]] = static_cast<std::int32_t>(pos);
                }
                const auto heavy = side_windows[1] > side_windows[0] ? 1 : 0;
                const auto total_windows = side_windows[0] + side_windows[1];
                const auto total_target_chunks = total_windows < 4'096
                    ? std::ptrdiff_t{2} : std::clamp<std::ptrdiff_t>(total_windows / 3'000'000, 32, 64);
                constexpr int max_workers = 16;
                const auto batch_pair_limit = use_replacement_batch
                    ? BboReplacementBatch::pairs_for_workspace(graph_budget / (2 * max_workers),
                        max_replacement_quotes, specs.size()) : 0;
                const auto target_pairs = std::clamp<std::int64_t>(batch_pair_limit * 3 / 4, 1, 1'500'000);
                std::array<std::vector<std::int64_t>, 2> side_bounds;
                for (std::size_t s = 0; s < 2; ++s) {
                    if (side_windows[s] <= 0) continue;
                    std::ptrdiff_t target_chunks = 1;
                    if (use_replacement_batch) {
                        const auto minimum = static_cast<int>(s) == heavy && total_windows >= 4'096 ? 16 : 1;
                        target_chunks = std::clamp<std::ptrdiff_t>(1 + (side_windows[s] - 1) / target_pairs, minimum, 4096);
                    } else if (total_windows >= 4'096) {
                        const auto share = static_cast<std::ptrdiff_t>(
                            (total_target_chunks * side_windows[s] + total_windows - 1) / total_windows);
                        if (static_cast<int>(s) == heavy) {
                            target_chunks = std::clamp<std::ptrdiff_t>(share, 16, 64);
                        } else if (side_windows[s] >= 16'384) {
                            target_chunks = std::clamp<std::ptrdiff_t>(share, 2, 16);
                        } else {
                            target_chunks = 1;
                        }
                    }
                    side_bounds[s] = bbo_replacement_bounds(cursor.p, s == 0 ? Side::buy : Side::sell,
                        first_either, target_chunks, batch_pair_limit);
                }
                using PriorActions = std::array<BboActionCandidate, 2>;
                struct UnifiedChunk {
                    std::size_t side = 0;
                    std::size_t side_rank = 0;
                    std::int64_t axis_begin = 0, axis_end = 0;
                    std::int64_t work = 0;
                    std::vector<std::int32_t> cancels;
                    std::vector<OpeningBboEdges> graphs;
                    std::int64_t accounted = 0;
                };
                std::vector<UnifiedChunk> chunks;
                std::array<std::size_t, 2> side_chunk_offset{0, 0};
                std::array<std::size_t, 2> side_chunk_count{0, 0};
                const auto bounds_bytes = static_cast<std::int64_t>(
                    (side_bounds[0].capacity() + side_bounds[1].capacity()) * sizeof(std::int64_t));
                chunks.reserve(side_bounds[0].size() + side_bounds[1].size());
                for (std::size_t s = 0; s < 2; ++s) {
                    side_chunk_offset[s] = chunks.size();
                    if (side_bounds[s].size() < 2) continue;
                    const auto count = side_bounds[s].size() - 1;
                    side_chunk_count[s] = count;
                    for (std::size_t k = 0; k < count; ++k) {
                        chunks.push_back({s, k, side_bounds[s][k], side_bounds[s][k + 1], 0, {}, {}, 0});
                    }
                }
                const auto* win_begin = cursor.p.integer[StockColumns::window_start];
                const auto* win_end = cursor.p.integer[StockColumns::window_end];
                const auto* win_owner = cursor.p.integer[StockColumns::cancel_owner];
                const auto* win_time = cursor.p.integer[StockColumns::cancel_time];
                std::vector<std::size_t> dispatch_order;
                dispatch_order.reserve(chunks.size());
                SharedByteBudget total_retained(graph_budget);
                total_retained.reserve(bounds_bytes + static_cast<std::int64_t>(axis_rank.capacity() * sizeof(std::int32_t)
                    + chunks.capacity() * sizeof(UnifiedChunk) + dispatch_order.capacity() * sizeof(std::size_t)));
                for (std::int64_t cancel = 0; cancel < cursor.p.cancels; ++cancel) {
                    if (first_either[cancel] > win_time[cancel] || win_begin[cancel] >= win_end[cancel]) continue;
                    const std::size_t s = cursor.p.side[win_owner[cancel]] == static_cast<std::int8_t>(Side::sell) ? 1 : 0;
                    const auto& b = side_bounds[s];
                    if (b.size() < 2) continue;
                    const auto low = win_begin[cancel], high = win_end[cancel];
                    if (high <= b.front() || low >= b.back()) continue;
                    const auto clamped_low = std::max(low, b.front());
                    auto k = static_cast<std::size_t>(
                        std::upper_bound(b.begin(), b.end(), clamped_low) - b.begin() - 1);
                    const auto limit_k = b.size() - 1;
                    for (; k < limit_k && b[k] < high; ++k) {
                        auto& chunk = chunks[side_chunk_offset[s] + k];
                        if (chunk.cancels.size() == chunk.cancels.capacity()) {
                            const auto old_capacity = chunk.cancels.capacity();
                            const auto capacity = std::max<std::size_t>(1, 2 * old_capacity);
                            total_retained.reserve(capacity * sizeof(std::int32_t));
                            chunk.cancels.reserve(capacity);
                            total_retained.release(old_capacity * sizeof(std::int32_t));
                        }
                        chunk.cancels.push_back(static_cast<std::int32_t>(cancel));
                        chunk.work += std::min(high, b[k + 1]) - std::max(low, b[k]);
                    }
                }
                for (auto& bounds : side_bounds) std::vector<std::int64_t>().swap(bounds);
                total_retained.release(bounds_bytes);
                for (std::size_t i = 0; i < chunks.size(); ++i) {
                    if (!chunks[i].cancels.empty()) dispatch_order.push_back(i);
                }
                if (dispatch_order.empty()) return;
                std::int64_t total_chunk_work = 0;
                for (const auto idx : dispatch_order) total_chunk_work += chunks[idx].work;
                const auto avg_chunk_work = total_chunk_work / static_cast<std::int64_t>(dispatch_order.size());
                // Promote genuine outlier chunks first to prevent straggler tails, while keeping
                // remaining chunks in heavy-side-first temporal order to preserve action-cache locality.
                std::stable_sort(dispatch_order.begin(), dispatch_order.end(), [&](std::size_t a, std::size_t b) {
                    const bool a_outlier = chunks[a].work > avg_chunk_work * 2;
                    const bool b_outlier = chunks[b].work > avg_chunk_work * 2;
                    if (a_outlier != b_outlier) return a_outlier;
                    if (a_outlier && chunks[a].work != chunks[b].work) return chunks[a].work > chunks[b].work;
                    const bool a_heavy = static_cast<int>(chunks[a].side) == heavy;
                    const bool b_heavy = static_cast<int>(chunks[b].side) == heavy;
                    if (a_heavy != b_heavy) return a_heavy;
                    return chunks[a].side_rank < chunks[b].side_rank;
                });
                const auto fixed_overhead = total_retained.used();
                const auto worker_scan_bytes = (4LL << 20) + cursor.p.cancels * 16 + 32768;
                auto desired_workers = std::min<std::ptrdiff_t>(max_workers, std::ssize(dispatch_order));
                while (desired_workers > 1
                        && fixed_overhead + desired_workers * worker_scan_bytes >= graph_budget / 2) {
                    --desired_workers;
                }
                opening_cpp::OpeningWorkerLease scan_permits(idle_slots, static_cast<int>(desired_workers - 1));
                const auto worker_count = scan_permits.count();
                const auto cache_budget = std::max<std::int64_t>(0,
                    graph_budget / 3 - fixed_overhead - worker_count * worker_scan_bytes);
                const auto fallback_action_slots = OpeningBboWindow::choose_action_cache(max_action_quotes, worker_count,
                    static_cast<std::int64_t>(specs.size()), cache_budget);
                const auto action_slots = use_replacement_batch ? std::min<std::int64_t>(fallback_action_slots, 256)
                    : fallback_action_slots;
                const auto worker_cache_bytes = static_cast<std::int64_t>(specs.size())
                    * OpeningBboWindow::workspace(max_action_quotes, action_slots);
                const auto extra_action_bytes = static_cast<std::int64_t>(specs.size())
                    * OpeningBboWindow::workspace(max_action_quotes, fallback_action_slots) - worker_cache_bytes;
                total_retained.reserve(worker_count * (worker_scan_bytes + worker_cache_bytes));
                const auto directory_bytes = BboCancelQuoteCache::directory_bytes(cursor.p.cancels);
                std::optional<BboCancelQuoteCache> cancel_quotes;
                if (use_replacement_batch && directory_bytes <= graph_budget / 16 && total_retained.try_reserve(directory_bytes)) {
                    cancel_quotes.emplace(cursor.p.cancels, graph_budget / 8, total_retained);
                }
                if (trace) {
                    std::osyncstream(std::clog) << "SZSE344_BBO_UNIFIED_WORKERS " << worker_count << " "
                        << dispatch_order.size() << " " << action_slots << " "
                        << side_windows[0] << " " << side_windows[1] << std::endl;
                }
                struct WorkerTotals {
                    std::int64_t enumerated = 0, scored = 0, dominated = 0, partially_dominated = 0;
                    std::int64_t batch_chunks = 0, fallback_chunks = 0;
                    std::array<std::int64_t, 2> action_hits{};
                    BboReplacementStats replacement;
                };
                std::vector<WorkerTotals> worker_totals(static_cast<std::size_t>(worker_count));
                opening_cpp::OpeningBlockQueue next_chunk;
                std::atomic<bool> failed{false};
                std::mutex error_mutex;
                std::exception_ptr first_exception;
                const auto& settings = specs.front();
                const auto run_worker = [&](std::size_t worker_id) {
                    std::int64_t admitted_action_bytes = 0;
                    try {
                        std::array<OpeningBboWindow, 2> kernels{
                            OpeningBboWindow(quote_axes, quote_positions, action_slots),
                            OpeningBboWindow(quote_axes, quote_positions, action_slots)};
                        SaturationCache<64> price_retreat{};
                        SaturationCache<1024> quantity_retreat{};
                        std::vector<std::int64_t> lower(cursor.p.cancels), upper(cursor.p.cancels), selected_scratch;
                        auto& stats = worker_totals[worker_id];
                        while (!failed.load(std::memory_order_relaxed)) {
                            const auto slot_index = next_chunk.claim();
                            if (slot_index >= dispatch_order.size()) break;
                            auto& chunk = chunks[dispatch_order[slot_index]];
                            const Side chunk_side = chunk.side == 0 ? Side::buy : Side::sell;
                            kernels[0].reset_active();
                            kernels[1].reset_active();
                            std::vector<PriorActions> prior;
                            auto release_chunk_temps = [&] {
                                for (auto& graph : chunk.graphs) graph.finish();
                                std::vector<PriorActions>().swap(prior);
                                const auto graph_objects = static_cast<std::int64_t>(chunk.graphs.capacity() * sizeof(OpeningBboEdges));
                                const auto kept = std::accumulate(chunk.graphs.begin(), chunk.graphs.end(), graph_objects,
                                    [](std::int64_t bytes, const auto& graph) { return bytes + graph.retained(); });
                                if (chunk.accounted > kept) {
                                    total_retained.release(chunk.accounted - kept);
                                    chunk.accounted = kept;
                                }
                            };
                            try {
                                const auto orders_in_chunk = chunk.axis_end - chunk.axis_begin;
                                const auto batch_bytes = BboReplacementBatch::workspace(orders_in_chunk,
                                    std::min(chunk.work, BboReplacementBatch::maximum_pairs), max_replacement_quotes, specs.size());
                                const bool replacement_batch = use_replacement_batch
                                    && chunk.work <= BboReplacementBatch::maximum_pairs
                                    && batch_bytes <= graph_budget / (2 * worker_count)
                                    && total_retained.try_reserve(batch_bytes);
                                if (!replacement_batch && extra_action_bytes && !admitted_action_bytes
                                        && total_retained.try_reserve(extra_action_bytes)) {
                                    admitted_action_bytes = extra_action_bytes;
                                    for (auto& kernel : kernels) kernel.reset_action_cache(fallback_action_slots);
                                }
                                stats.batch_chunks += replacement_batch;
                                stats.fallback_chunks += !replacement_batch;
                                const auto release_batch_bytes = [&](SharedByteBudget* budget) { budget->release(batch_bytes); };
                                const std::unique_ptr<SharedByteBudget, decltype(release_batch_bytes)> temporary(
                                    replacement_batch ? &total_retained : nullptr, release_batch_bytes);
                                const auto prior_bytes = orders_in_chunk * static_cast<std::int64_t>(sizeof(PriorActions));
                                if (!replacement_batch && (large_graph || !action_ranges.empty())
                                        && prior_bytes <= graph_budget / 16
                                        && total_retained.try_reserve(prior_bytes)) {
                                    prior.resize(orders_in_chunk);
                                    chunk.accounted += static_cast<std::int64_t>(prior.capacity() * sizeof(PriorActions));
                                }
                                const auto graph_objects = static_cast<std::int64_t>(specs.size() * sizeof(OpeningBboEdges));
                                total_retained.reserve(graph_objects);
                                chunk.accounted += graph_objects;
                                chunk.graphs.reserve(specs.size());
                                for (const auto& specification : specs) {
                                    auto& graph = chunk.graphs.emplace_back(cursor.p,
                                        std::max<std::int64_t>(1, memory_limit / 128));
                                    const auto init_bytes = graph.retained();
                                    total_retained.reserve(init_bytes);
                                    chunk.accounted += init_bytes;
                                    const auto index_budget = std::min<std::int64_t>(
                                        total_retained.available() / std::max<std::int64_t>(1, worker_count * 4),
                                        graph_budget / 8);
                                    if (!replacement_batch) {
                                        chunk.accounted += graph.index_replacement_windows(quote_axes, quote_positions,
                                            specification, &chunk_side, options.wall_limit_ns, index_budget,
                                            quote_windows ? &*quote_windows : nullptr, axis_rank,
                                            chunk.axis_begin, chunk.axis_end, &total_retained);
                                    }
                                }
                                const auto admit = [&](std::int64_t extra) {
                                    total_retained.reserve(extra);
                                    chunk.accounted += extra;
                                };
                                const auto reclaim = [&](std::int64_t freed) {
                                    total_retained.release(freed);
                                    chunk.accounted -= freed;
                                };
                                CandidateCounts chunk_counts{};
                                std::optional<BboReplacementBatch> batch;
                                if (replacement_batch) {
                                    batch.emplace(cursor.p, axis_rank, chunk.axis_begin, chunk.axis_end,
                                        chunk.work, settings, action_ranges, *quote_windows, quote_axes, quote_positions,
                                        first_quotes, 0, specs.size(), cancel_quotes ? &*cancel_quotes : nullptr);
                                }
                                scan_bbo_replacement_chunk(cursor, axis_rank, chunk.axis_begin, chunk.axis_end,
                                    chunk.cancels, lower, upper, selected_scratch, spec, chunk_counts,
                                    [&](const auto& candidate, const auto& scored_comp, double chase) {
                                        ++stats.scored;
                                        const auto& row = candidate.response;
                                        const double score = scored_comp.score;
                                        if (batch) {
                                            batch->collect(row, score, chase);
                                            return;
                                        }
                                        const auto old = cursor.p.integer[StockColumns::cancel_owner][row.cancel];
                                        if (!settings.is_limit[old] || !(settings.old_price[old] > 0.0)
                                                || !std::isfinite(score) || !(score > settings.penalty)) return;
                                        const auto submit = cursor.p.integer[StockColumns::submit_time][row.replacement];
                                        const auto time = std::min(cursor.p.integer[StockColumns::cancel_time][row.cancel], submit);
                                        const auto directed = std::isfinite(row.directed_price) ? row.directed_price : 0.0;
                                        const auto quantity = cursor.p.floating[StockColumns::remaining_before][row.cancel];
                                        const auto submitted = cursor.p.floating[StockColumns::submit_qty][row.replacement];
                                        const auto reduction = quantity > 0.0 ? std::max(quantity - submitted, 0.0) / quantity : 0.0;
                                        const auto retreat = std::max(
                                            price_retreat.get(std::max(-directed, 0.0), settings.profile->price),
                                            quantity_retreat.get(reduction, settings.profile->quantity));
                                        std::array amplitude{std::isfinite(chase) ? std::clamp(score * chase, 0.0, 1.0) : 0.0,
                                                                   std::clamp(score * retreat, 0.0, 1.0)};
                                        const auto active = static_cast<unsigned>(amplitude[0] > settings.penalty)
                                            | (static_cast<unsigned>(amplitude[1] > settings.penalty) << 1);
                                        if (!active) return;
                                        const auto submit_sequence = cursor.p.integer[StockColumns::submit_seq][row.replacement];
                                        const auto sequence = std::min(cursor.p.integer[StockColumns::cancel_seq][row.cancel], submit_sequence);
                                        const bool buy = cursor.p.side[old] == 1;
                                        unsigned quote_sides = 0;
                                        for (std::size_t i = 0; i < specs.size(); ++i) {
                                            quote_sides |= static_cast<unsigned>(first_quotes[i][row.cancel] <= time) << i;
                                        }
                                        if (!quote_sides) return;
                                        std::array<BboActionCandidate*, 2> remember{};
                                        const bool replacement_action = time == submit && sequence == submit_sequence;
                                        const auto* range = replacement_action && !action_ranges.empty()
                                            ? &action_ranges[row.replacement] : nullptr;
                                        if (!prior.empty() && replacement_action) {
                                            const auto rank = axis_rank[row.replacement] - chunk.axis_begin;
                                            auto& slot_prior = prior[rank];
                                            const BboActionCandidate action_cand{old, amplitude, quote_sides};
                                            auto covered = active & slot_prior[0].covered_amplitudes(
                                                action_cand, settings, ids.data(), time, sequence, buy, range);
                                            if (covered != active) {
                                                covered |= active & slot_prior[1].covered_amplitudes(
                                                    action_cand, settings, ids.data(), time, sequence, buy, range);
                                            }
                                            if (covered == active) {
                                                ++stats.dominated;
                                                return;
                                            }
                                            stats.partially_dominated += covered != 0;
                                            for (std::size_t kind = 0; kind < slot_prior.size(); ++kind) {
                                                const auto bit = 1U << kind;
                                                if (covered & bit) {
                                                    amplitude[kind] = 0.0;
                                                    continue;
                                                }
                                                if (!(active & bit)) continue;
                                                auto& previous = slot_prior[kind];
                                                if (previous.old < 0 || amplitude[kind] > previous.amplitude[kind]
                                                        || (amplitude[kind] == previous.amplitude[kind]
                                                            && ids[old] < ids[previous.old])) {
                                                    remember[kind] = &previous;
                                                }
                                            }
                                        }
                                        for (std::size_t i = 0; i < specs.size(); ++i) {
                                            if (quote_sides & (1U << i)) {
                                                const auto& spec_i = specs[i];
                                                auto& graph = chunk.graphs[i];
                                                bbo_sweep::QuoteWindow window{};
                                                if (quote_windows) {
                                                    const bool cancelled_first = time < submit;
                                                    window = quote_windows->action(buy == spec_i.own, cancelled_first,
                                                        cancelled_first ? row.cancel : row.replacement);
                                                }
                                                kernels[i].consume(spec_i, row, old, time, sequence, buy, amplitude, range,
                                                    quote_windows ? &window : nullptr, graph.has_incumbents(row.replacement),
                                                    [&](auto tile) { return graph.lower_bound(row.replacement, tile); },
                                                    [&](auto event, const auto& edge, auto value, auto ts, auto seq) {
                                                        graph.insert(event, edge, value, ts, seq, admit, reclaim);
                                                    });
                                            }
                                        }
                                        for (auto* slot : remember) if (slot) *slot = {old, amplitude, quote_sides};
                                    }, response.price, &chunk_side, first_either);
                                if (batch) {
                                    batch->drain(specs, chunk.graphs, kernels, admit, reclaim, stats.replacement);
                                    batch.reset();
                                }
                                stats.enumerated += chunk_counts[13];
                                const auto cancel_bytes = static_cast<std::int64_t>(chunk.cancels.capacity() * sizeof(std::int32_t));
                                std::vector<std::int32_t>().swap(chunk.cancels);
                                total_retained.release(cancel_bytes);
                                release_chunk_temps();
                            } catch (...) {
                                std::vector<PriorActions>().swap(prior);
                                std::vector<OpeningBboEdges>().swap(chunk.graphs);
                                total_retained.release(chunk.accounted);
                                chunk.accounted = 0;
                                throw;
                            }
                        }
                        stats.action_hits = {kernels[0].action_hits(), kernels[1].action_hits()};
                    } catch (...) {
                        failed.store(true, std::memory_order_relaxed);
                        std::lock_guard lock(error_mutex);
                        if (!first_exception) first_exception = std::current_exception();
                    }
                    total_retained.release(admitted_action_bytes);
                };
                opening_cpp::run_opening_workers(worker_count, run_worker);
                scan_permits.release();
                if (first_exception) std::rethrow_exception(first_exception);
                if (cancel_quotes) {
                    cancel_quotes.reset();
                    total_retained.release(directory_bytes);
                }
                std::int64_t total_enumerated = 0, total_scored = 0;
                std::int64_t batch_chunks = 0, fallback_chunks = 0;
                std::array<std::int64_t, 2> total_hits{};
                BboReplacementStats replacement_stats;
                for (const auto& stats : worker_totals) {
                    total_enumerated += stats.enumerated;
                    total_scored += stats.scored;
                    batch_chunks += stats.batch_chunks;
                    fallback_chunks += stats.fallback_chunks;
                    total_hits[0] += stats.action_hits[0];
                    total_hits[1] += stats.action_hits[1];
                    replacement_stats.candidates += stats.replacement.candidates;
                    replacement_stats.pruned += stats.replacement.pruned;
                }
                // Each of the four graphs retains its original chunk order. The record
                // blocks transfer ownership without allocating a second copy of the edges.
                std::array<std::array<std::optional<OpeningBboEdges>, 2>, 2> combined;
                opening_cpp::OpeningWorkerLease merge_permits(idle_slots, total_scored >= 1'000'000 ? 3 : 0);
                opening_cpp::score_opening_blocks(4, merge_permits, 1, [&](int, std::size_t index) {
                    const auto s = index / 2, f = index % 2;
                    auto& graph = combined[s][f].emplace(cursor.p, std::max<std::int64_t>(1, memory_limit / 128));
                    graph.finish();
                    for (std::size_t k = 0; k < side_chunk_count[s]; ++k) {
                        auto& chunk = chunks[side_chunk_offset[s] + k];
                        if (!chunk.graphs.empty()) graph.append_disjoint(chunk.graphs[f]);
                    }
                });
                merge_permits.release();
                std::vector<UnifiedChunk>().swap(chunks);
                std::vector<std::int32_t>().swap(axis_rank);
                std::int64_t retained_bytes = 0;
                for (std::size_t s = 0; s < 2; ++s) {
                    for (std::size_t f = 0; f < 2; ++f) retained_bytes += combined[s][f]->retained();
                }
                if (trace) {
                    if (use_replacement_batch) {
                        std::osyncstream(std::clog) << "SZSE344_BBO_REPLACEMENT_OUTER "
                            << replacement_stats.candidates << " " << replacement_stats.pruned << " "
                            << batch_chunks << " " << fallback_chunks << std::endl;
                    }
                    const auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(
                        std::chrono::steady_clock::now() - graph_started).count();
                    std::osyncstream(std::clog) << "SZSE344_BBO_GRAPH_UNIFIED " << elapsed << " "
                        << combined[0][0]->count + combined[1][0]->count << " "
                        << combined[0][1]->count + combined[1][1]->count << " "
                        << retained_bytes << " " << total_hits[0] << " " << total_hits[1] << std::endl;
                }
                if (retained_bytes > memory_limit) {
                    throw OpeningBboGraphBudget("opening BBO combined edges exceed the recorded byte budget");
                }
                const auto workspace = memory_limit - retained_bytes;
                const auto axis_workspace = 64 * static_cast<std::int64_t>(stock.side.size() + moves.size())
                    + (2LL << 20);
                struct SolveTask {
                    std::size_t side, factor;
                    std::int64_t needed;
                };
                std::vector<SolveTask> tasks;
                tasks.reserve(4);
                for (std::size_t s = 0; s < 2; ++s) {
                    for (std::size_t f = 0; f < 2; ++f) {
                        if (combined[s][f]->count > 0) {
                            tasks.push_back({s, f, 128 * combined[s][f]->count + axis_workspace});
                        }
                    }
                }
                std::stable_sort(tasks.begin(), tasks.end(), [](const auto& a, const auto& b) {
                    return a.needed > b.needed;
                });
                std::ptrdiff_t max_concurrent_solves = 1;
                if (tasks.size() > 1) {
                    std::int64_t top_sum = 0;
                    for (std::size_t k = 0; k < tasks.size(); ++k) {
                        top_sum += tasks[k].needed;
                        if (top_sum <= workspace) max_concurrent_solves = static_cast<std::ptrdiff_t>(k + 1);
                        else break;
                    }
                }
                std::ptrdiff_t borrowed_solve = 0;
                const auto release_solve = [&](auto* slots) { if (borrowed_solve > 0) slots->release(borrowed_solve); };
                std::unique_ptr<std::counting_semaphore<16>, decltype(release_solve)> solve_permits(idle_slots, release_solve);
                if (idle_slots) {
                    while (borrowed_solve + 1 < max_concurrent_solves && idle_slots->try_acquire()) ++borrowed_solve;
                }
                const auto solve_workers = 1 + borrowed_solve;
                const auto large_solves = std::count_if(tasks.begin(), tasks.end(), [&](const auto& task) {
                    return combined[task.side][task.factor]->count >= bbo_parallel_csr_edges;
                });
                const auto active_large = std::max<std::ptrdiff_t>(1, std::min(solve_workers, large_solves));
                const auto csr_workers = static_cast<int>(1 + 15 / active_large);
                if (trace && !tasks.empty()) {
                    std::osyncstream(std::clog) << "SZSE344_BBO_ASSIGN_WORKERS " << solve_workers << std::endl;
                }
                std::array<std::array<PartitionResult, 2>, 2> solved;
                if (!tasks.empty()) {
                    opening_cpp::OpeningBlockQueue next_task;
                    std::atomic<bool> solve_failed{false};
                    std::mutex solve_error_mutex;
                    std::exception_ptr solve_exception;
                    const auto run_solve = [&] {
                        try {
                            while (!solve_failed.load(std::memory_order_relaxed)) {
                                const auto idx = next_task.claim();
                                if (idx >= tasks.size()) break;
                                const auto& task = tasks[idx];
                                auto& output = solved[task.side][task.factor];
                                const auto& graph = *combined[task.side][task.factor];
                                output.evidence.retained_edges[task.factor] = graph.count;
                                const auto task_workspace = solve_workers == 1 ? workspace : task.needed;
                                output.matches[task.factor] = solve_bbo_graph(graph, stock, moves, penalty,
                                    static_cast<std::int64_t>(task.factor), task_workspace, output.evidence, idle_slots, csr_workers);
                            }
                        } catch (...) {
                            solve_failed.store(true, std::memory_order_relaxed);
                            std::lock_guard lock(solve_error_mutex);
                            if (!solve_exception) solve_exception = std::current_exception();
                        }
                    };
                    {
                        const auto release_one = [](auto* slots) { slots->release(); };
                        std::vector<std::jthread> helpers;
                        helpers.reserve(solve_workers - 1);
                        for (std::ptrdiff_t worker = 1; worker < solve_workers; ++worker) {
                            std::unique_ptr<std::counting_semaphore<16>, decltype(release_one)> slot(idle_slots, release_one);
                            --borrowed_solve;
                            helpers.emplace_back([&, slot = std::move(slot)]() mutable {
                                const auto held = std::move(slot);
                                run_solve();
                            });
                        }
                        run_solve();
                    }
                    solve_permits.reset();
                    if (solve_exception) std::rethrow_exception(solve_exception);
                }
                // Deterministic merge order: Buy (side 0) first, then Sell (side 1).
                for (std::size_t s = 0; s < 2; ++s) {
                    for (std::size_t f = 0; f < 2; ++f) {
                        auto& src = solved[s][f];
                        part.evidence.retained_edges[f] += src.evidence.retained_edges[f];
                        part.evidence.ordering_nanoseconds += src.evidence.ordering_nanoseconds;
                        part.evidence.assignment_nanoseconds += src.evidence.assignment_nanoseconds;
                        auto& dst = part.matches[f];
                        if (dst.empty()) dst = std::move(src.matches[f]);
                        else dst.insert(dst.end(), src.matches[f].begin(), src.matches[f].end());
                    }
                }
                part.evidence.scored_candidates += total_scored;
                part.evidence.enumerated_candidates += total_enumerated;
            });
            return part;
        };
        const auto merge = [](OpeningBboMatches& evidence, auto& output, PartitionResult&& part) {
            evidence.ordering_nanoseconds += part.evidence.ordering_nanoseconds;
            evidence.assignment_nanoseconds += part.evidence.assignment_nanoseconds;
            evidence.scored_candidates += part.evidence.scored_candidates;
            evidence.enumerated_candidates += part.evidence.enumerated_candidates;
            for (std::size_t factor = 0; factor < part.matches.size(); ++factor) {
                evidence.retained_edges[factor] += part.evidence.retained_edges[factor];
                auto& matches = output[factor];
                if (matches.empty()) matches = std::move(part.matches[factor]);
                else matches.insert(matches.end(), part.matches[factor].begin(), part.matches[factor].end());
            }
        };
        const auto append = [&](PartitionResult&& part) { merge(result, matches_by_factor, std::move(part)); };
        const auto run_side = [&](Side side, std::int64_t memory_limit, std::ptrdiff_t graph_helpers) {
            auto side_specs = specs;
            for (auto& specification : side_specs) specification.cache_budget = memory_limit / 16;
            const auto build = [&](std::span<const BboSpec> selected, std::size_t first) {
                for (auto helpers = graph_helpers; helpers && idle_slots;) {
                    try {
                        return process(selected, first, &side, memory_limit, helpers);
                    } catch (const OpeningBboGraphBudget&) {
                        // Fewer shards leave more budget per replacement partition.
                        helpers = helpers > default_graph_helpers ? default_graph_helpers : 0;
                        if (trace) {
                            std::osyncstream(std::clog) << (helpers ? "SZSE344_BBO_RETRY_WORKERS " : "SZSE344_BBO_SERIAL ")
                                << static_cast<int>(side) << " " << first << std::endl;
                        }
                    }
                }
                return process(selected, first, &side, memory_limit);
            };
            try {
                return build(side_specs, 0);
            } catch (const OpeningBboGraphBudget&) {
                if (trace) std::osyncstream(std::clog) << "SZSE344_BBO_SPLIT " << static_cast<int>(side) << std::endl;
            }
            // A failed attempt may have solved one factor already. Only merge completed partitions.
            auto part = build({&side_specs[0], 1}, 0);
            merge(part.evidence, part.matches, build({&side_specs[1], 1}, 1));
            return part;
        };
        if (response.production_math && response.memory_limit > 2LL * 1024 * 1024 * 1024) {
            const auto& owner = stock.integer[StockColumns::cancel_owner];
            const auto& cancel_time = stock.integer[StockColumns::cancel_time];
            const auto& begin = stock.integer[StockColumns::window_start];
            const auto& end = stock.integer[StockColumns::window_end];
            std::array<std::int64_t, 2> side_windows{};
            for (std::size_t cancel = 0; cancel < owner.size(); ++cancel) {
                if (first_either[cancel] <= cancel_time[cancel]) {
                    side_windows[stock.side[owner[cancel]] == static_cast<int>(Side::sell)] += end[cancel] - begin[cancel];
                }
            }
            if (idle_slots || use_replacement_batch) {
                try {
                    append(run_unified_sides(response.memory_limit, side_windows));
                } catch (const OpeningBboGraphBudget&) {
                    if (trace) std::osyncstream(std::clog) << "SZSE344_BBO_UNIFIED_FALLBACK" << std::endl;
                    append(run_side(Side::buy, response.memory_limit, default_graph_helpers));
                    append(run_side(Side::sell, response.memory_limit, default_graph_helpers));
                }
            } else {
                append(run_side(Side::buy, response.memory_limit, 0));
                append(run_side(Side::sell, response.memory_limit, 0));
            }
        } else {
            try {
                auto part = process(specs, 0, nullptr, response.memory_limit, 0, links);
                if (links && std::getenv("SIRUI_SZSE344_VERIFY_SHARED_BBO")) {
                    const auto reference = process(specs, 0, nullptr, response.memory_limit);
                    const auto key = [](const OpeningBboMatch& match) {
                        return std::tuple(match.factor, match.event_sequence, match.side, match.old_id, match.new_id,
                            match.action_time, match.action_sequence, match.new_time, match.new_sequence,
                            std::bit_cast<std::uint64_t>(match.score));
                    };
                    bool exact = part.evidence.retained_edges == reference.evidence.retained_edges
                        && part.evidence.scored_candidates == reference.evidence.scored_candidates
                        && part.evidence.enumerated_candidates == reference.evidence.enumerated_candidates;
                    for (std::size_t i = 0; i < part.matches.size(); ++i) {
                        exact = exact && std::equal(part.matches[i].begin(), part.matches[i].end(),
                            reference.matches[i].begin(), reference.matches[i].end(),
                            [&](const auto& left, const auto& right) { return key(left.match) == key(right.match); });
                    }
                    if (!exact) throw std::logic_error("shared BBO scan differs from the separate scan");
                    std::osyncstream(std::clog) << "SZSE344_BBO_SHARED_CHECK "
                        << part.evidence.scored_candidates << " " << part.matches[0].size() << " "
                        << part.matches[1].size() << std::endl;
                }
                append(std::move(part));
            } catch (const OpeningBboGraphBudget&) {
                if (!response.production_math) throw;
                if (trace) std::osyncstream(std::clog) << "SZSE344_BBO_SPLIT_SIDES" << std::endl;
                append(run_side(Side::buy, response.memory_limit, 0));
                append(run_side(Side::sell, response.memory_limit, 0));
            }
        }
    }
    result.rows.reserve(matches_by_factor[0].size() + matches_by_factor[1].size());
    std::vector<std::array<std::int32_t, 2>> matched_orders;
    if (sink) matched_orders.reserve(result.rows.capacity());
    for (const auto& matches : matches_by_factor) {
        for (const auto& located : matches) {
            result.rows.push_back(located.match);
            if (sink) matched_orders.push_back(located.orders);
        }
    }
    if (sink) {
        std::array<std::vector<DirectionalContribution>, 2> contributions;
        for (auto& row : contributions) {
            for (auto ts : submit_time) row.push_back({0.0, ts});
        }
        std::vector<std::size_t> order(result.rows.size());
        std::iota(order.begin(), order.end(), 0);
        std::stable_sort(order.begin(), order.end(), [&](auto a, auto b) {
            const auto key = [&](auto i) {
                const auto& match = result.rows[i];
                return std::tuple(match.factor, -match.score, match.action_time, match.action_sequence);
            };
            return key(a) < key(b);
        });
        for (const bool replacement : {false, true}) {
            std::array<std::vector<bool>, 2> seen{std::vector<bool>(ids.size()), std::vector<bool>(ids.size())};
            for (auto i : order) {
                const auto& match = result.rows[i];
                const auto pos = matched_orders[i][replacement];
                if (seen[match.factor][pos]) continue;
                seen[match.factor][pos] = true;
                auto& score = contributions[match.factor][pos];
                score.value = std::max(score.value, match.score);
                score.anchor = std::max(match.action_time, match.new_time);
            }
        }
        const auto start = day + opening_time;
        const auto end = start + 300000000000LL;
        for (std::size_t i = 0; i < ids.size(); ++i) {
            for (std::size_t factor = 0; factor < contributions.size(); ++factor) {
                const auto& score = contributions[factor][i];
                const auto observed = score.anchor >= start && score.anchor < end && score.anchor <= end - horizon_ns;
                sink(ids[i], factor, observed ? score.value : 0.0, observed);
            }
        }
    }
    return result;
}
#endif

TemplateActions opening_template_actions(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, CandidateOptions candidates, std::span<const std::byte> signature, const TemplateOptions& options,
    const OpeningCandidateStock* prepared, std::counting_semaphore<16>* idle_slots,
    const OpeningTemplateActionSeed* template_seed) {
    if (signature.size() != signature_bytes || options.memory_limit <= 0) {
        throw std::invalid_argument("invalid opening template action configuration");
    }
    Signature spec;
    std::memcpy(&spec, signature.data(), signature.size());
    score_opening_edges({}, signature);
    if (spec.include_price || spec.sequence || spec.quantity_source != 1) {
        throw std::invalid_argument("opening template actions require the price-free residual link");
    }
    candidates.capture_fifo = true;
    validate_candidate_options(candidates);
    StockColumns owned;
    const auto& stock = scoring_columns(prepared, owned, candidates, [&] {
        return prepare(events, plan, day, candidates, nullptr, false, false, true);
    });
    const auto& ids = stock.integer[StockColumns::order_id];
    const auto& submit_time = stock.integer[StockColumns::submit_time];
    const auto& submit_sequence = stock.integer[StockColumns::submit_seq];
    const auto& cancel_owner = stock.integer[StockColumns::cancel_owner];
    const auto& cancel_time = stock.integer[StockColumns::cancel_time];
    const auto& cancel_sequence = stock.integer[StockColumns::cancel_seq];
    const auto& cancel_remaining = stock.floating[StockColumns::remaining_before];
    const auto& cancel_quantity = stock.floating[StockColumns::cancel_qty];
    const auto& effective = stock.floating[StockColumns::effective_price];
    TemplateActions output;
    if (static_cast<__int128>(ids.size()) * sizeof(TemplateOrder)
            + static_cast<__int128>(cancel_owner.size()) * 2 * sizeof(TemplateAction) > options.memory_limit / 3) {
        throw std::length_error("opening template actions exceed the recorded byte budget");
    }
    output.orders.reserve(ids.size());
    for (std::size_t i = 0; i < ids.size(); ++i) output.orders.push_back({ids[i], submit_time[i], static_cast<Side>(stock.side[i])});
    output.actions.reserve(2 * cancel_owner.size());
    for (std::size_t c = 0; c < cancel_owner.size(); ++c) {
        const auto old = static_cast<std::size_t>(cancel_owner[c]);
        output.actions.push_back({old, ids[old], ids[old], cancel_time[c], cancel_sequence[c], submit_sequence[old],
            stock.terminal_sequence[old], output.orders[old].side, false, false, 1.0, effective[old],
            missing, missing, missing, missing, std::clamp(cancel_quantity[c] / cancel_remaining[c], 0.0, 1.0)});
    }
    if (cancel_owner.empty()) return output;
    const bool seeded = template_seed && prepared && template_seed->stock == prepared
        && template_seed->candidates == candidates && std::ranges::equal(template_seed->signature, signature)
        && template_seed->selections.size() == cancel_owner.size();
    const auto selections = seeded ? std::span(template_seed->selections)
        : std::span<const OpeningTemplateActionSeed::Selection>{};
    const auto ambiguous = std::ranges::count_if(selections, [](const auto& item) { return item.review != 0; });
    if (template_seed && std::getenv("SIRUI_SZSE344_TRACE_STAGES")) {
        std::osyncstream(std::clog) << "SZSE344_TEMPLATE_FUSION " << selections.size() - ambiguous << ' '
            << cancel_owner.size() << ' ' << (seeded ? ambiguous : cancel_owner.size()) << std::endl;
    }
    auto shards = with_prepared_candidate_cursor(stock, candidates, [&](const CandidateCursor& cursor) {
        const std::uint8_t display = 0;
        const bool time_bounds_score = template_time_bounds_score(spec);
        const auto maximum_distance = template_quantity_limit(spec);
        constexpr auto winner_bytes = static_cast<std::int64_t>(sizeof(LocalWinner));
        const auto budget = options.memory_limit / 6;
        const auto overhead = budget - winner_bytes * cursor.p.cancels;
        const auto workers = std::min<std::int64_t>(16, overhead / 4096);
        return score_cancel_shards(cursor.p, seeded && !ambiguous ? nullptr : idle_slots, workers, "template_workers",
            [&](auto first, auto last, auto parts, auto) {
                CandidateCursor shard(cursor.p, cursor.clock_seconds);
                shard.select_window = cursor.select_window;
                shard.monotone_identity = cursor.monotone_identity;
                shard.cancel = first;
                shard.stop = last;
                const auto part_budget = overhead / parts + winner_bytes * (last - first);
                NativeLocalPlan local(shard, 1, &spec, &display, nullptr, part_budget, true, first, last);
                if (seeded) {
                    for (auto c = first; c < last; ++c) {
                        const auto& seed = selections[c];
                        if (!seed.review && seed.replacement >= 0) {
                            auto& winner = local.winners[c - first];
                            winner.cancel = c;
                            winner.replacement = seed.replacement;
                            winner.delta_time = seed.delta_time;
                        }
                    }
                    if (!ambiguous) return std::move(local.winners);
                }
                const double* wall_decay = nullptr;
                if (time_bounds_score && shard.clock_seconds && last - first >= 128) {
                    constexpr auto radius = CandidateCursor::max_clock_tick;
                    struct TemplateWallDecay {
                        double scale = -1.0;
                        std::array<double, 2 * radius + 1> terms{};
                    };
                    thread_local TemplateWallDecay decay;
                    if (decay.scale != spec.wall) {
                        std::transform(shard.clock_seconds - radius, shard.clock_seconds + radius + 1,
                            decay.terms.begin(), [&](double seconds) { return std::exp(-(seconds / spec.wall)); });
                        decay.scale = spec.wall;
                    }
                    wall_decay = decay.terms.data() + radius;
                }
                CandidateCounts counts{};
                const auto score_row = [&](CandidateRow& row, std::int64_t) {
                    const auto submitted = shard.p.floating[StockColumns::submit_qty][row.replacement];
                    const auto distance = [&] {
                        return std::abs(std::log((submitted + 1e-12) / (cancel_remaining[row.cancel] + 1e-12)));
                    };
                    if (!time_bounds_score) {
                        row.values[8] = distance();
                        local.consume(row);
                        return;
                    }
                    const auto wall = wall_decay ? wall_decay[row.clock_delta] : std::exp(-(row.values[5] / spec.wall));
                    const auto event = std::exp(-(row.values[6] / spec.events));
                    const auto time = std::sqrt(wall * event);
                    auto& winner = local.winners[row.cancel - first];
                    // The quantity term is at most one. Equality can still improve the original tie order.
                    if (winner.replacement >= 0 && time < winner.values[3]) return;
                    const auto quantity_distance = distance();
                    if (!(quantity_distance <= maximum_distance)) return;
                    const auto quantity = std::exp(-quantity_distance / spec.quantity);
                    update_local_winner(winner, row, {time, quantity, missing, time * quantity}, shard.p);
                };
                if (!seeded) {
                    shard.advance<false>(INT64_MAX, counts.data(), score_row);
                } else {
                    for (auto begin = first; begin < last;) {
                        if (!selections[begin].review) { ++begin; continue; }
                        auto end = begin + 1;
                        while (end < last && selections[end].review) ++end;
                        shard.cancel = begin;
                        shard.stop = end;
                        shard.prepared = false;
                        shard.advance<false>(INT64_MAX, counts.data(), score_row);
                        begin = end;
                    }
                }
                return std::move(local.winners);
            });
    });
    for (const auto& winners : shards.second) {
        for (const auto& winner : winners) {
            if (winner.replacement < 0) continue;
            const auto c = winner.cancel, old = cancel_owner[c], next = winner.replacement;
            const std::uint8_t buy = stock.side[next] == 1;
            const std::uint8_t market = stock.kind[next] == static_cast<int>(OrderType::market) + 1;
            const bool two_limit = stock.kind[old] == static_cast<int>(OrderType::limit) + 1
                && stock.kind[next] == static_cast<int>(OrderType::limit) + 1;
            const auto seq_gap = std::abs(submit_sequence[next] - cancel_sequence[c]);
            const std::array<double, 8> inputs{winner.delta_time, static_cast<double>(std::max<std::int64_t>(seq_gap - 1, 0)),
                stock.floating[StockColumns::submit_qty][next], cancel_remaining[c],
                two_limit ? stock.side[old] * (stock.floating[StockColumns::submit_ticks][next] -
                    stock.floating[StockColumns::submit_ticks][old]) : missing,
                effective[old], effective[next], stock.floating[buy ? StockColumns::ask_price : StockColumns::bid_price][next]};
            std::array<const double*, 8> columns;
            for (std::size_t i = 0; i < columns.size(); ++i) columns[i] = &inputs[i];
            const std::array scales{options.wall, options.events, spec.quantity, options.price, options.marketability};
            std::array<double, 5> values;
            std::array<std::uint8_t, 3> reasons;
            if (pair_response_features(1, columns.data(), &buy, &market, scales.data(), values.data(), reasons.data())) {
                throw std::logic_error("opening template replacement features failed");
            }
            output.actions.push_back({static_cast<std::size_t>(next), ids[next], ids[old], submit_time[next], submit_sequence[next],
                submit_sequence[old], stock.terminal_sequence[old], output.orders[next].side, true, static_cast<bool>(market),
                values[0], effective[old], effective[next], static_cast<double>(stock.order_ahead[next]),
                values[1], values[3], values[4]});
        }
    }
    return output;
}

}  // namespace szse344
