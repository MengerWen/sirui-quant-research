#include "ofi_l1.hpp"
#include "ofi_snapshot_parquet.hpp"
#include <algorithm>
#include <array>
#include <arrow/api.h>
#include <arrow/compute/api.h>
#include <arrow/compute/initialize.h>
#include <arrow/io/api.h>
#include <charconv>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <iostream>
#include <iterator>
#include <limits>
#include <memory>
#include <parquet/arrow/reader.h>
#include <parquet/arrow/writer.h>
#include <string>
#include <vector>

namespace fs = std::filesystem;
namespace {
using I = std::int64_t;
using Ptr = std::shared_ptr<arrow::Array>;
constexpr I second = 1'000'000'000, day_ns = 86400 * second;
constexpr char usage[] =
    "factor_lab_ofi CODE DELTA_SECONDS WINDOW_SECONDS OUTPUT.parquet "
    "[--price-scale N] [--session AM_FROM AM_TO PM_FROM PM_TO] "
    "[--horizon SECONDS ...] [--label-base-shift] INPUT.parquet [INPUT.parquet ...]";

template <class T> T take(arrow::Result<T> value) {
    if (!value.ok())
        throw std::runtime_error(value.status().ToString());
    return std::move(value).ValueUnsafe();
}
std::string utf8_path(const fs::path &path) {
    auto bytes = path.u8string();
    return {bytes.begin(), bytes.end()};
}
void check(const arrow::Status &s) {
    if (!s.ok())
        throw std::runtime_error(s.ToString());
}
I number(const std::string &text) {
    I n = 0;
    auto [pos, error] = std::from_chars(text.data(), text.data() + text.size(), n);
    if (error != std::errc{} || pos != text.data() + text.size())
        throw std::invalid_argument("invalid integer: " + text);
    return n;
}
int minute(const std::string &text) {
    if (text.size() != 5 || text[2] != ':')
        throw std::invalid_argument("session clocks require HH:MM");
    auto h = number(text.substr(0, 2)), m = number(text.substr(3));
    if (h < 0 || h >= 24 || m < 0 || m >= 60)
        throw std::invalid_argument("invalid session clock");
    return static_cast<int>(60 * h + m);
}
struct Settings {
    std::string code;
    I delta, window, scale = 10000;
    fs::path output;
    std::array<int, 4> session{570, 690, 780, 897};
    std::vector<std::string> inputs;
    std::vector<I> horizons;
    bool label_base_shift = false;
};
Settings parse(int argc, char **argv) {
    if (argc < 6)
        throw std::invalid_argument(usage);
    Settings s{argv[1], number(argv[2]), number(argv[3]), 10000, fs::u8path(argv[4]), {570, 690, 780, 897}, {}, {}};
    if (s.code.empty() || s.delta <= 0 || s.delta > INT64_MAX / second || s.window > INT64_MAX / second ||
        s.window < INT64_MIN / second)
        throw std::invalid_argument("invalid OFI grid");
    for (int i = 5; i < argc; ++i) {
        const std::string value = argv[i];
        if (value == "--price-scale" && i + 1 < argc)
            s.scale = number(argv[++i]);
        else if (value == "--session" && i + 4 < argc)
            for (auto &clock : s.session)
                clock = minute(argv[++i]);
        else if (value == "--horizon" && i + 1 < argc) {
            const auto horizon = number(argv[++i]);
            if (horizon > INT64_MAX / second || horizon < INT64_MIN / second)
                throw std::invalid_argument("label horizon exceeds the timestamp range");
            if (std::find(s.horizons.begin(), s.horizons.end(), horizon) == s.horizons.end())
                s.horizons.push_back(horizon);
        } else if (value == "--label-base-shift")
            s.label_base_shift = true;
        else if (value.rfind("--", 0) == 0)
            throw std::invalid_argument(usage);
        else
            s.inputs.push_back(value);
    }
    if (s.scale <= 0 || s.inputs.empty())
        throw std::invalid_argument(usage);
    return s;
}

using Row = factor_lab::SnapshotRow;
Ptr cast(const Ptr &array, const std::shared_ptr<arrow::DataType> &type) {
    if (array->type()->Equals(*type))
        return array;
    return take(arrow::compute::Cast(array, type, arrow::compute::CastOptions::Unsafe())).make_array();
}

void read_stock(const std::string &path, const std::string &security, I scale,
                const std::array<int, 4>& session, std::vector<Row> &rows,
                std::shared_ptr<arrow::TimestampType> &clock) {
    auto input = take(arrow::io::ReadableFile::Open(path));
    auto reader = take(parquet::arrow::OpenFile(input, arrow::default_memory_pool()));
    reader->set_use_threads(true);
    std::shared_ptr<arrow::Schema> schema;
    check(reader->GetSchema(&schema));
    std::vector<int> leaves;
    for (const auto name : {"code", "dt", "phase", "b1", "b1_v", "a1", "a1_v"}) {
        const int leaf = reader->parquet_reader()->metadata()->schema()->ColumnIndex(name);
        if (leaf < 0 || schema->GetFieldIndex(name) < 0)
            throw std::invalid_argument(std::string("missing snapshot field: ") + name);
        leaves.push_back(leaf);
    }
    auto table = take(take(reader->ReadTable(leaves))->CombineChunks());
    const auto time_type = table->schema()->GetFieldByName("dt")->type();
    if (time_type->id() != arrow::Type::TIMESTAMP)
        throw std::invalid_argument("snapshot dt requires a Parquet timestamp");
    auto time = std::static_pointer_cast<arrow::TimestampType>(time_type);
    if (clock && !clock->Equals(*time))
        throw std::invalid_argument("snapshot files must share their timestamp unit and timezone");
    clock = time;
    if (!table->num_rows())
        return;
    auto column = [&](const char *name) { return table->GetColumnByName(name)->chunk(0); };
    auto strings = [&](const char *name) {
        return std::static_pointer_cast<arrow::StringArray>(cast(column(name), arrow::utf8()));
    };
    auto doubles = [&](const char *name) {
        return std::static_pointer_cast<arrow::DoubleArray>(cast(column(name), arrow::float64()));
    };
    auto codes = strings("code"), phase = strings("phase");
    auto ticks = std::static_pointer_cast<arrow::TimestampArray>(column("dt"));
    auto ts = std::static_pointer_cast<arrow::TimestampArray>(
        take(arrow::compute::Cast(ticks, arrow::timestamp(arrow::TimeUnit::NANO, clock->timezone())))
            .make_array());
    auto local = ts;
    if (!clock->timezone().empty())
        local = std::static_pointer_cast<arrow::TimestampArray>(
            take(arrow::compute::CallFunction("local_timestamp", {ts})).make_array());
    const auto bid = doubles("b1"), bq = doubles("b1_v"), ask = doubles("a1"), aq = doubles("a1_v");
    for (I i = 0; i < table->num_rows(); ++i) {
        if (codes->IsNull(i) || phase->IsNull(i) || ts->IsNull(i) || phase->GetView(i) != "cont")
            continue;
        std::string code(codes->GetView(i));
        if (code.size() < 6)
            code.insert(0, 6 - code.size(), '0');
        if (code != security)
            continue;
        I date = local->Value(i) / day_ns, within = local->Value(i) % day_ns;
        if (within < 0) {
            --date;
            within += day_ns;
        }
        const auto m = within / (60 * second);
        if (!((m >= session[0] && m <= session[1]) || (m >= session[2] && m < session[3])))
            continue;
        if (bid->IsNull(i) || ask->IsNull(i) || bq->IsNull(i) || aq->IsNull(i))
            continue;
        const double b = bid->Value(i), a = ask->Value(i), bv = bq->Value(i), av = aq->Value(i);
        if (!(b > 0 && a > 0 && bv > 0 && av > 0))
            continue;
        const double mid = (b + a) / 2. / scale, micro = (a * bv + b * av) / (bv + av) / scale;
        if (mid > 0 && micro > 0)
            rows.push_back(
                {ts->Value(i), ticks->Value(i), static_cast<std::int32_t>(date), b, bv, a, av, mid, micro});
    }
}

void compute_ofi(const Settings &s, std::vector<Row> &rows) {
    for (std::size_t start = 0; start < rows.size();) {
        auto stop = start + 1;
        while (stop < rows.size() && rows[stop].day == rows[start].day)
            ++stop;
        const auto count = stop - start;
        std::vector<I> ts(count), segment(count);
        std::vector<double> b(count), bv(count), a(count), av(count), steps(count), factor(count);
        for (std::size_t i = 0; i < count; ++i) {
            const auto &row = rows[start + i];
            ts[i] = row.ns;
            b[i] = row.bid;
            bv[i] = row.bq;
            a[i] = row.ask;
            av[i] = row.aq;
        }
        if (factor_lab_ofi_l1(static_cast<I>(count), ts.data(), b.data(), bv.data(), a.data(), av.data(),
                              s.window * second, segment.data(), steps.data(), factor.data()))
            throw std::invalid_argument("invalid OFI snapshot clock");
        for (std::size_t i = 0; i < count; ++i) {
            rows[start + i].segment = segment[i];
            rows[start + i].factor = factor[i];
        }
        start = stop;
    }
}

const Row *price_at(const std::vector<Row> &rows, I timestamp, I offset) {
    if ((offset > 0 && timestamp > INT64_MAX - offset) || (offset < 0 && timestamp < INT64_MIN - offset))
        throw std::overflow_error("label lookup timestamp overflows");
    const auto wanted = timestamp + offset;
    const auto stop = std::upper_bound(rows.begin(), rows.end(), wanted,
                                      [](I ns, const Row &row) { return ns < row.ns; });
    // As in the reference, the price lookup retains the last row at each timestamp.
    if (stop == rows.begin() || std::prev(stop)->ns != wanted)
        return nullptr;
    return &*std::prev(stop);
}

void append_return(arrow::DoubleBuilder &column, double base, double target) {
    const auto value = base > 0. && target > 0. ? std::log(target / base) : std::numeric_limits<double>::quiet_NaN();
    check(std::isnan(value) ? column.AppendNull() : column.Append(value));
}

struct ReturnColumns {
    explicit ReturnColumns(I seconds) : horizon(seconds) {}
    I horizon;
    arrow::DoubleBuilder mid, micro;
};

std::shared_ptr<arrow::Table> panel(const Settings &s, const std::shared_ptr<arrow::TimestampType> &clock,
                                    std::vector<Row> &rows) {
    std::stable_sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) { return a.ns < b.ns; });
    compute_ofi(s, rows);
    arrow::StringBuilder dates, codes, names;
    arrow::TimestampBuilder times(clock, arrow::default_memory_pool());
    arrow::Int64Builder segments, deltas, windows;
    arrow::DoubleBuilder raw, mid, micro;
    std::vector<std::unique_ptr<ReturnColumns>> labels;
    for (auto horizon : s.horizons)
        labels.push_back(std::make_unique<ReturnColumns>(horizon));
    auto last_day = rows.front().day;
    auto date = arrow::Date32Scalar(last_day).ToString();
    for (const auto &row : rows) {
        if (row.ticks % (s.delta * second))
            continue;
        if (row.day != last_day) {
            last_day = row.day;
            date = arrow::Date32Scalar(last_day).ToString();
        }
        check(dates.Append(date));
        check(times.Append(row.ticks));
        check(codes.Append(s.code));
        check(segments.Append(row.segment));
        check(names.Append("OFI_L1"));
        check(deltas.Append(s.delta));
        check(windows.Append(s.window));
        check(std::isnan(row.factor) ? raw.AppendNull() : raw.Append(row.factor));
        check(mid.Append(row.mid));
        check(micro.Append(row.micro));
        if (labels.empty())
            continue;
        const auto *base = s.label_base_shift ? price_at(rows, row.ns, s.delta * second) : &row;
        for (auto &label : labels) {
            const auto *target = base ? price_at(rows, base->ns, label->horizon * second) : nullptr;
            if (target && base->segment == target->segment) {
                append_return(label->mid, base->mid, target->mid);
                append_return(label->micro, base->micro, target->micro);
            } else {
                check(label->mid.AppendNull());
                check(label->micro.AppendNull());
            }
        }
    }
    std::vector<std::shared_ptr<arrow::Field>> fields{
        arrow::field("date", arrow::utf8()), arrow::field("dt", clock),
        arrow::field("code", arrow::utf8()), arrow::field("segment_id", arrow::int64()),
        arrow::field("factor_name", arrow::utf8()), arrow::field("delta_s", arrow::int64()),
        arrow::field("W_s", arrow::int64()), arrow::field("raw_factor", arrow::float64()),
        arrow::field("mid_price", arrow::float64()), arrow::field("micro_price", arrow::float64())};
    std::vector<Ptr> columns{take(dates.Finish()), take(times.Finish()), take(codes.Finish()),
        take(segments.Finish()), take(names.Finish()), take(deltas.Finish()), take(windows.Finish()),
        take(raw.Finish()), take(mid.Finish()), take(micro.Finish())};
    for (auto &label : labels) {
        const auto suffix = std::to_string(label->horizon);
        fields.push_back(arrow::field("ret_mid_" + suffix, arrow::float64()));
        fields.push_back(arrow::field("ret_micro_" + suffix, arrow::float64()));
        columns.push_back(take(label->mid.Finish()));
        columns.push_back(take(label->micro.Finish()));
    }
    return arrow::Table::Make(arrow::schema(std::move(fields)), std::move(columns));
}

