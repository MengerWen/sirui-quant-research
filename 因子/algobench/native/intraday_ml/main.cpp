#include "engine.hpp"
#include "fold_group_scheduler.hpp"

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <fstream>
#include <iostream>
#include <numeric>
#include <set>
#include <sstream>
#include <stdexcept>
#include <type_traits>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#endif

namespace c1 {

namespace {

using Clock = std::chrono::steady_clock;

class RunLock {
public:
    explicit RunLock(const fs::path& path) {
#ifdef _WIN32
        lock_ = CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr,
                           OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (lock_ == INVALID_HANDLE_VALUE) throw std::runtime_error("cannot acquire exclusive output lock");
#else
        lock_ = open(path.c_str(), O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (lock_ < 0) throw std::runtime_error("cannot open output lock");
        if (flock(lock_, LOCK_EX | LOCK_NB) != 0) {
            close(lock_);
            throw std::runtime_error("cannot acquire exclusive output lock");
        }
#endif
    }
    ~RunLock() {
#ifdef _WIN32
        CloseHandle(lock_);
#else
        close(lock_);
#endif
    }
    RunLock(const RunLock&) = delete;
    RunLock& operator=(const RunLock&) = delete;
private:
#ifdef _WIN32
    HANDLE lock_;
#else
    int lock_;
#endif
};

template <class Number>
Number parse_number(const std::string& value) {
    Number output{};
    auto result = std::from_chars(value.data(), value.data() + value.size(), output);
    if (result.ec != std::errc{} || result.ptr != value.data() + value.size())
        throw std::runtime_error("invalid number: " + value);
    if constexpr (std::is_floating_point_v<Number>) {
        if (!std::isfinite(output)) throw std::runtime_error("nonfinite number: " + value);
    }
    return output;
}

template <class T, class Convert>
void binding(std::map<std::string, T>& entries, const std::string& value, Convert convert) {
    const auto split = value.find('=');
    if (split == std::string::npos || split == 0 || split + 1 == value.size() ||
        !entries.emplace(value.substr(0, split), convert(value.substr(split + 1))).second)
        throw std::runtime_error("expected unique name=value: " + value);
}

struct Options {
    fs::path contract, labels, output;
    std::map<std::string, fs::path> sources;
    std::string first, last, evaluate_asof, backend, transform;
    bool resume = false;
    int width = 0;
    int fold_workers = 1;
    TrainingConfig training;
    AdaConfig ada;
    LightGbmConfig lgbm;
};

Options parse(const std::vector<std::string>& args) {
    Options options;
    std::set<std::string> seen;
    int rounds = 0, threads = 1;
    double quantile = 0.20;
    for (std::size_t i = 1; i < args.size(); ++i) {
        const std::string& name = args[i];
        if (name != "--source" && name != "--param" && !seen.insert(name).second)
            throw std::runtime_error("duplicate option " + name);
        if (name == "--resume") {
            options.resume = true;
            continue;
        }
        if (++i == args.size() || args[i].rfind("--", 0) == 0)
            throw std::runtime_error("missing value for " + name);
        const std::string& value = args[i];
        if (name == "--width") options.width = parse_number<int>(value);
        else if (name == "--contract") options.contract = fs::u8path(value);
        else if (name == "--source") binding(options.sources, value, [](const auto& s) { return fs::u8path(s); });
        else if (name == "--labels") options.labels = fs::u8path(value);
        else if (name == "--output") options.output = fs::u8path(value);
        else if (name == "--from") options.first = value;
        else if (name == "--through") options.last = value;
        else if (name == "--evaluate-asof") options.evaluate_asof = value;
        else if (name == "--backend") options.backend = value;
        else if (name == "--transform") options.transform = value;
        else if (name == "--side") {
            if (value == "long") options.training.side = Side::long_;
            else if (value == "short") options.training.side = Side::short_;
            else throw std::runtime_error("side must be long or short");
        } else if (name == "--target") {
            if (value == "robust") options.training.target = Target::robust;
            else if (value == "percentile") options.training.target = Target::percentile;
            else if (value == "relevance") options.training.target = Target::relevance;
            else throw std::runtime_error("target must be robust, percentile or relevance");
        } else if (name == "--fold-workers") options.fold_workers = parse_number<int>(value);
        else if (name == "--threads") threads = parse_number<int>(value);
        else if (name == "--history-days") options.training.history_days = parse_number<int>(value);
        else if (name == "--half-life") options.training.half_life = parse_number<double>(value);
        else if (name == "--date-weight-alpha") options.training.date_weight_alpha = parse_number<double>(value);
        else if (name == "--quantile") quantile = parse_number<double>(value);
        else if (name == "--rounds") rounds = parse_number<int>(value);
        else if (name == "--ada-depth") options.ada.depth = parse_number<int>(value);
        else if (name == "--ada-seed") options.ada.seed = parse_number<uint32_t>(value);
        else if (name == "--ada-learning-rate") options.ada.learning_rate = parse_number<double>(value);
        else if (name == "--ada-max-new-rounds") options.ada.max_new_rounds = parse_number<int>(value);
        else if (name == "--lightgbm-library") options.lgbm.library = fs::u8path(value);
        else if (name == "--param") binding(options.lgbm.parameters, value, [](const auto& s) { return s; });
        else throw std::runtime_error("unrecognized option " + name);
    }
    if (options.contract.empty() || options.labels.empty() || options.output.empty() || options.sources.empty())
        throw std::runtime_error("--contract, --source, --labels and --output are required");
    validate_date(options.first);
    validate_date(options.last);
    if (!options.evaluate_asof.empty()) validate_timestamp(options.evaluate_asof);
    if (options.last < options.first || rounds <= 0 || threads < 1 || threads > 16 ||
        !(quantile > 0 && quantile < 1) || options.training.history_days < 0 ||
        options.training.half_life < 0 || options.training.date_weight_alpha < 0)
        throw std::runtime_error("invalid date range, rounds, history, quantile or thread count");

    if (options.transform.empty()) options.transform = options.width == 330 ? "raw330" : "prepared";
    if (options.transform != "raw330" && options.transform != "prepared")
        throw std::runtime_error("transform must be raw330 or prepared");
    if (options.training.target != Target::relevance && options.training.side != Side::long_)
        throw std::runtime_error("short orientation requires a relevance target");

    if (options.backend == "ada") {
        if (!options.lgbm.library.empty() || !options.lgbm.parameters.empty() ||
            options.training.target == Target::relevance || options.training.side != Side::long_ ||
            (options.ada.depth != 1 && options.ada.depth != 2) || options.ada.learning_rate <= 0 ||
            options.ada.max_new_rounds < 0)
            throw std::runtime_error("invalid Ada options or non-regression target");
    } else if (options.backend == "lightgbm") {
        if (options.lgbm.library.empty() || options.resume || seen.count("--ada-depth") ||
            seen.count("--ada-learning-rate") || seen.count("--ada-max-new-rounds") || seen.count("--ada-seed"))
            throw std::runtime_error("LightGBM needs --lightgbm-library and accepts no Ada options");
    } else {
        throw std::runtime_error("backend must be ada or lightgbm");
    }
    if (options.fold_workers < 1 || options.fold_workers > 16 ||
        (options.fold_workers > 1 && (options.backend != "lightgbm" || threads != 1)))
        throw std::runtime_error("parallel folds require CPU LightGBM, one thread per member, and 1..16 fold workers");
    options.ada.rounds = options.lgbm.rounds = rounds;
    options.ada.threads = options.lgbm.threads = threads;
    options.lgbm.quantile = quantile;
    options.lgbm.side = options.training.side;
    return options;
}

std::ofstream output(const fs::path& path) {
    std::ofstream out(path, std::ios::binary | std::ios::trunc);
    if (!out) throw std::runtime_error("cannot write " + path.u8string());
    return out;
}

void close_output(std::ofstream& stream, const fs::path& path) {
    stream.close();
    if (!stream) throw std::runtime_error("output write failed: " + path.u8string());
}

struct Mean {
    double sum = 0;
    std::size_t count = 0;
    void add(double value) {
        if (std::isfinite(value)) {
            sum += value;
            ++count;
        }
    }
    double value() const { return count ? sum / count : missing; }
};

double elapsed(Clock::time_point since) {
    return std::chrono::duration<double>(Clock::now() - since).count();
}

int run(const Options& options) {
    const auto start = Clock::now();
    const auto panel = read_panel(options.contract, options.width, options.sources, options.labels,
                                  options.transform == "raw330");
    const auto read_seconds = elapsed(start);
    std::map<std::string, std::vector<const Day*>> months;
    for (const auto& day : panel.days) {
        if (day.date >= options.first && day.date <= options.last)
            months[day.date.substr(0, 7)].push_back(&day);
    }
    if (months.empty()) throw std::runtime_error("requested interval has no prediction dates");

    fs::create_directories(options.output);
    const RunLock lock(options.output / ".c1.lock");
    if (fs::exists(options.output / "audit.json"))
        throw std::runtime_error("output already contains a completed run");
    if (!options.resume) {
        for (const auto& item : fs::directory_iterator(options.output)) {
            if (item.path().filename() != ".c1.lock")
                throw std::runtime_error("use an empty output directory for a new run");
        }
    }
    const auto prediction_tmp = options.output / "predictions.csv.tmp";
    auto predictions = output(prediction_tmp);
    predictions << "trade_date,stock_code,score\n";
    const auto audit_tmp = options.output / "audit.json.tmp";
    auto audit = output(audit_tmp);
    audit << "{\"schema\":\"sirui_intraday_ml_c1_v1\",\"backend\":" << json(options.backend)
          << ",\"width\":" << options.width << ",\"threads\":" << options.ada.threads
          << ",\"fold_workers\":" << options.fold_workers
          << ",\"transform\":" << json(options.transform)
          << ",\"prediction_from\":" << json(options.first)
          << ",\"prediction_through\":" << json(options.last)
          << ",\"target\":" << json(options.training.target == Target::relevance ? "relevance" :
                                options.training.target == Target::percentile ? "percentile" : "robust")
          << ",\"side\":" << json(options.training.side == Side::short_ ? "short" : "long")
          << ",\"rolling_history_days\":" << options.training.history_days
          << ",\"half_life\":" << options.training.half_life
          << ",\"date_weight_alpha\":" << options.training.date_weight_alpha
          << ",\"quantile\":" << options.lgbm.quantile
          << ",\"evaluate_asof\":" << (options.evaluate_asof.empty() ? "null" : json(options.evaluate_asof))
          << ",\"late_source_rows\":" << panel.late_source_rows
          << ",\"unmatched_feature_keys\":" << panel.unmatched_feature_keys
          << ",\"unmatched_label_keys\":" << panel.unmatched_label_keys
          << ",\"read_seconds\":";
    write_number(audit, read_seconds);
    audit << ",\"columns\":[";
    for (std::size_t i = 0; i < panel.columns.size(); ++i) {
        if (i) audit << ',';
        audit << json(panel.columns[i]);
    }
    audit << "],\"months\":[";
    std::size_t month_count = 0, prediction_rows = 0, evaluated = 0;
    Mean ic, rankic, ndcg, long_return, short_return, spread;
    struct MonthFit {
        FitResult fit;
        std::size_t train_rows,train_dates,late_labels,query_groups;
        double seconds;
    };
    using Month=std::map<std::string,std::vector<const Day*>>::value_type;
    auto fit_month=[&](const Month& month)->MonthFit{
        const auto month_start = Clock::now();
        const auto training = assemble_training(panel, month.first, options.training);
        Matrix input{options.width, {}};
        const auto capacity = std::accumulate(month.second.begin(), month.second.end(), std::size_t{0},
            [](auto count, const Day* day) { return count + day->features.values.size(); });
        input.values.reserve(capacity);
        for (const Day* day : month.second)
            input.values.insert(input.values.end(), day->features.values.begin(), day->features.values.end());
        auto fit = options.backend == "ada"
            ? fit_ada(training, input, options.ada, options.output / (month.first + ".ada"), options.resume)
            : fit_lightgbm(training, input, options.lgbm, options.output / (month.first + ".lgbm"));
        if (fit.scored && fit.score.size() != input.rows()) throw std::runtime_error("score count differs");
        return {std::move(fit),training.target.size(),training.dates.size(),training.late_labels,
                training.groups.size(),elapsed(month_start)};
    };
    std::map<std::string,MonthFit> fitted;
    if(options.fold_workers>1){
        // Conservative dense-matrix admission in addition to the production
        // scope's hard memory limit. Tasks retain only scores and scalar metadata.
        std::uint64_t panel_bytes=0;
        for(const auto& day:panel.days)panel_bytes+=day.features.values.size()*sizeof(double);
        if(panel_bytes > 100000000000ULL/(1U+3U*options.fold_workers))
            throw std::runtime_error("Parallel-fold memory estimate exceeds 100 GB");
        FoldGroupScheduler schedule(options.fold_workers);
        std::map<std::string,std::future<MonthFit>> pending;
        for(const auto& month:months){
            const auto* item=&month;
            pending.emplace(month.first,schedule.submit([&,item]{return fit_month(*item);}));
        }
        // Wait for all fits before serial, canonical date-order publication.
        for(auto& item:pending)fitted.emplace(item.first,item.second.get());
    }
    for (const auto& month : months) {
        const auto result=options.fold_workers==1?fit_month(month):std::move(fitted.at(month.first));
        const auto& fit=result.fit;
        if (fit.scored == 0) {
            std::cout << "{\"status\":\"checkpointed\",\"month\":" << json(month.first)
                      << ",\"reached\":" << fit.reached << "}\n";
            return 75;
        }
        if (month_count++) audit << ',';
        audit << "{\"month\":" << json(month.first) << ",\"refit_cutoff\":" << json(prior_month_end(month.first))
              << ",\"train_rows\":" << result.train_rows << ",\"train_dates\":" << result.train_dates
              << ",\"late_training_labels\":" << result.late_labels
              << ",\"query_groups\":" << result.query_groups
              << ",\"requested_rounds\":" << options.ada.rounds << ",\"reached_rounds\":" << fit.reached
              << ",\"scored_rounds\":" << fit.scored << ",\"termination\":" << json(fit.reason)
              << ",\"assemble_fit_predict_seconds\":";
        write_number(audit, result.seconds);
        audit << ",\"daily\":[";
        std::size_t offset = 0;
        for (const Day* day : month.second) {
            if (offset) audit << ',';
            const std::vector<double> scores(fit.score.begin() + offset,
                                             fit.score.begin() + offset + day->labels.size());
            for (std::size_t row = 0; row < day->codes.size(); ++row) {
                if (!std::isfinite(scores[row])) throw std::runtime_error("nonfinite score");
                predictions << day->date << ',' << day->codes[row] << ',';
                write_number(predictions, scores[row]);
                predictions << '\n';
            }
            offset += scores.size();
            audit << "{\"date\":" << json(day->date) << ",\"rows\":" << scores.size();
            const auto pending = std::count_if(day->labels.begin(), day->labels.end(), [&](const Label& label) {
                return label.available_at.empty() || label.available_at > options.evaluate_asof;
            });
            if (options.evaluate_asof.empty()) {
                audit << ",\"evaluation\":\"disabled\"}";
            } else if (pending > 0) {
                audit << ",\"evaluation\":\"pit_pending\",\"pending_labels\":" << pending << '}';
            } else {
                const auto metric = evaluate(scores, day->labels, options.training.side, options.lgbm.quantile);
                ++evaluated;
                ic.add(metric.ic);
                rankic.add(metric.rankic);
                ndcg.add(metric.ndcg);
                long_return.add(metric.long_leg.value);
                short_return.add(metric.short_leg.value);
                spread.add(metric.spread_long.value + metric.spread_short.value);
                audit << ",\"evaluation\":\"complete\",\"metrics\":";
                write_metrics(audit, metric);
                audit << '}';
            }
        }
        prediction_rows += offset;
        audit << "]}";
    }
    audit << "],\"prediction_rows\":" << prediction_rows << ",\"evaluated_dates\":" << evaluated
          << ",\"mean_ic\":";
    write_number(audit, ic.value());
    audit << ",\"mean_rankic\":";
    write_number(audit, rankic.value());
    audit << ",\"mean_ndcg\":";
    write_number(audit, ndcg.value());
    audit << ",\"mean_long_return\":";
    write_number(audit, long_return.value());
    audit << ",\"mean_short_return\":";
    write_number(audit, short_return.value());
    audit << ",\"mean_long_short_return\":";
    write_number(audit, spread.value());
    audit << ",\"elapsed_seconds\":";
    write_number(audit, elapsed(start));
    audit << "}\n";

    close_output(predictions, prediction_tmp);
    close_output(audit, audit_tmp);
    replace_file(prediction_tmp, options.output / "predictions.csv");
    replace_file(audit_tmp, options.output / "audit.json");
    std::cout << "{\"status\":\"complete\",\"months\":" << month_count
              << ",\"prediction_rows\":" << prediction_rows << ",\"evaluated_dates\":" << evaluated << "}\n";
    return 0;
}

}  // namespace
}  // namespace c1

int entry(const std::vector<std::string>& args) {
    try {
        if (args.size() == 2 && args[1] == "--help") {
            std::cout << "intraday_ml --backend ada|lightgbm --width 330|340|344 --contract columns.csv "
                         "--source name=panel.csv --labels pit.csv --from YYYY-MM-DD --through YYYY-MM-DD "
                         "--rounds N --output dir [--evaluate-asof YYYY-MM-DDTHH:MM:SS] [--fold-workers N]\n";
            return 0;
        }
        return c1::run(c1::parse(args));
    } catch (const std::exception& error) {
        std::cerr << "intraday_ml: " << error.what() << '\n';
        return 1;
    }
}

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
    std::vector<std::string> utf8;
    for (int i = 0; i < argc; ++i) utf8.push_back(c1::fs::path(argv[i]).u8string());
    return entry(utf8);
}
#else
int main(int argc, char** argv) {
    return entry({argv, argv + argc});
}
#endif
