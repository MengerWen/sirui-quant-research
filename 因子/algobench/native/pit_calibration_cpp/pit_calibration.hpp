#pragma once

#include <array>
#include <compare>
#include <cstdint>
#include <memory>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <vector>

namespace sirui::pit {

using Day = std::int32_t;           // Days since 1970-01-01.
using Timestamp = std::int64_t;    // UTC nanoseconds since the Unix epoch.
Day parse_day(std::string_view text);
std::string format_day(Day day);
Timestamp parse_timestamp(std::string_view text);
Day shanghai_day(Timestamp time);

enum class Market { sse, szse };
enum class Bucket { all_market, sse_main_60, sse_star_688, szse_main_00, szse_chinext_30 };
inline constexpr std::array buckets{Bucket::all_market, Bucket::sse_main_60,
    Bucket::sse_star_688, Bucket::szse_main_00, Bucket::szse_chinext_30};
std::string_view name(Bucket bucket);
std::optional<Bucket> classify_board(std::string_view code);

enum class Estimator { kernel_median, exact_quantile, log_quantile };
enum class Transform { identity, divide_by_ln2, ceil_nanoseconds, ceil_integer };

struct Metric {
    std::string name;
    Estimator estimator;
    double probability;
    Transform transform;
};

std::vector<Metric> catalogue(Market market);
Metric metric(Market market, std::string_view name);
double parameter_value(const Metric& metric, double statistic);

struct Series {
    Market market;
    std::string metric;
    std::string stage;
    std::string upstream_sha256;
    std::string observation_contract;
    std::string cutoff;
    std::string universe_contract;
    std::vector<double> edges;
    bool retain_exact = true;
    bool operator==(const Series&) const = default;
};

struct DayIdentity {
    Day day;
    Timestamp available_at;
    std::uint64_t revision;
    std::string input_sha256;
    std::string availability_sha256;
    std::string stock_pool_sha256;
    bool operator==(const DayIdentity&) const = default;
};

struct Point {
    double value;
    double weight;
    bool operator==(const Point&) const = default;
};

struct Observation {
    double value;
    double weight;
    std::uint64_t count;
};

struct StockRun {
    std::string code;
    // Unique, ascending support. For a kernel, zero or one stock-day median.
    std::vector<Observation> points;
    std::uint64_t zero_events = 0;
    std::uint64_t missing_events = 0;
};

struct Bin {
    std::uint64_t count = 0;
    double weight = 0;
    double weighted_sum = 0;
    double weighted_square_sum = 0;
    bool operator==(const Bin&) const = default;
};

struct Coverage {
    std::uint64_t stocks = 0;
    std::uint64_t defined_stocks = 0;
    std::uint64_t events = 0;
    std::uint64_t zero_events = 0;
    std::uint64_t missing_events = 0;
    bool operator==(const Coverage&) const = default;
};

struct LogBin {
    int index;
    double weight;
    bool operator==(const LogBin&) const = default;
};

struct BucketSummary {
    Coverage coverage;
    std::vector<Bin> histogram;
    std::vector<Point> exact;
    std::vector<LogBin> sketch;
};

struct DailySummary {
    Series series;
    DayIdentity identity;
    std::array<BucketSummary, buckets.size()> data;
    Coverage unbucketed;
    std::string sha256;
};

inline constexpr double sketch_alpha = 0.00025;
inline constexpr double ln2 = 0x1.62e42fefa39efp-1;

int sketch_index(double value);
double sketch_value(int index);
std::vector<Point> merge_equal_runs(std::span<const std::span<const Point>> runs);
double exact_quantile(std::span<const Point> points, double probability);

// The input pool is already certified as of the day. Valid out-of-board codes
// contribute only to all_market. Syntax, exchange conflicts and duplicates fail.
DailySummary summarize(const Series& series, const DayIdentity& identity, std::span<const StockRun> stocks);
void verify(const DailySummary& day);

struct Window {
    int half_life = 0;  // 0 expanding, 5/10/20/40/60/120 EWMA.
    bool exact = false;
    std::size_t checkpoint_every = 32;
};

struct BucketEstimate {
    Coverage coverage;
    std::uint64_t supported_days;
    double effective_days;
    std::optional<double> statistic;
    std::optional<double> parameter;
    std::vector<Bin> histogram;
};

struct Result {
    Timestamp decision_at;
    std::size_t eligible_days;
    Coverage unbucketed;
    std::array<BucketEstimate, buckets.size()> data;
};

struct Work {
    std::uint64_t day_additions = 0;
    std::uint64_t revisions = 0;
    std::uint64_t replayed_days = 0;
    std::uint64_t exact_boundary_fallbacks = 0;
};

class Reducer {
public:
    Reducer(Series series, std::vector<Day> calendar, Window window = {});
    ~Reducer();
    Reducer(Reducer&&) noexcept;
    Reducer& operator=(Reducer&&) noexcept;

    // Re-offering the identical receipt is safe. New receipts must be first
    // offered before they could have affected an already-published decision.
    void offer(DailySummary day);
    void advance(Timestamp decision_at);
    Result result() const;
    Work work() const;

    // Restore into a fresh reducer after offering the immutable receipts.
    // Additional receipts with a later eligibility clock may already be offered.
    std::string checkpoint() const;
    void restore(std::string_view checkpoint);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace sirui::pit
