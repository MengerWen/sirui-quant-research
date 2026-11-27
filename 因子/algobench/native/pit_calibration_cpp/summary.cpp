#include "wire.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <limits>
#include <map>
#include <stdexcept>

extern "C" std::int64_t calibration_merge_support_v1(std::int64_t, const std::int64_t*,
    const double* const*, const double* const*, double*, double*, std::int64_t) noexcept;
extern "C" int calibration_support_quantiles_v1(std::int64_t, const double*, std::int64_t,
    const double*, std::int64_t*, int) noexcept;

namespace sirui::pit {
namespace {
constexpr auto nanos = 1'000'000'000LL;
constexpr auto day_seconds = 86'400LL;
const double log_gamma = std::log1p(sketch_alpha) - std::log1p(-sketch_alpha);

bool digit(char value) { return value >= '0' && value <= '9'; }

int decimal(std::string_view text) {
    int value = 0;
    for (const char c : text) {
        if (!digit(c)) throw std::invalid_argument("invalid date or timestamp digit");
        value = value * 10 + (c - '0');
    }
    return value;
}

struct Symbol {
    std::string_view ticker;
    std::optional<Market> market;
    std::optional<Bucket> board;
};

Symbol symbol(std::string_view code) {
    constexpr std::string_view whitespace = " \t\r\n\f\v";
    const auto first = code.find_first_not_of(whitespace);
    if (first == code.npos) throw std::invalid_argument("empty stock code");
    code = code.substr(first, code.find_last_not_of(whitespace) - first + 1);
    const auto ticker = code.substr(0, 6);
    if (ticker.size() != 6 || !std::ranges::all_of(ticker, digit))
        throw std::invalid_argument("stock code must have six ASCII digits");
    std::optional<Market> exchange;
    if (code.size() > 6) {
        if (code[6] != '.' || code.size() > 11) throw std::invalid_argument("invalid stock suffix");
        std::string suffix(code.substr(7));
        for (auto& c : suffix) if (c >= 'a' && c <= 'z') c -= 'a' - 'A';
        if (suffix == "SH" || suffix == "XSHG") exchange = Market::sse;
        else if (suffix == "SZ" || suffix == "XSHE") exchange = Market::szse;
        else throw std::invalid_argument("invalid stock exchange suffix");
    }
    std::optional<Bucket> board;
    std::optional<Market> inferred;
    if (ticker.starts_with("6")) inferred = Market::sse;
    else if (ticker.starts_with("0") || ticker.starts_with("3")) inferred = Market::szse;
    if (exchange && inferred && exchange != inferred)
        throw std::invalid_argument("stock prefix conflicts with exchange suffix");
    if (ticker.starts_with("60")) board = Bucket::sse_main_60;
    else if (ticker.starts_with("688")) board = Bucket::sse_star_688;
    else if (ticker.starts_with("00")) board = Bucket::szse_main_00;
    else if (ticker.starts_with("30")) board = Bucket::szse_chinext_30;
    return {ticker, exchange ? exchange : inferred, board};
}

bool positive(double value) { return std::isfinite(value) && value > 0; }

std::uint64_t add_count(std::uint64_t left, std::uint64_t right) {
    if (right > UINT64_MAX - left) throw std::overflow_error("coverage counter overflow");
    return left + right;
}

bool digest(std::string_view sha) {
    return sha.size() == 64 && std::ranges::all_of(sha, [](char c) {
        return digit(c) || (c >= 'a' && c <= 'f');
    });
}

double median(std::vector<double>& values) {
    const auto middle = values.begin() + values.size() / 2;
    std::nth_element(values.begin(), middle, values.end());
    const double value = values.size() % 2 ? *middle : (*std::max_element(values.begin(), middle) + *middle) / 2.;
    if (!positive(value)) throw std::overflow_error("kernel day median is out of range");
    return value;
}

void check_mass(long double mass, bool present, const char* message) {
    if (std::abs(mass - (present ? 1.L : 0.L)) > 1e-12L) throw std::invalid_argument(message);
}

struct PreparedStock {
    std::string_view ticker;
    std::optional<Bucket> board;
    std::span<const Observation> observations;
    std::vector<Point> exact;
    Coverage coverage{1, 0, 0};
    long double mass = 0;
};

}  // namespace

Day parse_day(std::string_view text) {
    using namespace std::chrono;
    if (text.size() != 10 || text[4] != '-' || text[7] != '-')
        throw std::invalid_argument("expected YYYY-MM-DD");
    const auto y = decimal(text.substr(0, 4));
    const year_month_day date{year{y}, month{static_cast<unsigned>(decimal(text.substr(5, 2)))},
        day{static_cast<unsigned>(decimal(text.substr(8, 2)))}};
    if (y < 1992 || y > 2261 || !date.ok()) throw std::invalid_argument("date outside supported Shanghai clock range");
    return static_cast<Day>(sys_days{date}.time_since_epoch().count());
}

std::string format_day(Day day) {
    using namespace std::chrono;
    const auto minimum = sys_days{year{1992}/1/1}.time_since_epoch().count();
    const auto maximum = sys_days{year{2261}/12/31}.time_since_epoch().count();
    if (day < minimum || day > maximum) throw std::invalid_argument("date outside timestamp range");
    const year_month_day date{sys_days{days{day}}};
    const auto padded = [](unsigned value) {
        auto text = std::to_string(value);
        if (value < 10) text.insert(text.begin(), '0');
        return text;
    };
    return std::to_string(static_cast<int>(date.year())) + "-" +
        padded(static_cast<unsigned>(date.month())) + "-" + padded(static_cast<unsigned>(date.day()));
}

Timestamp parse_timestamp(std::string_view text) {
    if (text.size() < 20 || text[10] != 'T' || text[13] != ':' || text[16] != ':')
        throw std::invalid_argument("expected RFC 3339 timestamp with explicit offset");
    const auto date = parse_day(text.substr(0, 10));
    const int hours = decimal(text.substr(11, 2));
    const int minutes = decimal(text.substr(14, 2));
    const int seconds = decimal(text.substr(17, 2));
    if (hours > 23 || minutes > 59 || seconds > 59) throw std::invalid_argument("invalid clock time");
    text.remove_prefix(19);
    int fraction = 0;
    if (text.front() == '.') {
        text.remove_prefix(1);
        const auto offset = text.find_first_not_of("0123456789");
        if (offset == 0 || offset > 9) throw std::invalid_argument("invalid fractional seconds");
        fraction = decimal(text.substr(0, offset));
        for (auto i = offset; i < 9; ++i) fraction *= 10;
        text.remove_prefix(offset);
    }
    int offset_seconds = 0;
    if (text != "Z") {
        if (text.size() != 6 || (text[0] != '+' && text[0] != '-') || text[3] != ':')
            throw std::invalid_argument("timestamp offset is required");
        const int h = decimal(text.substr(1, 2));
        const int m = decimal(text.substr(4, 2));
        if (h > 23 || m > 59 || text == "-00:00") throw std::invalid_argument("invalid timestamp offset");
        offset_seconds = (text[0] == '+' ? 1 : -1) * (h * 3600 + m * 60);
    }
    return (date * day_seconds + hours * 3600 + minutes * 60 + seconds - offset_seconds) * nanos + fraction;
}

Day shanghai_day(Timestamp time) {
    constexpr auto day_ns = day_seconds * nanos;
    const auto offset = time % day_ns + 8 * 3600 * nanos;
    return static_cast<Day>(time / day_ns + (offset < 0 ? -1 : offset >= day_ns ? 1 : 0));
}

std::string_view name(Bucket bucket) {
    constexpr std::array<std::string_view, 5> names{"all_market", "sse_main_60", "sse_star_688",
        "szse_main_00", "szse_chinext_30"};
    return names.at(static_cast<std::size_t>(bucket));
}

std::optional<Bucket> classify_board(std::string_view code) {
    try {
        return symbol(code).board;
    } catch (const std::invalid_argument&) {
        return std::nullopt;
    }
}

std::vector<Metric> catalogue(Market market) {
    using enum Estimator;
    using enum Transform;
    if (market != Market::sse && market != Market::szse) throw std::invalid_argument("unknown calibration market");
    std::vector<Metric> metrics;
    for (const auto* id : {"theta_wall_seconds", "theta_events", "theta_qty", "theta_price_ticks",
                           "theta_bbo_ticks", "theta_marketability_ticks"})
        metrics.push_back({id, kernel_median, .5, divide_by_ln2});
    metrics.push_back({"episode_wall_seconds", exact_quantile, .99, ceil_nanoseconds});
    metrics.push_back({"episode_event_gate", exact_quantile, .99, ceil_integer});
    metrics.push_back({"search_wall_seconds", exact_quantile, .999, ceil_nanoseconds});
    metrics.push_back({"search_event_gate", exact_quantile, .999, ceil_integer});
    metrics.push_back({"price_upper_ticks", exact_quantile, .999, ceil_integer});
    metrics.push_back({"theta40_L", exact_quantile, .5, identity});
    metrics.push_back({"c_priceprio", exact_quantile, .5, divide_by_ln2});
    metrics.push_back({"c_queue", log_quantile, .5, divide_by_ln2});
    metrics.push_back({"tau_hc", log_quantile, .75, identity});
    metrics.push_back({"lambda42", log_quantile, .05, identity});
    metrics.push_back({"lambda40", log_quantile, .05, identity});
    metrics.push_back({"lambda_RV", log_quantile, .1, identity});
    metrics.push_back({"theta_D_p03", log_quantile, .5, identity});
    const std::string exchange = market == Market::sse ? "XSHG" : "XSHE";
    for (const auto* board : market == Market::sse ? std::array{"Main", "STAR"} : std::array{"MainBoard", "GEM"}) {
        const auto key = exchange + "|" + board;
        metrics.push_back({"f85_depth_scale/exchange_board_liquidity/" + key + "|global", log_quantile, .5, identity});
        metrics.push_back({"f85_depth_scale/exchange_board/" + key, log_quantile, .5, identity});
    }
    metrics.push_back({"f85_depth_scale/exchange/" + exchange, log_quantile, .5, identity});
    metrics.push_back({"f85_depth_scale/global/global", log_quantile, .5, identity});
    if (market == Market::sse) metrics.push_back({"lambda42_act", log_quantile, .05, identity});
    return metrics;
}

Metric metric(Market market, std::string_view id) {
    const auto metrics = catalogue(market);
    const auto found = std::ranges::find(metrics, id, &Metric::name);
    if (found == metrics.end()) throw std::invalid_argument("unknown calibration metric: " + std::string(id));
    return *found;
}

double parameter_value(const Metric& definition, double statistic) {
    using enum Transform;
    double value = statistic;
    switch (definition.transform) {
    case identity: break;
    case divide_by_ln2: value = statistic / ln2; break;
    case ceil_nanoseconds: value = std::ceil(statistic * 1e9) / 1e9; break;
    case ceil_integer:
        value = std::ceil(statistic);
        if (value >= 0x1p63) throw std::overflow_error("calibration integer gate exceeds int64");
        break;
    }
    if (!positive(value)) throw std::overflow_error("calibration parameter out of range");
    return value;
}

int sketch_index(double value) {
    if (!positive(value)) throw std::invalid_argument("sketch values must be positive and finite");
    const auto index = static_cast<int>(std::ceil(std::log(value) / log_gamma));
    if (!positive(sketch_value(index))) throw std::range_error("sketch representative is out of range");
    return index;
}

double sketch_value(int index) {
    return std::exp(static_cast<double>(index) * log_gamma + std::log1p(-sketch_alpha));
}

std::vector<Point> merge_equal_runs(std::span<const std::span<const Point>> runs) {
    std::vector<std::int64_t> lengths;
    std::vector<double> values, weights;
    std::vector<const double*> value_rows, weight_rows;
    std::size_t size = 0;
    for (const auto run : runs) {
        if (run.empty()) continue;
        if (run.size() > INT64_MAX - size) throw std::length_error("exact support exceeds native capacity");
        lengths.push_back(static_cast<std::int64_t>(run.size()));
        size += run.size();
    }
    if (size == 0) return {};
    values.reserve(size);
    weights.reserve(size);
    for (const auto run : runs) {
        if (run.empty()) continue;
        value_rows.push_back(values.data() + values.size());
        weight_rows.push_back(weights.data() + weights.size());
        for (const auto& point : run) {
            values.push_back(point.value);
            weights.push_back(point.weight);
        }
    }
    std::vector<double> out_values(size), out_weights(size);
    const auto written = calibration_merge_support_v1(
        lengths.size(), lengths.data(), value_rows.data(), weight_rows.data(),
        out_values.data(), out_weights.data(), size);
    if (written < 0) throw std::invalid_argument("invalid native calibration support");
    std::vector<Point> result;
    result.reserve(static_cast<std::size_t>(written));
    for (std::int64_t i = 0; i < written; ++i) result.push_back({out_values[i], out_weights[i]});
    return result;
}

double exact_quantile(std::span<const Point> points, double probability) {
    std::vector<double> weights;
    weights.reserve(points.size());
    for (const auto& point : points) weights.push_back(point.weight);
    std::int64_t index;
    if (calibration_support_quantiles_v1(weights.size(), weights.data(), 1, &probability, &index, 1) != 0)
        throw std::invalid_argument("invalid native quantile input");
    return points[index].value;
}

namespace detail {
void validate_series(const Series& series) {
    const auto definition = metric(series.market, series.metric);
    if (series.stage.empty() || !digest(series.upstream_sha256) || series.observation_contract.empty() ||
        series.cutoff.empty() || series.universe_contract.empty())
        throw std::invalid_argument("incomplete daily summary series identity");
    if (!series.retain_exact && definition.estimator != Estimator::log_quantile)
        throw std::invalid_argument("kernels and discrete metrics require exact support");
    if (series.edges.empty() || !std::ranges::all_of(series.edges, [](double v) { return std::isfinite(v); }) ||
        std::adjacent_find(series.edges.begin(), series.edges.end(), std::greater_equal<>()) != series.edges.end())
        throw std::invalid_argument("histogram needs finite, strictly increasing edges");
}

void validate_identity(const DayIdentity& identity) {
    format_day(identity.day);
    if (identity.revision == 0 || shanghai_day(identity.available_at) < identity.day ||
        !digest(identity.input_sha256) || !digest(identity.availability_sha256) || !digest(identity.stock_pool_sha256))
        throw std::invalid_argument("invalid day, availability evidence or revision");
}

void add_coverage(Coverage& left, const Coverage& right) {
    left = {add_count(left.stocks, right.stocks), add_count(left.defined_stocks, right.defined_stocks),
            add_count(left.events, right.events), add_count(left.zero_events, right.zero_events),
            add_count(left.missing_events, right.missing_events)};
}

void add_bin(Bin& left, const Bin& right, double scale) {
    left = {add_count(left.count, right.count), left.weight + scale * right.weight,
        left.weighted_sum + scale * right.weighted_sum,
        left.weighted_square_sum + scale * right.weighted_square_sum};
    if (!std::isfinite(left.weight) || !std::isfinite(left.weighted_sum) || !std::isfinite(left.weighted_square_sum))
        throw std::overflow_error("histogram moments overflow");
}
}  // namespace detail

DailySummary summarize(const Series& series, const DayIdentity& identity, std::span<const StockRun> stocks) {
    detail::validate_series(series);
    detail::validate_identity(identity);
    const auto definition = metric(series.market, series.metric);
    const bool kernel = definition.estimator == Estimator::kernel_median;
    const bool sketch = definition.estimator == Estimator::log_quantile;
    DailySummary result{series, identity, {}, {}, {}};
    std::vector<PreparedStock> inputs;
    inputs.reserve(stocks.size());
    for (const auto& stock : stocks) {
        const auto code = symbol(stock.code);
        if (code.market && code.market != series.market) throw std::invalid_argument("stock in the wrong market");
        if (kernel && stock.points.size() > 1) throw std::invalid_argument("multiple kernel stock-day medians");
        PreparedStock input{code.ticker, code.board, stock.points, {}};
        input.coverage.zero_events = stock.zero_events;
        input.coverage.missing_events = stock.missing_events;
        double before = 0;
        for (const auto& point : stock.points) {
            if (!positive(point.value) || !positive(point.weight) || point.value <= before || point.count == 0)
                throw std::invalid_argument("invalid or non-unique stock support point");
            input.exact.push_back({point.value, point.weight});
            input.mass += point.weight;
            input.coverage.events = add_count(input.coverage.events, point.count);
            before = point.value;
        }
        input.coverage.defined_stocks = !stock.points.empty();
        inputs.push_back(std::move(input));
    }
    std::ranges::sort(inputs, {}, &PreparedStock::ticker);
    if (std::adjacent_find(inputs.begin(), inputs.end(), [](const auto& a, const auto& b) {
            return a.ticker == b.ticker;
        }) != inputs.end()) throw std::invalid_argument("duplicate certified stock code");

    std::array<std::vector<const PreparedStock*>, buckets.size()> grouped;
    for (const auto& stock : inputs) {
        grouped[0].push_back(&stock);
        if (stock.board) grouped[static_cast<std::size_t>(*stock.board)].push_back(&stock);
        else detail::add_coverage(result.unbucketed, stock.coverage);
    }
    for (std::size_t i = 0; i < grouped.size(); ++i) {
        auto& bucket = result.data[i];
        bucket.histogram.resize(series.edges.size() + 1);
        std::vector<std::span<const Point>> runs;
        std::vector<double> medians;
        for (const auto* stock : grouped[i]) detail::add_coverage(bucket.coverage, stock->coverage);
        for (const auto* stock : grouped[i]) {
            if (stock->exact.empty()) continue;
            runs.emplace_back(stock->exact);
            if (kernel) medians.push_back(stock->exact.front().value);
            for (const auto& point : stock->observations) {
                const double weight = kernel ? 1. / bucket.coverage.defined_stocks :
                    static_cast<double>(point.weight / (stock->mass * bucket.coverage.defined_stocks));
                const auto pos = std::ranges::upper_bound(series.edges, point.value) - series.edges.begin();
                const double weighted = weight * point.value;
                detail::add_bin(bucket.histogram[pos], {point.count, weight, weighted, weighted * point.value}, 1.);
            }
        }
        if (kernel) {
            if (!medians.empty()) bucket.exact.push_back({median(medians), 1.});
            continue;
        }
        auto exact = merge_equal_runs(runs);
        if (sketch) {
            for (const auto& p : exact) {
                const int index = sketch_index(p.value);
                if (!bucket.sketch.empty() && bucket.sketch.back().index == index)
                    bucket.sketch.back().weight += p.weight;
                else bucket.sketch.push_back({index, p.weight});
            }
        }
        if (series.retain_exact) bucket.exact = std::move(exact);
    }
    result.sha256 = detail::summary_digest(result);
    return result;
}

void verify(const DailySummary& day) {
    detail::validate_series(day.series);
    detail::validate_identity(day.identity);
    const auto definition = metric(day.series.market, day.series.metric);
    Coverage accounted = day.unbucketed;
    if (accounted.defined_stocks > accounted.stocks || accounted.events < accounted.defined_stocks ||
        (accounted.defined_stocks == 0 && accounted.events != 0))
        throw std::invalid_argument("invalid unbucketed coverage");
    for (std::size_t i = 0; i < day.data.size(); ++i) {
        const auto& b = day.data[i];
        const bool present = b.coverage.defined_stocks != 0;
        if (b.coverage.defined_stocks > b.coverage.stocks || b.coverage.events < b.coverage.defined_stocks ||
            (b.coverage.events != 0) != present ||
            b.histogram.size() != day.series.edges.size() + 1 ||
            (present && day.series.retain_exact) != !b.exact.empty() ||
            (present && definition.estimator == Estimator::log_quantile) != !b.sketch.empty() ||
            (definition.estimator == Estimator::kernel_median && b.exact.size() > 1) ||
            (day.series.market == Market::sse && i >= 3 && b.coverage.stocks != 0) ||
            (day.series.market == Market::szse && (i == 1 || i == 2) && b.coverage.stocks != 0))
            throw std::invalid_argument("inconsistent bucket support and coverage");
        if (i != 0) detail::add_coverage(accounted, b.coverage);
        std::uint64_t count = 0;
        long double mass = 0, exact_mass = 0, sketch_mass = 0;
        for (const auto& bin : b.histogram) {
            if (!std::isfinite(bin.weight) || !std::isfinite(bin.weighted_sum) ||
                !std::isfinite(bin.weighted_square_sum) || bin.weight < 0 || bin.weighted_sum < 0 ||
                bin.weighted_square_sum < 0 || (bin.count != 0) != (bin.weight > 0) ||
                (!bin.count && (bin.weighted_sum != 0 || bin.weighted_square_sum != 0)))
                throw std::invalid_argument("invalid histogram bin");
            count = add_count(count, bin.count);
            mass += bin.weight;
        }
        double previous = 0;
        for (const auto& point : b.exact) {
            if (!positive(point.value) || point.value <= previous || !positive(point.weight))
                throw std::invalid_argument("invalid exact run");
            previous = point.value;
            exact_mass += point.weight;
        }
        int index = std::numeric_limits<int>::min();
        for (const auto& bin : b.sketch) {
            if (bin.index <= index || !positive(sketch_value(bin.index)) || !positive(bin.weight))
                throw std::invalid_argument("invalid logarithmic sketch bin");
            index = bin.index;
            sketch_mass += bin.weight;
        }
        if (count != b.coverage.events) throw std::invalid_argument("histogram event coverage disagrees");
        check_mass(mass, present, "invalid histogram unit mass");
        check_mass(exact_mass, !b.exact.empty(), "invalid exact unit mass");
        check_mass(sketch_mass, !b.sketch.empty(), "invalid sketch unit mass");
    }
    if (accounted != day.data.front().coverage) throw std::invalid_argument("all_market coverage disagrees");
    for (std::size_t bin = 0; bin < day.data.front().histogram.size(); ++bin) {
        auto remaining = day.data.front().histogram[bin].count;
        for (std::size_t i = 1; i < day.data.size(); ++i) {
            if (day.data[i].histogram[bin].count > remaining)
                throw std::invalid_argument("all_market bin coverage disagrees");
            remaining -= day.data[i].histogram[bin].count;
        }
    }
    if (day.sha256 != detail::summary_digest(day)) throw std::invalid_argument("daily summary SHA-256 mismatch");
}

}  // namespace sirui::pit
