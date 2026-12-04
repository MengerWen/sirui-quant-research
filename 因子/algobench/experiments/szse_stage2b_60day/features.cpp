#include "doris_stream.hpp"
#include "page_core.hpp"
#include "projection.hpp"

#include <arrow/io/api.h>
#include <arrow/ipc/api.h>
#include <arrow/util/thread_pool.h>
#include <algorithm>
#include <cmath>
#include <cstring>
#include <deque>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>

namespace ds = sirui::doris_stream;
namespace fs = std::filesystem;

namespace {
constexpr auto second_ns = 1'000'000'000LL;
constexpr auto cut_seconds = 9 * 3600 + 35 * 60;
constexpr auto features = 2 * stage2b::projections.size();
constexpr auto missing = std::numeric_limits<double>::quiet_NaN();
constexpr std::uint64_t max_score_bytes = 1536ULL << 20;

void require(bool ok, const std::string& message) {
    if (!ok) throw std::runtime_error(message);
}

template<class T>
T checked(arrow::Result<T> value) {
    require(value.ok(), value.status().ToString());
    return std::move(value).ValueUnsafe();
}

ds::Json read_json(const fs::path& path) {
    std::ifstream stream(path, std::ios::binary);
    return ds::Json::parse(stream);
}

std::string result_sha256(const fs::path& path) {
    require(fs::is_regular_file(path) && fs::file_size(path) <= 16ULL << 20, "invalid daily feature file");
    std::ifstream input(path, std::ios::binary);
    const std::string bytes((std::istreambuf_iterator<char>(input)), {});
    require(bytes.size() == fs::file_size(path), "daily feature file readback failed");
    return ds::sha256(bytes);
}

std::int64_t midnight_ns(const std::string& date) {
    using namespace std::chrono;
    const auto day = year(std::stoi(date.substr(0, 4))) / std::stoi(date.substr(5, 2)) / std::stoi(date.substr(8, 2));
    require(day.ok(), "invalid feature date");
    return duration_cast<nanoseconds>(sys_days(day).time_since_epoch()).count();
}

struct Receipt {
    std::array<std::uint64_t, 3> received{}; // Visible, late, or unsupported clock.
    std::uint64_t raw_nulls = 0;
    std::uint64_t raw_values = 0;
};

ds::Table visible_rows(const ds::Table& table, std::int64_t midnight, Receipt& receipt) {
    const auto cut = midnight + cut_seconds * second_ns;
    arrow::TableBatchReader reader(*table);
    std::vector<ds::Table> parts;
    std::int64_t position = 0;
    std::int64_t begin = 0;
    while (const auto batch = checked(reader.Next())) {
        const auto events = std::static_pointer_cast<arrow::TimestampArray>(batch->GetColumnByName("data_time"));
        const auto arrivals =
            std::static_pointer_cast<arrow::TimestampArray>(batch->GetColumnByName("received_time"));
        for (std::int64_t i = 0; i < batch->num_rows(); ++i, ++position) {
            require(!events->IsNull(i) && events->Value(i) >= midnight && events->Value(i) < cut,
                    "native replay event is outside the authorized time window");
            const auto arrival = arrivals->Value(i);
            const bool usable = !arrivals->IsNull(i) && arrival > events->Value(i) &&
                arrival < midnight + 86'400 * second_ns;
            if (usable && arrival < cut) {
                ++receipt.received[0];
                continue;
            }
            ++receipt.received[usable ? 1 : 2];
            if (position > begin) parts.push_back(table->Slice(begin, position - begin));
            begin = position + 1;
        }
    }
    if (begin == 0) return table;
    if (position > begin) parts.push_back(table->Slice(begin, position - begin));
    if (parts.empty()) return table->Slice(0, 0);
    return checked(arrow::ConcatenateTables(parts));
}

double read_number(const arrow::RecordBatch& batch, const char* field, std::int64_t row) {
    const auto column = batch.GetColumnByName(field);
    require(column != nullptr, std::string("missing native out field ") + field);
    if (column->IsNull(row)) return missing;
    if (column->type_id() == arrow::Type::INT64)
        return static_cast<const arrow::Int64Array&>(*column).Value(row);
    require(column->type_id() == arrow::Type::DOUBLE, std::string("unexpected native out type ") + field);
    return static_cast<const arrow::DoubleArray&>(*column).Value(row);
}

struct Result {
    std::string code;
    std::string status = "no_observed_orders";
    std::array<double, features> row;
    Receipt receipt;
};

Result score(ds::Stock stock, const std::int64_t midnight, const long long previous_cents) {
    Result out{stock.code, "no_observed_orders", {}, {}};
    out.row.fill(missing);
    for (auto& [_, frame] : stock.tables) frame.table = visible_rows(frame.table, midnight, out.receipt);
    if (!stock.tables.at("order").table->num_rows()) return out;
    const auto envelope = ds::opening_envelope(stock, ds::EnvelopeFormat::szpages3);
    auto bytes = std::make_unique_for_overwrite<char[]>(envelope.size);
    std::size_t offset = 0;
    for (const auto& segment : envelope.segments) {
        std::memcpy(bytes.get() + offset, segment->data(), segment->size());
        offset += segment->size();
    }
    require(offset == envelope.size, "native input envelope size mismatch");
    const auto end = std::to_string(cut_seconds);
    const auto previous = std::to_string(previous_cents);
    const char* options[] = {end.c_str(), previous.c_str(), "1000"};
    const void* output = nullptr;
    std::int64_t output_size = 0;
    void* lease = nullptr;
    if (szse344_page_run(bytes.get(), envelope.size, "native-rule-probes", 3, options,
                         &output, &output_size, &lease)) {
        out.status = szse344_page_last_error();
        return out;
    }
    const std::unique_ptr<void, decltype(&szse344_page_release)> guard(lease, szse344_page_release);
    require(lease && output && output_size > 0 && output_size <= 65536, "invalid native feature output extent");
    const auto buffer = std::make_shared<arrow::Buffer>(static_cast<const std::uint8_t*>(output), output_size);
    const auto reader = checked(arrow::ipc::RecordBatchStreamReader::Open(std::make_shared<arrow::io::BufferReader>(buffer)));
    const auto batch = checked(reader->Next());
    require(batch && batch->num_columns() == 30 && batch->num_rows() == 8 && !checked(reader->Next()),
            "unexpected native feature schema or extent");
    out.receipt.raw_values = 28 * 8;
    for (int i = 2; i < batch->num_columns(); ++i) out.receipt.raw_nulls += batch->column(i)->null_count();
    const auto sides = std::static_pointer_cast<arrow::StringArray>(batch->GetColumnByName("side"));
    const auto bindings = std::static_pointer_cast<arrow::StringArray>(batch->GetColumnByName("cage_binding"));
    constexpr std::array expected_bindings{"all", "ten_ticks", "proportion", "tie"};
    for (unsigned side = 0; side < 2; ++side) {
        for (unsigned b = 0; b < expected_bindings.size(); ++b)
            require(sides->GetView(side * 4 + b) == (side == 0 ? "buy" : "sell") &&
                    bindings->GetView(side * 4 + b) == expected_bindings[b], "native side or cage binding differs");
        for (std::size_t i = 0; i < stage2b::projections.size(); ++i) {
            const auto& p = stage2b::projections[i];
            const auto row = side * 4 + p.binding;
            const double n = read_number(*batch, p.field, row);
            const double d = p.denominator ? read_number(*batch, p.denominator, row) : 1.;
            require(!std::isinf(n), "infinite native microstructure value");
            out.row[side * stage2b::projections.size() + i] = d > 0. ? n / d : missing;
        }
    }
    out.status = "ok";
    return out;
}

std::uint64_t stock_memory(const ds::Stock& stock) {
    std::uint64_t rows = 0;
    for (const auto& [_, frame] : stock.tables) rows += frame.table->num_rows();
    return (1ULL << 20) + rows * 512;
}

void run_day(const std::string& date, const ds::Json& universe, const ds::Fetch& fetch,
             arrow::internal::ThreadPool& workers, unsigned width, const fs::path& target) {
    const auto started = std::chrono::steady_clock::now();
    const auto file = target / (date + ".tsv");
    const auto receipt_file = target / (date + ".json");
    require(!fs::exists(file) && !fs::exists(receipt_file), "day already exists in output");
    std::ofstream output(file.string() + ".partial", std::ios::binary);
    output << std::setprecision(17);
    const auto day = midnight_ns(date);
    const auto codes = universe.at("codes").get<ds::Codes>();
    const auto previous = universe.at("previous_close_cents").get<std::map<std::string, long long>>();
    require(!codes.empty() && codes.size() == std::set<std::string>(codes.begin(), codes.end()).size(),
            "invalid signed trading universe");
    ds::Json times;
    const std::vector<std::string> tables{"order", "trade", "cancel"};
    for (const auto& table : tables)
        times[table] = ds::Json::array({{{"start_inclusive", date + " 09:15:00"}, {"end_exclusive", date + " 09:35:00"}}});
    const auto plan = ds::Plan::from_json({{"date", date}, {"codes", codes}, {"tables", tables},
        {"data_time_intervals_by_table", times}, {"code_range_page_size", width}});
    ds::Options options;
    std::deque<std::pair<arrow::Future<Result>, std::uint64_t>> active;
    std::uint64_t reserved = 0, stocks = 0, previous_unknown = 0;
    Receipt receipt;
    std::array<std::uint64_t, features> finite{}, nonzero{};
    std::map<std::string, std::uint64_t> statuses;
    const auto drain = [&] {
        const auto r = checked(active.front().first.MoveResult());
        reserved -= active.front().second;
        active.pop_front();
        ++stocks;
        ++statuses[r.status];
        for (unsigned n = 0; n < receipt.received.size(); ++n) receipt.received[n] += r.receipt.received[n];
        receipt.raw_nulls += r.receipt.raw_nulls;
        receipt.raw_values += r.receipt.raw_values;
        output << r.code;
        for (unsigned n = 0; n < features; ++n) {
            output << '\t' << r.row[n];
            finite[n] += std::isfinite(r.row[n]);
            nonzero[n] += std::isfinite(r.row[n]) && r.row[n] != 0.;
        }
        output << '\n';
    };
    const auto metrics = ds::stream(plan, fetch, [&](ds::Stock stock) {
        const auto bytes = stock_memory(stock);
        while (!active.empty() && (active.size() >= 24 || reserved + bytes > max_score_bytes)) drain();
        const auto found = previous.find(stock.code);
        const auto prev = found == previous.end() ? 0 : found->second;
        previous_unknown += prev == 0;
        active.emplace_back(checked(workers.Submit([s = std::move(stock), day, prev]() mutable {
            return score(std::move(s), day, prev);
        })), bytes);
        reserved += bytes;
    }, options);
    while (!active.empty()) drain();
    output.close();
    require(output.good() && stocks == codes.size(), "daily feature output count differs");
    fs::rename(file.string() + ".partial", file);
    const ds::Json details{{"date", date}, {"stocks", stocks}, {"statuses", statuses}, {"metrics", metrics.json()},
        {"feature_sha256", result_sha256(file)},
        {"finite_by_feature", finite}, {"nonzero_by_feature", nonzero}, {"previous_close_missing", previous_unknown},
        {"observed_rows", receipt.received[0]}, {"late_rows", receipt.received[1]},
        {"unverified_clock_rows", receipt.received[2]}, {"native_numeric_cells", receipt.raw_values},
        {"native_null_cells", receipt.raw_nulls},
        {"wall_seconds", std::chrono::duration<double>(std::chrono::steady_clock::now()-started).count()}};
    std::ofstream receipted(receipt_file.string() + ".partial", std::ios::binary);
    receipted << details.dump() << '\n';
    receipted.close();
    require(receipted.good(), "daily feature receipt write failed");
    fs::rename(receipt_file.string() + ".partial", receipt_file);
    std::cout << details.dump() << std::endl;
}
}  // namespace

