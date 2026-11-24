#include "engine.hpp"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <stdexcept>

namespace {

using namespace c1;

const std::vector<std::string> dates{
    "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02", "2024-03-01", "2024-03-04"};
const std::vector<std::string> ids{"old_factor_bank", "cancel_phase_buy", "cancel_phase_sell", "depth_match"};

void require(bool condition, const char* explanation) {
    if (!condition) throw std::runtime_error(explanation);
}

std::vector<std::string> exclusions() {
    std::vector<std::string> names;
    for (int f : {87, 88, 89, 90, 93, 94, 95, 129, 130, 135}) {
        const auto prefix = "f" + std::to_string(f) + "_synthetic__side_";
        names.push_back(prefix + "buy__value");
        names.push_back(prefix + "sell__value");
    }
    for (int f = 110; f <= 115; ++f)
        names.push_back("f" + std::to_string(f) + "_synthetic__side_" +
                        (f % 2 == 0 ? "sell" : "buy") + "__value");
    for (int f = 22; f <= 25; ++f)
        names.push_back("f" + std::to_string(f) + "_synthetic__status_diagnostic__value");
    return names;
}

void write_panel(const fs::path& root, int width) {
    const bool open5m = width == 330;
    const auto suffix = std::to_string(width);
    const auto sources = open5m ? ids : std::vector<std::string>{"panel"};
    std::ofstream layout(root / ("contract" + suffix + ".csv"));
    layout << "source,source_column,model_column\n";
    int first = 0;
    for (std::size_t source = 0; source < sources.size(); ++source) {
        const int count = !open5m ? width : source == 0 ? 258 : 24;
        std::ofstream file(root / (sources[source] + suffix + ".csv"));
        file << "trade_date,stock_code,available_at";
        for (int col = 0; col < count; ++col) {
            const std::string name = open5m && source == 0
                ? "f" + std::to_string(1000 + col) + "_synthetic__side_buy__value"
                : "synthetic_" + std::to_string(col);
            const std::string prefix = !open5m ? "" : source == 1 ? "buy__" : source == 2 ? "sell__" : "";
            layout << sources[source] << ',' << name << ',' << prefix << name << '\n';
            file << ',' << name;
        }
        const auto excluded = open5m && source == 0 ? exclusions() : std::vector<std::string>{};
        for (const auto& name : excluded) file << ',' << name;
        file << '\n';
        for (int d = 0; d < static_cast<int>(dates.size()); ++d) {
            for (int position = 0; position < 32; ++position) {
                const int stock = source % 2 == 0 ? position : 31 - position;
                const bool late = source == 1 && d == 0 && stock == 3;
                file << dates[d] << ',' << 600000 + stock << ',' << dates[d]
                     << (late ? "T09:35:01" : "T09:35:00");
                for (int column = first; column < first + count; ++column) {
                    file << ',';
                    if (column == 3 && stock < 3) continue;
                    if (column == 0) file << (stock * 7 + 3 * d) % 29;
                    else if (column == 1) file << stock;
                    else if (column == 2) file << (stock == 30 ? 4096 : stock % 4);
                    else if (column < 10) file << (stock * (column + 5) + d) % 13;
                    else if (column == 258) file << stock % 7;
                    else file << 0;
                }
                for (std::size_t i = 0; i < excluded.size(); ++i) file << ",0";
                file << '\n';
            }
        }
        require(static_cast<bool>(file), "write fixture panel");
        first += count;
    }
    require(static_cast<bool>(layout), "write fixture layout");
}

void generate(const fs::path& root) {
    fs::create_directories(root);
    for (int width : {330, 340, 344}) write_panel(root, width);
    std::ofstream labels(root / "labels.csv");
    labels << "trade_date,stock_code,common_universe,entry_trade_present,no_long,no_short,"
              "label_valid,raw_return,label_available_at\n";
    labels << std::setprecision(17);
    for (int d = 0; d < static_cast<int>(dates.size()); ++d) {
        for (int stock = 0; stock < 32; ++stock) {
            labels << dates[d] << ',' << 600000 + stock << ',' << (stock != 31) << ','
                   << (stock != 0) << ',' << (stock % 11 == 5) << ',' << (stock % 13 == 7) << ','
                   << (stock != 0 && stock != 2) << ',';
            if (stock != 0) labels << (((stock * 7 + 3 * d) % 29 - 14) * 10 + stock % 5) / 10000.0;
            labels << ',' << (d == 0 && stock == 1 ? "2024-02-15" : dates[d]) << "T10:00:00\n";
        }
    }
    labels.close();
    require(static_cast<bool>(labels), "write fixture labels");

    const auto identical = robust_scale({3, 3, missing, 3});
    require(identical[0] == 0 && std::isnan(identical[2]), "robust transform constant and NaN");
    require(prior_month_end("2024-03") == "2024-02-29" && prior_month_end("2024-01") == "2023-12-31",
            "calendar month cutoff");

    Training training{{1, {0, 0, 0, 0}}, {1, 1, 1, 1}, {1, 1, 1, 1}, {}, {}, 0};
    AdaConfig config{6, 1, 1, 0, 42, 0.2};
    const auto perfect = fit_ada(training, training.features, config, root / "perfect.ada", false);
    require(perfect.reached == 1 && perfect.score[0] == 1 &&
            perfect.reason == "perfect_fit_zero_weighted_error", "Ada perfect fit stop");
    training.target = {0, 0, 1, 1};
    const auto weak = fit_ada(training, training.features, config, root / "weak.ada", false);
    require(weak.reached == 1 && weak.reason == "next_weak_learner_weighted_error_at_least_half",
            "Ada half-error stop");
}

std::string read_text(const fs::path& path) {
    std::ifstream file(path, std::ios::binary);
    if (!file) throw std::runtime_error("unable to read " + path.u8string());
    return {std::istreambuf_iterator<char>(file), {}};
}

std::vector<std::string> fields(const std::string& line) {
    std::istringstream input(line);
    std::vector<std::string> result;
    std::string value;
    while (std::getline(input, value, ',')) result.push_back(value);
    return result;
}

std::vector<std::vector<std::string>> records(const fs::path& path) {
    std::ifstream file(path);
    require(static_cast<bool>(file), "open frozen predictions");
    std::vector<std::vector<std::string>> result;
    std::string line;
    std::getline(file, line);
    while (std::getline(file, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        result.push_back(fields(line));
    }
    return result;
}

void compare_metrics(const fs::path& root, const fs::path& path, const std::string& backend,
                     const std::vector<std::vector<std::string>>& prediction_rows) {
    std::map<std::string, fs::path> sources;
    for (const auto& id : ids) sources.emplace(id, root / (id + "330.csv"));
    const auto panel = read_panel(root / "contract330.csv", 330, sources, root / "labels.csv", true);
    std::map<std::string, std::vector<double>> scores;
    for (const auto& row : prediction_rows) scores[row[0]].push_back(std::stod(row[2]));
    double max_error = 0;
    std::size_t dates_checked = 0;
    for (const auto& row : records(path)) {
        require(row.size() == 17, "frozen metrics row width");
        if (row[1] != backend) continue;
        const auto day = std::find_if(panel.days.begin(), panel.days.end(), [&](const Day& entry) {
            return entry.date == row[0];
        });
        require(day != panel.days.end(), "metric date present in panel");
        const auto side = backend == "lgbm-short" ? Side::short_ : Side::long_;
        const auto observed = evaluate(scores.at(row[0]), day->labels, side, 0.20);
        const std::vector<std::pair<double, int>> numeric{
            {observed.ic, 2}, {observed.rankic, 3}, {observed.ndcg, 4},
            {observed.long_leg.value, 5}, {observed.short_leg.value, 9},
            {observed.spread_long.value + observed.spread_short.value, 13}};
        for (const auto& entry : numeric) {
            require(std::isfinite(entry.first), "finite frozen metric");
            max_error = std::max(max_error, std::abs(entry.first - std::stod(row[entry.second])));
        }
        const std::vector<std::pair<std::size_t, int>> discrete{
            {observed.long_leg.selected, 6}, {observed.long_leg.priced, 7}, {observed.long_leg.ties, 8},
            {observed.short_leg.selected, 10}, {observed.short_leg.priced, 11}, {observed.short_leg.ties, 12},
            {observed.spread_long.priced, 14}, {observed.spread_short.priced, 15}, {observed.netted, 16}};
        for (const auto& entry : discrete)
            require(entry.first == std::stoull(row[entry.second]), "frozen portfolio audit count");
        ++dates_checked;
    }
    std::cout << backend << " frozen metric dates=" << dates_checked << " max_abs_error=" << max_error << '\n';
    require(dates_checked == 4 && max_error <= 1e-12, "frozen evaluation tolerance");
}

void compare(const fs::path& root, const fs::path& golden, const fs::path& metrics, const std::string& backend) {
    const auto out = root / backend;
    const auto matches = records(out / "predictions.csv");
    const auto reference = records(golden);
    const auto expected_field = backend == "ada" ? 2 : backend == "lgbm-regression" ? 3 : 4;
    require(matches.size() == reference.size(), "frozen prediction row count");
    double max_error = 0;
    for (std::size_t i = 0; i < matches.size(); ++i) {
        const auto& actual = matches[i];
        const auto& expected = reference[i];
        require(actual.size() == 3 && expected.size() == 5 &&
                actual[0] == expected[0] && actual[1] == expected[1], "frozen prediction stock/date keys");
        max_error = std::max(max_error, std::abs(std::stod(actual[2]) - std::stod(expected[expected_field])));
    }
    std::cout << backend << " frozen predictions=" << matches.size() << " max_abs_error=" << max_error << '\n';
    require(max_error <= 1e-12, "frozen prediction tolerance");
    compare_metrics(root, metrics, backend, matches);
    const auto audit = read_text(out / "audit.json");
    require(audit.find("\"late_source_rows\":1") != std::string::npos &&
            audit.find("\"late_training_labels\":1") != std::string::npos &&
            audit.find("\"late_training_labels\":0") != std::string::npos &&
            audit.find("\"refit_cutoff\":\"2024-01-31\"") != std::string::npos &&
            audit.find("\"refit_cutoff\":\"2024-02-29\"") != std::string::npos &&
            audit.find("\"evaluated_dates\":4") != std::string::npos, "monthly PIT audit");
}

int execute(const std::vector<fs::path>& args) {
    if (args.size() == 3 && args[1] == "generate") {
        generate(args[2]);
        return 0;
    }
    if (args.size() == 6 && args[1] == "compare") {
        compare(args[2], args[3], args[4], args[5].u8string());
        return 0;
    }
    throw std::runtime_error("invalid self-test invocation");
}

}  // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
#else
int main(int argc, char** argv) {
#endif
    try {
        return execute({argv, argv + argc});
    } catch (const std::exception& error) {
        std::cerr << "C1 test: " << error.what() << '\n';
        return 1;
    }
}
