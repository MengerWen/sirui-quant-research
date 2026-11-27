#include "internal.hpp"
#include "mock_s3.hpp"
#include "multicutoff.hpp"

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>
#include <parquet/arrow/writer.h>

#include <bit>
#include <chrono>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <thread>

namespace pub = sirui::publication;
namespace fs = std::filesystem;
using pub::Json;
using pub::detail::path_utf8;
using pub::detail::require;

namespace {
constexpr auto date = "2026-11-27";
const auto identity = pub::hash_bytes("multicutoff test identity").sha256;

void checked(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}
template<class T>
T checked(arrow::Result<T> result) {
    checked(result.status());
    return std::move(result).ValueUnsafe();
}
template<class Action>
void rejects(Action action, std::string_view expected) {
    try {
        action();
    } catch (const std::exception& error) {
        if (std::string_view(error.what()).find(expected) != std::string_view::npos) return;
        throw std::runtime_error("unexpected error: " + std::string(error.what()));
    }
    throw std::runtime_error("expected error: " + std::string(expected));
}

pub::S3Options options(const test::MockS3& mock, bool multipart = false) {
    pub::S3Options config;
    config.endpoint = mock.endpoint();
    config.bucket = "a2mock";
    config.access_key = test::access_key;
    config.secret_key = test::secret_key;
    config.session_token = test::session_token;
    config.single_put_max_bytes = (multipart ? 1 : 16) * 1024 * 1024;
    config.part_bytes = 5 * 1024 * 1024;
    return config;
}

std::string stock_code(int row) {
    return std::to_string(100000 + row);
}
std::uint64_t factor_bits(int cutoff, int col, int row, bool dense) {
    switch (row) {
    case 1: return 0x7ff8000000000001ull;
    case 2: return 0xfff8000000000002ull;
    case 3: return 0x8000000000000000ull;
    case 4: return 0;
    case 5: return 1;
    case 6: return 0x7fefffffffffffffull;
    default: break;
    }
    if (!dense) return std::bit_cast<std::uint64_t>(static_cast<double>(cutoff * 100 + col + row / 32));
    // SplitMix64 finalizer over distinct inputs, followed by a finite exponent.
    auto bits = static_cast<std::uint64_t>(cutoff * 10000000 + col * 10000 + row);
    bits = (bits ^ (bits >> 30)) * 0xbf58476d1ce4e5b9ull;
    bits = (bits ^ (bits >> 27)) * 0x94d049bb133111ebull;
    return ((bits ^ (bits >> 31)) & 0x800fffffffffffffull) | 0x3ff0000000000000ull;
}

enum class Fault { none, reversed_columns, infinity, duplicate_code, wrong_date, float_factor };
void write_panel(const fs::path& path, const std::vector<std::string>& columns, int cutoff, int rows,
                 bool dense, Fault fault = Fault::none) {
    arrow::FieldVector fields{arrow::field("date", arrow::utf8()), arrow::field("code", arrow::utf8())};
    std::vector<std::shared_ptr<arrow::Array>> data;
    arrow::StringBuilder dates, codes;
    for (int row = 0; row < rows; ++row) {
        checked(dates.Append(fault == Fault::wrong_date ? "2026-11-26" : date));
        checked(codes.Append(stock_code(fault == Fault::duplicate_code ? 0 : row)));
    }
    data.push_back(checked(dates.Finish()));
    data.push_back(checked(codes.Finish()));
    parquet::WriterProperties::Builder props;
    props.compression(parquet::Compression::SNAPPY)->disable_statistics();
    for (int col = 0; col < static_cast<int>(columns.size()); ++col) {
        const auto& name = fault == Fault::reversed_columns ? columns[columns.size() - 1 - col] : columns[col];
        props.disable_dictionary(name);
        if (fault == Fault::float_factor) {
            arrow::FloatBuilder values;
            checked(values.AppendValues(std::vector<float>(rows, 1.0f)));
            data.push_back(checked(values.Finish()));
        } else {
            arrow::DoubleBuilder values;
            for (int row = 0; row < rows; ++row) {
                if (row == 0) checked(values.AppendNull());
                else if (fault == Fault::infinity) checked(values.Append(std::numeric_limits<double>::infinity()));
                else checked(values.Append(std::bit_cast<double>(factor_bits(cutoff, col, row, dense))));
            }
            data.push_back(checked(values.Finish()));
        }
        fields.push_back(arrow::field(name, data.back()->type()));
    }
    const auto table = arrow::Table::Make(arrow::schema(std::move(fields)), std::move(data));
    const auto output = checked(arrow::io::FileOutputStream::Open(path_utf8(path)));
    checked(parquet::arrow::WriteTable(*table, arrow::default_memory_pool(), output, rows, props.build()));
    checked(output->Close());
}

struct Fixture {
    std::vector<std::string> columns;
    std::vector<pub::CutoffPanel> cutoffs;
    int base_rows;
    bool variable_rows;
    bool dense;

