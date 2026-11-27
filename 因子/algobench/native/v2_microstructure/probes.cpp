#include "probes.hpp"

#include <algorithm>
#include <deque>
#include <limits>
#include <list>
#include <map>
#include <stdexcept>
#include <tuple>
#include <unordered_map>

namespace algobench::v2_microstructure {
namespace {

constexpr Millis morning_length = morning_close - morning_open;
constexpr Millis day_length = morning_length + afternoon_close - afternoon_open;
constexpr auto max_integer = std::numeric_limits<Integer>::max();

Millis trading_time(Millis wall_ms) {
    if (wall_ms < morning_open || wall_ms > afternoon_close) {
        throw std::invalid_argument("watermark outside the continuous trading day");
    }
    if (wall_ms < morning_close) return wall_ms - morning_open;
    return morning_length + std::max<Millis>(0, wall_ms - afternoon_open);
}

bool is_continuous(Millis time) {
    return (time >= morning_open && time < morning_close)
        || (time >= afternoon_open && time < afternoon_close);
}

void add_checked(Integer& sum, Integer quantity) {
    if (quantity > max_integer - sum) throw std::overflow_error("integer measure overflow");
    sum += quantity;
}

struct BookView {
    std::array<Integer, 2> depth{};
    std::optional<Integer> mid2;
};

BookView observe(const Book& book) {
    BookView view;
    for (std::size_t side = 0; side < 2; ++side) {
        Integer previous = 0;
        bool empty = false;
        for (const auto& level : book.levels[side]) {
            if (level.price == 0 && level.quantity == 0) {
                empty = true;
                continue;
            }
            if (empty || level.price <= 0 || level.price > max_integer / 2 || level.quantity <= 0
                || (previous && (side == 0 ? level.price >= previous : level.price <= previous))) {
                throw std::invalid_argument("invalid fixed-rank book");
            }
            previous = level.price;
            add_checked(view.depth[side], level.quantity);
        }
    }
    const auto bid = book.levels[0][0].price;
    const auto ask = book.levels[1][0].price;
    if (bid && bid <= ask) view.mid2 = bid + ask;
    return view;
}

template<std::size_t N>
void validate_widths(const std::array<Millis, N>& widths) {
    Millis previous = 0;
    for (const auto width : widths) {
        if (width <= previous || width > day_length) {
            throw std::invalid_argument("window widths must be positive and strictly increasing");
        }
        previous = width;
    }
}

struct Cohort;
struct Order;
struct Allocation;
using Allocations = std::list<Allocation>;
using Owners = std::list<Allocation*>;

struct PriceWatch {
    Integer entries{}, exits{};
    std::size_t cohorts{};
    std::map<std::size_t, Cohort*> eligible;
};

struct Cohort {
    Shock shock;
    PriceWatch* watch;
    std::size_t serial;
    Integer initial_entries, initial_exits;
    bool started_at_best;
    bool had_add = false;
    Integer alive = 0, filled = 0;
    std::optional<Millis> t50;
    Owners owners;

    Integer capacity() const { return shock.loss - alive - filled; }
};

struct Order {
    Integer id, price, head, tail;
    Side side;
    Allocations segments;
};

struct Allocation {
    Integer begin, end;
    Cohort* cohort;
    Order* order;
    Allocations::iterator order_link;
    Owners::iterator cohort_link;
};

struct Flow {
    Integer quantity{}, impact{}, refill_filled{};
    bool valid = true;
};

struct Window {
    std::array<Flow, 2> sides{};
    std::optional<Integer> opening_mid2;
    BookView close;
};

struct ExitClock {
    Millis width{}, next{};
    bool complete{};
    Window current;
    std::optional<Window> previous;
};

ExitSide compare(const Window& previous, const Window& current, std::size_t aggressor) {
    const auto& past = previous.sides[aggressor];
    const auto& now = current.sides[aggressor];
    ExitSide side;
    side.previous_trade_quantity = past.quantity;
    side.trade_quantity = now.quantity;
    side.refill_filled = now.refill_filled;
    side.previous_depth = previous.close.depth[1 - aggressor];
    side.depth = current.close.depth[1 - aggressor];
    if (past.valid && now.valid) side.impact_change_mid2 = now.impact - past.impact;
    if (side.previous_depth > 0) {
        side.depth_change = static_cast<double>(side.depth - side.previous_depth)
            / static_cast<double>(side.previous_depth);
    }
    if (side.impact_change_mid2 && side.depth_change) {
        const auto decay = std::max<Integer>(0, -*side.impact_change_mid2);
        const auto growth = std::max(0.0, *side.depth_change);
        side.interaction = static_cast<double>(decay) * growth;
        side.control = decay == 0 || growth == 0;
    }
    const auto sign = aggressor == 0 ? 1 : -1;
    if (previous.opening_mid2 && previous.close.mid2) {
        side.previous_move_mid2 = sign * (*previous.close.mid2 - *previous.opening_mid2);
    }
    if (previous.opening_mid2 && current.close.mid2) {
        side.retained_move_mid2 = sign * (*current.close.mid2 - *previous.opening_mid2);
    }
    if (side.previous_move_mid2 && *side.previous_move_mid2 > 0 && side.retained_move_mid2) {
        side.retention = static_cast<double>(*side.retained_move_mid2)
            / static_cast<double>(*side.previous_move_mid2);
    }
    return side;
}

}  // namespace

class Probe::State {
public:
    State(Sink& sink, Millis begin, const Book& before, Config config)
        : sink_(sink), config_(config), begin_(begin), book_(before), view_(observe(before)) {
        validate_widths(config_.recovery_ms);
        validate_widths(config_.exit_ms);
        const auto time = trading_time(begin);
        for (std::size_t i = 0; i < exits_.size(); ++i) {
            auto& clock = exits_[i];
            clock.width = config_.exit_ms[i];
            clock.next = (time / clock.width + 1) * clock.width;
            clock.complete = time % clock.width == 0;
            clock.current.opening_mid2 = view_.mid2;
        }
        update_deadline();
    }

