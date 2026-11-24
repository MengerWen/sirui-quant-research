#pragma once

#include <cstdint>
#include <filesystem>
#include <iosfwd>
#include <limits>
#include <map>
#include <string>
#include <vector>

namespace c1 {

namespace fs = std::filesystem;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

struct Matrix {
    int columns = 0;
    std::vector<double> values;

    std::size_t rows() const { return values.size() / static_cast<std::size_t>(columns); }
};

enum class Target { robust, percentile, relevance };
enum class Side { long_, short_ };

struct Label {
    std::string available_at;
    double raw_return = missing;
    bool common_universe = false;
    bool valid = false;
    bool no_long = true;
    bool no_short = true;
};

struct Day {
    std::string date;
    std::vector<std::string> codes;
    Matrix features;
    std::vector<Label> labels;
};

struct Panel {
    std::vector<std::string> columns;
    std::vector<Day> days;
    std::size_t late_source_rows = 0;
    std::size_t unmatched_feature_keys = 0;
    std::size_t unmatched_label_keys = 0;
};

struct TrainingConfig {
    Target target = Target::robust;
    Side side = Side::long_;
    int history_days = 0;
    double half_life = 0;
    double date_weight_alpha = 1;
};

struct Training {
    Matrix features;
    std::vector<double> target;
    std::vector<double> weights;
    std::vector<int32_t> groups;
    std::vector<std::string> dates;
    std::size_t late_labels = 0;
};

struct FitResult {
    int reached;
    int scored;
    std::string reason;
    std::vector<double> score;
};

struct AdaConfig {
    int rounds = 0;
    int depth = 2;
    int threads = 1;
    int max_new_rounds = 0;
    uint32_t seed = 0;
    double learning_rate = 0.1;
};

struct LightGbmConfig {
    fs::path library;
    std::map<std::string, std::string> parameters;
    int rounds = 0;
    int threads = 1;
    Side side = Side::long_;
    double quantile = 0.2;
};

Panel read_panel(const fs::path& contract, int width,
                 const std::map<std::string, fs::path>& sources,
                 const fs::path& labels, bool raw330);
Training assemble_training(const Panel& panel, const std::string& month,
                           const TrainingConfig& config);
std::vector<double> robust_scale(const std::vector<double>& values, bool* constant = nullptr);
std::vector<double> average_rank(const std::vector<double>& values);
std::vector<double> ranking_gain();
int relevance(double rank, std::size_t size);
std::string prior_month_end(const std::string& month);
void validate_date(const std::string& value);
void validate_timestamp(const std::string& value);

FitResult fit_ada(const Training& training, const Matrix& predict, const AdaConfig& config,
                  const fs::path& checkpoint, bool resume);
FitResult fit_lightgbm(const Training& training, const Matrix& predict,
                       const LightGbmConfig& config, const fs::path& model);

struct Leg {
    std::size_t selected = 0;
    std::size_t priced = 0;
    std::size_t ties = 0;
    double value = 0;
};

struct DayMetrics {
    double ic = missing;
    double rankic = missing;
    double ndcg = missing;
    bool constant_score = false;
    Leg long_leg;
    Leg short_leg;
    Leg spread_long;
    Leg spread_short;
    std::size_t netted = 0;
};

DayMetrics evaluate(const std::vector<double>& score, const std::vector<Label>& labels,
                    Side side, double quantile);
void write_metrics(std::ostream& out, const DayMetrics& metrics);
std::string json(const std::string& value);
void write_number(std::ostream& out, double number);
void replace_file(const fs::path& temporary, const fs::path& target);

}  // namespace c1