    int rows(int cutoff) const { return base_rows + (variable_rows ? cutoff % 3 : 0); }

    Fixture(const fs::path& root, int count, int rows, int factors, bool variable, bool high_entropy)
        : base_rows(rows), variable_rows(variable), dense(high_entropy) {
        fs::create_directory(root);
        for (int col = 0; col < factors; ++col) columns.push_back("factor_" + std::to_string(col));
        for (int i = 0; i < count; ++i) {
            const auto path = root / ("input-" + std::to_string(i) + ".parquet");
            cutoffs.push_back({i, 1795743000000000000LL + 60000000000LL * i, path});
            write_panel(path, columns, i, this->rows(i), dense);
        }
    }
};

std::uint64_t compare_slice(const fs::path& path, const Fixture& input, int first, int end) {
    auto file = checked(arrow::io::ReadableFile::Open(path_utf8(path)));
    auto reader = checked(parquet::arrow::OpenFile(file, arrow::default_memory_pool()));
    require(reader->num_row_groups() == end - first, "slice has wrong number of row groups");
    std::uint64_t compared = 0;
    for (int i = first; i < end; ++i) {
        const auto table = checked(checked(reader->ReadRowGroup(i - first))->CombineChunks());
        require(table->num_rows() == input.rows(i), "slice row count differs");
        require(table->num_columns() == static_cast<int>(input.columns.size()) + 3, "slice column count differs");
        const auto& indices = static_cast<const arrow::Int64Array&>(*table->column(0)->chunk(0));
        const auto& times = static_cast<const arrow::Int64Array&>(*table->column(1)->chunk(0));
        const auto& codes = static_cast<const arrow::StringArray&>(*table->column(2)->chunk(0));
        for (int row = 0; row < table->num_rows(); ++row) {
            require(indices.Value(row) == i && times.Value(row) == input.cutoffs[i].cutoff_ts_ns &&
                    codes.GetView(row) == stock_code(row), "slice key differs");
        }
        for (int col = 3; col < table->num_columns(); ++col) {
            require(table->field(col)->name() == input.columns[col - 3], "slice factor column order differs");
            const auto& values = static_cast<const arrow::DoubleArray&>(*table->column(col)->chunk(0));
            for (int row = 0; row < table->num_rows(); ++row) {
                require(values.IsNull(row) == (row == 0), "slice null mask differs");
                if (row != 0) {
                    require(std::bit_cast<std::uint64_t>(values.Value(row)) ==
                            factor_bits(i, col - 3, row, input.dense), "nonzero ULP or changed NaN bits");
                    ++compared;
                }
            }
        }
    }
    return compared;
}

void set_env(const char* name, const char* value) {
#ifdef _WIN32
    require(_putenv_s(name, value) == 0, "cannot set mock CLI environment");
#else
    require(setenv(name, value, 1) == 0, "cannot set mock CLI environment");
#endif
}

Json cli(const fs::path& binary, const fs::path& scratch, const char* command, const Json& request) {
    const auto input = scratch / "request.json";
    const auto output = scratch / "response.json";
    pub::durable_bytes(input, pub::canonical_json(request));
    if (pub::detail::run_program(binary, input, output, {command}) != 0) {
        std::ifstream error(fs::path(output).concat(".stderr"), std::ios::binary);
        throw std::runtime_error(std::string(command) + ": " +
                                 std::string(std::istreambuf_iterator<char>(error), {}));
    }
    std::ifstream response(output, std::ios::binary);
    return Json::parse(response);
}

void check_cli(const fs::path& binary, const fs::path& scratch, const Fixture& input, const test::MockS3& mock) {
    for (const auto& pair : {std::pair{"AWS_ACCESS_KEY_ID", test::access_key},
                             std::pair{"AWS_SECRET_ACCESS_KEY", test::secret_key},
                             std::pair{"AWS_SESSION_TOKEN", test::session_token}})
        set_env(pair.first, pair.second);
    const auto endpoint = options(mock);
    Json request{{"store", {{"backend", "s3"}, {"endpoint", endpoint.endpoint}, {"bucket", endpoint.bucket}}},
                 {"key_prefix", "cli"}, {"date", date}, {"run_identity_sha256", identity},
                 {"scratch_root", path_utf8(scratch)}, {"columns", input.columns}};
    const auto& panel = input.cutoffs.front();
    request["cutoffs"] = Json::array({{{"cutoff_index", panel.cutoff_index}, {"cutoff_ts_ns", panel.cutoff_ts_ns},
                                      {"panel", path_utf8(panel.panel)}}});
    require(cli(binary, scratch, "recover-multicutoff-day", request).is_null(), "missing CLI day has a receipt");
    const auto accepted = cli(binary, scratch, "publish-multicutoff-day", request);
    require(cli(binary, scratch, "verify-multicutoff-day", request) == accepted &&
            cli(binary, scratch, "recover-multicutoff-day", request) == accepted, "CLI receipt differs after readback");
    const auto slice = scratch / "cli-slice.parquet";
    request.update(Json{{"first_cutoff", 0}, {"end_cutoff", 1}, {"destination", path_utf8(slice)}});
    require(cli(binary, scratch, "read-multicutoff-slice", request) == accepted, "CLI slice receipt differs");
    compare_slice(slice, input, 0, 1);
}

void failure_tests(pub::ObjectStore& objects, test::MockS3& mock, const Fixture& fixture, const fs::path& work) {
    pub::MulticutoffDayStore days(objects, {"faults", identity, work});
    const auto key = std::string("faults/multicutoff_days/") + date + "/";
    const auto first = fixture.cutoffs.front();
    require(!days.recover(date) && !days.verify_day(date), "empty day is visible");
    auto reversed = fixture.cutoffs;
    std::swap(reversed[0], reversed[1]);
    rejects([&] { days.publish(date, fixture.columns, reversed); }, "out of order");
    reversed = fixture.cutoffs;
    reversed[1].cutoff_ts_ns = reversed[0].cutoff_ts_ns;
    rejects([&] { days.publish(date, fixture.columns, reversed); }, "out of order");
    reversed[1].cutoff_ts_ns--;
    rejects([&] { days.publish(date, fixture.columns, reversed); }, "out of order");
    reversed = fixture.cutoffs;
    reversed[1].cutoff_index = reversed[0].cutoff_index;
    rejects([&] { days.publish(date, fixture.columns, reversed); }, "out of order");
    rejects([&] { days.publish("2026-02-30", fixture.columns, {first}); }, "date");
    rejects([&] { days.publish(date, fixture.columns, {}); }, "at least one cutoff");
    const auto bad = work / "bad-panel.parquet";
    for (const auto& [fault, error] : {std::pair{Fault::reversed_columns, "factor columns"},
         {Fault::infinity, "infinite factor"}, {Fault::duplicate_code, "duplicate multicutoff stock"},
         {Fault::wrong_date, "input date"}, {Fault::float_factor, "factor columns"}}) {
        write_panel(bad, fixture.columns, 0, fixture.rows(0), true, fault);
        rejects([&] { days.publish(date, fixture.columns, {{0, first.cutoff_ts_ns, bad}}); }, error);
    }
    require(!objects.head(key + "factors.parquet"), "invalid input left a payload");

    const std::vector<pub::CutoffPanel> panel{first};
    mock.corrupt_get_once("/a2mock/" + key + "factors.parquet");
    rejects([&] { days.publish(date, fixture.columns, panel); }, "GET SHA-256 differs");
    require(objects.head(key + "factors.parquet") && !days.recover(date), "orphan payload is not resumable by retry");
    mock.fail_put_once("/a2mock/" + key + "receipt.json");
    rejects([&] { days.publish(date, fixture.columns, panel); }, "S3 PUT failed (HTTP 503)");
    require(!days.recover(date) && !objects.head(key + "COMMIT.json"), "payload alone was committed");

    mock.fail_put_once("/a2mock/" + key + "COMMIT.json");
    rejects([&] { days.publish(date, fixture.columns, panel); }, "S3 PUT failed (HTTP 503)");
    const auto absent_slice = work / "uncommitted.parquet";
    require(!days.verify_day(date) && !days.read_slice(date, 0, 1, absent_slice) && !fs::exists(absent_slice),
            "prepared day is visible");
    mock.corrupt_get_once("/a2mock/" + key + "factors.parquet");
    rejects([&] { days.recover(date); }, "GET SHA-256 differs");
    require(!objects.head(key + "COMMIT.json"), "failed recovery committed damaged bytes");
    const auto recovered = days.recover(date);
    require(recovered && days.publish(date, fixture.columns, panel).sha256 == recovered->sha256 &&
            days.recover(date)->sha256 == recovered->sha256, "recovery or replay was not idempotent");
    auto changed = first;
    changed.cutoff_ts_ns += 1;
    rejects([&] { days.publish(date, fixture.columns, {changed}); }, "differs");

    pub::MulticutoffDayStore wrong(objects, {"faults", pub::hash_bytes("other identity").sha256, work});
    rejects([&] { wrong.verify_day(date); }, "identity");
    rejects([&] { wrong.publish(date, fixture.columns, panel); }, "GET SHA-256 differs");
    require(days.verify_day(date)->sha256 == recovered->sha256, "conflict changed committed day");
    mock.corrupt_get_once("/a2mock/" + key + "receipt.json");
    rejects([&] { days.read_slice(date, 0, 1, absent_slice); }, "parse error");
    mock.corrupt_get_once("/a2mock/" + key + "COMMIT.json");
    rejects([&] { days.verify_day(date); }, "COMMIT hash or identity differs");
}

void concurrent_retry(pub::ObjectStore& objects, const Fixture& fixture, const fs::path& work) {
    std::exception_ptr errors[2];
    std::string receipts[2];
    const auto publish = [&](int participant) {
        try {
            pub::MulticutoffDayStore days(objects, {"concurrent", identity, work});
            receipts[participant] = days.publish(date, fixture.columns, {fixture.cutoffs.front()}).sha256;
        } catch (...) {
            errors[participant] = std::current_exception();
        }
    };
    std::thread first(publish, 0), second(publish, 1);
    first.join();
    second.join();
    for (const auto& error : errors) if (error) std::rethrow_exception(error);
    require(receipts[0] == receipts[1], "same-content concurrent retry differs");
}

void file_backend(const Fixture& fixture, const fs::path& work) {
    const auto root = work / "file-store";
    const auto objects = pub::file_store(root);
    pub::MulticutoffDayStore days(*objects, {"", identity, work});
    const auto accepted = days.publish(date, fixture.columns, fixture.cutoffs);
    const auto path = work / "file-slice.parquet";
    require(days.read_slice(date, 1, 2, path)->sha256 == accepted.sha256, "file range receipt differs");
    compare_slice(path, fixture, 1, 2);
    const auto relative = accepted.document.at("payload").at("key").get<std::string>();
    const auto offset = accepted.document.at("cutoffs")[1].at("data").at("offset").get<std::int64_t>();
    {
        std::fstream target(root / relative, std::ios::in | std::ios::out | std::ios::binary);
        target.exceptions(std::ios::badbit | std::ios::failbit);
        target.seekg(offset);
        const char damaged = static_cast<char>(target.get() ^ 1);
        target.seekp(offset);
        target.put(damaged);
    }
    const auto absent = work / "damaged-group.parquet";
    rejects([&] { days.read_slice(date, 1, 2, absent); }, "range SHA-256 differs");
    require(!fs::exists(absent), "damaged row group became visible");
    days.read_slice(date, 2, 3, absent);
    compare_slice(absent, fixture, 2, 3);
    rejects([&] { days.verify_day(date); }, "GET SHA-256 differs");
}

void functional(const fs::path& binary, const fs::path& work) {
    test::MockS3 mock;
    const auto normal = pub::s3_store(options(mock));
    const auto multipart = pub::s3_store(options(mock, true));
    const Fixture single(work / "single", 1, 17, 4, false, true);
    const Fixture medium(work / "medium", 48, 23, 5, true, true);
    const Fixture large(work / "large", 88, 256, 32, true, true);
    std::uint64_t bitwise = 0;
    for (const auto* fixture : {&single, &medium, &large}) {
        const auto count = static_cast<int>(fixture->cutoffs.size());
        const auto prefix = std::string("day") + std::to_string(count);
        pub::MulticutoffDayStore days(count == 88 ? *multipart : *normal, {prefix, identity, work});
        if (count == 88) {
            mock.fail_multipart_complete_once();
            rejects([&] { days.publish(date, fixture->columns, fixture->cutoffs); }, "multipart response did not confirm success");
            require(mock.aborts() == 1 && !days.recover(date), "failed multipart left a prepared day");
        }
        const auto parts = mock.multipart_parts();
        const auto publish_requests = mock.signed_requests();
        const auto accepted = days.publish(date, fixture->columns, fixture->cutoffs);
        require(mock.multipart_parts() - parts == (count == 88 ? 2 : 0), "wrong PUT/multipart path");
        require(mock.signed_requests() - publish_requests == (count == 88 ? 13 : 9), "wrong publish request count");
        require(accepted.document.at("cutoffs").size() == fixture->cutoffs.size(), "receipt index count differs");
        require(days.verify_day(date)->sha256 == accepted.sha256, "verification receipt differs");

        // Compare the writer's complete output and the independently staged slices.
        const auto all = work / (prefix + "-all.parquet");
        days.read_slice(date, 0, count, all);
        bitwise += compare_slice(all, *fixture, 0, count);
        const auto first = count / 2;
        const auto slice = work / (prefix + "-one.parquet");
        const auto ranges = mock.range_requests();
        const auto bytes = mock.range_read_bytes();
        const auto requests = mock.signed_requests();
        require(days.read_slice(date, first, first + 1, slice)->sha256 == accepted.sha256, "slice receipt differs");
        bitwise += compare_slice(slice, *fixture, first, first + 1);
        if (count > 1) {
            const auto& doc = accepted.document;
            const auto expected_bytes = doc.at("footer").at("bytes").get<std::uint64_t>() +
                                        doc.at("cutoffs")[first].at("data").at("bytes").get<std::uint64_t>();
            require(mock.range_requests() - ranges == 2 && mock.signed_requests() - requests == 7 &&
                    mock.range_read_bytes() - bytes == expected_bytes, "slice downloaded outside its row group and footer");
            const auto several = work / (prefix + "-several.parquet");
            days.read_slice(date, first - 1, first + 2, several);
            bitwise += compare_slice(several, *fixture, first - 1, first + 2);
            const auto key = doc.at("payload").at("key").get<std::string>();
            mock.corrupt_get_once("/a2mock/" + key);
            const auto corrupt = work / (prefix + "-corrupt.parquet");
            rejects([&] { days.read_slice(date, first, first + 1, corrupt); }, "range SHA-256 differs");
            require(!fs::exists(corrupt), "damaged footer left a destination");
        }
        rejects([&] { days.read_slice(date, -1, 1, slice); }, "slice bounds");
        rejects([&] { days.read_slice(date, 0, count + 1, slice); }, "outside committed bounds");
        rejects([&] { days.read_slice(date, first, first + 1, slice); }, "already exists");
    }
    failure_tests(*normal, mock, medium, work);
    concurrent_retry(*normal, single, work);
    file_backend(medium, work);
    check_cli(binary, work, single, mock);
    require(mock.auth_failures() == 0, "mock SigV4 failure");
    std::cout << "1/48/88 cutoffs, single PUT, 2-part upload, recovery, range/CLI, "
              << bitwise << " populated binary64 comparisons at 0 ULP and zero SigV4 errors\n";
}

struct Sample {
    double wall, cpu;
    unsigned int requests;
    std::uint64_t payload_bytes, stored_bytes;
};

Sample measure(const Fixture& fixture, int count, bool compact, const fs::path& scratch) {
    test::MockS3 mock;
    auto config = options(mock);
    config.part_bytes = 16 * 1024 * 1024;
    const auto storage = pub::s3_store(config);
    std::vector<std::string> codes;
    for (int row = 0; row < fixture.base_rows; ++row) codes.push_back(stock_code(row));
    const auto stock_key = pub::hash_bytes(pub::canonical_json(codes)).sha256;
    const auto start = std::chrono::steady_clock::now();
    const auto cpu_start = std::clock();
    std::uint64_t payload_bytes = 0;
    if (compact) {
        pub::MulticutoffDayStore days(*storage, {"bench", identity, scratch});
        const std::vector<pub::CutoffPanel> cutoffs(fixture.cutoffs.begin(), fixture.cutoffs.begin() + count);
        payload_bytes = days.publish(date, fixture.columns, cutoffs).document.at("payload").at("bytes").get<std::uint64_t>();
    } else {
        // Minimal A2 per-cutoff baseline: validate the source panel, publish it,
        // then independently verify the artifact at receipt acceptance.
        for (int i = 0; i < count; ++i) {
            const auto& cutoff = fixture.cutoffs[i];
            const auto name = "bench/" + std::to_string(i) + "/";
            const auto expected = pub::detail::validate_source_panel(cutoff.panel, date, fixture.base_rows,
                                                 fixture.columns, stock_key, 16ull * 1024 * 1024);
            const auto digest = pub::publish_file(*storage, name + "factors.parquet", cutoff.panel,
                                                 pub::WriteMode::create_only, expected);
            pub::verify(*storage, name + "factors.parquet", digest.sha256, digest.bytes);
            payload_bytes += digest.bytes;
            const Json receipt{{"date", date}, {"run_identity_sha256", identity}, {"cutoff_index", i},
                               {"cutoff_ts_ns", cutoff.cutoff_ts_ns}, {"columns", fixture.columns},
                               {"rows", fixture.base_rows}, {"stock_keys_sha256", stock_key},
                               {"payload_sha256", digest.sha256}, {"payload_bytes", digest.bytes}};
            const auto accepted = pub::publish_bytes(*storage, name + "receipt.json", pub::canonical_json(receipt) + "\n");
            const auto marker = Json{{"receipt_sha256", accepted.sha256}, {"run_identity_sha256", identity}};
            pub::publish_bytes(*storage, name + "COMMIT.json", pub::canonical_json(marker) + "\n");
        }
    }
    const auto wall = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    const double cpu = double(std::clock() - cpu_start) / CLOCKS_PER_SEC;
    const bool multipart = compact && payload_bytes > config.single_put_max_bytes;
    const auto parts = multipart ? (payload_bytes - 1) / config.part_bytes + 1 : 0;
    require(mock.auth_failures() == 0 && mock.multipart_parts() == parts, "benchmark transport differs");
    require(mock.signed_requests() == (compact ? (multipart ? 11 + parts : 9) : 11u * count),
            "benchmark request count differs");
    return {wall, cpu, mock.signed_requests(), payload_bytes, mock.uploaded_object_bytes()};
}

void benchmark(const fs::path& work, int columns) {
    const Fixture input(work / "bench-inputs", 88, 2884, columns, false, false);
    std::cout << "cuts,variant,wall_s,cpu_s,requests,payload_bytes,stored_bytes\n" << std::fixed << std::setprecision(6);
    for (int count : {48, 88}) {
        for (bool compact : {false, true, true, false}) {
            const auto sample = measure(input, count, compact, work);
            std::cout << count << ',' << (compact ? "compact" : "per_cutoff") << ',' << sample.wall << ','
                      << sample.cpu << ',' << sample.requests << ',' << sample.payload_bytes << ','
                      << sample.stored_bytes << std::endl;
        }
    }
}

int run(const std::vector<fs::path>& args) {
    try {
        require(args.size() == 3, "usage: multicutoff_test CLI|--benchmark|--benchmark-wide SCRATCH_ROOT");
        set_env("NO_PROXY", "127.0.0.1");
        set_env("no_proxy", "127.0.0.1");
        pub::detail::Scratch scratch(fs::absolute(args[2]));
        if (args[1] == "--benchmark") benchmark(scratch.path(), 32);
        else if (args[1] == "--benchmark-wide") benchmark(scratch.path(), 340);
        else functional(args[1], scratch.path());
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
}  // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) { return run({argv, argv + argc}); }
#else
int main(int argc, char** argv) { return run({argv, argv + argc}); }
#endif
