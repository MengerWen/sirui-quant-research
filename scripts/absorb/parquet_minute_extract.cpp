// Fast streaming C++20 Arrow/Parquet extractor for rq1m-full SZSE 1-minute bars.
// Reads length-prefixed Parquet buckets on stdin, validates exact 240-bar clock grid
// and ordinary SZSE codes, and emits contiguous float64 arrays on stdout.
#include <arrow/api.h>
#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>

#include <array>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <limits>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

inline void check(bool ok, const char* msg) {
    if (!ok) throw std::runtime_error(msg);
}

template <class T>
T unwrap(arrow::Result<T> r) {
    if (!r.ok()) throw std::runtime_error(r.status().ToString());
    return std::move(r).ValueOrDie();
}

int64_t midnight_ns(const std::string& day) {
    check(day.size() == 10 && day[4] == '-' && day[7] == '-', "invalid day string");
    using namespace std::chrono;
    const year_month_day ymd{
        year{std::stoi(day.substr(0, 4))},
        month{static_cast<unsigned>(std::stoi(day.substr(5, 2)))},
        std::chrono::day{static_cast<unsigned>(std::stoi(day.substr(8, 2)))}
    };
    check(ymd.ok(), "invalid calendar day");
    return duration_cast<nanoseconds>(sys_days{ymd}.time_since_epoch()).count();
}

bool is_ordinary_xshe(const std::string& code) {
    if (code.size() != 11) return false;
    if (code.compare(6, 5, ".XSHE") != 0) return false;
    if (code[0] != '0' && code[0] != '3') return false;
    for (int i = 0; i < 6; ++i) {
        if (code[i] < '0' || code[i] > '9') return false;
    }
    return true;
}

std::array<int64_t, 240> build_clock_offsets_ns() {
    std::array<int64_t, 240> out{};
    int idx = 0;
    for (int m = 571; m <= 690; ++m) out[idx++] = static_cast<int64_t>(m) * 60000000000LL;
    for (int m = 781; m <= 900; ++m) out[idx++] = static_cast<int64_t>(m) * 60000000000LL;
    return out;
}

void read_exact(void* dst, size_t n) {
    check(static_cast<bool>(std::cin.read(static_cast<char*>(dst), static_cast<std::streamsize>(n))),
          "unexpected EOF on stdin");
}

void write_exact(const void* src, size_t n) {
    check(static_cast<bool>(std::cout.write(static_cast<const char*>(src), static_cast<std::streamsize>(n))),
          "failed writing stdout");
}

double extract_numeric(const std::shared_ptr<arrow::Array>& arr, int64_t row) {
    if (arr->IsNull(row)) return std::numeric_limits<double>::quiet_NaN();
    switch (arr->type_id()) {
        case arrow::Type::DOUBLE:
            return std::static_pointer_cast<arrow::DoubleArray>(arr)->Value(row);
        case arrow::Type::FLOAT:
            return static_cast<double>(std::static_pointer_cast<arrow::FloatArray>(arr)->Value(row));
        case arrow::Type::INT64:
            return static_cast<double>(std::static_pointer_cast<arrow::Int64Array>(arr)->Value(row));
        case arrow::Type::INT32:
            return static_cast<double>(std::static_pointer_cast<arrow::Int32Array>(arr)->Value(row));
        default:
            throw std::runtime_error("unsupported numeric column type");
    }
}

