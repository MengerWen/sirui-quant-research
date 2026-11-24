#include "arrow_io.hpp"
#include "cli_main.hpp"
#include "evaluate_ofi.hpp"
#include "ofi_snapshot_parquet.hpp"

#include <algorithm>
#include <arrow/compute/initialize.h>
#include <cmath>
#include <iomanip>
#include <sstream>
#include <yaml-cpp/yaml.h>

namespace {
using namespace research;
using namespace factor_lab;
using Integer = std::int64_t;

struct Config {
    fs::path snapshots, output;
    std::vector<std::string> codes, dates;
    std::array<int, 4> session{570, 690, 780, 897};
    std::vector<Integer> deltas{1}, windows{10}, horizons{10};
    std::vector<std::string> labels{"mid", "micro"};
    Integer price_scale = 10000;
    int zscore_minutes = 30, min_xs_names = 8;
    double low = 0.01, high = 0.99, cost_bps = 20;
    bool shift_base = false;
};

fs::path config_path(std::string_view value, const fs::path& base) {
    std::string expanded;
    while (!value.empty()) {
        const auto variable = value.find('$');
        expanded += value.substr(0, variable);
        if (variable == value.npos) break;
        value.remove_prefix(variable + 1);
        const bool braced = value.starts_with('{');
        if (braced) value.remove_prefix(1);
        const auto end = braced ? value.find('}') :
            value.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_");
        if ((braced && end == value.npos) || end == 0)
            throw std::invalid_argument("invalid environment interpolation in factor path");
        const std::string key(value.substr(0, end));
        const auto* contents = std::getenv(key.c_str());
        if (!contents || !*contents) throw std::invalid_argument("unresolved environment variable " + key);
        expanded += contents;
        if (end == value.npos) break;
        value.remove_prefix(end + (braced ? 1 : 0));
    }
    if (expanded.starts_with("~/") || expanded.starts_with("~\\")) {
#ifdef _WIN32
        const auto* home = std::getenv("USERPROFILE");
#else
        const auto* home = std::getenv("HOME");
#endif
        if (!home || !*home) throw std::invalid_argument("cannot expand home in factor path");
        expanded.replace(0, 1, home);
    }
    if (expanded.empty()) throw std::invalid_argument("empty configured factor path");
    return fs::weakly_canonical(base / path(expanded));
}

int minute(std::string_view text) {
    if (text.size() != 5 || text[2] != ':') throw std::invalid_argument("expected session clock HH:MM");
    const auto hour = number<unsigned>(text.substr(0, 2)), mins = number<unsigned>(text.substr(3, 2));
    if (hour > 23 || mins > 59) throw std::invalid_argument("invalid session clock");
    return static_cast<int>(hour * 60 + mins);
}

Config load(const fs::path& name) {
    std::ifstream input(name, std::ios::binary);
    if (!input) throw std::runtime_error("cannot read config " + utf8(name));
    const auto yaml = YAML::Load(input);
    if (!yaml.IsMap()) throw std::invalid_argument("factor configuration must be a YAML mapping");
    Config out;
    const auto base = fs::absolute(name).parent_path();
    out.snapshots = config_path(yaml["snapshot_root"].as<std::string>(), base);
    out.output = config_path(yaml["output_root"].as<std::string>(), base);
    out.price_scale = yaml["price_scale"].as<Integer>(out.price_scale);
    out.shift_base = yaml["label_base_shift"].as<bool>(out.shift_base);
    out.labels = yaml["labels"].as<std::vector<std::string>>(out.labels);
    if (yaml["factor"].as<std::string>("OFI_L1") != "OFI_L1")
        throw std::invalid_argument("native factor-lab supports OFI_L1");
    const auto market = yaml["market"].as<std::string>("SZ");
    for (const auto& raw : yaml["universe"].as<std::vector<std::string>>(std::vector<std::string>{})) {
        const auto code = stock_code(raw);
        if ((market == "SZ" || market == "sz" || market == "Sz" || market == "sZ") && code[0] != '0' && code[0] != '3')
            throw std::invalid_argument("SZ market mode rejects non-SZ security " + code);
        if (std::find(out.codes.begin(), out.codes.end(), code) != out.codes.end())
            throw std::invalid_argument("repeated security " + code);
        out.codes.push_back(code);
    }
    out.dates = yaml["dates"].as<std::vector<std::string>>(std::vector<std::string>{});
    for (const auto& day : out.dates) trading_day(day);
    if (const auto hours = yaml["session"]) {
        for (const auto [key, index] : {std::pair{"am", 0}, {"pm", 2}}) {
            if (!hours[key]) continue;
            const auto bounds = hours[key].as<std::vector<std::string>>();
            if (bounds.size() != 2) throw std::invalid_argument("each session requires two clocks");
            out.session[index] = minute(bounds[0]);
            out.session[index + 1] = minute(bounds[1]);
        }
    }
    if (const auto grids = yaml["grids"]) {
        out.deltas = grids["delta_s"].as<std::vector<Integer>>();
        out.windows = grids["W_s"].as<std::vector<Integer>>();
        out.horizons = grids["h_s"].as<std::vector<Integer>>();
    }
    for (const auto* grid : {&out.deltas, &out.windows, &out.horizons}) {
        if (grid->empty() || std::set<Integer>(grid->begin(), grid->end()).size() != grid->size())
            throw std::invalid_argument("factor grids must be nonempty and unique");
    }
    if (const auto preprocess = yaml["preprocess"]) {
        out.zscore_minutes = preprocess["zscore_window_min"].as<int>(out.zscore_minutes);
        const auto winsor = preprocess["winsor"].as<std::vector<double>>(std::vector{out.low, out.high});
        if (winsor.size() != 2 || !(0 <= winsor[0] && winsor[0] <= winsor[1] && winsor[1] <= 1))
            throw std::invalid_argument("winsor must be two ordered probabilities");
        out.low = winsor[0];
        out.high = winsor[1];
    }
    if (const auto eval = yaml["eval"]) {
        out.min_xs_names = eval["min_xs_names"].as<int>(out.min_xs_names);
        out.cost_bps = eval["round_trip_cost_bps"].as<double>(out.cost_bps);
    }
    if (out.codes.empty() || out.price_scale <= 0 || out.min_xs_names <= 0 ||
        !std::isfinite(out.cost_bps) || out.labels.empty() ||
        std::any_of(out.labels.begin(), out.labels.end(), [](const auto& label) { return label != "mid" && label != "micro"; }))
        throw std::invalid_argument("invalid factor universe, price scale, label or evaluation option");
    return out;
}

std::map<std::string, fs::path> stock_files(const fs::path& root, const std::string& code) {
    std::map<std::string, fs::path> files;
    const auto directory = root / ("code=" + code);
    if (!fs::is_directory(directory)) return files;
    for (const auto& item : fs::recursive_directory_iterator(directory)) {
        if (item.path().filename() != "snapshots.parquet" || !item.is_regular_file()) continue;
        const auto partition = utf8(item.path().parent_path().filename());
        if (!partition.starts_with("date=")) continue;
        const auto day = partition.substr(5);
        const auto existing = files.find(day);
        if (existing == files.end() || item.path() < existing->second) files[day] = item.path();
    }
    return files;
}

std::vector<StockSnapshots> load_stocks(const Config& cfg, std::vector<std::string>& issues) {
    std::vector<StockSnapshots> stocks;
    for (const auto& code : cfg.codes) {
        StockSnapshots stock{code, {}, {}};
        const auto files = stock_files(cfg.snapshots, code);
        auto dates = cfg.dates;
        if (dates.empty()) {
            for (const auto& item : files) dates.push_back(item.first);
        }
        for (const auto& day : dates) {
            const auto match = files.find(day);
            if (match == files.end()) issues.push_back(code + " " + day + ": missing_snapshot");
            else if (add_snapshot(stock, match->second, cfg.price_scale, cfg.session) == 0)
                issues.push_back(code + " " + day + ": no_valid_cont_rows");
        }
        if (!stock.rows.empty()) stocks.push_back(std::move(stock));
    }
    if (stocks.empty()) throw std::runtime_error("no usable snapshot parquet files found");
    return stocks;
}

std::string join(const std::vector<std::string>& entries, std::size_t limit) {
    std::string text;
    for (std::size_t i = 0; i < std::min(entries.size(), limit); ++i) {
        if (i) text += ", ";
        text += entries[i];
    }
    return text;
}

void run(const Config& cfg, const std::vector<std::string>& args) {
    const auto started = std::chrono::steady_clock::now();
    check(arrow::compute::Initialize());
    std::vector<std::string> issues;
    const auto snapshots = load_stocks(cfg, issues);
    std::set<std::int32_t> used_days;
    for (const auto& stock : snapshots)
        for (const auto& row : stock.rows) used_days.insert(row.day);
    std::vector<std::string> dates;
    for (const auto day : used_days) dates.push_back(arrow::Date32Scalar(day).ToString());
    std::ostringstream metrics;
    write_metrics_header(metrics);
    for (const auto delta : cfg.deltas) {
        for (const auto window : cfg.windows) {
            std::vector<std::shared_ptr<arrow::Table>> panels;
            for (const auto& stock : snapshots) {
                auto panel = build_ofi_panel(stock, delta, window, cfg.horizons, cfg.shift_base);
                if (panel->num_rows()) panels.push_back(std::move(panel));
            }
            if (panels.empty()) throw std::runtime_error("no sampled OFI rows");
            const auto panel = preprocess(panels, cfg.low, cfg.high, cfg.zscore_minutes);
            const auto name = "OFI_L1_delta" + std::to_string(delta) + "_W" + std::to_string(window) + ".parquet";
            write_parquet(cfg.output / "panels" / name, *panel);
            write_metrics(metrics, *panel, delta, window, cfg.horizons, cfg.labels, cfg.min_xs_names, cfg.cost_bps);
        }
    }
    const auto metrics_path = cfg.output / "metrics" / "OFI_L1_metrics.csv";
    const auto report = cfg.output / "reports" / "OFI_L1_report.md";
    const auto notes = cfg.output.parent_path() / "RUN_NOTES.md";
    write_text(metrics_path, metrics.str());
    write_text(report, "# OFI_L1 因子报告\n\n- 股票池：`" + join(cfg.codes, cfg.codes.size()) +
        "`\n- 交易日：`" + join(dates, 5) + (dates.size() > 5 ? " ..." : "") +
        "`\n- [指标表](../metrics/OFI_L1_metrics.csv)\n- 图表数量：0（表格模式）\n");
    std::ostringstream log;
    log << "# RUN_NOTES\n\n- command: `factor-lab";
    for (const auto& arg : args) log << ' ' << arg;
    log << "`\n- elapsed_s: `" << std::fixed << std::setprecision(2) <<
        std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count() <<
        "`\n- dates_count: `" << dates.size() << "`\n\n## 数据问题\n";
    for (const auto& item : issues) log << "- " << item << '\n';
    if (issues.empty()) log << "- 未发现缺失快照或空连续竞价样本。\n";
    write_text(notes, log.str());
    for (const auto& [key, file] : {std::pair{"metrics", metrics_path}, {"report", report},
            {"run_notes", notes}, {"output_root", cfg.output}})
        std::cout << key << ": " << utf8(file) << '\n';
}
} // namespace

int run_cli(const std::vector<std::string>& args) {
    if (args.empty() || args == std::vector<std::string>{"--help"} || args == std::vector<std::string>{"run", "--help"}) {
        std::cout << "factor-lab run --tables-only [--config configs/default.yaml]\n";
        return args.empty() ? 1 : 0;
    }
    if (args.front() != "run") throw std::invalid_argument("unsupported native factor command: " + args.front());
    const research::Options options(args, 1, {"--config"}, {"--tables-only"});
    if (!options.has("--tables-only")) throw std::invalid_argument("native factor-lab run requires --tables-only");
    run(load(research::path(options.get("--config", "configs/default.yaml"))), args);
    return std::cout ? 0 : 1;
}