    void push(const Event& event, const Book& after) {
        validate_event(event);
        const auto view_after = observe(after);
        const auto time = trading_time(event.wall_ms);
        if (time >= deadline_) advance(time);

        if (event.kind == Kind::trade) {
            trade(event, time, view_after);
        } else if (event.kind == Kind::add) {
            add(event, time);
        } else if (event.kind == Kind::cancel) {
            reduce(event, false);
        }

        for (std::size_t side = 0; side < 2; ++side) {
            const auto from = book_.levels[side][0].price;
            const auto to = after.levels[side][0].price;
            if (from == to) continue;
            auto departed = prices_[side].find(from);
            if (departed != prices_[side].end()) ++departed->second.exits;
            auto arrived = prices_[side].find(to);
            if (arrived != prices_[side].end()) ++arrived->second.entries;
        }
        book_ = after;
        view_ = view_after;
        last_wall_ = event.wall_ms;
        last_sequence_ = event.sequence;
    }

    void finish(Millis cutoff) {
        if (finished_ || cutoff < begin_ || cutoff <= last_wall_) {
            throw std::invalid_argument("cutoff must be exclusive and follow all pushed events");
        }
        const auto time = trading_time(cutoff);
        advance(time);
        for (std::size_t index = 0; index < buckets_.size(); ++index) {
            auto& queue = buckets_[index];
            for (const auto* cohort : queue) {
                sink_.on_bucket({cohort->shock, config_.recovery_ms[index], Censor::cutoff, std::nullopt});
            }
            queue.clear();
        }
        while (!cohorts_.empty()) expire(cohorts_.front(), time, Censor::cutoff);
        finished_ = true;
    }

    Stats stats() const { return stats_; }

private:
    void validate_event(const Event& event) const {
        if (finished_ || event.wall_ms < begin_ || !is_continuous(event.wall_ms)
            || event.sequence < 0 || std::tie(event.wall_ms, event.sequence) <= std::tie(last_wall_, last_sequence_)) {
            throw std::invalid_argument("event outside replay range or out of causal order");
        }
        if (event.kind == Kind::quote) {
            if (event.order_id || event.price || event.quantity || event.depth_before) {
                throw std::invalid_argument("quote event contains an order delta");
            }
            return;
        }
        const auto side = static_cast<std::size_t>(event.resting_side);
        if (side >= 2 || event.order_id <= 0 || event.price <= 0 || event.price > max_integer / 2
            || event.quantity <= 0) {
            throw std::invalid_argument("invalid resting-order delta");
        }
        switch (event.kind) {
        case Kind::trade:
            if (event.depth_before < event.quantity) throw std::invalid_argument("trade exceeds prestate depth");
            for (const auto& level : book_.levels[side]) {
                if (level.price == event.price && level.quantity != event.depth_before) {
                    throw std::invalid_argument("visible trade depth differs from prestate");
                }
            }
            break;
        case Kind::add:
        case Kind::cancel:
            if (event.depth_before) throw std::invalid_argument("depth_before is reserved for trades");
            break;
        default:
            throw std::invalid_argument("unknown event kind");
        }
    }

