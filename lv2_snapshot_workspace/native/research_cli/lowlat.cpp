#include "arrow_io.hpp"
#include "cli_main.hpp"
#include "stability.hpp"

#include <algorithm>
#include <array>
#include <arrow/compute/initialize.h>
#include <cmath>
#include <iomanip>
#include <numeric>
#include <sstream>
#include <tuple>

namespace {
using namespace research;
using Integer = std::int64_t;
constexpr Integer ns_per_ms = 1000000, ns_per_day = 86400000 * ns_per_ms;
constexpr std::size_t gcd_sample = 100000;

struct TimeEvent {
    Integer channel, seq, timestamp;
    bool operator<(const TimeEvent& other) const {
        return std::tie(channel, seq) < std::tie(other.channel, other.seq);
    }
};

bool continuous(Integer clock_ns) {
    const auto microseconds = clock_ns / 1000;
    return (34200000000 <= microseconds && microseconds <= 41400000000) ||
           (46800000000 <= microseconds && microseconds < 53820000000);
}

std::vector<TimeEvent> continuous_times(const arrow::Table& source, const std::string& code,
                                        std::chrono::sys_days day) {
    const auto midnight = std::chrono::duration_cast<std::chrono::nanoseconds>(day.time_since_epoch()).count();
    const auto time_type = column(source, "ts")->type();
    if (time_type->id() != arrow::Type::TIMESTAMP)
        throw std::runtime_error("ts must be an Arrow timestamp");
    const auto zone = static_cast<const arrow::TimestampType&>(*time_type).timezone();
    const auto times = column_as<arrow::TimestampArray>(source, "ts", arrow::timestamp(arrow::TimeUnit::NANO, zone));
    const auto local = zone.empty() ? times : std::static_pointer_cast<arrow::TimestampArray>(
        take(arrow::compute::CallFunction("local_timestamp", {times})).make_array());
    const auto channels = column_as<arrow::Int64Array>(source, "channel_no", arrow::int64());
    const auto sequences = column_as<arrow::Int64Array>(source, "seq", arrow::int64());
    const auto phases = source.GetColumnByName("phase") ?
        column_as<arrow::StringArray>(source, "phase", arrow::utf8()) : nullptr;
    const auto codes = source.GetColumnByName("code") ?
        column_as<arrow::StringArray>(source, "code", arrow::utf8()) : nullptr;
    std::vector<TimeEvent> events;
    events.reserve(static_cast<std::size_t>(source.num_rows()));
    for (Integer i = 0; i < source.num_rows(); ++i) {
        if (codes && (codes->IsNull(i) ||
            stock_code(codes->GetView(i).substr(0, codes->GetView(i).find('.'))) != code))
            throw std::runtime_error("event security differs from --code");
        if (phases && (phases->IsNull(i) || phases->GetView(i) != "cont")) continue;
        if (times->IsNull(i)) throw std::runtime_error("continuous event has no timestamp");
        const auto timestamp = local->Value(i);
        if (timestamp < midnight || timestamp >= midnight + ns_per_day)
            throw std::runtime_error("event date differs from --date");
        if (!phases && !continuous(timestamp - midnight)) continue;
        events.push_back({channels->IsNull(i) ? 0 : channels->Value(i),
            sequences->IsNull(i) ? 0 : sequences->Value(i), times->Value(i)});
    }
    if (!std::is_sorted(events.begin(), events.end())) std::stable_sort(events.begin(), events.end());
    return events;
}

struct Diagnostics {
    Integer events, distinct, minimum, sample_gcd, resolution;
    double median;
    std::vector<Integer> remainders, remainder_counts, deltas, delta_counts;
    std::vector<double> shares;
};

Diagnostics diagnose(const std::vector<TimeEvent>& events) {
    std::array<Integer, 1000> remainders{};
    std::array<Integer, 1001> clipped{};
    std::vector<Integer> positive;
    positive.reserve(events.size());
    Integer sample_gcd = 0, positive_gcd = 0;
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto clock = events[i].timestamp;
        const auto ms = std::chrono::floor<std::chrono::milliseconds>(std::chrono::nanoseconds(clock)).count();
        ++remainders[static_cast<std::size_t>((ms % 1000 + 1000) % 1000)];
        if (i == 0 || clock <= events[i - 1].timestamp) continue;
        const auto delta = clock - events[i - 1].timestamp;
        const auto rounded = static_cast<Integer>(std::nearbyint(static_cast<double>(delta) / 1e9 * 1000.0));
        if (positive.size() < gcd_sample) {
            sample_gcd = std::gcd(sample_gcd, rounded);
            if (rounded > 0) positive_gcd = std::gcd(positive_gcd, rounded);
        }
        positive.push_back(rounded);
        ++clipped[static_cast<std::size_t>(std::min<Integer>(1000, rounded))];
    }
    Diagnostics result{};
    result.events = static_cast<Integer>(events.size());
    result.sample_gcd = sample_gcd;
    Integer resolution = 0;
    for (std::size_t ms = 0; ms < remainders.size(); ++ms) {
        if (remainders[ms] == 0) continue;
        if (!result.remainders.empty()) resolution = std::gcd(resolution, static_cast<Integer>(ms) - result.remainders.back());
        result.remainders.push_back(static_cast<Integer>(ms));
        result.remainder_counts.push_back(remainders[ms]);
        result.shares.push_back(static_cast<double>(remainders[ms]) / static_cast<double>(result.events));
    }
    result.distinct = static_cast<Integer>(result.remainders.size());
    result.resolution = resolution ? resolution : positive_gcd ? positive_gcd : 1000;
    for (std::size_t ms = 0; ms < clipped.size(); ++ms) {
        if (clipped[ms] == 0) continue;
        result.deltas.push_back(static_cast<Integer>(ms));
        result.delta_counts.push_back(clipped[ms]);
    }
    if (!positive.empty()) {
        result.minimum = *std::min_element(positive.begin(), positive.end());
        const auto middle = positive.begin() + positive.size() / 2;
        std::nth_element(positive.begin(), middle, positive.end());
        result.median = static_cast<double>(*middle);
        if ((positive.size() % 2) == 0)
            result.median = (result.median + static_cast<double>(*std::max_element(positive.begin(), middle))) / 2.0;
    }
    return result;
}

