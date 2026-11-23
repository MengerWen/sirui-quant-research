#include "../../../third_party/nlohmann-json/json.hpp"

#include <algorithm>
#include <array>
#include <cmath>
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
struct StockStratum {
    int population = 0;
    std::map<int, Curve> draws;
};

struct Day {
    Curve counts;
    std::map<std::pair<std::string, std::string>, StockStratum> stocks;
};

struct Layer {
    int population = 0;
    std::vector<Day> days;
    Curve counts;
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

struct Receipts {
    Json header;
    std::map<std::string, Json> days;
};

Receipts load_receipts(const std::vector<std::filesystem::path>& paths) {
    Receipts receipts;
    for (const auto& path : paths) {
        std::ifstream stream(path);
        std::string line;
        if (!std::getline(stream, line)) throw std::runtime_error("empty receipt: " + path.string());
        const auto header = Json::parse(line);
        if (receipts.header.is_null()) receipts.header = header;
        for (const auto* field : {"cutoffs", "metrics", "phases", "library_sha256"})
            if (header.at(field) != receipts.header.at(field)) throw std::runtime_error("receipt identity differs");
        std::map<std::string, bool> seen;
        while (std::getline(stream, line)) {
            auto part = Json::parse(line);
            const auto date = part.at("date").get<std::string>();
            if (!seen.emplace(date, true).second) throw std::runtime_error("repeated date within receipt file");
            auto [position, inserted] = receipts.days.try_emplace(date, std::move(part));
            if (inserted) continue;
            auto& day = position->second;
            for (auto& stock : part.at("stocks")) day.at("stocks").push_back(std::move(stock));
            for (const auto* key : {"collection_seconds", "stock_seconds", "cpu_seconds"})
                day[key] = day.at(key).get<double>() + part.at(key).get<double>();
            auto& previous = day.at("queries");
            const auto& added = part.at("queries");
            for (const auto* key : {"read_rows", "bytes_read", "query_count"})
                previous[key] = previous.at(key).get<std::uint64_t>() + added.at(key).get<std::uint64_t>();
            for (const auto* key : {"drain_seconds", "sql_lock_wait_seconds"})
                previous[key] = previous.at(key).get<double>() + added.at(key).get<double>();
        }
        if (stream.bad()) throw std::runtime_error("failed reading receipt: " + path.string());
    }
    return receipts;
}

Sample read(const Receipts& receipts, const Json& selection) {
    Sample sample;
    sample.cutoffs = receipts.header.at("cutoffs").get<std::vector<std::string>>();
    if (receipts.header.at("metrics") != Json::array({"order", "trade", "cancel", "cancel_submit_1s"}))
        throw std::runtime_error("receipt metrics differ");
    for (const auto& [date, receipt] : receipts.days) {
        const auto& frame = selection.at("dates").at(date);
        const auto date_layer = frame.at("cohort").get<std::string>() + "/" + frame.at("tercile").get<std::string>();
        auto& layer = sample.layers[date_layer];
        const auto population = frame.at("population_days").get<int>();
        if (layer.population && layer.population != population) throw std::runtime_error("layer size differs");
        layer.population = population;
        if (layer.counts.empty()) layer.counts.resize(sample.cutoffs.size());
        auto& day = layer.days.emplace_back(Day{Curve(sample.cutoffs.size()), {}});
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
            auto curve = stock.at("counts").get<Curve>();
            if (curve.size() != sample.cutoffs.size()) throw std::runtime_error("cutoff coverage differs");
            for (std::size_t t = 1; t < curve.size(); ++t)
                for (std::size_t k = 0; k < Counts{}.size(); ++k)
                    if (curve[t][k] < curve[t - 1][k]) throw std::runtime_error("cumulative count decreased");
            auto& stock_layer = day.stocks[{stratum->at("board").get<std::string>(),
                                            stratum->at("activity").get<std::string>()}];
            if (stock_layer.population && stock_layer.population != count)
                throw std::runtime_error("stock population differs within layer");
            stock_layer.population = count;
            if (!stock_layer.draws.emplace(stratum->value("draw", 1), std::move(curve)).second)
                throw std::runtime_error("duplicate stock draw");
            sample.native += stock.at("native_seconds").get<double>();
        }
        for (const auto& [key, stock_layer] : day.stocks) {
            if (stock_layer.draws.size() > static_cast<std::size_t>(stock_layer.population))
                throw std::runtime_error("stock sample exceeds its population");
            for (const auto& [draw, counts] : stock_layer.draws)
                add(day.counts, counts, double(stock_layer.population) / stock_layer.draws.size());
        }
        add(layer.counts, day.counts, 1);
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
    if (receipts.days.size() != selection.at("dates").size() || sample.missing_stocks)
        throw std::runtime_error("selected dates or stock strata are missing");
    return sample;
}

struct Moments {
    double mean = 0, squared_deviation = 0;
    int n = 0;
    void add(double value) {
        const auto delta = value - mean;
        mean += delta / ++n;
        squared_deviation += delta * (value - mean);
    }
    double expansion_variance(int population) const {
        if (population == n) return 0;
        return double(population) * (population - n) * squared_deviation / (n * (n - 1));
    }
};

Json summarize(const Sample& sample, bool calibration) {
    const auto opening = std::find(sample.cutoffs.begin(), sample.cutoffs.end(), "09:35");
    if (opening == sample.cutoffs.end()) throw std::runtime_error("opening cutoff missing");
    const auto base = static_cast<std::size_t>(opening - sample.cutoffs.begin());
    Curve total(sample.cutoffs.size());
    std::map<int, Curve> by_draw;
    std::vector<const Layer*> layers;
    bool estimable_stock_variance = true;
    int days = 0, sampled_days = 0;
    for (const auto& [key, layer] : sample.layers) {
        if (calibration && key.starts_with("2026H2/")) continue;
        if (layer.days.size() < 2 || layer.days.size() > static_cast<std::size_t>(layer.population))
            throw std::runtime_error("invalid number of days in layer");
        layers.push_back(&layer);
        days += layer.population;
        sampled_days += static_cast<int>(layer.days.size());
        const auto date_weight = double(layer.population) / layer.days.size();
        add(total, layer.counts, date_weight);
        for (const auto& day : layer.days) {
            for (const auto& [stock_key, stock_layer] : day.stocks) {
                if (stock_layer.draws.size() == 1 && stock_layer.population > 1) estimable_stock_variance = false;
                for (const auto& [draw, counts] : stock_layer.draws) {
                    auto& draw_totals = by_draw[draw];
                    if (draw_totals.empty()) draw_totals.resize(sample.cutoffs.size());
                    add(draw_totals, counts, date_weight * stock_layer.population);
                }
            }
        }
    }

    auto estimates = Json::array(), errors = Json::array(), draw_ratios = Json::array();
    for (std::size_t t = 0; t < total.size(); ++t) {
        auto row = Json::array(), error_row = Json::array(), draw_row = Json::array();
        for (std::size_t k = 0; k < Counts{}.size(); ++k) {
            const auto numerator = total[t][k];
            const auto denominator = total[base][k];
            if (denominator <= 0) throw std::runtime_error("zero opening denominator");
            const auto ratio = numerator / denominator;
            double lower = ratio, upper = ratio;
            double date_variance = 0, stock_variance = 0;
            const auto residual = [&](const Curve& curve) { return curve[t][k] - ratio * curve[base][k]; };
            for (const auto* layer : layers) {
                const auto n = layer->days.size();
                const auto weight = double(layer->population) / n;
                const auto omission_weight = weight / (n - 1);
                Moments date_values;
                for (const auto& day : layer->days) {
                    const auto adjusted_denominator = denominator + omission_weight *
                        (layer->counts[base][k] - n * day.counts[base][k]);
                    if (adjusted_denominator <= 0) throw std::runtime_error("zero leave-one-date denominator");
                    const auto resampled = (numerator + omission_weight *
                        (layer->counts[t][k] - n * day.counts[t][k])) / adjusted_denominator;
                    lower = std::min(lower, resampled);
                    upper = std::max(upper, resampled);
                    date_values.add(residual(day.counts));
                    if (estimable_stock_variance) {
                        for (const auto& [key, stratum] : day.stocks) {
                            Moments stock_values;
                            for (const auto& [draw, values] : stratum.draws) stock_values.add(residual(values));
                            stock_variance += weight * stock_values.expansion_variance(stratum.population);
                        }
                    }
                }
                date_variance += date_values.expansion_variance(layer->population);
            }
            row.push_back(Json::array({ratio, lower, upper, numerator}));
            error_row.push_back(estimable_stock_variance
                ? Json(std::sqrt(std::max(0., date_variance + stock_variance)) / denominator)
                : Json(nullptr));
            auto ratios = Json::array();
            for (const auto& [draw, sums] : by_draw)
                ratios.push_back(sums[base][k] > 0 ? Json(sums[t][k] / sums[base][k]) : Json(nullptr));
            draw_row.push_back(ratios);
        }
        estimates.push_back(row);
        errors.push_back(error_row);
        draw_ratios.push_back(draw_row);
    }
    return {{"target_days", days}, {"sample_days", sampled_days}, {"estimates", estimates},
            {"linearized_standard_error", errors}, {"by_stock_draw", draw_ratios}};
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
    if (argc < 4) {
        std::cerr << "usage: summarize_szse_intraday_preflight collection.jsonl selection.json baseline_evidence_dir [additional.jsonl ...]\n";
        return 2;
    }
    try {
        std::vector<std::filesystem::path> inputs{argv[1]};
        for (int i = 4; i < argc; ++i) inputs.emplace_back(argv[i]);
        std::ifstream selection_file(argv[2]);
        const auto selection = Json::parse(selection_file);
        const auto sample = read(load_receipts(inputs), selection);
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