    void add(const Event& event, Millis time) {
        if (orders_.contains(event.order_id)) throw std::invalid_argument("reused live order id");
        auto& prices = prices_[static_cast<std::size_t>(event.resting_side)];
        const auto found = prices.find(event.price);
        if (found == prices.end() || found->second.eligible.empty()) return;

        auto& order = orders_.try_emplace(event.order_id, event.order_id, event.price, 0,
                                          event.quantity, event.resting_side, Allocations{}).first->second;
        auto& eligible = found->second.eligible;
        Integer start = 0;
        while (start < event.quantity && !eligible.empty()) {
            auto& cohort = *eligible.begin()->second;
            const auto quantity = std::min(cohort.capacity(), event.quantity - start);
            const auto end = start + quantity;
            const auto segment = order.segments.insert(order.segments.end(), {start, end, &cohort, &order, {}, {}});
            segment->order_link = segment;
            segment->cohort_link = cohort.owners.insert(cohort.owners.end(), &*segment);
            ++allocation_count_;
            cohort.alive += quantity;
            cohort.had_add = true;
            if (!cohort.t50 && cohort.capacity() <= cohort.shock.loss / 2) {
                cohort.t50 = time - cohort.shock.trading_ms;
            }
            if (!cohort.capacity()) eligible.erase(eligible.begin());
            start = end;
        }
        stats_.peak_orders = std::max(stats_.peak_orders, orders_.size());
        stats_.peak_allocations = std::max(stats_.peak_allocations, allocation_count_);
    }

    void unlink(Allocation& segment) {
        segment.cohort->owners.erase(segment.cohort_link);
        segment.order->segments.erase(segment.order_link);
        --allocation_count_;
    }

    Integer reduce(const Event& event, bool fill) {
        const auto found = orders_.find(event.order_id);
        if (found == orders_.end()) return 0;
        auto& order = found->second;
        if (order.side != event.resting_side || order.price != event.price || event.quantity > order.tail - order.head) {
            throw std::invalid_argument("delta conflicts with a tracked maker order");
        }
        if (fill) order.head += event.quantity;
        else order.tail -= event.quantity;
        Integer credited = 0;
        while (!order.segments.empty()) {
            auto& segment = fill ? order.segments.front() : order.segments.back();
            const auto remaining_begin = std::max(segment.begin, order.head);
            const auto remaining_end = std::min(segment.end, order.tail);
            const auto remaining = std::max<Integer>(0, remaining_end - remaining_begin);
            const auto quantity = segment.end - segment.begin - remaining;
            if (!quantity) break;
            auto& cohort = *segment.cohort;
            const auto was_full = cohort.capacity() == 0;
            cohort.alive -= quantity;
            if (fill) {
                cohort.filled += quantity;
                credited += quantity;
            } else if (was_full) {
                cohort.watch->eligible.emplace(cohort.serial, &cohort);
            }
            if (remaining) {
                segment.begin = remaining_begin;
                segment.end = remaining_end;
                break;
            }
            unlink(segment);
        }
        if (order.segments.empty()) orders_.erase(found);
        return credited;
    }

    void trade(const Event& event, Millis time, const BookView& after) {
        const auto credited = reduce(event, true);
        const auto side = static_cast<std::size_t>(event.resting_side);
        const auto aggressor = 1 - side;
        const auto impact_valid = view_.mid2 && after.mid2;
        const auto directed_move = impact_valid ? (aggressor == 0 ? 1 : -1) * (*after.mid2 - *view_.mid2) : 0;
        for (auto& clock : exits_) {
            auto& flow = clock.current.sides[aggressor];
            add_checked(flow.quantity, event.quantity);
            add_checked(flow.impact, std::max<Integer>(0, directed_move));
            add_checked(flow.refill_filled, credited);
            flow.valid = flow.valid && impact_valid;
        }

        auto& watch = prices_[side][event.price];
        const auto serial = next_serial_++;
        const Shock shock{event.wall_ms, time, event.sequence, event.order_id, event.resting_side,
                          event.price, event.quantity, event.depth_before, book_};
        auto& cohort = cohorts_.emplace_back(shock, &watch, serial, watch.entries, watch.exits,
                                           event.price == book_.levels[side][0].price,
                                           false, 0, 0, std::nullopt, Owners{});
        ++watch.cohorts;
        watch.eligible.emplace(serial, &cohort);
        for (auto& queue : buckets_) queue.push_back(&cohort);
        stats_.peak_cohorts = std::max(stats_.peak_cohorts, cohorts_.size());
        deadline_ = std::min(deadline_, time + config_.recovery_ms.front());
    }

