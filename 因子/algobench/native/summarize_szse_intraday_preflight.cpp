#include "../../../third_party/nlohmann-json/json.hpp"

#include <algorithm>
#include <array>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

using Json = nlohmann::json;
using Counts = std::array<double, 4>;
using Curve = std::vector<Counts>;

namespace {
struct Day {
    std::string date;
    Curve counts;
};

struct Layer {
    int population = 0;
    std::vector<Day> days;
};

struct Sample {
    std::vector<std::string> cutoffs;
    std::map<std::string, Layer> layers;
    int dates = 0, requested_stocks = 0, missing_stocks = 0;
    double seconds = 0, cpu = 0, native = 0, stock_seconds = 0, query_drain_seconds = 0, lock_wait_seconds = 0;
    std::uint64_t rows = 0, bytes = 0, queries = 0;
};

void add(Curve& total, const Curve& counts, double weight) {
    for (std::size_t t = 0; t < counts.size(); ++t)
        for (std::size_t k = 0; k < Counts{}.size(); ++k) total[t][k] += counts[t][k] * weight;
}

Sample read(std::istream& stream, const Json& selection) {
    Sample sample;
    std::string line;
    if (!std::getline(stream, line)) throw std::runtime_error("empty receipt");
    const auto header = Json::parse(line);
    sample.cutoffs = header.at("cutoffs").get<std::vector<std::string>>();
    if (header.at("metrics") != Json::array({"order", "trade", "cancel", "cancel_submit_1s"}))
        throw std::runtime_error("receipt metrics differ");
    std::map<std::string, bool> seen;
    while (std::getline(stream, line)) {
        const auto receipt = Json::parse(line);
        const auto date = receipt.at("date").get<std::string>();
        if (!seen.emplace(date, true).second) throw std::runtime_error("repeated date");
        const auto& frame = selection.at("dates").at(date);
        const auto key = frame.at("cohort").get<std::string>() + "/" + frame.at("tercile").get<std::string>();
        auto& layer = sample.layers[key];
        const auto population = frame.at("population_days").get<int>();
        if (layer.population && layer.population != population) throw std::runtime_error("layer size differs");
        layer.population = population;
        auto& day = layer.days.emplace_back(Day{date, Curve(sample.cutoffs.size())});
        const auto& stock_strata = frame.at("stock_strata");
        const auto& stocks = receipt.at("stocks");
        if (stocks.size() != stock_strata.size()) throw std::runtime_error("stock coverage differs");
        std::map<std::string, bool> stock_seen;
        for (const auto& stock : stocks) {
            ++sample.requested_stocks;
            const auto code = stock.at("code").get<std::string>();
            if (!stock_seen.emplace(code, true).second) throw std::runtime_error("duplicate stock");
            const auto stratum = std::find_if(stock_strata.begin(), stock_strata.end(),
                [&](const Json& row) { return row.at("code") == code; });
            if (stratum == stock_strata.end()) throw std::runtime_error("unrequested stock");
            const auto count = stratum->at("pool").get<int>();
            if (count <= 0) throw std::runtime_error("invalid stock stratum");
            if (stock.at("status") == "missing_all_tables") {
                ++sample.missing_stocks;
                continue;
            }
            if (stock.at("status") != "observed") throw std::runtime_error("stock not observed");
            const auto curve = stock.at("counts").get<Curve>();
            if (curve.size() != sample.cutoffs.size()) throw std::runtime_error("cutoff coverage differs");
            for (std::size_t t = 1; t < curve.size(); ++t)
                for (std::size_t k = 0; k < Counts{}.size(); ++k)
                    if (curve[t][k] < curve[t - 1][k]) throw std::runtime_error("cumulative count decreased");
            add(day.counts, curve, count);
            sample.native += stock.at("native_seconds").get<double>();
        }
        ++sample.dates;
        sample.seconds += receipt.at("collection_seconds").get<double>();
        sample.stock_seconds += receipt.at("stock_seconds").get<double>();
        sample.cpu += receipt.at("cpu_seconds").get<double>();
        const auto& query = receipt.at("queries");
        sample.rows += query.at("read_rows").get<std::uint64_t>();
        sample.bytes += query.at("bytes_read").get<std::uint64_t>();
        sample.queries += query.at("query_count").get<std::uint64_t>();
        sample.query_drain_seconds += query.at("drain_seconds").get<double>();
        sample.lock_wait_seconds += query.at("sql_lock_wait_seconds").get<double>();
    }
    if (seen.size() != selection.at("dates").size() || sample.missing_stocks)
        throw std::runtime_error("selected dates or stock strata are missing");
    return sample;
}

Json summarize(const Sample& sample, bool calibration) {
    const auto opening = std::find(sample.cutoffs.begin(), sample.cutoffs.end(), "09:35");
    if (opening == sample.cutoffs.end()) throw std::runtime_error("opening cutoff missing");
    const auto base = static_cast<std::size_t>(opening - sample.cutoffs.begin());
    Curve total(sample.cutoffs.size());
    std::vector<const Layer*> layers;
    int days = 0;
    for (const auto& [key, layer] : sample.layers) {
        if (calibration && key.starts_with("2026H2/")) continue;
        if (layer.days.size() < 2) throw std::runtime_error("leave-one-date requires repeated layers");
        layers.push_back(&layer);
        days += layer.population;
        for (const auto& day : layer.days) add(total, day.counts, double(layer.population) / layer.days.size());
    }
    const auto normalized = [&](const Curve& curve, std::size_t t, std::size_t k) {
        if (curve[base][k] <= 0) throw std::runtime_error("zero opening denominator");
        return curve[t][k] / curve[base][k];
    };
    auto estimates = Json::array();
    for (std::size_t t = 0; t < total.size(); ++t) {
        auto row = Json::array();
        for (std::size_t k = 0; k < Counts{}.size(); ++k) {
            const double ratio = normalized(total, t, k);
            double lower = ratio, upper = ratio;
            for (const auto* layer : layers) {
                for (const auto& omit : layer->days) {
                    Curve adjusted = total;
                    const auto weight = double(layer->population) / layer->days.size();
                    add(adjusted, omit.counts, -weight);
                    for (const auto& day : layer->days) {
                        if (&day != &omit) add(adjusted, day.counts, weight / (layer->days.size() - 1));
                    }
                    const auto resampled = normalized(adjusted, t, k);
                    lower = std::min(lower, resampled);
                    upper = std::max(upper, resampled);
                }
            }
            row.push_back(Json::array({ratio, lower, upper, total[t][k]}));
        }
        estimates.push_back(row);
    }
    return {{"target_days", days}, {"estimates", estimates}};
}
Json proxy_sensitivity(const Json& report, const std::filesystem::path& baseline) {
    std::ifstream parameters(baseline / "calculation.json");
    const auto constants = Json::parse(parameters);
    const auto& factors = constants.at("timing_parameters").at("1e202ef4a");
    const auto& stages = constants.at("calibration_stage_o5_hours");
    std::map<std::string, std::map<std::string, double>> row_multiples;
    std::ifstream reference(baseline / "workload-curve.csv");
    std::string line;
    if (!std::getline(reference, line)) throw std::runtime_error("reference workload table is missing");
    if (line.starts_with("\xEF\xBB\xBF")) line.erase(0, 3);
    if (!line.starts_with(
        "metric,target_days,time,point,lower,upper,unit,opening_denominator,multiple,"))
        throw std::runtime_error("reference workload table is missing or incompatible");
    while (std::getline(reference, line)) {
        if (!line.starts_with("physical_rows,")) continue;
        std::istringstream row(line);
        std::array<std::string, 9> values;
        for (auto& value : values)
            if (!std::getline(row, value, ',')) throw std::runtime_error("invalid workload row");
        row_multiples[values[2]][values[1]] = std::stod(values[8]);
    }
    const auto times = report.at("times").get<std::vector<std::string>>();
    auto results = Json::array();
    for (const auto* clock : {"09:35", "10:00", "10:30", "11:30", "14:25", "14:57"}) {
        const auto found = std::find(times.begin(), times.end(), clock);
        if (found == times.end()) throw std::runtime_error("reference cutoff missing");
        const auto index = static_cast<std::size_t>(found - times.begin());
        const auto& inputs = row_multiples.at(clock);
        const auto r683 = inputs.at("683"), r601 = inputs.at("601");
        const auto fixed = factors.at("fixed").get<double>(), tail = factors.at("tail").get<double>();
        const auto base = factors.at("point").get<double>();
        const auto m683 = report.at("production").at("estimates").at(index).at(3).at(0).get<double>();
        const auto m601 = report.at("calibration").at("estimates").at(index).at(3).at(0).get<double>();
        const double production = fixed + (base - fixed - tail) * (.6 * r683 + .4 * m683) + tail * m683;
        double calibration = 0;
        for (const auto& [name, value] : stages.items()) {
            double multiplier = r601;
            if (name == "structural_delivery") multiplier = 1;
            if (name == "kernel_observe") multiplier = .8 * r601 + .2 * m601;
            if (name == "f40_anchor" || name == "f40_cost" || name == "f40_match") multiplier = m601;
            calibration += value.get<double>() * multiplier;
        }
        const auto& preparation = constants.at("io_o5_parameters");
        const auto io = r683 * std::max(preparation.at("io_point_h").get<double>(),
                                        preparation.at("shared_state_proxy_h").get<double>());
        results.push_back({{"time", clock}, {"production_proxy", m683}, {"calibration_proxy", m601},
            {"hours", Json::array({io, production, calibration, production + calibration})}});
    }
    return results;
}

}

int main(int argc, char** argv) {
    if (argc != 4) {
        std::cerr << "usage: summarize_szse_intraday_preflight collection.jsonl selection.json baseline_evidence_dir\n";
        return 2;
    }
    try {
        std::ifstream input(argv[1]), selection_file(argv[2]);
        const auto selection = Json::parse(selection_file);
        const auto sample = read(input, selection);
        Json output = {
            {"times", sample.cutoffs}, {"production", summarize(sample, false)}, {"calibration", summarize(sample, true)},
            {"coverage", {{"dates", sample.dates}, {"stocks", sample.requested_stocks}, {"strata", sample.layers.size()}}},
            {"timing", {{"collection_seconds", sample.seconds}, {"cpu_seconds", sample.cpu},
                        {"stock_seconds", sample.stock_seconds}, {"native_seconds", sample.native},
                        {"sql_work_seconds", sample.query_drain_seconds}, {"sql_lock_wait_seconds", sample.lock_wait_seconds},
                        {"rows", sample.rows}, {"bytes", sample.bytes}, {"queries", sample.queries}}}
        };
        output["proxy_sensitivity"] = proxy_sensitivity(output, argv[3]);
        std::cout << output.dump() << '\n';
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
