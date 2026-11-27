#include "opening_replay.hpp"
#include "page_core.hpp"

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/ipc/api.h>

#include <spawn.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <bit>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <memory>
#include <random>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

namespace {
using szse344::Event;
using szse344::Kind;
using Batch = std::shared_ptr<arrow::RecordBatch>;
using Clock = std::chrono::steady_clock;
using Options = std::array<std::string, 47>;
using Tables = std::array<std::vector<Event>, 3>;

constexpr std::int64_t second = 1'000'000'000, ms = 1'000'000;
constexpr std::int64_t open = (9 * 3600 + 30 * 60) * second;
constexpr std::uint64_t overlap_bytes = 8ULL << 30;
constexpr auto stock = "000001";
constexpr auto full_mode = "opening-four-sources";
constexpr auto fast_mode = "opening-four-sources-fast";
constexpr auto full_parallel = "opening-four-sources-parallel-iceberg";
constexpr auto fast_parallel = "opening-four-sources-fast-parallel-iceberg";
const std::vector<std::string> full_names{"factors", "proxies", "order_maxima", "matching",
    "f40_matching_edges", "cancel", "depth"};
const std::vector<std::string> fast_names{"factors", "proxies", "cancel", "depth"};

void require(bool condition, const std::string& error) {
    if (!condition) throw std::runtime_error(error);
}

void checked(const arrow::Status& result) {
    if (!result.ok()) throw std::runtime_error(result.ToString());
}

template<class T>
T checked(arrow::Result<T> result) {
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return std::move(result).ValueUnsafe();
}

std::string signature(double quantity_gate, std::int64_t sign, std::int64_t quantity_source, std::int64_t price) {
    const std::array real{0.3, 4000., 0.45, 3., 1., 1., 1., 1., quantity_gate, 2.};
    std::array<std::uint64_t, 13> words{};
    std::transform(real.begin(), real.end(), words.begin(), [](double x) { return std::bit_cast<std::uint64_t>(x); });
    words[10] = sign;
    words[11] = quantity_source;
    words[12] = price;
    std::string hex;
    for (const auto byte : std::bit_cast<std::array<unsigned char, 104>>(words)) {
        hex += "0123456789abcdef"[byte >> 4];
        hex += "0123456789abcdef"[byte & 15];
    }
    return hex;
}

Options options() {
    static_assert(std::endian::native == std::endian::little);
    return {"50000000", "-1", "100", "0.4", "3",
        signature(0.4, 0, 2, 1), signature(0.4, 0, 0, 1), signature(0.4, 0, 1, 1),
        signature(0.4, 0, 1, 0), signature(0.4, 0, 2, 0),
        "0.3", "4000", "1", "2", "0.45", "2", "3", "2", "2", "0.25", "200000000",
        "3", "2", "2", "0.3", "400000000", "536870912", "0.1", "30",
        "100000000", "2000", "5", "2", "0.02", "536870912", "2", "3", "2", "2", "0.002",
        "2", "2", "100", "1", "1", "1", "100"};
}

Tables fixture(int waves, std::size_t width = 96) {
    Tables tables;
    std::int64_t sequence = 0, time = open - second;
    constexpr std::int32_t channel = 201;
    auto& [orders, trades, cancels] = tables;
    const auto submit = [&](bool buy, std::int64_t price, std::int64_t quantity) {
        ++sequence;
        const auto id = 9'007'199'254'740'993 + sequence;
        orders.push_back({Kind::order, sequence, channel, time, quantity, price, id, 0, 0,
            buy ? "B" : "S", "L"});
        return id;
    };
    const auto cancel = [&](std::int64_t id, std::int64_t quantity) {
        cancels.push_back({Kind::cancel, ++sequence, channel, time, quantity, 0, id, 0, 0, "", ""});
    };
    submit(true, 99'500, 1000);
    submit(false, 100'500, 1000);
    for (int wave = 0; wave < waves; ++wave) {
        for (bool buy : {true, false}) {
            time = open + (2 + 4 * wave) * second + (buy ? 0 : 2 * second);
            const auto price = buy ? 99'800 : 100'200;
            std::vector<std::int64_t> passive(width), refill(width);
            for (auto& id : passive) id = submit(buy, price, 200);
            time += 20 * ms;
            for (const auto id : passive) {
                const auto active = submit(!buy, price, 100);
                trades.push_back({Kind::trade, ++sequence, channel, time, 100, price, 0,
                    buy ? id : active, buy ? active : id, "", ""});
                cancel(id, 100);
            }
            time += 10 * ms;
            for (auto& id : refill) id = submit(buy, price, 100);
            time += 1200 * ms;
            for (std::size_t i = 0; i < refill.size(); ++i) {
                if (i && i % 12 == 0) time += 10 * ms;
                cancel(refill[i], 100);
            }
        }
    }
    return tables;
}

Tables shuffled(Tables tables, std::uint32_t seed) {
    std::mt19937 random(seed);
    const auto by_sequence = [](const Event& left, const Event& right) { return left.sequence < right.sequence; };
    for (auto& rows : tables) {
        require(std::adjacent_find(rows.begin(), rows.end(), [](const Event& a, const Event& b) {
            return a.timestamp == b.timestamp && a.channel == b.channel && a.sequence != b.sequence;
        }) != rows.end(), "fixture lacks tied timestamps and distinct sequence numbers");
        std::shuffle(rows.begin(), rows.end(), random);
        require(!std::is_sorted(rows.begin(), rows.end(), by_sequence), "fixture table was left sorted");
    }
    return tables;
}

std::shared_ptr<arrow::Buffer> table_ipc(Kind kind, const std::vector<Event>& rows, bool compact) {
    arrow::Int64Builder sequence, quantity, id, bid, ask;
    arrow::Int32Builder channel;
    arrow::DoubleBuilder price;
    arrow::StringBuilder code, side, order_type;
    arrow::TimestampBuilder timestamp(arrow::timestamp(arrow::TimeUnit::NANO), arrow::default_memory_pool());
    for (const auto& row : rows) {
        checked(sequence.Append(row.sequence));
        checked(channel.Append(row.channel));
        if (!compact) checked(code.Append(stock));
        checked(quantity.Append(row.quantity));
        if (kind != Kind::cancel) checked(price.Append(static_cast<double>(row.price) / 10000.0));
        checked(timestamp.Append(row.timestamp));
        if (!compact || kind == Kind::order) checked(side.Append(*row.side));
        if (kind == Kind::trade) {
            checked(bid.Append(row.bid));
            checked(ask.Append(row.ask));
        } else {
            checked(id.Append(row.id));
        }
        if (kind == Kind::order) checked(order_type.Append(*row.order_type));
    }
    arrow::FieldVector fields;
    arrow::ArrayVector arrays;
    const auto add = [&](const char* name, auto& builder) {
        auto array = checked(builder.Finish());
        fields.push_back(arrow::field(name, array->type()));
        arrays.push_back(std::move(array));
    };
    add("seq", sequence);
    add("channel_no", channel);
    if (!compact) add("code", code);
    add("qty", quantity);
    if (kind != Kind::cancel) add("price", price);
    add("data_time", timestamp);
    if (!compact || kind == Kind::order) add("side", side);
    if (kind == Kind::trade) {
        add("bid_id", bid);
        add("ask_id", ask);
    } else {
        add("order_id", id);
    }
    if (kind == Kind::order) add("ord_type", order_type);
    const auto batch = arrow::RecordBatch::Make(arrow::schema(fields), rows.size(), std::move(arrays));
    const auto sink = checked(arrow::io::BufferOutputStream::Create());
    const auto writer = checked(arrow::ipc::MakeStreamWriter(sink, batch->schema()));
    checked(writer->WriteRecordBatch(*batch));
    checked(writer->Close());
    return checked(sink->Finish());
}

void append_word(std::string& bytes, std::uint64_t word) {
    bytes.append(reinterpret_cast<const char*>(&word), sizeof(word));
}

std::string envelope(const Tables& tables, bool compact) {
    std::string result = compact ? "SZPAGES3" : "SZPAGES1";
    result += stock;
    append_word(result, 0);
    for (const auto kind : {Kind::order, Kind::trade, Kind::cancel}) {
        const auto ipc = table_ipc(kind, tables[static_cast<std::size_t>(kind)], compact);
        append_word(result, ipc->size());
        result.append(reinterpret_cast<const char*>(ipc->data()), ipc->size());
    }
    return result;
}

Batch decode(std::shared_ptr<arrow::Buffer> bytes) {
    auto source = std::make_shared<arrow::io::BufferReader>(bytes);
    auto read_options = arrow::ipc::IpcReadOptions::Defaults();
    read_options.ensure_alignment = arrow::ipc::Alignment::kDataTypeSpecificAlignment;
    const auto reader = checked(arrow::ipc::RecordBatchStreamReader::Open(source, read_options));
    const auto batch = checked(reader->Next());
    require(batch && batch->num_rows() == 1 && !checked(reader->Next()), "expected exactly one stock response");
    require(checked(source->Tell()) == bytes->size(), "unexpected trailing Arrow bytes");
    checked(batch->ValidateFull());
    return batch;
}

const arrow::StructArray& records(const Batch& batch, const std::string& name) {
    const auto list = std::dynamic_pointer_cast<arrow::ListArray>(batch->GetColumnByName(name));
    require(list && list->null_count() == 0 && list->value_offset(0) == 0, "invalid source list " + name);
    const auto* values = dynamic_cast<const arrow::StructArray*>(list->values().get());
    require(values && values->length() == list->value_length(0) && values->null_count() == 0,
        "invalid source rows " + name);
    return *values;
}

void compare_array(const arrow::Array& expected, const arrow::Array& actual, const std::string& field) {
    require(expected.type()->Equals(actual.type()) && expected.length() == actual.length(), "shape differs " + field);
    if (expected.type_id() != arrow::Type::DOUBLE) {
        require(expected.Equals(actual), "values differ " + field);
        return;
    }
    const auto& lhs = static_cast<const arrow::DoubleArray&>(expected);
    const auto& rhs = static_cast<const arrow::DoubleArray&>(actual);
    for (std::int64_t i = 0; i < lhs.length(); ++i) {
        require(lhs.IsNull(i) == rhs.IsNull(i) && (lhs.IsNull(i)
            || std::bit_cast<std::uint64_t>(lhs.Value(i)) == std::bit_cast<std::uint64_t>(rhs.Value(i))),
            "floating-point bits or nullity differ " + field + " row " + std::to_string(i));
    }
}

void compare(const Batch& expected, const Batch& actual, bool fast) {
    require(actual->schema()->field_names() == (fast ? fast_names : full_names), "response field order differs");
    const auto& names = fast ? fast_names : full_names;
    for (const auto& name : names) {
        require(expected->schema()->GetFieldByName(name)->Equals(*actual->schema()->GetFieldByName(name), true),
            "nested schema differs " + name);
        const auto& lhs = records(expected, name);
        const auto& rhs = records(actual, name);
        require(lhs.length() == rhs.length(), "row count differs " + name);
        const auto& columns = static_cast<const arrow::StructType&>(*lhs.type()).fields();
        for (int i = 0; i < lhs.num_fields(); ++i) {
            const auto& field = columns[i]->name();
            if (name == "matching" && field.ends_with("_nanoseconds")) continue;
            compare_array(*lhs.field(i), *rhs.field(i), name + "." + field);
        }
    }
}

std::int64_t check_factor_count(const Batch& batch) {
    constexpr std::array counts{130, 142, 48, 24};
    std::int64_t missing = 0;
    for (std::size_t i = 0; i < fast_names.size(); ++i) {
        const auto& source = records(batch, fast_names[i]);
        const auto values = std::dynamic_pointer_cast<arrow::DoubleArray>(source.GetFieldByName("value"));
        require(values && values->length() == counts[i], "factor inventory differs " + fast_names[i]);
        for (std::int64_t row = 0; row < values->length(); ++row) {
            missing += values->IsNull(row) || std::isnan(values->Value(row));
        }
    }
    return missing;
}

struct PageResult {
    Batch batch;
    std::int64_t bytes;
    double milliseconds;
};

PageResult run_core(const char* mode, const std::string& input, const Options& options) {
    std::array<const char*, 47> args;
    std::transform(options.begin(), options.end(), args.begin(), [](const auto& option) { return option.c_str(); });
    const void* output = nullptr;
    std::int64_t size = 0;
    void* lease = nullptr;
    const auto start = Clock::now();
    const auto status = szse344_page_run(input.data(), input.size(), mode, args.size(), args.data(), &output, &size, &lease);
    const auto finish = Clock::now();
    const std::unique_ptr<void, decltype(&szse344_page_release)> owner(lease, szse344_page_release);
    if (status != 0) throw std::runtime_error(std::string(mode) + ": " + szse344_page_last_error());
    // Copy before releasing the C ABI lease. Decode and comparison are excluded from the timing.
    auto bytes = arrow::Buffer::FromString(std::string(static_cast<const char*>(output), size));
    using Milliseconds = std::chrono::duration<double, std::milli>;
    return {decode(std::move(bytes)), size, Milliseconds(finish - start).count()};
}

class MemoryFile {
public:
    explicit MemoryFile(const char* name) : fd(memfd_create(name, MFD_CLOEXEC)) {
        if (fd < 0) throw std::system_error(errno, std::generic_category(), "memfd_create");
    }
    ~MemoryFile() { close(fd); }
    MemoryFile(const MemoryFile&) = delete;
    MemoryFile& operator=(const MemoryFile&) = delete;

    std::string contents() const {
        struct stat st{};
        require(fstat(fd, &st) == 0 && st.st_size >= 0, "stat child output failed");
        std::string result(st.st_size, '\0');
        for (std::size_t off = 0; off < result.size();) {
            const auto n = pread(fd, result.data() + off, result.size() - off, off);
            if (n < 0 && errno == EINTR) continue;
            require(n > 0, "read child output failed");
            off += n;
        }
        return result;
    }

    void load(std::string_view input) const {
        while (!input.empty()) {
            const auto n = write(fd, input.data(), input.size());
            if (n < 0 && errno == EINTR) continue;
            require(n > 0, "write child input failed");
            input.remove_prefix(n);
        }
        require(lseek(fd, 0, SEEK_SET) == 0, "rewind child input failed");
    }

    const int fd;
};

struct ProbeResult {
    std::string output, trace;
};

ProbeResult run_probe(const char* probe, std::vector<std::string> args, std::string_view input) {
    args.insert(args.begin(), probe);
    std::vector<char*> argv;
    for (auto& arg : args) argv.push_back(arg.data());
    argv.push_back(nullptr);
    char path[] = "PATH=/nonexistent";
    char page_trace[] = "SIRUI_SZSE344_TRACE_PAGE_COST=1";
    char stages[] = "SIRUI_SZSE344_TRACE_STAGES=1";
    std::array<char*, 4> env{path, page_trace, stages, nullptr};
    const MemoryFile in("s3a-input"), out("s3a-output"), err("s3a-trace");
    in.load(input);
    const auto check_spawn = [](int code) {
        if (code) throw std::system_error(code, std::generic_category(), "launch szse344_page_probe");
    };
    posix_spawn_file_actions_t actions;
    check_spawn(posix_spawn_file_actions_init(&actions));
    const auto destroy = [](auto* value) { posix_spawn_file_actions_destroy(value); };
    const std::unique_ptr<posix_spawn_file_actions_t, decltype(destroy)> owned(&actions, destroy);
    check_spawn(posix_spawn_file_actions_adddup2(&actions, in.fd, STDIN_FILENO));
    check_spawn(posix_spawn_file_actions_adddup2(&actions, out.fd, STDOUT_FILENO));
    check_spawn(posix_spawn_file_actions_adddup2(&actions, err.fd, STDERR_FILENO));
    pid_t pid;
    check_spawn(posix_spawn(&pid, probe, &actions, nullptr, argv.data(), env.data()));
    int status{};
    pid_t waited;
    do { waited = waitpid(pid, &status, 0); } while (waited < 0 && errno == EINTR);
    auto trace = err.contents();
    require(waited == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0,
        "szse344_page_probe failed: " + trace);
    return {out.contents(), std::move(trace)};
}

void check_trace(const std::string& trace, bool fast, bool parallel) {
    for (const std::string_view stage : {"raw_pages", "event_order", "order_scoring", "directional_factors",
            "proxies", "cancel_phase", "depth", "output_ipc"}) {
        require(trace.find("SZSE344_PAGE_COST 000001 " + std::string(stage) + " ") != std::string::npos,
            "missing page trace " + std::string(stage));
    }
    for (const std::string stage : {"order_maxima", "matching_evidence"}) {
        require((trace.find("SZSE344_PAGE_COST 000001 " + stage + " ") != std::string::npos) == !fast,
            "audit trace differs " + stage);
    }
    require((trace.find("SZSE344_STAGE f40_parallel ") != std::string::npos) == parallel,
        "parallel iceberg dispatch differs");
}

void append_request(std::string& stream, const std::string& input, const Options& options,
    std::uint64_t ordinal, std::initializer_list<std::string_view> flags) {
    std::string encoded;
    for (const auto& option : options) {
        encoded += option;
        encoded += '\0';
    }
    for (const auto flag : flags) {
        encoded += flag;
        encoded += '\0';
    }
    for (auto word : {ordinal, overlap_bytes, std::uint64_t(encoded.size()), std::uint64_t(input.size())}) {
        append_word(stream, word);
    }
    stream += encoded;
    stream += input;
}

Batch next_response(std::string_view& response, std::uint64_t ordinal) {
    std::array<std::uint64_t, 4> header{};
    require(response.size() >= sizeof(header), "short stock stream response");
    std::memcpy(header.data(), response.data(), sizeof(header));
    response.remove_prefix(sizeof(header));
    const auto [id, status, size, nanoseconds] = header;
    require(id == ordinal && status == 0 && size <= response.size() && nanoseconds > 0, "invalid stock stream response");
    const auto batch = decode(arrow::Buffer::FromString(std::string(response.substr(0, size))));
    response.remove_prefix(size);
    return batch;
}

void check_cli(const char* probe, const char* baseline, const std::string& input,
    const Options& config, const Batch& reference) {
    for (const auto* mode : {full_mode, fast_mode, full_parallel, fast_parallel}) {
        const std::string_view name(mode);
        const auto fast = name.find("-fast") != std::string_view::npos;
        const auto parallel = name.ends_with("-parallel-iceberg");
        std::vector<std::string> args{mode};
        args.insert(args.end(), config.begin(), config.end());
        const auto result = run_probe(probe, std::move(args), input);
        check_trace(result.trace, fast, parallel);
        compare(reference, decode(arrow::Buffer::FromString(result.output)), fast);
        if (mode == full_mode) {
            for (const std::string stage : {"order_maxima", "matching_evidence"}) {
                const auto prefix = "SZSE344_PAGE_COST 000001 " + stage + " ";
                const auto value = result.trace.find(prefix) + prefix.size();
                std::cout << stage << " (full traced CLI, ns): "
                          << result.trace.substr(value, result.trace.find('\n', value) - value) << '\n';
            }
        }
    }
    const auto stream = [&](std::vector<std::string> flags, std::initializer_list<std::string_view> stock_flags,
                            bool fast, bool parallel) {
        std::vector<std::string> args{"opening-stock-stream", "2", std::to_string(overlap_bytes)};
        args.insert(args.end(), flags.begin(), flags.end());
        std::string request;
        append_request(request, input, config, 0, stock_flags);
        if (baseline && !fast) {
            const auto old = run_probe(baseline, args, request);
            check_trace(old.trace, false, parallel);
            std::string_view old_response(old.output);
            compare(reference, next_response(old_response, 0), false);
            require(old_response.empty(), "unexpected extra baseline response");
        }
        const auto result = run_probe(probe, std::move(args), request);
        check_trace(result.trace, fast, parallel);
        std::string_view response(result.output);
        compare(reference, next_response(response, 0), fast);
        require(response.empty(), "unexpected extra stock stream response");
    };
    stream({}, {}, false, false);
    stream({"3"}, {}, false, false);
    stream({"parallel-iceberg"}, {"allow-heavy-overlap"}, false, true);
    stream({"3", "parallel-iceberg"}, {"allow-early-bbo"}, false, true);
    stream({"production-fast"}, {}, true, false);
    stream({"3", "production-fast"}, {"allow-heavy-overlap"}, true, false);
    stream({"parallel-iceberg", "production-fast"}, {"allow-heavy-overlap"}, true, true);
    stream({"3", "production-fast", "parallel-iceberg"}, {"allow-early-bbo"}, true, true);
    stream({"parallel-iceberg"}, {"production-fast", "allow-heavy-overlap"}, true, true);
    stream({"parallel-iceberg"}, {"allow-early-bbo", "production-fast"}, true, true);
    stream({"parallel-iceberg"}, {"production-fast"}, true, false);

    std::string requests;
    append_request(requests, input, config, 0, {"production-fast"});
    append_request(requests, input, config, 1, {});
    const auto result = run_probe(probe, {"opening-stock-stream", "1", std::to_string(overlap_bytes)}, requests);
    std::string_view response(result.output);
    compare(reference, next_response(response, 0), true);
    compare(reference, next_response(response, 1), false);
    require(response.empty(), "unexpected mixed stock stream response");
}

double median(std::vector<double> values) {
    std::sort(values.begin(), values.end());
    const auto middle = values.size() / 2;
    return (values[middle - 1] + values[middle]) / 2;
}

void benchmark(std::string_view name, const std::string& input, const Options& config) {
    const auto full = run_core(full_mode, input, config);
    const auto fast = run_core(fast_mode, input, config);
    compare(full.batch, fast.batch, true);
    std::vector<double> times_full, times_fast, savings;
    for (int round = 0; round < 5; ++round) {
        for (const bool reverse : {false, true}) {
            const auto first = run_core(reverse ? fast_mode : full_mode, input, config);
            const auto second = run_core(reverse ? full_mode : fast_mode, input, config);
            const auto& lhs = reverse ? second : first;
            const auto& rhs = reverse ? first : second;
            compare(full.batch, lhs.batch, false);
            compare(full.batch, rhs.batch, true);
            times_full.push_back(lhs.milliseconds);
            times_fast.push_back(rhs.milliseconds);
            savings.push_back(lhs.milliseconds - rhs.milliseconds);
        }
    }
    std::cout << name << " full / fast: " << full.bytes << " / " << fast.bytes << " bytes, "
              << median(times_full) << " / " << median(times_fast) << " ms; paired median saved "
              << median(savings) << " ms (10 pairs, raw input to IPC output)\n";
}
}  // namespace

int main(int argc, char** argv) try {
    require(argc == 2 || argc == 3, "usage: s3a_production_fast_check /path/to/szse344_page_probe [/path/to/baseline]");
    const auto config = options();
    const auto tables = fixture(16);
    const auto ordered = envelope(tables, true);
    const auto full = run_core(full_mode, ordered, config);
    const auto fast = run_core(fast_mode, ordered, config);
    const auto missing = check_factor_count(full.batch);
    require(missing < 344, "fixture did not produce observed factors");
    const auto matches = records(full.batch, "f40_matching_edges").length();
    require(matches > 0 && records(full.batch, "order_maxima").length() > 0, "fixture did not exercise omitted audit");
    compare(full.batch, full.batch, false);
    compare(full.batch, fast.batch, true);
    require(fast.bytes * 4 < full.bytes * 3, "fast response did not shrink by at least 25%");

    for (const bool compact : {true, false}) {
        for (const std::uint32_t seed : {74, 20261125}) {
            const auto scrambled = envelope(shuffled(tables, seed), compact);
            require(scrambled != ordered, "shuffled raw Arrow payload did not change");
            compare(full.batch, run_core(full_mode, scrambled, config).batch, false);
            compare(full.batch, run_core(fast_mode, scrambled, config).batch, true);
            compare(full.batch, run_core(full_parallel, scrambled, config).batch, false);
            compare(full.batch, run_core(fast_parallel, scrambled, config).batch, true);
        }
    }
    const auto sparse = envelope(fixture(0), true);
    const auto sparse_full = run_core(full_mode, sparse, config);
    const auto sparse_missing = check_factor_count(sparse_full.batch);
    require(sparse_missing > 0, "sparse fixture did not exercise missing values");
    compare(sparse_full.batch, run_core(fast_mode, sparse, config).batch, true);
    if (argc == 3) {
        for (const auto* mode : {full_mode, fast_mode}) {
            const auto verify_baseline = [&](const std::string& input, const Batch& reference) {
                std::vector<std::string> args{mode};
                args.insert(args.end(), config.begin(), config.end());
                const auto baseline = run_probe(argv[2], std::move(args), input);
                compare(reference, decode(arrow::Buffer::FromString(baseline.output)), mode == fast_mode);
            };
            verify_baseline(ordered, full.batch);
            verify_baseline(sparse, sparse_full.batch);
        }
    }
    check_cli(argv[1], argc == 3 ? argv[2] : nullptr, envelope(shuffled(tables, 811), true), config, full.batch);

    std::cout << "S3a 0-ULP PASS: 344 factor values and every field of the four sources; "
              << missing << " rich and " << sparse_missing << " sparse missing factor values\n"
              << "Raw rows order/trade/cancel: " << tables[0].size() << '/' << tables[1].size() << '/'
              << tables[2].size() << ", selected F40 edges: " << matches << '\n'
              << "Shuffle: 2 seeds x 2 envelope versions x 4 modes; probe: 4 direct modes, "
              << "11 stock stream combinations and mixed per-stock dispatch\n"
              << (argc == 3 ? "Baseline binary: rich/sparse full and fast cases plus 4 legacy stream cases matched\n" : "");
    benchmark("Dense matching", ordered, config);
    benchmark("Smaller matching groups", envelope(fixture(60, 24), true), config);
    return 0;
} catch (const std::exception& error) {
    std::cerr << "S3a check failed: " << error.what() << '\n';
    return 1;
}
