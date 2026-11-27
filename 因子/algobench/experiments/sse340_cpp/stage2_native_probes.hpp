#pragma once

#include "sse_clock_map.hpp"

#include <array>
#include <deque>
#include <map>

namespace sse340 {

inline constexpr std::string_view native_probe_version = "sse-stage2-native-probes-v1";
inline constexpr std::string_view native_probe_mode = "opening-native-probes-v1";
inline constexpr std::string_view native_probe_fixture_mode = "contract-native-probes-v1";
inline constexpr Integer units_per_tick = 100;
inline constexpr std::array<Integer, 3> cancel_horizons{second, 3 * second, 5 * second};
inline constexpr Integer cancel_baseline_phase = 60 * second;

std::size_t probe_side(Side side);
double probe_ratio(double numerator, double denominator);

struct AggressiveAtom {
    // Exact order of the existing sse_order_ledger_aggressiveness_v1 ABI.
    enum Field { levels, d1, d2, legs, first, farthest, quantity, closed, width };
    std::array<Integer, width> values{};
    Integer order_id = 0, first_seq = 0, first_ts = 0;
    Side side = Side::unknown;
    bool has_add = false;
};

struct AggressiveStats {
    Integer orders = 0, unclosed = 0, level_sum = 0, level_ge2 = 0, level_max = 0;
    Integer l1_count = 0, l1_l2_count = 0, leg_sum = 0, leg_ge3 = 0;
    double l1_sum = 0, l1_l2_sum = 0, ticks_sum = 0, bps_sum = 0;
    void add(const AggressiveAtom& atom);
};

struct CancelStats {
    Integer mature = 0, matched = 0, crossed = 0, censored = 0, ambiguous = 0;
    double weight = 0, crossed_weight = 0, independent_weight = 0, censored_weight = 0;
};

// Calls may interleave channels at one timestamp. The next timestamp is the
// watermark which proves that every trade candidate at the old clock arrived.
class CancelFollow {
public:
    explicit CancelFollow(const Window& window) : window_(window) {}
    void cancel(Integer ts, Integer channel, Integer seq, Side side, Integer price,
                Integer quantity, Integer l1_l2_depth);
    void trade(Integer ts, Integer channel, Integer seq, Side side, Integer price);
    void finish();
    const auto& statistics() const { return stats_; }

private:
    struct Cancel { Integer ts, channel, seq, price; double weight; };
    struct Trade { Integer channel, seq, price; };
    struct PriceMass { double cancel_weight = 0; Integer first_trades = 0; };
    struct Phase { Integer mature = 0; std::map<Integer, PriceMass> prices; };
    using Phases = std::map<Integer, Phase>;
    using Queues = std::array<std::deque<Cancel>, cancel_horizons.size()>;

    void advance(Integer ts);
    void flush_clock();
    void record(std::size_t side, std::size_t horizon, const Cancel& cancel,
                Integer trade_price, bool ambiguous);
    void expire(std::size_t side, std::size_t horizon, Integer ts);
    void fold_phases(std::size_t side, std::size_t horizon, Integer ts);

    Window window_;
    Integer clock_ = absent;
    std::array<std::vector<Cancel>, 2> clock_cancels_;
    std::array<std::vector<Trade>, 2> clock_trades_;
    std::array<Queues, 2> pending_;
    std::array<std::array<Phases, cancel_horizons.size()>, 2> phases_;
    std::array<std::array<CancelStats, cancel_horizons.size()>, 2> stats_{};
};

enum class CageRule { rules_2023, rules_2026_07_06 };
enum class CageBoard { star, main };
enum class CageSource { missing, opposite, own, trade, previous_close };
enum class CageTerm { percent, ten_ticks, tie, minimum_tick, count };

struct CageBound {
    Integer ticks = 0;
    CageSource source = CageSource::missing;
    CageTerm term = CageTerm::percent;
};

inline constexpr Integer cage_version_cutover = 20'640 * day_ns;  // 2026-07-06
CageRule cage_rule(Integer day);
CageBound cage_bound(CageRule rule, CageBoard board, Side side, Integer best_bid,
    Integer best_ask, Integer last_trade, Integer previous_close);

struct CageBand {
    Integer eligible = 0;
    std::array<Integer, 3> near{}, neighbor{};
};

struct CageSide {
    Integer observed_adds = 0, unknown_limits = 0, unknown_limits_with_base = 0, missing_base = 0, outside = 0;
    std::array<Integer, 5> base_sources{};
    CageBand total;
    std::array<CageBand, static_cast<std::size_t>(CageTerm::count)> by_term{};
    void add(CageBound bound, Integer distance);
};

struct NativeProbeResult {
    NativeProbeResult(const Window& window, std::string_view code, Integer channel,
        Integer previous_close_ticks = 0);
    void aggressive(AggressiveAtom atom);
    void observe_add(const Event& add, const Event& entry, Integer deepest_execution,
        const Integer* prebook, Integer last_trade_before_entry);

    CageRule rule;
    CageBoard board;
    Integer channel, previous_close_ticks;
    Window window;
    std::array<std::array<AggressiveStats, 2>, 2> aggressiveness{};  // pure T, all active
    std::vector<AggressiveAtom> atoms;
    CancelFollow follow;
    std::array<CageSide, 2> cage{};
    bool continuous_phase_proven = false;
};

}  // namespace sse340
