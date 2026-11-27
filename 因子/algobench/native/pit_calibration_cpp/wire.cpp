#include "wire.hpp"

#include <openssl/evp.h>

#include <algorithm>
#include <bit>
#include <cmath>
#include <fstream>
#include <iterator>
#include <limits>
#include <stdexcept>

namespace sirui::pit {
namespace {
constexpr std::string_view schema = "sirui.pit-calibration.day.v1";

using detail::read_count;
using detail::read_coverage;
using detail::write_coverage;

void check_array(const Json& value, std::size_t width) {
    if (!value.is_array() || value.size() != width) throw std::invalid_argument("wrong summary array width");
}

Json write_identity(const DayIdentity& identity) {
    return {{"trading_day", format_day(identity.day)}, {"available_at_utc_ns", identity.available_at},
        {"revision", identity.revision}, {"input_sha256", identity.input_sha256},
        {"availability_sha256", identity.availability_sha256}, {"stock_pool_sha256", identity.stock_pool_sha256}};
}

Json write_histogram(const std::vector<Bin>& bins) {
    Json result = Json::array();
    for (const auto& bin : bins) result.push_back({bin.count, bin.weight, bin.weighted_sum, bin.weighted_square_sum});
    return result;
}

Json day_payload(const DailySummary& day) {
    Json bucket_rows = Json::object();
    for (const auto bucket : buckets) {
        const auto& b = day.data[static_cast<std::size_t>(bucket)];
        Json exact = Json::array(), sketch = Json::array();
        for (const auto& p : b.exact) exact.push_back({p.value, p.weight});
        for (const auto& bin : b.sketch) sketch.push_back({bin.index, bin.weight});
        bucket_rows[name(bucket)] = {{"coverage", write_coverage(b.coverage)}, {"histogram", write_histogram(b.histogram)},
            {"exact", std::move(exact)}, {"log_sketch", std::move(sketch)}};
    }
    return {{"schema", schema}, {"series", write_series(day.series)}, {"identity", write_identity(day.identity)},
        {"unbucketed", write_coverage(day.unbucketed)}, {"buckets", std::move(bucket_rows)}};
}

void require_array(const Json& value) {
    if (!value.is_array()) throw std::invalid_argument("expected JSON array");
}

std::string read_bytes(const std::filesystem::path& path) {
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("cannot open " + path.string());
    std::string bytes(std::istreambuf_iterator<char>{input}, {});
    if (input.bad() || bytes.empty()) throw std::runtime_error("cannot read " + path.string());
    return bytes;
}

Json flatten(const Json& row) {
    Json result = row.at("parameters");
    if (row.contains("lambda42_act")) result["lambda42_act"] = row.at("lambda42_act");
    if (!row.contains("structural_calibration")) return result;
    for (const auto& values : row.at("structural_calibration").at("parameter_groups")) {
        for (const auto& [key, value] : values.at("values").items()) {
            if (key == "group_depth_scales") {
                for (const auto& [level, groups] : value.items())
                    for (const auto& [group, number] : groups.items())
                        result["f85_depth_scale/" + level + "/" + group] = number;
            } else if (key != "q0" && key != "merge_rounds" && key != "minimum_group_stock_days") {
                result[key] = value;
            }
        }
    }
    return result;
}

bool same(double a, double b) { return std::bit_cast<std::uint64_t>(a) == std::bit_cast<std::uint64_t>(b); }

void require(bool condition, const std::string& label) {
    if (!condition) throw std::runtime_error("Phase 1 evidence disagrees: " + label);
}

bool exact_key(const Metric& m) { return m.estimator != Estimator::log_quantile; }

}  // namespace

namespace detail {
std::uint64_t read_count(const Json& value) {
    if (value.is_number_unsigned()) return value.get<std::uint64_t>();
    if (value.is_number_integer() && value.get<std::int64_t>() >= 0) return value.get<std::uint64_t>();
    throw std::invalid_argument("expected nonnegative integer");
}

Json write_coverage(const Coverage& coverage) {
    return Json::array({coverage.stocks, coverage.defined_stocks, coverage.events, coverage.zero_events,
        coverage.missing_events});
}

Coverage read_coverage(const Json& value) {
    check_array(value, 5);
    Coverage result{read_count(value[0]), read_count(value[1]), read_count(value[2]),
        read_count(value[3]), read_count(value[4])};
    if (result.defined_stocks > result.stocks || result.defined_stocks > result.events)
        throw std::invalid_argument("inconsistent coverage counters");
    return result;
}

std::string sha256(std::string_view bytes) {
    std::array<unsigned char, EVP_MAX_MD_SIZE> digest{};
    unsigned size = 0;
    if (EVP_Digest(bytes.data(), bytes.size(), digest.data(), &size, EVP_sha256(), nullptr) != 1 || size != 32)
        throw std::runtime_error("SHA-256 failed");
    constexpr std::string_view digits = "0123456789abcdef";
    std::string hex;
    hex.reserve(64);
    for (unsigned i = 0; i < size; ++i) {
        hex.push_back(digits[digest[i] >> 4]);
        hex.push_back(digits[digest[i] & 15]);
    }
    return hex;
}

std::string summary_digest(const DailySummary& day) { return sha256(day_payload(day).dump()); }
}  // namespace detail

Json write_series(const Series& series) {
    return {{"market", series.market == Market::sse ? "SSE" : "SZSE"}, {"metric", series.metric},
        {"stage", series.stage}, {"upstream_sha256", series.upstream_sha256},
        {"observation_contract", series.observation_contract}, {"cutoff", series.cutoff},
        {"universe_contract", series.universe_contract}, {"edges", series.edges}, {"retain_exact", series.retain_exact}};
}

Series read_series(const Json& document) {
    const auto market = document.at("market").get<std::string_view>();
    if (market != "SSE" && market != "SZSE") throw std::invalid_argument("unknown market");
    Series result{market == "SSE" ? Market::sse : Market::szse, document.at("metric"), document.at("stage"),
        document.at("upstream_sha256"), document.at("observation_contract"), document.at("cutoff"),
        document.at("universe_contract"), document.at("edges").get<std::vector<double>>(),
        document.value("retain_exact", true)};
    detail::validate_series(result);
    return result;
}

DayIdentity read_identity(const Json& document) {
    Timestamp time;
    if (document.contains("available_at") == document.contains("available_at_utc_ns"))
        throw std::invalid_argument("exactly one availability clock is required");
    if (document.contains("available_at")) time = parse_timestamp(document.at("available_at").get<std::string_view>());
    else {
        const auto& utc = document.at("available_at_utc_ns");
        if (!utc.is_number_integer() || (utc.is_number_unsigned() && read_count(utc) > INT64_MAX))
            throw std::invalid_argument("availability nanosecond count must fit int64");
        time = utc.get<Timestamp>();
    }
    DayIdentity result{parse_day(document.at("trading_day").get<std::string_view>()), time, read_count(document.at("revision")),
        document.at("input_sha256"), document.at("availability_sha256"), document.at("stock_pool_sha256")};
    detail::validate_identity(result);
    return result;
}

std::vector<StockRun> read_stocks(const Json& document) {
    require_array(document);
    std::vector<StockRun> stocks;
    for (const auto& value : document) {
        StockRun stock{value.at("code"), {}, read_count(value.value("zero_events", Json(0))),
            read_count(value.value("missing_events", Json(0)))};
        const auto& points = value.at("points");
        require_array(points);
        for (const auto& p : points) {
            check_array(p, 3);
            stock.points.push_back({p[0].get<double>(), p[1].get<double>(), read_count(p[2])});
        }
        stocks.push_back(std::move(stock));
    }
    return stocks;
}

Json write_day(const DailySummary& day) {
    auto result = day_payload(day);
    result["sha256"] = day.sha256;
    return result;
}

DailySummary read_day(const Json& document) {
    if (document.at("schema") != schema) throw std::invalid_argument("unknown daily summary schema");
    DailySummary day{read_series(document.at("series")), read_identity(document.at("identity")), {},
        read_coverage(document.at("unbucketed")), document.at("sha256")};
    const auto& entries = document.at("buckets");
    if (!entries.is_object() || entries.size() != buckets.size())
        throw std::invalid_argument("daily summary requires exactly five buckets");
    for (const auto bucket : buckets) {
        const auto& row = entries.at(name(bucket));
        auto& out = day.data[static_cast<std::size_t>(bucket)];
        out.coverage = read_coverage(row.at("coverage"));
        for (const auto& key : {"histogram", "exact", "log_sketch"}) require_array(row.at(key));
        for (const auto& b : row.at("histogram")) {
            check_array(b, 4);
            out.histogram.push_back({read_count(b[0]), b[1].get<double>(), b[2].get<double>(), b[3].get<double>()});
        }
        for (const auto& p : row.at("exact")) {
            check_array(p, 2);
            out.exact.push_back({p[0].get<double>(), p[1].get<double>()});
        }
        for (const auto& b : row.at("log_sketch")) {
            check_array(b, 2);
            const auto index = b[0].get<std::int64_t>();
            if (!b[0].is_number_integer() || (b[0].is_number_unsigned() && read_count(b[0]) > INT32_MAX) ||
                index < INT32_MIN || index > INT32_MAX) throw std::invalid_argument("invalid sketch index");
            out.sketch.push_back({static_cast<int>(index), b[1].get<double>()});
        }
    }
    // Reject unknown/ambiguous wire fields. Integer and floating encodings
    // still canonicalize through the typed payload before digest comparison.
    const auto canonical = write_day(day);
    if (canonical != document) throw std::invalid_argument("noncanonical daily summary fields");
    verify(day);
    return day;
}

Json write_result(const Result& result) {
    Json data = Json::object();
    for (const auto bucket : buckets) {
        const auto& value = result.data[static_cast<std::size_t>(bucket)];
        data[name(bucket)] = {{"coverage", write_coverage(value.coverage)}, {"supported_days", value.supported_days},
            {"effective_days", value.effective_days}, {"parameter", value.parameter ? Json(*value.parameter) : Json(nullptr)},
            {"statistic", value.statistic ? Json(*value.statistic) : Json(nullptr)},
            {"histogram", write_histogram(value.histogram)}};
    }
    return {{"decision_at_utc_ns", result.decision_at}, {"eligible_days", result.eligible_days},
        {"unbucketed", write_coverage(result.unbucketed)}, {"buckets", std::move(data)}};
}

Json phase1_evidence(const std::filesystem::path& directory) {
    constexpr std::string_view cutoff = "2026-10-30";
    Json hashes = Json::object();
    const auto load = [&](const auto* file) {
        const auto bytes = read_bytes(directory / file);
        hashes[file] = detail::sha256(bytes);
        return Json::parse(bytes);
    };
    hashes["track_d_phase1_summary.md"] = detail::sha256(read_bytes(directory / "track_d_phase1_summary.md"));
    const auto validation = load("uddsketch_683d_validation.json");
    const auto plateau = load("smooth_window_plateau_683d.json");
    const auto perturbation = load("upstream_perturbation_10d.json");
    require(validation.at("date_cutoff") == cutoff && validation.at("total_dates") == 683, "research boundary");
    Json result = {{"schema", "sirui.pit-calibration.phase1-evidence.v1"},
        {"scope", "checks published output tables and receipts; raw support frames not read"},
        {"cutoff", cutoff}, {"historical_delivery_verified", validation.at("historical_provider_delivery_timestamp_verified")}};
    std::vector<std::string> common_dates;
    for (const auto market : {Market::sse, Market::szse}) {
        const auto id = market == Market::sse ? "SSE" : "SZSE";
        const auto table = load(market == Market::sse ? "pit_runtime_params_683d_sse.json" : "pit_runtime_params_683d_szse.json");
        const auto& coverage = validation.at("market_coverage").at(id);
        const auto& smooth = plateau.at("markets").at(id);
        const auto& comparisons = coverage.at("phase1_reference_precision").at(market == Market::sse ? "metrics" : "precision");
        const auto& paired = perturbation.at("markets").at(id);
        const auto dates = table.at("dates").get<std::vector<std::string>>();
        require(table.at("market") == id && table.at("end_date_limit") == cutoff &&
            dates.size() == 683 && dates.front() == "2024-01-02" && dates.back() == cutoff &&
            table.at("dates") == coverage.at("observed_dates") && table.at("dates") == smooth.at("dates"),
            "calendar or market identity");
        if (common_dates.empty()) common_dates = dates;
        require(common_dates == dates, "two-market calendar");
        const auto metrics = catalogue(market);
        require(metrics.size() == comparisons.size() && metrics.size() == table.at("research_windows").size(),
            "market metric coverage");
        std::size_t exact_receipts = 0, continuous_receipts = 0, observed_values = 0, research_differences = 0;
        double max_error = 0.;
        for (const auto& m : metrics) {
            const auto& cell = comparisons.at(m.name);
            const double reference = cell.at(market == Market::sse ? "signed_reference" : "expected");
            const double estimate = cell.at(market == Market::sse ? "estimate" : "observed");
            require(coverage.at("reference_gate").at("metrics").at(m.name).at("direct_phase1_comparison") == true &&
                std::isfinite(reference) && reference > 0 && cell.at("passed") == true, m.name);
            if (exact_key(m)) {
                require(same(reference, estimate) && cell.at("zero_ulp") == true, m.name + " exact reference");
                ++exact_receipts;
            } else {
                const auto error = std::abs(estimate / reference - 1.) * 100.;
                require(error <= .025 && std::abs(error - cell.at("error_pct").get<double>()) < 1e-10, m.name + " error");
                max_error = std::max(max_error, error);
                ++continuous_receipts;
            }
            require(smooth.at("metrics").at(m.name).at("coverage") == dates.size(), m.name + " window support");
            const auto& options = smooth.at("metrics").at(m.name).at("options");
            for (const auto* option : {"expanding", "5", "10", "20", "40", "60", "120"})
                require(options.at(option).at("segments").at("all_predictable").at("days") == 682, m.name + " window grid");
        }
        const auto& expanding = table.at("expanding");
        const auto& research = table.at("recommended_window_research");
        require(expanding.size() == dates.size() && research.size() == dates.size(), "output row coverage");
        for (std::size_t i = 0; i < dates.size(); ++i) {
            if (i) require(parse_day(dates[i]) > parse_day(dates[i - 1]), "ordered trading dates");
            const Json as_of = i ? Json(dates[i - 1]) : Json(nullptr);
            for (const auto* lane : {&expanding, &research}) {
                const auto& row = lane->at(i);
                require(row.at("date") == dates[i] && row.at("as_of_date") == as_of &&
                    row.at("history_days") == i, "strict prior-session output label");
            }
            const auto a = flatten(expanding.at(i));
            const auto b = flatten(research.at(i));
            require(a.size() == b.size() && (i != 0 || a.empty()), "window availability");
            observed_values += a.size();
            for (const auto& [key, value] : a.items()) {
                const auto rule = metric(market, key);
                const double first = value.get<double>();
                const double second = b.at(key).get<double>();
                require(std::isfinite(first) && first > 0 && std::isfinite(second) && second > 0, key + " parameter");
                if (!same(first, second)) {
                    require(rule.name == "c_queue" && market == Market::szse &&
                        table.at("research_windows").at(key) == "120", key + " unexpected window change");
                    ++research_differences;
                }
            }
        }
        require(paired.size() == 10, "paired comparison count");
        for (const auto& [date, row] : paired.items()) {
            require(std::ranges::binary_search(dates, date) && row.at("paired_stock_hashes").get<int>() > 0,
                "paired input date or coverage");
            for (const auto& [key, values] : row.at("metrics").items()) {
                metric(market, key);
                const double causal = values.at("causal"), fixed = values.at("fixed");
                require(std::isfinite(causal) && std::isfinite(fixed), "nonfinite perturbation result");
            }
        }
        result["markets"][id] = {{"decision_rows", dates.size()}, {"expanding_values_checked", observed_values},
            {"published_research_value_differences", research_differences}, {"published_601d_exact_0ulp", exact_receipts},
            {"published_601d_continuous_metrics", continuous_receipts}, {"published_601d_max_relative_error_pct", max_error},
            {"upstream_pair_count", paired.size()}};
    }
    result["sha256"] = std::move(hashes);
    return result;
}

Json kernel_bootstrap_evidence(const std::filesystem::path& directory, const std::filesystem::path& daily_file) {
    const auto bytes = read_bytes(daily_file);
    const auto digest = detail::sha256(bytes);
    const auto daily = Json::parse(bytes);
    require(daily.at("schema") == "track-d-daily-estimates-v1", "kernel bootstrap schema");
    Json result = {{"scope", "all-market signed daily kernel medians, converted from published parameter units"},
        {"clock", "historical replay assumption: available 15:00 Shanghai on each input date"},
        {"daily_file_sha256", digest}};
    for (const auto market : {Market::sse, Market::szse}) {
        const auto* id = market == Market::sse ? "SSE" : "SZSE";
        const auto table = Json::parse(read_bytes(directory /
            (market == Market::sse ? "pit_runtime_params_683d_sse.json" : "pit_runtime_params_683d_szse.json")));
        const auto& inputs = daily.at("markets").at(id);
        const auto dates = inputs.at("dates").get<std::vector<std::string>>();
        require(table.at("market") == id && table.at("end_date_limit") == "2026-10-30" &&
            dates.size() == 601 && dates.front() == "2024-01-02" && dates.back() == "2026-06-30" &&
            table.at("dates").at(601) == "2026-07-01", "kernel bootstrap date boundary");
        std::vector<Day> calendar;
        for (std::size_t i = 0; i < dates.size(); ++i) {
            require(dates[i] == table.at("dates").at(i).get<std::string>(), "kernel bootstrap calendar");
            calendar.push_back(parse_day(dates[i]));
        }
        calendar.push_back(parse_day("2026-07-01"));
        std::uint64_t checked = 0, bit_matches = 0, max_ulp = 0, terminal_matches = 0;
        for (const auto& m : catalogue(market)) {
            if (m.estimator != Estimator::kernel_median) continue;
            const auto& data = inputs.at("parameters").at(m.name);
            const auto& medians = data.at("exact_daily");
            require(data.at("source") == "signed daily nested kernel median" && medians.size() == 601,
                m.name + " daily kernel values");
            Series series{market, m.name, "kernel-bootstrap", digest, "signed-market-day-median",
                "09:30:00", "all-market-evidence-only", {0.}, true};
            Reducer reducer(series, calendar);
            for (std::size_t i = 0; i < medians.size(); ++i) {
                const double parameter = medians.at(i);
                const auto available = parse_timestamp(dates[i] + "T15:00:00+08:00");
                const DayIdentity identity{calendar[i], available, 1, digest, digest, digest};
                // A day median is sufficient here. The evidence includes
                // neither per-stock support nor per-board medians.
                const StockRun aggregate{"999999", {{parameter * ln2, 1., 1}}};
                reducer.offer(summarize(series, identity, std::span(&aggregate, 1)));
                reducer.advance(parse_timestamp(format_day(calendar[i + 1]) + "T09:30:00+08:00"));
                const auto observed = reducer.result().data.front().parameter.value();
                const double expected = table.at("expanding").at(i + 1).at("parameters").at(m.name);
                const auto a = std::bit_cast<std::uint64_t>(observed), b = std::bit_cast<std::uint64_t>(expected);
                const auto ulp = a >= b ? a - b : b - a;
                require(ulp <= 1, m.name + " converted kernel replay");
                ++checked;
                bit_matches += ulp == 0;
                max_ulp = std::max(max_ulp, ulp);
                if (i + 1 == medians.size()) terminal_matches += ulp == 0;
            }
        }
        require(terminal_matches == 6, "six signed terminal kernel values");
        result["markets"][id] = {{"expanding_values_compared", checked}, {"zero_ulp", bit_matches},
            {"max_ulp", max_ulp}, {"terminal_601d_zero_ulp", terminal_matches}};
    }
    return result;
}

}  // namespace sirui::pit
