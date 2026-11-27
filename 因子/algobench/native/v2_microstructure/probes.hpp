#pragma once

#include <array>
#include <cstdint>
#include <memory>
#include <optional>
#include <span>

namespace algobench::v2_microstructure {

using Integer = std::int64_t;
using Millis = Integer;
inline constexpr Millis morning_open = 34'200'000;
inline constexpr Millis morning_close = 41'400'000;
inline constexpr Millis afternoon_open = 46'800'000;
inline constexpr Millis afternoon_close = 54'000'000;
inline constexpr std::size_t ranks = 5;

enum class Side : unsigned { bid, ask };
enum class Kind { quote, add, cancel, trade };
enum class Censor { none, horizon, cutoff };

struct Level {
    Integer price{}, quantity{};
    bool operator==(const Level&) const = default;
};
using Ladder = std::array<Level, ranks>;

struct Book {
    std::array<Ladder, 2> levels{};
    bool operator==(const Book&) const = default;
};

struct Event {
    Millis wall_ms{};
    Integer sequence{};
    Kind kind{};
    Side resting_side{};
    Integer order_id{}, price{}, quantity{}, depth_before{};
};

struct Frame {
    Event event;
    Book after;
};

struct Config {
    std::array<Millis, 4> recovery_ms{1'000, 3'000, 5'000, 10'000};
    std::array<Millis, 3> exit_ms{30'000, 60'000, 300'000};
};

struct Shock {
    Millis wall_ms{}, trading_ms{};
    Integer sequence{}, maker_id{};
    Side resting_side{};
    Integer price{}, loss{}, depth_before{};
    Book before;
    bool operator==(const Shock&) const = default;
};

struct Recovery {
    Integer alive{}, filled{};
    Integer best_entries{}, best_exits{}, best_returns{};
    bool had_add{}, at_best{}, quote_only_return{};
    double ratio{}, ratio_alive{}, ratio_filled{};
    bool operator==(const Recovery&) const = default;
};

struct Bucket {
    Shock shock;
    Millis horizon_ms{};
    Censor censor{};
    std::optional<Recovery> recovery;
    bool operator==(const Bucket&) const = default;
};

struct HalfRecovery {
    Shock shock;
    Millis observed_ms{};
    Censor censor{};
    std::optional<Millis> t50_ms;
    bool operator==(const HalfRecovery&) const = default;
};

struct ExitSide {
    Integer previous_trade_quantity{}, trade_quantity{}, refill_filled{};
    Integer previous_depth{}, depth{};
    std::optional<Integer> impact_change_mid2, previous_move_mid2, retained_move_mid2;
    std::optional<double> depth_change, interaction, retention;
    std::optional<bool> control;
    bool operator==(const ExitSide&) const = default;
};

struct Exit {
    Millis width_ms{}, end_trading_ms{};
    std::array<ExitSide, 2> by_aggressor{};
    bool operator==(const Exit&) const = default;
};

struct Stats {
    std::size_t peak_cohorts{}, peak_orders{}, peak_allocations{};
    bool operator==(const Stats&) const = default;
};

class Sink {
public:
    virtual ~Sink() = default;
    virtual void on_bucket(const Bucket&) {}
    virtual void on_half_recovery(const HalfRecovery&) {}
    virtual void on_exit(const Exit&) {}
};

// Each instance consumes one stock-day. The caller owns the existing book and
// supplies exact poststates. The sink must outlive the probe and must not reenter it.
class Probe {
public:
    Probe(Sink& sink, Millis begin_wall_ms, const Book& before, Config config = {});
    ~Probe();
    Probe(const Probe&) = delete;
    Probe& operator=(const Probe&) = delete;

    void push(const Event& event, const Book& after);
    void finish(Millis exclusive_cutoff_wall_ms);
    [[nodiscard]] Stats stats() const;

private:
    class State;
    std::unique_ptr<State> state_;
};

Stats replay(std::span<const Frame> frames, Sink& sink, Millis begin_wall_ms,
             const Book& before, Millis exclusive_cutoff_wall_ms, Config config = {});

}  // namespace algobench::v2_microstructure