void publish(const fs::path &target, const arrow::Table &table) {
    const auto staging =
        target.parent_path() /
        (".factor-lab-ofi-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    if (!fs::create_directory(staging))
        throw std::runtime_error("cannot reserve OFI staging directory");
    const auto file = staging / "panel.parquet";
    try {
        auto stream = take(arrow::io::FileOutputStream::Open(utf8_path(file)));
        auto properties = parquet::ArrowWriterProperties::Builder().store_schema()->build();
        check(parquet::arrow::WriteTable(table, arrow::default_memory_pool(), stream, 65536,
                                         parquet::default_writer_properties(), properties));
        check(stream->Close());
        auto input = take(arrow::io::ReadableFile::Open(utf8_path(file)));
        auto reader = take(parquet::arrow::OpenFile(input, arrow::default_memory_pool()));
        if (!take(reader->ReadTable())->Equals(table))
            throw std::runtime_error("OFI staged Parquet differs from the calculated panel");
        check(input->Close());
        fs::create_hard_link(file, target);
    } catch (...) {
        std::error_code ignored;
        fs::remove(file, ignored);
        fs::remove(staging, ignored);
        throw;
    }
    fs::remove(file);
    fs::remove(staging);
}
} // namespace

namespace factor_lab {
std::size_t add_snapshot(StockSnapshots& stock, const fs::path& input, I price_scale,
                         const std::array<int, 4>& session) {
    const auto before = stock.rows.size();
    read_stock(utf8_path(input), stock.code, price_scale, session, stock.rows, stock.clock);
    return stock.rows.size() - before;
}

std::shared_ptr<arrow::Table> build_ofi_panel(const StockSnapshots& stock, I delta, I window,
    const std::vector<I>& horizons, bool shift_base) {
    if (stock.rows.empty() || !stock.clock || delta <= 0 || delta > INT64_MAX / second ||
        window < 0 || window > INT64_MAX / second)
        throw std::invalid_argument("invalid stock snapshot input or OFI grid");
    for (const auto horizon : horizons)
        if (horizon > INT64_MAX / second || horizon < INT64_MIN / second)
            throw std::invalid_argument("label horizon exceeds the timestamp range");
    auto rows = stock.rows;
    Settings s{stock.code, delta, window};
    s.horizons = horizons;
    s.label_base_shift = shift_base;
    return panel(s, stock.clock, rows);
}
} // namespace factor_lab

#ifndef SIRUI_OFI_LIBRARY_ONLY
int run(int argc, char **argv) {
    try {
        if (argc == 2 && std::string(argv[1]) == "--help") {
            std::cout << usage << '\n';
            return 0;
        }
        const auto s = parse(argc, argv);
        check(arrow::compute::Initialize());
        std::vector<Row> rows;
        std::shared_ptr<arrow::TimestampType> clock;
        for (const auto &input : s.inputs)
            read_stock(input, s.code, s.scale, s.session, rows, clock);
        if (rows.empty())
            throw std::invalid_argument("no usable continuous snapshot rows for " + s.code);
        publish(s.output, *panel(s, clock, rows));
        return 0;
    } catch (const std::exception &e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
#ifdef _WIN32
int wmain(int argc, wchar_t **argv) {
    std::vector<std::string> text;
    for (int i = 0; i < argc; ++i)
        text.push_back(utf8_path(fs::path(argv[i])));
    std::vector<char *> args;
    for (auto &arg : text)
        args.push_back(arg.data());
    return run(argc, args.data());
}
#else
int main(int argc, char **argv) {
    return run(argc, argv);
}
#endif
#endif
