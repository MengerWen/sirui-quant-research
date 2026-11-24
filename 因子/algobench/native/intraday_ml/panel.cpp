#include "engine.hpp"

#include <algorithm>
#include <charconv>
#include <cmath>
#include <fstream>
#include <numeric>
#include <regex>
#include <set>
#include <stdexcept>
#include <string_view>

namespace c1 {
namespace {

using Fields = std::vector<std::string>;
using Key = std::pair<std::string, std::string>;

Fields split(const std::string& line) {
    if (line.find('"') != std::string::npos)
        throw std::runtime_error("normalized CSV must not contain quoted fields");
    Fields result;
    std::size_t start = 0;
    for (auto end = line.find(','); end != std::string::npos; end = line.find(',', start)) {
        result.push_back(line.substr(start, end - start));
        start = end + 1;
    }
    result.push_back(line.substr(start));
    return result;
}

class Csv {
public:
    explicit Csv(const fs::path& path) : path_(path), file_(path, std::ios::binary) {
        if (!file_) throw std::runtime_error("cannot open " + path_.u8string());
        if (!next(header)) fail("missing header");
        if (header.front().compare(0, 3, "\xef\xbb\xbf") == 0) header.front().erase(0, 3);
        for (std::size_t i = 0; i < header.size(); ++i) {
            if (header[i].empty() || !index_.emplace(header[i], i).second)
                fail("empty or duplicate column " + header[i]);
        }
    }

    bool next(Fields& values) {
        std::string line;
        if (!std::getline(file_, line)) {
            if (!file_.eof()) fail("read failed");
            return false;
        }
        ++line_;
        if (!line.empty() && line.back() == '\r') line.pop_back();
        values = split(line);
        if (!header.empty() && values.size() != header.size()) fail("row width differs");
        return true;
    }

    std::size_t column(const std::string& value) const {
        const auto found = index_.find(value);
        if (found == index_.end()) fail("missing column " + value);
        return found->second;
    }

    [[noreturn]] void fail(const std::string& message) const {
        throw std::runtime_error(path_.u8string() + ":" + std::to_string(line_) + ": " + message);
    }

