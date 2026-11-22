#include "ofi_l1.hpp"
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
#include <limits>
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
    "[--price-scale N] [--session AM_FROM AM_TO PM_FROM PM_TO] INPUT.parquet [INPUT.parquet ...]";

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
};
Settings parse(int argc, char **argv) {
    if (argc < 6)
        throw std::invalid_argument(usage);
    Settings s{argv[1], number(argv[2]), number(argv[3]), 10000, fs::u8path(argv[4]), {570, 690, 780, 897}, {}};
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
        else if (value.rfind("--", 0) == 0)
            throw std::invalid_argument(usage);
        else
            s.inputs.push_back(value);
    }
    if (s.scale <= 0 || s.inputs.empty())
        throw std::invalid_argument(usage);
    return s;
}

struct Row {
    I ns, ticks;
    std::int32_t day;
    double bid, bq, ask, aq, mid, micro;
};
Ptr cast(const Ptr &array, const std::shared_ptr<arrow::DataType> &type) {
    if (array->type()->Equals(*type))
        return array;
    return take(arrow::compute::Cast(array, type, arrow::compute::CastOptions::Unsafe())).make_array();
}

void read_stock(const std::string &path, const Settings &s, std::vector<Row> &rows,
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
        if (code != s.code)
            continue;
        I date = local->Value(i) / day_ns, within = local->Value(i) % day_ns;
        if (within < 0) {
            --date;
            within += day_ns;
        }
        const auto m = within / (60 * second);
        if (!((m >= s.session[0] && m <= s.session[1]) || (m >= s.session[2] && m < s.session[3])))
            continue;
        if (bid->IsNull(i) || ask->IsNull(i) || bq->IsNull(i) || aq->IsNull(i))
            continue;
        const double b = bid->Value(i), a = ask->Value(i), bv = bq->Value(i), av = aq->Value(i);
        if (!(b > 0 && a > 0 && bv > 0 && av > 0))
            continue;
        const double mid = (b + a) / 2. / s.scale, micro = (a * bv + b * av) / (bv + av) / s.scale;
        if (mid > 0 && micro > 0)
            rows.push_back(
                {ts->Value(i), ticks->Value(i), static_cast<std::int32_t>(date), b, bv, a, av, mid, micro});
    }
}

std::shared_ptr<arrow::Table> panel(const Settings &s, const std::shared_ptr<arrow::TimestampType> &clock,
                                    std::vector<Row> &rows) {
    std::stable_sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) { return a.ns < b.ns; });
    arrow::StringBuilder dates, codes, names;
    arrow::TimestampBuilder times(clock, arrow::default_memory_pool());
    arrow::Int64Builder segments, deltas, windows;
    arrow::DoubleBuilder raw, mid, micro;
    for (std::size_t start = 0; start < rows.size();) {
        auto stop = start + 1;
        while (stop < rows.size() && rows[stop].day == rows[start].day)
            ++stop;
        const auto count = stop - start;
        std::vector<I> ts(count), segment(count);
        std::vector<double> b(count), bv(count), a(count), av(count), steps(count), factor(count);
        for (std::size_t i = 0; i < count; ++i) {
            const auto &v = rows[start + i];
            ts[i] = v.ns;
            b[i] = v.bid;
            bv[i] = v.bq;
            a[i] = v.ask;
            av[i] = v.aq;
        }
        if (factor_lab_ofi_l1(static_cast<I>(count), ts.data(), b.data(), bv.data(), a.data(), av.data(),
                              s.window * second, segment.data(), steps.data(), factor.data()))
            throw std::invalid_argument("invalid OFI snapshot clock");
        const auto date = arrow::Date32Scalar(rows[start].day).ToString();
        for (std::size_t i = 0; i < count; ++i) {
            const auto &v = rows[start + i];
            if (v.ticks % (s.delta * second))
                continue;
            check(dates.Append(date));
            check(times.Append(v.ticks));
            check(codes.Append(s.code));
            check(segments.Append(segment[i]));
            check(names.Append("OFI_L1"));
            check(deltas.Append(s.delta));
            check(windows.Append(s.window));
            check(std::isnan(factor[i]) ? raw.AppendNull() : raw.Append(factor[i]));
            check(mid.Append(v.mid));
            check(micro.Append(v.micro));
        }
        start = stop;
    }
    return arrow::Table::Make(
        arrow::schema({arrow::field("date", arrow::utf8()), arrow::field("dt", clock),
                       arrow::field("code", arrow::utf8()), arrow::field("segment_id", arrow::int64()),
                       arrow::field("factor_name", arrow::utf8()), arrow::field("delta_s", arrow::int64()),
                       arrow::field("W_s", arrow::int64()), arrow::field("raw_factor", arrow::float64()),
                       arrow::field("mid_price", arrow::float64()),
                       arrow::field("micro_price", arrow::float64())}),
        {take(dates.Finish()), take(times.Finish()), take(codes.Finish()), take(segments.Finish()),
         take(names.Finish()), take(deltas.Finish()), take(windows.Finish()), take(raw.Finish()),
         take(mid.Finish()), take(micro.Finish())});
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
            read_stock(input, s, rows, clock);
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
