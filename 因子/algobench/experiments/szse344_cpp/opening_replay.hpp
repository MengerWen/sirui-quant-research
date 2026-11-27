#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <limits>
#include <memory>
#include <optional>
#include <span>
#include <string_view>
#include <vector>

namespace szse344 {

struct OpeningPrestate;

enum class Kind : std::size_t { order, trade, cancel };
enum class Side : std::int8_t { buy = 1, sell = -1 };
enum class OrderType : std::int8_t { limit, market, own_best };

struct Event {
    Kind kind;
    std::int64_t sequence, channel, timestamp, quantity, price;
    std::int64_t id, bid, ask;
    std::optional<std::string_view> side, order_type;
};

struct ChannelMessage {
    std::int64_t sequence, bid, ask;
};

enum class Visibility {
    published, active_cancel, immediate_no_residual, missing_own_quote,
    zero_fill, partial_remainder, delayed_multilevel_cancel, multilevel_missing_cancel,
    missing_opposite_quote,
};

enum class TerminalProof { none, opposite_empty, opposite_outside_limit, channel_successor };

struct Order {
    std::size_t event;
    Side side;
    OrderType type;
    std::int64_t initial_quantity, initial_levels, initial_messages;
    std::size_t initial_end;
    bool contiguous = false;
    std::int64_t market_price = 0, visible_price = 0, published_remainder = 0;
    Visibility visibility = Visibility::published;
    bool automatic = false, uncertain = false, terminal = false;
    TerminalProof terminal_proof = TerminalProof::none;
    std::optional<std::int64_t> removed_cancel_sequence = std::nullopt;
    std::optional<std::int64_t> witness_sequence = std::nullopt;
};

struct EventSlots {
    std::size_t first;
    std::size_t second;
};

class OrderSlotIndex {
public:
    static constexpr auto missing = std::numeric_limits<std::size_t>::max();
    explicit OrderSlotIndex(std::size_t size = 0);
    bool insert(std::int64_t id, std::size_t slot);
    std::size_t find(std::int64_t id) const;
    bool empty() const { return entries_.empty(); }

private:
    struct Entry {
        std::int64_t id = 0;
        std::size_t slot = missing;
    };
    std::size_t bucket(std::int64_t id) const;
    std::vector<Entry> entries_;
};

struct ReplayPlan {
    std::vector<Order> orders;
    std::vector<EventSlots> slots;
    OrderSlotIndex order_ids{};

    std::size_t find_order(std::span<const Event> events, std::int64_t id) const;
};

using OpeningOrderScoreSink = std::function<void(std::int64_t order_id, std::size_t factor, double value, bool observed)>;

inline bool projects_opening_quantity(const Order& order) {
    return order.terminal || order.visibility == Visibility::immediate_no_residual;
}

inline bool is_observable_opening_event(const Event& event, const Order& order) {
    if (!projects_opening_quantity(order)) return true;
    if (event.kind == Kind::order) return order.initial_quantity > 0;
    if (event.kind == Kind::cancel) return order.removed_cancel_sequence != event.sequence;
    return true;
}

// The input is a single stock-day ordered by native channel sequence.
// Exclude the right endpoint before any state is derived.
void keep_opening_events(std::vector<Event>& events, std::int64_t day);

ReplayPlan make_replay_plan(std::span<const Event> events, std::int64_t day,
                            std::span<const ChannelMessage> channel = {});
ReplayPlan make_replay_plan_until(std::span<const Event> events, std::int64_t day,
                                 std::span<const ChannelMessage> channel, std::int64_t end);
std::string_view visibility_name(Visibility value);

struct LiveOrder {
    std::int64_t remaining = 0, price = 0;
    bool seen = false, resting = false;
};

// Match the price/quantity iteration order of the previous ordered map.
struct DepthLevel {
    std::int64_t first = 0, second = 0;
};

struct DepthState {
    std::vector<DepthLevel> bids;
    std::vector<DepthLevel> asks;
    std::int64_t bid_quantity = 0, ask_quantity = 0;

    std::int64_t best(Side side) const;
    void change(Side side, std::int64_t price, std::int64_t delta);
};

class OpeningReplay {
public:
    OpeningReplay(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day, bool capture_fifo = false);
    ~OpeningReplay();

    const DepthState& depth() const { return depth_; }
    const LiveOrder& order(std::size_t slot) const { return orders_.at(slot); }
    std::optional<std::int64_t> quantity_ahead_of_next(std::size_t trade_leg = 0) const;

    void apply_next();

private:
    struct QueueIndex;
    std::span<const Event> events_;
    const ReplayPlan& plan_;
    std::size_t position_ = 0;
    std::vector<LiveOrder> orders_;
    std::vector<std::size_t> releases_;
    std::vector<bool> deferred_;
    DepthState depth_;
    std::unique_ptr<QueueIndex> queues_;
};

}  // namespace szse344