    Fields header;

private:
    fs::path path_;
    std::ifstream file_;
    std::map<std::string, std::size_t> index_;
    std::size_t line_ = 0;
};

double number(const std::string& value) {
    if (value.empty() || value == "NaN" || value == "nan") return missing;
    double result = 0;
    const auto first = value.data();
    const auto last = first + value.size();
    auto parsed = std::from_chars(first, last, result, std::chars_format::general);
    if (parsed.ec != std::errc{} || parsed.ptr != last || !std::isfinite(result))
        throw std::runtime_error("invalid finite CSV number: " + value);
    return result;
}

bool bit(const std::string& value) {
    if (value == "1") return true;
    if (value == "0") return false;
    throw std::runtime_error("expected CSV boolean 0 or 1");
}

int digits(std::string_view value) {
    int result = 0;
    const auto parsed = std::from_chars(value.data(), value.data() + value.size(), result);
    if (value.empty() || value.find_first_not_of("0123456789") != std::string_view::npos ||
        parsed.ec != std::errc{})
        throw std::runtime_error("invalid date/time digits");
    return result;
}

int month_length(int year, int month) {
    const int lengths[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    if (year < 1 || month < 1 || month > 12) throw std::runtime_error("invalid year/month");
    return lengths[month - 1] + (month == 2 && year % 4 == 0 && (year % 100 != 0 || year % 400 == 0));
}

Key key(const Fields& fields) {
    validate_date(fields[0]);
    if (fields[1].empty() || fields[1].find_first_not_of("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ.") != std::string::npos)
        throw std::runtime_error("invalid normalized stock_code: " + fields[1]);
    return {fields[0], fields[1]};
}

struct Column {
    std::string input;
    std::string output;
    std::size_t position;
};
using Layout = std::map<std::string, std::vector<Column>>;

std::string old_exclusion(const std::string& name) {
    static const std::regex token(R"(^(f[0-9]+)_)");
    static const std::set<std::string> both{
        "f87", "f88", "f89", "f90", "f93", "f94", "f95", "f129", "f130", "f135"};
    static const std::set<std::string> diagnostics{"f22", "f23", "f24", "f25"};
    static const std::map<std::string, std::string> single{
        {"f110", "sell"}, {"f111", "buy"}, {"f112", "sell"},
        {"f113", "buy"}, {"f114", "sell"}, {"f115", "buy"}};
    std::smatch match;
    if (!std::regex_search(name, match, token))
        throw std::runtime_error("old factor column lacks its factor token: " + name);
    const std::string factor = match[1];
    const bool buy = name.find("__side_buy__") != std::string::npos;
    const bool sell = name.find("__side_sell__") != std::string::npos;
    if (buy == sell) {
        if (!buy && diagnostics.count(factor) && name.find("__status_diagnostic__") != std::string::npos)
            return factor + ":diagnostic";
        throw std::runtime_error("old factor direction/diagnostic is invalid: " + name);
    }
    const std::string direction = buy ? "buy" : "sell";
    const auto found = single.find(factor);
    if (both.count(factor) || (found != single.end() && found->second == direction))
        return factor + ":" + direction;
    return {};
}

Layout read_layout(const fs::path& path, int width, Panel& panel) {
    Csv file(path);
    if (file.header != Fields{"source", "source_column", "model_column"})
        file.fail("expected source,source_column,model_column");
    Layout result;
    Fields fields;
    std::set<std::string> output_names;
    std::set<std::pair<std::string, std::string>> input_names;
    std::vector<std::string> source_order;
    while (file.next(fields)) {
        for (const auto& field : fields) {
            if (field.empty() || field.find_first_of("\t \r") != std::string::npos)
                file.fail("empty or non-normalized contract name");
        }
        const auto reserved = [](const std::string& name) {
            return name == "trade_date" || name == "stock_code" || name == "available_at";
        };
        if (reserved(fields[1]) || reserved(fields[2]) ||
            !input_names.emplace(fields[0], fields[1]).second || !output_names.insert(fields[2]).second)
            file.fail("reserved or duplicate contract column");
        if (source_order.empty() || source_order.back() != fields[0]) source_order.push_back(fields[0]);
        result[fields[0]].push_back({fields[1], fields[2], panel.columns.size()});
        panel.columns.push_back(fields[2]);
    }
    if (panel.columns.size() != static_cast<std::size_t>(width)) file.fail("contract width differs");
    if (width != 330 || source_order == Fields{"panel"}) return result;

    const Fields expected{"old_factor_bank", "cancel_phase_buy", "cancel_phase_sell", "depth_match"};
    const std::size_t expected_counts[] = {258, 24, 24, 24};
    if (source_order != expected) file.fail("330-column source order differs");
    for (std::size_t i = 0; i < expected.size(); ++i) {
        const auto& columns = result.at(expected[i]);
        if (columns.size() != expected_counts[i]) file.fail("330-column source width differs");
        const std::string prefix = i == 1 ? "buy__" : i == 2 ? "sell__" : "";
        for (const auto& column : columns) {
            if (column.output != prefix + column.input || (i == 0 && !old_exclusion(column.input).empty()))
                file.fail("330-column namespace or exclusion differs: " + column.input);
        }
    }
    return result;
}

struct FeatureRow {
    std::vector<double> values;
    std::size_t sources = 0;
};

void read_source(const std::string& id, const fs::path& path, const std::vector<Column>& columns,
                 std::map<Key, FeatureRow>& rows, Panel& panel) {
    Csv file(path);
    if (file.header.size() < 3 || file.header[0] != "trade_date" ||
        file.header[1] != "stock_code" || file.header[2] != "available_at")
        file.fail("expected trade_date,stock_code,available_at before factor columns");
    std::vector<std::size_t> positions;
    Fields expected{"trade_date", "stock_code", "available_at"};
    for (const auto& column : columns) {
        positions.push_back(file.column(column.input));
        expected.push_back(column.input);
    }
    auto observed = file.header;
    if (id == "old_factor_bank" && panel.columns.size() == 330 && observed.size() != expected.size()) {
        if (observed.size() != 291) file.fail("raw old-factor bank must contain 288 factors");
        std::set<std::string> dropped;
        observed.erase(std::remove_if(observed.begin() + 3, observed.end(), [&](const auto& name) {
            const auto exclusion = old_exclusion(name);
            if (exclusion.empty()) return false;
            if (!dropped.insert(exclusion).second) file.fail("repeated old-factor exclusion " + exclusion);
            return true;
        }), observed.end());
        if (dropped.size() != 30) file.fail("old-factor exclusions are incomplete");
    }
    if (observed != expected) file.fail("ordered factor columns differ from the frozen contract");

    Fields fields;
    std::set<Key> seen;
    while (file.next(fields)) {
        auto identity = key(fields);
        if (!seen.insert(identity).second) file.fail("duplicate feature key");
        if (!fields[2].empty()) validate_timestamp(fields[2]);
        const bool available = !fields[2].empty() && fields[2] <= identity.first + "T09:35:00";
        if (!available) ++panel.late_source_rows;
        auto& row = rows[std::move(identity)];
        if (row.sources == 0) row.values.assign(panel.columns.size(), missing);
        ++row.sources;
        if (available) {
            for (std::size_t i = 0; i < columns.size(); ++i)
                row.values[columns[i].position] = number(fields[positions[i]]);
        }
    }
}

std::map<Key, Label> read_labels(const fs::path& path, bool open5m330) {
    Csv file(path);
    if (file.header != Fields{"trade_date", "stock_code", "common_universe", "entry_trade_present",
                             "no_long", "no_short", "label_valid", "raw_return", "label_available_at"})
        file.fail("PIT label header differs from contract");
    Fields fields;
    std::map<Key, Label> result;
    while (file.next(fields)) {
        auto identity = key(fields);
        const bool entry = bit(fields[3]);
        Label label{fields[8], number(fields[7]), bit(fields[2]), bit(fields[6]),
                    bit(fields[4]) || !entry, bit(fields[5]) || !entry};
        if (!label.available_at.empty()) {
            validate_timestamp(label.available_at);
            if (label.available_at < identity.first + (open5m330 ? "T09:46:00" : "T00:00:00"))
                file.fail("label availability predates its outcome window");
        }
        if (label.valid && !std::isfinite(label.raw_return)) file.fail("valid label has missing return");
        if (!result.emplace(std::move(identity), label).second) file.fail("duplicate label key");
    }
    return result;
}

double quantile_sorted(const std::vector<double>& values, double quantile) {
    const double index = quantile * static_cast<double>(values.size() - 1);
    const auto left = static_cast<std::size_t>(index);
    const double fraction = index - static_cast<double>(left);
    if (fraction == 0) return values[left];
    const double distance = values[left + 1] - values[left];
    return fraction < 0.5 ? values[left] + distance * fraction
                          : values[left + 1] - distance * (1 - fraction);
}

void scale_day(Matrix& matrix) {
    std::vector<double> values(matrix.rows());
    for (int column = 0; column < matrix.columns; ++column) {
        for (std::size_t row = 0; row < values.size(); ++row)
            values[row] = matrix.values[row * matrix.columns + column];
        const auto scaled = robust_scale(values);
        for (std::size_t row = 0; row < values.size(); ++row)
            matrix.values[row * matrix.columns + column] = scaled[row];
    }
}

}  // namespace

void validate_date(const std::string& value) {
    if (value.size() != 10 || value[4] != '-' || value[7] != '-')
        throw std::runtime_error("expected YYYY-MM-DD: " + value);
    const int limit = month_length(digits(std::string_view(value).substr(0, 4)),
                                   digits(std::string_view(value).substr(5, 2)));
    const int day = digits(std::string_view(value).substr(8, 2));
    if (day < 1 || day > limit) throw std::runtime_error("invalid day: " + value);
}

void validate_timestamp(const std::string& value) {
    if (value.size() != 19 || value[10] != 'T' || value[13] != ':' || value[16] != ':')
        throw std::runtime_error("expected Asia/Shanghai YYYY-MM-DDTHH:MM:SS: " + value);
    validate_date(value.substr(0, 10));
    const std::string_view timestamp(value);
    if (digits(timestamp.substr(11, 2)) > 23 || digits(timestamp.substr(14, 2)) > 59 ||
        digits(timestamp.substr(17, 2)) > 59)
        throw std::runtime_error("invalid timestamp: " + value);
}

std::string prior_month_end(const std::string& month) {
    validate_date(month + "-01");
    int year = digits(std::string_view(month).substr(0, 4));
    int previous = digits(std::string_view(month).substr(5, 2)) - 1;
    if (previous == 0) {
        --year;
        previous = 12;
    }
    const int last = month_length(year, previous);
    const std::string y = std::to_string(year);
    return std::string(4 - y.size(), '0') + y + "-" +
           (previous < 10 ? "0" : "") + std::to_string(previous) + "-" + std::to_string(last);
}

std::vector<double> robust_scale(const std::vector<double>& values, bool* constant) {
    std::vector<double> observed;
    observed.reserve(values.size());
    for (double value : values) if (std::isfinite(value)) observed.push_back(value);
    std::vector<double> result(values.size(), missing);
    if (constant) *constant = true;
    if (observed.empty()) return result;

    std::sort(observed.begin(), observed.end());
    const double center = quantile_sorted(observed, 0.5);
    const double maximum = std::max(std::abs(observed.front()), std::abs(observed.back()));
    const double tolerance = std::max(1e-12, 1e-10 * maximum);
    std::vector<double> deviations;
    deviations.reserve(observed.size());
    for (double value : observed) deviations.push_back(std::abs(value - center));
    std::sort(deviations.begin(), deviations.end());
    double scale = quantile_sorted(deviations, 0.5) * 1.4826;
    if (!(scale > tolerance && std::isfinite(scale))) {
        scale = (quantile_sorted(observed, 0.75) - quantile_sorted(observed, 0.25)) / 1.349;
    }
    if (!(scale > tolerance && std::isfinite(scale))) {
        const double mean = std::accumulate(observed.begin(), observed.end(), 0.0) / observed.size();
        double squares = 0;
        for (double value : observed) squares += (value - mean) * (value - mean);
        scale = std::sqrt(squares / observed.size());
    }
    const bool usable = scale > tolerance && std::isfinite(scale);
    if (constant) *constant = !usable;
    for (std::size_t i = 0; i < values.size(); ++i) {
        if (!std::isfinite(values[i])) continue;
        const double z = usable ? (values[i] - center) / scale : 0.0;
        result[i] = std::abs(z) > 6 ? std::copysign(6 + std::log1p(std::abs(z) - 6), z) : z;
    }
    return result;
}

Panel read_panel(const fs::path& contract, int width,
                 const std::map<std::string, fs::path>& sources,
                 const fs::path& labels, bool raw330) {
    if ((width != 330 && width != 340 && width != 344) || (raw330 && width != 330))
        throw std::runtime_error("expected width 330, 340 or 344; raw330 requires 330");
    Panel panel;
    const auto layout = read_layout(contract, width, panel);
    if (sources.size() != layout.size()) throw std::runtime_error("panel source set differs");
    std::map<Key, FeatureRow> features;
    for (const auto& source : layout) {
        const auto found = sources.find(source.first);
        if (found == sources.end()) throw std::runtime_error("missing source " + source.first);
        read_source(source.first, found->second, source.second, features, panel);
    }
    auto outcomes = read_labels(labels, width == 330);
    const bool requires_identical_keys = width != 330;
    while (!features.empty()) {
        const auto node = features.extract(features.begin());
        const auto& row = node.mapped();
        const auto& key = node.key();
        const auto label = outcomes.find(key);
        if (row.sources != layout.size() || label == outcomes.end()) {
            ++panel.unmatched_feature_keys;
            continue;
        }
        const auto outcome = label->second;
        outcomes.erase(label);
        if (!outcome.common_universe) continue;
        if (panel.days.empty() || panel.days.back().date != key.first) {
            panel.days.push_back({key.first, {}, {width, {}}, {}});
        }
        auto& day = panel.days.back();
        day.features.values.insert(day.features.values.end(), row.values.begin(), row.values.end());
        day.codes.push_back(key.second);
        day.labels.push_back(outcome);
    }
    panel.unmatched_label_keys = outcomes.size();
    if (requires_identical_keys && (panel.unmatched_feature_keys || panel.unmatched_label_keys))
        throw std::runtime_error("prepared market panel and labels must carry identical keys");
    if (panel.days.empty()) throw std::runtime_error("no candidate row after panel/label join");
    if (raw330) for (auto& day : panel.days) scale_day(day.features);
    return panel;
}

Training assemble_training(const Panel& panel, const std::string& month,
                           const TrainingConfig& config) {
    const auto cutoff = month + "-01T00:00:00";
    const auto end = std::lower_bound(panel.days.begin(), panel.days.end(), month + "-01",
                                     [](const Day& day, const std::string& date) { return day.date < date; });
    const auto history = static_cast<std::size_t>(end - panel.days.begin());
    const auto start = config.history_days > 0 && history > static_cast<std::size_t>(config.history_days)
        ? end - config.history_days : panel.days.begin();
    Training fit{{static_cast<int>(panel.columns.size()), {}}, {}, {}, {}, {}, 0};
    for (auto it = start; it != end; ++it) {
        const Day& day = *it;
        fit.dates.push_back(day.date);
        std::vector<double> target;
        for (std::size_t row = 0; row < day.labels.size(); ++row) {
            const auto& label = day.labels[row];
            if (!label.valid) continue;
            if (label.available_at.empty() || label.available_at >= cutoff) {
                ++fit.late_labels;
                continue;
            }
            if (config.target == Target::relevance &&
                (config.side == Side::long_ ? label.no_long : label.no_short)) continue;
            const double oriented = config.target == Target::relevance && config.side == Side::short_
                ? -label.raw_return : label.raw_return;
            target.push_back(oriented);
            const auto first = day.features.values.begin() + row * day.features.columns;
            fit.features.values.insert(fit.features.values.end(), first, first + day.features.columns);
        }
        if (target.empty()) continue;
        if (config.target == Target::robust) {
            bool constant = false;
            target = robust_scale(target, &constant);
            if (constant) throw std::runtime_error(day.date + ": constant training target");
        } else {
            const auto span = std::minmax_element(target.begin(), target.end());
            if (*span.first == *span.second) throw std::runtime_error(day.date + ": constant training target");
            const auto ranks = average_rank(target);
            for (std::size_t i = 0; i < ranks.size(); ++i)
                target[i] = config.target == Target::relevance
                    ? relevance(ranks[i], ranks.size()) : (ranks[i] - 0.5) / ranks.size();
        }
        if (config.target == Target::relevance) {
            if (target.size() > static_cast<std::size_t>(std::numeric_limits<int32_t>::max()))
                throw std::runtime_error("ranking group exceeds int32 rows");
            fit.groups.push_back(static_cast<int32_t>(target.size()));
        }
        const double age = static_cast<double>(end - it - 1);
        const double decay = config.half_life > 0 ? std::exp2(-age / config.half_life) : 1;
        const double weight = std::pow(static_cast<double>(target.size()), -config.date_weight_alpha) * decay;
        fit.target.insert(fit.target.end(), target.begin(), target.end());
        fit.weights.insert(fit.weights.end(), target.size(), weight);
    }
    if (fit.target.size() < 2) throw std::runtime_error(month + ": fewer than two PIT training rows");
    const double total = std::accumulate(fit.weights.begin(), fit.weights.end(), 0.0);
    if (!(total > 0 && std::isfinite(total))) throw std::runtime_error("training weights do not normalize");
    for (double& weight : fit.weights) weight /= total / fit.weights.size();
    return fit;
}

}  // namespace c1