void output(const Diagnostics& result, const fs::path& directory, bool save) {
    const std::vector<std::string> names{"events", "distinct_rem_ms", "min_nonzero_delta_ms",
        "median_nonzero_delta_ms", "gcd_delta_ms_sample", "inferred_resolution_ms"};
    const auto events = std::to_string(result.events), distinct = std::to_string(result.distinct);
    std::ostringstream median;
    median << std::fixed << std::setprecision(1) << result.median;
    const std::vector<std::string> display{events, distinct, std::to_string(result.minimum),
        median.str(), std::to_string(result.sample_gcd), std::to_string(result.resolution)};
    for (const auto& name : names) std::cout << ' ' << name;
    std::cout << '\n';
    for (std::size_t i = 0; i < display.size(); ++i)
        std::cout << ' ' << std::setw(static_cast<int>(names[i].size())) << display[i];
    std::cout << '\n';
    if (!save) return;
    auto one = [](Integer value) { return values<arrow::Int64Builder>(std::vector<Integer>{value}); };
    write_parquet(directory / "timestamp_resolution_summary.parquet", *table(names,
        {one(result.events), one(result.distinct), one(result.minimum),
         values<arrow::DoubleBuilder>(std::vector{result.median}), one(result.sample_gcd), one(result.resolution)}));
    write_parquet(directory / "timestamp_subsecond_hist.parquet", *table({"rem_ms", "count", "share"},
        {values<arrow::Int64Builder>(result.remainders), values<arrow::Int64Builder>(result.remainder_counts),
         values<arrow::DoubleBuilder>(result.shares)}));
    write_parquet(directory / "timestamp_delta_hist.parquet", *table({"delta_ms_clipped", "count"},
        {values<arrow::Int64Builder>(result.deltas), values<arrow::Int64Builder>(result.delta_counts)}));
    std::cout << "saved: " << utf8(directory) << '\n';
}
} // namespace

int run_cli(const std::vector<std::string>& args) {
    using namespace research;
    if (args.empty() || args == std::vector<std::string>{"--help"} ||
        args == std::vector<std::string>{"diagnose", "--help"} ||
        args == std::vector<std::string>{"stability", "--help"}) {
        std::cout << "lowlat diagnose --code CODE --date YYYY-MM-DD --events EVENTS.parquet [--output-root ROOT] [--save]\n";
        std::cout << "lowlat stability --code CODE --dates DATE,... [--output-root ROOT] [--save]\n";
        return args.empty() ? 1 : 0;
    }
    if (args.front() == "stability") {
        check(arrow::compute::Initialize());
        return run_stability(Options(args, 1, {"--code", "--dates", "--output-root"}, {"--save"}));
    }
    if (args.front() != "diagnose") throw std::invalid_argument("unsupported native lowlat command: " + args.front());
    const Options options(args, 1, {"--code", "--date", "--events", "--output-root"}, {"--save"});
    auto code = options.require("--code");
    code = stock_code(std::string_view(code).substr(0, code.find('.')));
    if (code[0] != '0' && code[0] != '3') throw std::invalid_argument("lowlat diagnose supports SZSE 0/3 codes");
    const auto& date = options.require("--date");
    const auto day = trading_day(date);
    if (date < "1678-01-01" || date > "2261-12-31")
        throw std::invalid_argument("date outside native nanosecond timestamp range");
    check(arrow::compute::Initialize());
    const auto events = read_parquet(path(options.require("--events")), {"ts", "channel_no", "seq"}, {"code", "phase"});
    const auto root = options.has("--output-root") ? path(options.require("--output-root")) : default_output("lowlat");
    output(diagnose(continuous_times(*events, code, day)), root / ("code=" + code) / ("date=" + date),
        options.has("--save"));
    return std::cout ? 0 : 1;
}
