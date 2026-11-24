#include "arrow_io.hpp"
#include "stability.hpp"
#include "../../../third_party/nlohmann-json/json.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <numeric>

namespace {
using namespace research;
using Json = nlohmann::ordered_json;
using Integer = std::int64_t;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

std::shared_ptr<arrow::Table> load(const fs::path& day, const std::string& filename,
                                  const std::vector<std::string>& columns) {
    const auto name = day / filename;
    if (!fs::exists(name)) return nullptr;
    const auto table = read_parquet(name, {}, columns);
    if (table->num_rows() == 0) return nullptr;
    for (const auto& field : columns) column(*table, field);
    return table;
}

std::shared_ptr<arrow::StringArray> strings(const arrow::Table& table, const std::string& name) {
    return column_as<arrow::StringArray>(table, name, arrow::utf8());
}

std::vector<double> numbers(const arrow::Table& table, const std::string& name) {
    const auto data = column_as<arrow::DoubleArray>(table, name, arrow::float64());
    std::vector<double> result;
    result.reserve(static_cast<std::size_t>(data->length()));
    for (Integer i = 0; i < data->length(); ++i)
        result.push_back(data->IsNull(i) ? missing : data->Value(i));
    return result;
}

Integer integer_at(const arrow::Table& table, const std::string& name, Integer row) {
    const auto value = take(take(column(table, name)->GetScalar(row))->CastTo(arrow::int64()));
    if (!value->is_valid) throw std::runtime_error("missing integer value in " + name);
    return static_cast<const arrow::Int64Scalar&>(*value).value;
}

double sum(const std::vector<double>& values) {
    double total = 0;
    for (auto value : values)
        if (!std::isnan(value)) total += value;
    return total;
}

double mean(const std::vector<double>& values) {
    const auto count = std::count_if(values.begin(), values.end(), [](auto v) { return !std::isnan(v); });
    return count == 0 ? missing : sum(values) / static_cast<double>(count);
}

double maximum(const std::vector<double>& values) {
    double result = missing;
    for (auto value : values)
        if (!std::isnan(value) && (std::isnan(result) || value > result)) result = value;
    return result;
}

Json daily_row(const fs::path& root, const std::string& code, const std::string& date) {
    const auto day = root / ("code=" + code) / ("date=" + date);
    Json out{{"code", code}, {"date", date}, {"exists", fs::exists(day)}};
    if (const auto summary = load(day, "timestamp_resolution_summary.parquet",
                                 {"events", "inferred_resolution_ms", "distinct_rem_ms"})) {
        for (const auto field : {"events", "inferred_resolution_ms", "distinct_rem_ms"})
            out[field] = integer_at(*summary, field, 0);
    }
    if (const auto periodicity = load(day, "periodicity.parquet", {"group", "peak_ms", "peak_share", "kl_divergence"})) {
        const auto kinds = strings(*periodicity, "group");
        const auto shares = numbers(*periodicity, "peak_share"), kl = numbers(*periodicity, "kl_divergence");
        for (const std::string group : {"all", "order", "cancel", "trade"}) {
            for (Integer i = 0; i < kinds->length(); ++i) {
                if (kinds->IsNull(i) || kinds->GetView(i) != group) continue;
                out[group + "_peak_ms"] = integer_at(*periodicity, "peak_ms", i);
                out[group + "_peak_share"] = shares[i];
                out[group + "_kl"] = kl[i];
                break;
            }
        }
    }
    if (const auto runs = load(day, "runs.parquet", {"message_count"})) {
        const auto messages = numbers(*runs, "message_count");
        if (!std::isfinite(maximum(messages))) throw std::runtime_error("missing runs.message_count");
        const auto count = std::count_if(messages.begin(), messages.end(), [](auto n) { return n >= 10; });
        out["runs"] = runs->num_rows();
        out["long_runs"] = count;
        out["long_run_share"] = static_cast<double>(count) / static_cast<double>(runs->num_rows());
        out["messages_in_runs"] = static_cast<Integer>(sum(messages));
        out["max_run_messages"] = static_cast<Integer>(maximum(messages));
    }
    if (const auto stats = load(day, "run_stats_table.parquet", {"length_bucket", "message_share"})) {
        const auto buckets = strings(*stats, "length_bucket");
        const auto shares = numbers(*stats, "message_share");
        double long_message_share = 0;
        for (Integer i = 0; i < buckets->length(); ++i) {
            if (buckets->IsNull(i) || std::isnan(shares[i])) continue;
            const auto bucket = buckets->GetView(i);
            if (bucket == "10-14" || bucket == "15-19" || bucket == "20-99" || bucket == "100+")
                long_message_share += shares[i];
        }
        out["long_message_share"] = long_message_share;
    }
    if (const auto rip = load(day, "runs_in_process.parquet", {"runs_in_process", "runs_in_process_all"})) {
        const auto in_process = numbers(*rip, "runs_in_process");
        out["mean_runs_in_process"] = mean(in_process);
        out["max_runs_in_process"] = maximum(in_process);
        out["mean_runs_in_process_all"] = mean(numbers(*rip, "runs_in_process_all"));
    }
    if (const auto hazard = load(day, "hazard.parquet", {"response_kind", "hazard", "lag_ms"})) {
        const auto kinds = strings(*hazard, "response_kind");
        const auto rates = numbers(*hazard, "hazard");
        std::map<std::string, Integer> peaks;
        for (Integer i = 0; i < kinds->length(); ++i) {
            if (kinds->IsNull(i) || std::isnan(rates[i])) continue;
            const auto kind = kinds->GetString(i);
            auto [it, inserted] = peaks.try_emplace(kind, i);
            if (!inserted && rates[i] > rates[it->second]) it->second = i;
        }
        for (const auto& [kind, i] : peaks) {
            out["hazard_" + kind + "_peak_lag_ms"] = integer_at(*hazard, "lag_ms", i);
            out["hazard_" + kind + "_peak"] = rates[i];
        }
    }
    return out;
}

std::vector<Json> summarize(const std::vector<Json>& daily) {
    std::vector<Json> rows;
    for (const auto field : {"all_peak_ms", "all_peak_share", "all_kl", "runs", "long_run_share",
             "long_message_share", "max_run_messages", "mean_runs_in_process", "max_runs_in_process"}) {
        std::vector<double> values;
        for (const auto& row : daily)
            if (row.contains(field) && !std::isnan(row[field].get<double>())) values.push_back(row[field].get<double>());
        if (values.empty()) continue;
        const auto avg = mean(values);
        double squared = 0;
        for (const auto value : values) squared += (value - avg) * (value - avg);
        const auto stdev = std::sqrt(squared / static_cast<double>(values.size()));
        const auto [min, max] = std::minmax_element(values.begin(), values.end());
        rows.push_back({{"metric", field}, {"n_days", values.size()}, {"mean", avg}, {"std", stdev},
            {"cv", avg == 0 ? 0.0 : stdev / avg}, {"min", *min}, {"max", *max}});
    }
    return rows;
}

template<class Builder, class T>
std::shared_ptr<arrow::Array> series(const std::vector<Json>& rows, const std::string& name) {
    Builder builder;
    for (const auto& row : rows) {
        if (!row.contains(name)) {
            check(builder.AppendNull());
        } else if constexpr (std::is_floating_point_v<T>) {
            const auto value = row[name].get<T>();
            check(std::isnan(value) ? builder.AppendNull() : builder.Append(value));
        } else {
            check(builder.Append(row[name].get<T>()));
        }
    }
    return take(builder.Finish());
}

enum class Kind { text, flag, integer, number };

struct TableData {
    std::vector<std::string> names;
    std::map<std::string, Kind> types;
};

TableData describe(const std::vector<Json>& rows) {
    TableData data;
    for (const auto& row : rows) {
        for (const auto& [name, value] : row.items()) {
            const auto type = value.is_string() ? Kind::text : value.is_boolean() ? Kind::flag :
                value.is_number_integer() ? Kind::integer : Kind::number;
            if (data.types.emplace(name, type).second) data.names.push_back(name);
        }
    }
    return data;
}

void publish(const std::vector<Json>& rows, const TableData& data, const fs::path& target) {
    std::vector<std::shared_ptr<arrow::Array>> columns;
    for (const auto& name : data.names) {
        switch (data.types.at(name)) {
        case Kind::text: columns.push_back(series<arrow::StringBuilder, std::string>(rows, name)); break;
        case Kind::flag: columns.push_back(series<arrow::BooleanBuilder, bool>(rows, name)); break;
        case Kind::integer: columns.push_back(series<arrow::Int64Builder, Integer>(rows, name)); break;
        case Kind::number: columns.push_back(series<arrow::DoubleBuilder, double>(rows, name)); break;
        }
    }
    write_parquet(target, *table(data.names, std::move(columns)));
}

void print(const std::vector<Json>& rows, const TableData& data) {
    if (rows.empty()) {
        std::cout << "Empty DataFrame\nColumns: []\nIndex: []\n";
        return;
    }
    for (const auto& name : data.names) std::cout << name << '\t';
    std::cout << '\n';
    for (const auto& row : rows) {
        for (const auto& name : data.names) {
            if (row.contains(name)) {
                const auto& value = row[name];
                std::cout << (value.is_string() ? value.get<std::string>() : value.dump());
            }
            std::cout << '\t';
        }
        std::cout << '\n';
    }
}
} // namespace

int run_stability(const research::Options& options) {
    using namespace research;
    const auto& raw_code = options.require("--code");
    const auto code = stock_code(std::string_view(raw_code).substr(0, raw_code.find('.')));
    const auto days = split_dates(options.require("--dates"));
    if (days.empty()) throw std::invalid_argument("--dates requires at least one date");
    const auto root = options.has("--output-root") ? path(options.require("--output-root")) : default_output("lowlat");
    std::vector<Json> daily;
    for (const auto& day : days) daily.push_back(daily_row(root, code, day));
    const auto summary = summarize(daily);
    const auto daily_info = describe(daily), summary_info = describe(summary);
    print(daily, daily_info);
    print(summary, summary_info);
    if (options.has("--save")) {
        const auto out = root / ("code=" + code) / "stability";
        publish(daily, daily_info, out / "stability_daily.parquet");
        publish(summary, summary_info, out / "stability_summary.parquet");
        std::cout << "saved: " << utf8(out) << '\n';
    }
    return std::cout ? 0 : 1;
}
