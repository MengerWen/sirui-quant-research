#include "cli_main.hpp"

#include <algorithm>
#include <fstream>
#include <sstream>

extern "C" std::int64_t snapshot_grid_offsets(std::int64_t, std::int64_t*, std::int64_t) noexcept;

namespace {
using namespace research;
using Row = std::map<std::string, std::string>;
using Rows = std::vector<Row>;

std::vector<std::string> csv_record(std::istream& input) {
    std::vector<std::string> fields;
    std::string field;
    bool quoted = false, closed_quote = false, read = false;
    for (int c; (c = input.get()) != EOF;) {
        read = true;
        if (quoted) {
            if (c != '"') {
                field.push_back(static_cast<char>(c));
            } else if (input.peek() == '"') {
                input.get();
                field.push_back('"');
            } else {
                quoted = false;
                closed_quote = true;
            }
        } else if (c == ',' || c == '\n' || c == '\r') {
            fields.push_back(std::move(field));
            field.clear();
            closed_quote = false;
            if (c == ',') continue;
            if (c == '\r' && input.peek() == '\n') input.get();
            return fields;
        } else if (c == '"' && field.empty() && !closed_quote) {
            quoted = true;
        } else {
            if (closed_quote) throw std::runtime_error("unexpected character after quoted CSV field");
            field.push_back(static_cast<char>(c));
        }
    }
    if (quoted) throw std::runtime_error("unterminated quoted CSV field");
    if (input.bad()) throw std::runtime_error("CSV read failed");
    if (read) fields.push_back(std::move(field));
    return fields;
}

Rows read_csv(const fs::path& name) {
    std::ifstream input(name, std::ios::binary);
    if (!input) throw std::runtime_error("cannot read " + utf8(name));
    auto columns = csv_record(input);
    if (columns.empty()) throw std::runtime_error("empty CSV: " + utf8(name));
    if (columns[0].starts_with("\xef\xbb\xbf")) columns[0].erase(0, 3);
    if (std::set<std::string>(columns.begin(), columns.end()).size() != columns.size())
        throw std::runtime_error("duplicate CSV columns: " + utf8(name));
    Rows rows;
    while (input.peek() != EOF) {
        const auto fields = csv_record(input);
        if (fields.size() == 1 && trim(fields.front()).empty()) continue;
        if (fields.size() != columns.size()) throw std::runtime_error("CSV record width differs: " + utf8(name));
        auto& row = rows.emplace_back();
        for (std::size_t i = 0; i < columns.size(); ++i) row[columns[i]] = fields[i];
    }
    return rows;
}

const std::string& field(const Row& row, const std::string& key) {
    static const std::string missing;
    auto it = row.find(key);
    if (it == row.end() || it->second == "nan" || it->second == "NaN" ||
        it->second == "NA" || it->second == "NULL" || it->second == "None") return missing;
    return it->second;
}

double count(const Row& row, const std::string& key) {
    const auto& value = field(row, key);
    return value.empty() ? 0.0 : number<double>(trim(value));
}

std::int64_t sum(const Rows& rows, const std::string& key) {
    double total = 0;
    for (const auto& row : rows) total += count(row, key);
    if (!(total >= static_cast<double>(INT64_MIN) && total < -static_cast<double>(INT64_MIN)))
        throw std::runtime_error("invalid count total: " + key);
    return static_cast<std::int64_t>(total);
}

std::string status_summary(const Rows& rows) {
    if (rows.empty() || !rows.front().contains("status")) return "{}";
    std::vector<std::pair<std::string, std::size_t>> counts;
    for (const auto& row : rows) {
        const auto& value = field(row, "status");
        auto match = std::find_if(counts.begin(), counts.end(), [&](const auto& x) { return x.first == value; });
        if (match == counts.end()) counts.emplace_back(value, 1);
        else ++match->second;
    }
    std::stable_sort(counts.begin(), counts.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
    std::string result = "{";
    for (const auto& [name, frequency] : counts) {
        if (result.size() > 1) result += ", ";
        if (name.empty()) {
            result += "nan";
        } else {
            const char quote = name.find('\'') != name.npos && name.find('"') == name.npos ? '"' : '\'';
            result += quote;
            for (char c : name) {
                if (c == quote || c == '\\') result += '\\';
                result += c;
            }
            result += quote;
        }
        result += ": " + std::to_string(frequency);
    }
    return result + "}";
}

Rows eventwise_rows(const fs::path& reports, const std::string& code) {
    const auto directory = reports / "eventwise" / ("code=" + code);
    Rows rows;
    if (!fs::is_directory(directory)) return rows;
    std::vector<fs::path> sources;
    for (const auto& item : fs::directory_iterator(directory)) {
        const auto summary = item.path() / "summary.csv";
        if (utf8(item.path().filename()).starts_with("date=") && fs::is_regular_file(summary))
            sources.push_back(summary);
    }
    std::sort(sources.begin(), sources.end());
    for (const auto& source : sources) {
        auto batch = read_csv(source);
        rows.insert(rows.end(), std::make_move_iterator(batch.begin()), std::make_move_iterator(batch.end()));
    }
    return rows;
}

void markdown_table(std::ostream& out, const Rows& rows, const std::vector<std::string>& candidates) {
    std::vector<std::string> columns;
    for (const auto& name : candidates)
        if (std::any_of(rows.begin(), rows.end(), [&](const Row& row) { return row.contains(name); }))
            columns.push_back(name);
    out << '|';
    for (const auto& name : columns) out << ' ' << name << " |";
    out << "\n|";
    for (std::size_t i = 0; i < columns.size(); ++i) out << " --- |";
    out << '\n';
    for (const auto& row : rows) {
        out << '|';
        for (const auto& name : columns) {
            out << ' ';
            for (const char c : field(row, name)) {
                if (c == '|') out << '\\';
                out << c;
            }
            out << " |";
        }
        out << '\n';
    }
}

std::string render(const Rows& summary, const fs::path& source, const std::string& code,
                   std::size_t manifest_count, std::size_t coverage) {
    const auto successful = std::count_if(summary.begin(), summary.end(), [](const Row& row) {
        return field(row, "status") == "ok" || field(row, "status") == "skipped_existing";
    });
    std::ostringstream output;
    output << "# " << code << " Validation Report\n\nSummary source: `" << utf8(source)
        << "`\n\n## Overall\n\n- Dates in summary: " << summary.size() << "\n- Manifest coverage: " << coverage;
    if (manifest_count) output << '/' << manifest_count;
    output << "\n- Successful or reused dates: " << successful
        << "\n- Status counts: " << status_summary(summary)
        << "\n- Negative-size checks: " << sum(summary, "negative_sizes")
        << "\n- Continuous crossed-book checks: " << sum(summary, "continuous_crossed_book")
        << "\n- Ricequant top-5 book diff rows after real field comparison: " << sum(summary, "book_diff_rows")
        << "\n- Ricequant trade-stat diff rows after real field comparison: " << sum(summary, "stat_diff_rows")
        << "\n\n## Eventwise Evidence\n\n";
    const auto eventwise = eventwise_rows(source.parent_path(), code);
    if (eventwise.empty())
        output << "No eventwise validation summary has been generated yet. Run `eventwise-ref` for the mentor proof day.\n";
    else
        markdown_table(output, eventwise, {"date", "lookback_ms", "window_ms", "volume_keyed_cont_hit_rate",
            "volume_keyed_cont_matched", "volume_keyed_cont_total", "cont_hit_rate", "cont_matched",
            "cont_total", "open_call_hit_rate", "open_call_matched", "open_call_total",
            "close_call_hit_rate", "close_call_matched", "close_call_total"});
    output << "\n## Anomalies\n\n";
    Rows anomalies;
    std::copy_if(summary.begin(), summary.end(), std::back_inserter(anomalies), [](const Row& row) {
        return field(row, "status") == "error" || count(row, "negative_sizes") != 0 ||
            count(row, "continuous_crossed_book") != 0 || count(row, "book_diff_rows") != 0;
    });
    if (anomalies.empty())
        output << "No error dates, negative sizes, continuous crossed books, or regenerated top-5 book diffs were found in the summary.\n";
    else
        markdown_table(output, anomalies, {"date", "status", "negative_sizes", "continuous_crossed_book",
            "book_diff_rows", "stat_diff_rows", "error", "diff_path"});
    output << "\n## Notes\n\n"
        "- Top-5 book diffs are now produced by explicit per-field comparison; an empty diff count means the fields were actually compared.\n"
        "- Trade-stat diffs are reported separately from top-5 book diffs because Ricequant tick labels can map to non-fixed millisecond trade-stat windows.\n"
        "- The continuous-session authority metric is `volume_keyed_cont_hit_rate`: same cumulative volume, same top-5 book signature, no wall-clock window.\n"
        "- Eventwise validation is the primary proof for reconstruction correctness; grid-sampled comparison is an auxiliary measurement with a bounded alignment window.\n"
        "- The eventwise window is empirical and reported in milliseconds as `[T-lookback_ms, T+window_ms]`.\n"
        "- Full-depth columns remain in the Parquet outputs; Ricequant only validates the first five levels.\n";
    return output.str();
}

void report_range(const Options& options) {
    const auto root = options.has("--output-root") ? path(options.require("--output-root"))
                                                    : default_output("lv2_snapshot_workspace");
    const auto code = stock_code(options.get("--code", "000001"));
    const auto summary = options.has("--summary-path") ? path(options.require("--summary-path"))
        : root / "reports" / (code + "_range_summary.csv");
    const auto destination = options.has("--output-path") ? path(options.require("--output-path"))
        : root / "reports" / (code + "_validation_report.md");
    if (fs::exists(destination) && fs::equivalent(summary, destination))
        throw std::invalid_argument("report output must differ from its input CSV");
    const auto rows = read_csv(summary);
    std::set<std::string> dates;
    for (const auto& row : rows) {
        const auto& date = field(row, "date");
        if (!date.empty()) dates.insert(date);
    }
    std::size_t manifest_count = dates.size();
    if (options.has("--dates")) {
        manifest_count = split_dates(options.require("--dates")).size();
    } else {
        for (const auto& date : dates) trading_day(date);
    }
    write_text(destination, render(rows, summary, code, manifest_count, dates.size()));
    std::cout << "wrote report to " << utf8(destination) << '\n';
}

constexpr std::string_view usage =
    "snapshot [--output-root ROOT] report-range [--code CODE] [--summary-path CSV] [--output-path MD] [--dates DATE,...]\n"
    "snapshot grid --grid-ms MS\n";
} // namespace

int run_cli(const std::vector<std::string>& args) {
    if (args.empty() || args == std::vector<std::string>{"--help"}) {
        std::cout << usage;
        return 0;
    }
    auto remaining = args;
    std::string root;
    if (remaining.front() == "--output-root") {
        if (remaining.size() < 3) throw std::invalid_argument("expected --output-root ROOT and a command");
        root = remaining[1];
        remaining.erase(remaining.begin(), remaining.begin() + 2);
    } else if (remaining.front().starts_with("--output-root=")) {
        root = remaining.front().substr(std::string("--output-root=").size());
        remaining.erase(remaining.begin());
        if (remaining.empty() || root.empty()) throw std::invalid_argument("expected --output-root ROOT and a command");
    }
    if (remaining.size() == 2 && remaining[1] == "--help") {
        std::cout << usage;
        return 0;
    }
    if (remaining.front() == "grid") {
        if (!root.empty()) throw std::invalid_argument("grid has no output root");
        const Options options(remaining, 1, {"--grid-ms"});
        const auto step = number<std::int64_t>(options.require("--grid-ms"));
        const auto size = snapshot_grid_offsets(step, nullptr, 0);
        if (size < 0) throw std::invalid_argument("--grid-ms must be positive");
        std::vector<std::int64_t> offsets(static_cast<std::size_t>(size));
        if (snapshot_grid_offsets(step, offsets.data(), size) != size)
            throw std::runtime_error("snapshot grid changed between allocation and fill");
        for (const auto point : offsets) std::cout << point << '\n';
    } else if (remaining.front() == "report-range") {
        if (!root.empty()) remaining.push_back("--output-root=" + root);
        report_range(Options(remaining, 1, {"--code", "--dates", "--output-root", "--summary-path", "--output-path"}));
    } else {
        throw std::invalid_argument("unsupported native snapshot command: " + remaining.front());
    }
    return std::cout ? 0 : 1;
}