    void expire(Cohort& cohort, Millis time, Censor reason) {
        sink_.on_half_recovery({cohort.shock, time - cohort.shock.trading_ms,
                                cohort.t50 ? Censor::none : reason, cohort.t50});
        while (!cohort.owners.empty()) {
            auto& segment = *cohort.owners.front();
            auto& order = *segment.order;
            unlink(segment);
            if (order.segments.empty()) {
                const auto id = order.id;
                orders_.erase(id);
            }
        }
        auto& watch = *cohort.watch;
        watch.eligible.erase(cohort.serial);
        if (--watch.cohorts == 0) {
            prices_[static_cast<std::size_t>(cohort.shock.resting_side)].erase(cohort.shock.price);
        }
        cohorts_.pop_front();
    }

    void close_bucket(std::size_t index) {
        auto& queue = buckets_[index];
        auto& cohort = *queue.front();
        const auto horizon = config_.recovery_ms[index];
        const auto entries = cohort.watch->entries - cohort.initial_entries;
        const auto exits = cohort.watch->exits - cohort.initial_exits;
        const auto returns = entries - (!cohort.started_at_best && entries > 0 ? 1 : 0);
        const auto side = static_cast<std::size_t>(cohort.shock.resting_side);
        const auto denominator = static_cast<double>(cohort.shock.loss);
        const Recovery result{cohort.alive, cohort.filled, entries, exits, returns, cohort.had_add,
                              book_.levels[side][0].price == cohort.shock.price, returns > 0 && !cohort.had_add,
                              static_cast<double>(cohort.alive + cohort.filled) / denominator,
                              static_cast<double>(cohort.alive) / denominator,
                              static_cast<double>(cohort.filled) / denominator};
        sink_.on_bucket({cohort.shock, horizon, Censor::none, result});
        queue.pop_front();
        if (index + 1 == buckets_.size()) expire(cohort, cohort.shock.trading_ms + horizon, Censor::horizon);
    }

    void close_exit(ExitClock& clock) {
        clock.current.close = view_;
        if (clock.previous) {
            sink_.on_exit({clock.width, clock.next,
                           {compare(*clock.previous, clock.current, 0), compare(*clock.previous, clock.current, 1)}});
        }
        if (clock.complete) clock.previous = clock.current;
        clock.complete = true;
        clock.current = {};
        clock.current.opening_mid2 = view_.mid2;
        clock.next += clock.width;
    }

    void update_deadline() {
        deadline_ = max_integer;
        for (std::size_t i = 0; i < buckets_.size(); ++i) {
            if (!buckets_[i].empty()) {
                deadline_ = std::min(deadline_, buckets_[i].front()->shock.trading_ms + config_.recovery_ms[i]);
            }
        }
        for (const auto& clock : exits_) deadline_ = std::min(deadline_, clock.next);
    }

    void advance(Millis time) {
        while (deadline_ <= time) {
            for (std::size_t i = 0; i < buckets_.size(); ++i) {
                auto& queue = buckets_[i];
                while (!queue.empty() && queue.front()->shock.trading_ms + config_.recovery_ms[i] == deadline_) {
                    close_bucket(i);
                }
            }
            for (auto& clock : exits_) {
                if (clock.next == deadline_) close_exit(clock);
            }
            update_deadline();
        }
    }

    Sink& sink_;
    Config config_;
    Millis begin_, last_wall_ = -1, deadline_{};
    Integer last_sequence_ = -1;
    Book book_;
    BookView view_;
    bool finished_ = false;
    std::size_t next_serial_ = 0, allocation_count_ = 0;
    std::array<ExitClock, 3> exits_{};
    std::array<std::deque<Cohort*>, 4> buckets_;
    std::deque<Cohort> cohorts_;
    std::array<std::unordered_map<Integer, PriceWatch>, 2> prices_;
    std::unordered_map<Integer, Order> orders_;
    Stats stats_;
};

Probe::Probe(Sink& sink, Millis begin_wall_ms, const Book& before, Config config)
    : state_(std::make_unique<State>(sink, begin_wall_ms, before, config)) {}
Probe::~Probe() = default;
void Probe::push(const Event& event, const Book& after) { state_->push(event, after); }
void Probe::finish(Millis exclusive_cutoff_wall_ms) { state_->finish(exclusive_cutoff_wall_ms); }
Stats Probe::stats() const { return state_->stats(); }

Stats replay(std::span<const Frame> frames, Sink& sink, Millis begin_wall_ms,
             const Book& before, Millis exclusive_cutoff_wall_ms, Config config) {
    Probe probe(sink, begin_wall_ms, before, config);
    for (const auto& frame : frames) probe.push(frame.event, frame.after);
    probe.finish(exclusive_cutoff_wall_ms);
    return probe.stats();
}

}  // namespace algobench::v2_microstructure