void self_test() {
    check(is_ordinary_xshe("000001.XSHE"), "000001.XSHE must pass");
    check(is_ordinary_xshe("300750.XSHE"), "300750.XSHE must pass");
    check(!is_ordinary_xshe("200002.XSHE"), "B-share must fail");
    check(!is_ordinary_xshe("600519.XSHG"), "SSE must fail");
    auto offsets = build_clock_offsets_ns();
    check(offsets[0] == 571LL * 60000000000LL, "09:31 offset");
    check(offsets[119] == 690LL * 60000000000LL, "11:30 offset");
    check(offsets[120] == 781LL * 60000000000LL, "13:01 offset");
    check(offsets[236] == 897LL * 60000000000LL, "14:57 offset");
    check(offsets[239] == 900LL * 60000000000LL, "15:00 offset");
    check(midnight_ns("2024-07-01") > 0, "midnight_ns");
    std::cout << "SELF_TEST_OK\n";
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 2 && std::string(argv[1]) == "--test") {
            self_test();
            return 0;
        }
        std::ios::sync_with_stdio(false);
        std::cin.tie(nullptr);
        const auto offsets = build_clock_offsets_ns();
        const std::vector<std::string> col_names = {
            "rq_code", "timestamp", "open", "high", "low", "close", "volume", "total_turnover"
        };

        while (true) {
            uint32_t n_buckets = 0;
            if (!std::cin.read(reinterpret_cast<char*>(&n_buckets), sizeof(n_buckets))) {
                break;  // Clean EOF
            }
            if (n_buckets == 0) break;  // Explicit stop sentinel

            char day_buf[10];
            read_exact(day_buf, 10);
            std::string day(day_buf, 10);
            const int64_t base_ns = midnight_ns(day);

            std::vector<std::string> codes;
            std::array<std::vector<double>, 6> fields;
            std::set<std::string> seen;

            for (uint32_t b = 0; b < n_buckets; ++b) {
                uint32_t byte_len = 0;
                read_exact(&byte_len, sizeof(byte_len));
                check(byte_len > 0 && byte_len <= 64U * 1024U * 1024U, "invalid parquet byte_len");
                std::string raw(byte_len, '\0');
                read_exact(raw.data(), byte_len);

                auto buffer = arrow::Buffer::FromString(std::move(raw));
                auto reader = unwrap(parquet::arrow::OpenFile(
                    std::make_shared<arrow::io::BufferReader>(buffer),
                    arrow::default_memory_pool()));
                std::shared_ptr<arrow::Schema> schema;
                check(reader->GetSchema(&schema).ok(), "failed to read parquet schema");
                std::vector<int> col_idx;
                col_idx.reserve(col_names.size());
                for (const auto& name : col_names) {
                    int idx = schema->GetFieldIndex(name);
                    check(idx >= 0, "missing required parquet column");
                    col_idx.push_back(idx);
                }
                auto tbl = unwrap(reader->ReadTable(col_idx));
                tbl = unwrap(tbl->CombineChunks());
                const int64_t nrows = tbl->num_rows();
                check(nrows % 240 == 0, "parquet rows not multiple of 240");
                if (nrows == 0) continue;

                auto code_arr = std::static_pointer_cast<arrow::StringArray>(tbl->column(0)->chunk(0));
                auto ts_chunk = tbl->column(1)->chunk(0);
                check(ts_chunk->type_id() == arrow::Type::TIMESTAMP, "timestamp column not TIMESTAMP");
                auto ts_arr = std::static_pointer_cast<arrow::TimestampArray>(ts_chunk);
                auto ts_type = std::static_pointer_cast<arrow::TimestampType>(ts_chunk->type());
                int64_t ts_scale = 1;
                switch (ts_type->unit()) {
                    case arrow::TimeUnit::NANO: ts_scale = 1; break;
                    case arrow::TimeUnit::MICRO: ts_scale = 1000LL; break;
                    case arrow::TimeUnit::MILLI: ts_scale = 1000000LL; break;
                    case arrow::TimeUnit::SECOND: ts_scale = 1000000000LL; break;
                }

                std::array<std::shared_ptr<arrow::Array>, 6> num_arrs;
                for (int k = 0; k < 6; ++k) {
                    num_arrs[k] = tbl->column(k + 2)->chunk(0);
                }

                const int64_t n_blk = nrows / 240;
                const size_t old_n = codes.size();
                codes.reserve(old_n + static_cast<size_t>(n_blk));
                for (int k = 0; k < 6; ++k) {
                    fields[k].resize((old_n + static_cast<size_t>(n_blk)) * 240);
                }

                for (int64_t s = 0; s < n_blk; ++s) {
                    const int64_t row0 = s * 240;
                    check(!code_arr->IsNull(row0), "null rq_code");
                    std::string code = code_arr->GetString(row0);
                    check(is_ordinary_xshe(code), "non-ordinary XSHE code in parquet");
                    check(seen.insert(code).second, "duplicate rq_code within day");
                    const size_t dst_off = (old_n + static_cast<size_t>(s)) * 240;
                    for (int m = 0; m < 240; ++m) {
                        const int64_t r = row0 + m;
                        check(!code_arr->IsNull(r) && code_arr->GetView(r) == code, "broken stock block order");
                        check(!ts_arr->IsNull(r), "null timestamp");
                        const int64_t ts_ns = ts_arr->Value(r) * ts_scale;
                        check(ts_ns == base_ns + offsets[m], "minute grid timestamp mismatch");
                        for (int k = 0; k < 6; ++k) {
                            fields[k][dst_off + static_cast<size_t>(m)] = extract_numeric(num_arrs[k], r);
                        }
                    }
                    codes.push_back(std::move(code));
                }
            }

            const uint32_t n_stocks = static_cast<uint32_t>(codes.size());
            write_exact(&n_stocks, sizeof(n_stocks));
            for (const auto& c : codes) {
                write_exact(c.data(), 11);
            }
            const size_t elem_count = static_cast<size_t>(n_stocks) * 240;
            for (int k = 0; k < 6; ++k) {
                if (elem_count > 0) {
                    write_exact(fields[k].data(), elem_count * sizeof(double));
                }
            }
            std::cout.flush();
        }
        return 0;
    } catch (const std::exception& ex) {
        std::cerr << "EXTRACTOR_ERROR: " << ex.what() << "\n";
        return 2;
    }
}