int main(int argc, char** argv) try {
    require(argc >= 7, "usage: stage2b_features SELECTION UNIVERSE CALENDAR OUTPUT WORKERS PAGE_WIDTH [DATE ...]");
    std::ifstream cgroup("/proc/self/cgroup");
    std::string scope;
    std::getline(cgroup, scope);
    require(scope.find("/guard-n5-stage2b-features-") != scope.npos && scope.ends_with(".scope"),
            "the shared N5 feature guard is required");
    const auto selection = read_json(argv[1]);
    const auto universe = read_json(argv[2]);
    std::set<std::string> allowed;
    for (const auto& row : selection.at("dates")) {
        const auto date = row.at("date").get<std::string>();
        require(date >= "2024-07-01" && date <= "2026-10-30" && allowed.insert(date).second,
                "invalid or duplicated date in selection");
    }
    require(allowed.size() == 60 && universe.size() == allowed.size(), "the 60-day trading universe is incomplete");
    std::vector<std::string> run;
    for (int i = 7; i < argc; ++i) run.emplace_back(argv[i]);
    if (run.empty()) run.assign(allowed.begin(), allowed.end());
    for (const auto& date : run)
        require(allowed.erase(date) && universe.contains(date), "date outside the authorized feature selection");
    const auto worker_count = std::stoi(argv[5]);
    const auto width = std::stoi(argv[6]);
    require(worker_count >= 1 && worker_count <= 12 && width >= 1 && width <= 160, "invalid feature resource request");
    auto workers = checked(arrow::internal::ThreadPool::Make(worker_count));
    const auto fetch = ds::doris_source(argv[3], 2, {}, ds::DorisTransport::text_fast);
    const auto target = fs::path(argv[4]);
    fs::create_directories(target);
    for (const auto& date : run) {
        if (fs::is_regular_file(target / (date + ".json"))) {
            const auto receipt = read_json(target / (date + ".json"));
            require(receipt.at("date") == date && fs::is_regular_file(target / (date + ".tsv")) &&
                    receipt.at("stocks") == universe.at(date).at("codes").size() &&
                    receipt.at("feature_sha256") == result_sha256(target / (date + ".tsv")),
                    "invalid daily resume receipt");
            continue;
        }
        run_day(date, universe.at(date), fetch, *workers, width, target);
    }
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
