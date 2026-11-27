#pragma once

#include "sse_clock_map.hpp"

#include <array>
#include <functional>
#include <limits>

namespace sse340 {

inline constexpr std::string_view replay_contract = "sse-native-resting-v2";
inline constexpr Integer missing_integer = std::numeric_limits<Integer>::min();
inline constexpr std::size_t top_levels = 5;

struct Level {
    Integer price = 0, quantity = 0;
};

struct BookSide {
    std::array<Level, top_levels> levels{};
    Integer depth = 0;
};

struct BookState {
    std::array<BookSide, 2> sides;
    bool complete = true;
};

struct PublicOrder {
    Integer id, quantity, initial_quantity, display_price, execution_price;
    Integer first_time, last_initial_time, initial_end_seq;
    Integer first_source, add_source, last_initial_source, native_close_seq;
    Integer deepest_price;
    Side side;
    bool has_add() const { return add_source != absent; }
    bool complete() const { return native_close_seq != absent; }
    Integer price() const { return has_add() ? display_price : execution_price; }
};

struct PublicEvent {
    Event event;
    Side vendor_side;
    Integer source_pos;
    bool logical_birth;
};

enum class Leg : std::int8_t { order, trade_bid, trade_ask, cancel };

struct ActionState {
    Integer event_pos, action_order, qty_ahead, public_level_before, action_price, size;
    Integer display_best_bid, display_best_ask;
    Integer reference_price, prior_trade_price, prior_trade_time;
    Integer ts;
    Side side, prior_trade_direction;
    Leg leg;
    bool reference_complete;
    BookState before, after;
};

struct Lifecycle {
    Integer order_id, submit_pos, submit_seq, submit_ts, price, quantity;
    Integer traded = 0, cancelled = 0, remaining = 0;
    Integer first_trade = absent, last_trade = absent, first_cancel = absent, last_cancel = absent;
    Integer terminal_pos = absent, terminal_ts = 0;
    Integer child_begin = 0, child_end = 0;
    bool count_eligible = false, visible_has_add = false;
    Integer visible_initial_quantity = 0;
};

struct Child {
    Integer event_pos, before, after;
    Leg leg;
};

// Columns are the matching native ledger ABI and are sorted by first source message.
struct DepthRow {
    Integer side, quantity, d1, d2, p1, p2, active, room, cap, execution, excess_cancel;
    Integer submit_time, lag_d1, lag_p1, lag_known, quantity_known, origin_known;
};

enum class DepthObservabilityMode : int { Strict = 0, PublicQv = 1 };

struct OpeningReplay {
    std::vector<PublicOrder> orders;
    std::vector<PublicEvent> events;
    std::vector<ActionState> states;
    std::vector<Lifecycle> lifecycle;
    std::vector<Child> children;
    std::vector<DepthRow> depth;
    Integer cutoff_proof_order = absent;
    bool excluded = false;
};

using OpeningOrderScoreSink = std::function<void(Integer order_id, std::size_t factor,
    double score, bool observed)>;

OpeningReplay replay_opening(std::span<const Event> source, std::span<const ClockPosition> clock,
    const Window& window, bool phase_present, bool capture_states = true);

struct PublicDepthDiagnostics;
struct NativeProbeResult;
OpeningReplay replay_opening(std::span<const Event> source, std::span<const ClockPosition> clock,
    const Window& window, bool phase_present, bool capture_states,
    DepthObservabilityMode depth_mode, PublicDepthDiagnostics* depth_diagnostics = nullptr);
OpeningReplay replay_opening(std::span<const Event> source, std::span<const ClockPosition> clock,
    const Window& window, bool phase_present, bool capture_states,
    DepthObservabilityMode depth_mode, PublicDepthDiagnostics* depth_diagnostics, NativeProbeResult* probes);

}  // namespace sse340
