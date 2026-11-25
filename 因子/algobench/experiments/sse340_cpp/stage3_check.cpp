#include "driver.hpp"
#include "sse_page_envelope.hpp"

#include <archive.h>
#include <archive_entry.h>
#include <parquet/arrow/reader.h>

#include <bit>
#include <cmath>
#include <csignal>
#include <cstring>
#include <fstream>
#include <iostream>
#include <thread>

namespace sse340::driver {
namespace {

const ds::Codes codes{"600000", "600520", "600580", "600839", "601069", "601318"};
constexpr std::array tables{"order", "trade", "cancel"};
constexpr std::string_view day = "2024-07-22";

struct FixturePage {
    explicit FixturePage(const fs::path& path) : bytes(read_bytes(path, max_envelope_bytes)) {
        require(bytes.size() >= 22 && bytes.starts_with("SHPAGES1"), "fixture page preamble differs");
        std::string_view remaining(bytes.data() + 22, bytes.size() - 22);
        for (auto& batch : batches) {
            Integer length = 0;
            require(remaining.size() >= sizeof(length), "fixture page missing section");
            std::memcpy(&length, remaining.data(), sizeof(length));
            remaining.remove_prefix(sizeof(length));
            require(length > 0 && length <= static_cast<Integer>(remaining.size()), "invalid fixture section");
            const auto reader = std::make_shared<arrow::io::BufferReader>(
                std::make_shared<arrow::Buffer>(remaining.substr(0, length)));
            const auto ipc = checked(arrow::ipc::RecordBatchStreamReader::Open(reader));
            batch = checked(ipc->Next());
            require(batch && !checked(ipc->Next()), "fixture section must have one batch");
            remaining.remove_prefix(length);
        }
        require(remaining.empty(), "fixture page trailing bytes");
    }

    std::uint64_t rows() const {
        return batches[0]->num_rows() + batches[1]->num_rows() + batches[2]->num_rows();
    }

    std::string bytes;
    std::array<Batch, 4> batches;
};

ds::Envelope envelope(const std::string& bytes) {
    return {{arrow::Buffer::FromString(bytes)}, bytes.size()};
}

std::vector<std::string> arguments(const fs::path& runtime) {
    return {"opening-stock-stream", runtime.string(), "3", "16", std::to_string(4 * gib), "8192", "0", "--audit"};
}

void protocol_error(const fs::path& probe_path, const fs::path& runtime, const StreamHeader& request,
    const std::string& payload) {
    Probe probe(probe_path, arguments(runtime));
    probe.send(request, envelope(payload));
    probe.close_input();
    StreamHeader reply;
    StreamTimings timings;
    std::string failure;
    require(probe.receive(reply, timings, failure) && reply[0] == stream_fatal_ordinal &&
        reply[1] == 2 && failure.find("truncated") != failure.npos && !probe.receive(reply, timings, failure) &&
        probe.wait() == 1, "wrong order or truncated stream was accepted");
}

void stream_test(const fs::path& probe_path, const fs::path& runtime, const fs::path& root) {
    const ds::Codes order{"600704", "600703", "600702", "600000", "601318", "601069", "600580", "600520", "600839", "600706"};
    auto probe = Probe(probe_path, arguments(runtime));
    std::exception_ptr error;
    std::jthread sender([&] {
        try {
            for (std::size_t i = 0; i < order.size(); ++i) {
                const FixturePage page(root / (order[i] + ".shpages"));
                probe.send({i, page.rows(), 0, page.bytes.size()}, envelope(page.bytes));
            }
            const FixturePage page(root / "600000.shpages");
            // Memory rejection, authenticated row-count mismatch and scorer graph failure.
            probe.send({10, 2'000'000, 0, page.bytes.size()}, envelope(page.bytes));
            probe.send({11, page.rows() + 1, 0, page.bytes.size()}, envelope(page.bytes));
            probe.send({12, page.rows(), 1, page.bytes.size()}, envelope(page.bytes));
            probe.send({13, page.rows(), 0, page.bytes.size()}, envelope(page.bytes));
        } catch (...) {
            error = std::current_exception();
            probe.stop();
        }
        probe.close_input();
    });
    StreamHeader reply;
    StreamTimings timings;
    std::string payload;
    std::set<std::uint64_t> seen;
    std::uint64_t parallel_stocks = 0, borrowed = 0, f42 = 0;
    try {
        while (probe.receive(reply, timings, payload)) {
            const auto id = reply[0];
            require(id <= 13 && seen.insert(id).second, "duplicate or unknown response ordinal");
            if (id >= 10 && id <= 12) {
                constexpr std::array errors{"memory admission", "raw row claim", "graph exceeds"};
                require(reply[1] == 1 && payload.find(errors[id - 10]) != payload.npos,
                    "expected per-stock rejection: " + payload);
                continue;
            }
            const auto code = id == 13 ? "600000" : order.at(id);
            const auto expected = read_bytes(root / (code + ".arrow"), stream_max_reply);
            require(!reply[1] && reply[3] && payload == expected, "stock stream bytes differ: " + code);
            require(timings[decode_ns] && timings[old_score_ns] && timings[f40_match_ns] && timings[f42_match_ns],
                "missing score stage telemetry: " + code);
            parallel_stocks = std::max(parallel_stocks, timings[concurrent_stocks]);
            borrowed = std::max(borrowed, timings[f40_workers]);
            f42 = std::max(f42, timings[f42_workers]);
        }
    } catch (...) {
        probe.stop();
        sender.join();
        throw;
    }
    sender.join();
    if (error) std::rethrow_exception(error);
    require(probe.wait() == 0 && seen.size() == 14 && parallel_stocks > 1 && (borrowed > 1 || f42 > 1),
        "stream did not exercise concurrent stocks and dynamic kernel borrowing");
    protocol_error(probe_path, runtime, {1, 0, 0, 1}, "");
    protocol_error(probe_path, runtime, {0, 0, 0, 20}, "cut");
    std::cout << "10 stocks + successful retry after three rejections, peak concurrent stocks " << parallel_stocks
              << ", F40 workers " << borrowed << ", F42 scan workers " << f42 << '\n';
}

std::string npy_header(std::string_view format, std::size_t count) {
    auto header = "{'descr': '" + std::string(format) + "', 'fortran_order': False, 'shape': (" + std::to_string(count) + ",), }";
    header.append(63 - (10 + header.size()) % 64, ' ').push_back('\n');
    const auto size = static_cast<std::uint16_t>(header.size());
    std::string output("\x93NUMPY\x01\x00", 8);
    output.append(reinterpret_cast<const char*>(&size), sizeof(size));
    return output + header;
}

std::string array_bytes(const std::vector<Integer>& values) {
    if (values.empty()) return {};
    return std::string(reinterpret_cast<const char*>(values.data()), values.size() * sizeof(Integer));
}

void archive_member(archive* file, const std::string& name, const std::string& data) {
    const std::unique_ptr<archive_entry, decltype(&archive_entry_free)> entry(archive_entry_new(), archive_entry_free);
    archive_entry_set_pathname(entry.get(), (name + ".npy").c_str());
    archive_entry_set_filetype(entry.get(), AE_IFREG);
    archive_entry_set_perm(entry.get(), 0600);
    archive_entry_set_size(entry.get(), data.size());
    require(archive_write_header(file, entry.get()) == ARCHIVE_OK &&
        archive_write_data(file, data.data(), data.size()) == static_cast<Integer>(data.size()), "cannot write clock fixture");
}

Json file_binding(const fs::path& path) {
    return {{"path", path.string()}, {"sha256", pub::hash_file(path).sha256}};
}

Json clock_fixture(const fs::path& root, const Batch& batch) {
    const auto number = std::stoi(checked(batch->schema()->metadata()->Get("channel_no")));
    const auto path = root / ("equity-" + std::string(day) + "-channel-" + std::to_string(number) + ".npz");
    const auto manifest_path = fs::path(path).concat(".json");
    const auto& seq = static_cast<const arrow::Int64Array&>(*batch->column(0));
    const auto& birth = static_cast<const arrow::BooleanArray&>(*batch->column(1));
    const auto& residual = static_cast<const arrow::BooleanArray&>(*batch->column(2));
    std::map<std::string, std::vector<Integer>> arrays{{"observed", {}}, {"births", {}}, {"residuals", {}}};
    for (Integer i = 0; i < batch->num_rows(); ++i) {
        arrays["observed"].push_back(seq.Value(i));
        if (birth.Value(i)) arrays["births"].push_back(seq.Value(i));
        if (residual.Value(i)) arrays["residuals"].push_back(seq.Value(i));
    }

    Json hashes = Json::object();
    const std::unique_ptr<archive, decltype(&archive_write_free)> file(archive_write_new(), archive_write_free);
    require(archive_write_set_format_zip(file.get()) == ARCHIVE_OK &&
        archive_write_open_filename(file.get(), path.c_str()) == ARCHIVE_OK, "cannot open channel fixture archive");
    const bool use_deltas = number % 2 == 0;
    for (const auto& [name, values] : arrays) {
        const auto raw = array_bytes(values);
        hashes[name] = ds::sha256(raw);
        if (use_deltas) {
            const auto n = std::min(values.size(), std::size_t{1});
            auto packed = npy_header("<u8", values.size() - n);
            for (std::size_t i = 1; i < values.size(); ++i) {
                const auto diff = values[i] - values[i - 1];
                packed.append(reinterpret_cast<const char*>(&diff), sizeof(diff));
            }
            archive_member(file.get(), name, packed);
            archive_member(file.get(), name + "_initial", npy_header("<i8", n) + raw.substr(0, n * sizeof(Integer)));
        } else archive_member(file.get(), name, npy_header("<i8", values.size()) + raw);
    }
    require(archive_write_close(file.get()) == ARCHIVE_OK, "cannot close channel fixture archive");
    Json metadata{{"clock", equity_clock}, {"day", day}, {"channel_no", number}, {"arrays", hashes},
        {"completeness", {{"cutoff_exclusive", std::string(day) + " 09:35:00"}}},
        {"kappa_enabled", false}, {"descriptive_kappa", nullptr}, {"input_sha256", std::string(64, '0')},
        {"code_version", std::string(64, '1')}};
    metadata["content_sha256"] = digest(metadata);
    metadata["payload_sha256"] = pub::hash_file(path).sha256;
    if (use_deltas) metadata["array_encoding"] = "positive_deltas_v1";
    pub::durable_bytes(manifest_path, metadata.dump());
    return {{"path", path.string()}, {"manifest", file_binding(manifest_path)}};
}

void write_tsv(std::ostream& out, const Batch& batch) {
    for (Integer row = 0; row < batch->num_rows(); ++row) {
        for (int i = 0; i < batch->num_columns(); ++i) {
            if (i) out << '\t';
            const auto scalar = checked(batch->column(i)->GetScalar(row));
            out << (scalar->is_valid ? scalar->ToString() : "\\N");
        }
        out << '\n';
    }
    require(static_cast<bool>(out), "could not write A1 replay TSV");
}

void prepare(const fs::path& work, const fs::path& probe, const fs::path& core, const fs::path& merger,
    const fs::path& scope, const fs::path& runtime, const fs::path& reference) {
    const auto input_root = work / "inputs";
    fs::create_directories(input_root);
    std::array<std::ofstream, tables.size()> outputs;
    for (std::size_t i = 0; i < tables.size(); ++i) outputs[i].open(input_root / (std::string(tables[i]) + ".tsv"));
    Json columns, stocks, bindings, clocks = Json::array();
    for (const auto& code : codes) {
        const FixturePage pages(work / "pages" / (code + ".shpages"));
        const auto& clock = pages.batches.back();
        clocks.push_back(clock_fixture(input_root, clock));
        stocks[code] = {{"channel", std::stoi(checked(clock->schema()->metadata()->Get("channel_no")))}, {"phase", "missing"}};
        for (std::size_t i = 0; i < tables.size(); ++i) {
            columns[tables[i]] = pages.batches[i]->schema()->field_names();
            write_tsv(outputs[i], pages.batches[i]);
        }
    }
    for (std::size_t i = 0; i < tables.size(); ++i) {
        outputs[i].close();
        bindings[tables[i]] = file_binding(input_root / (std::string(tables[i]) + ".tsv"));
    }
    Json input{{"plan", {{"date", day}, {"codes", codes}, {"tables", tables}, {"columns_by_table", columns},
            {"data_time_upper_bound", std::string(day) + " 09:35:00"}, {"code_range_page_size", 3},
            {"adaptive_page_size", false}}},
        {"clocks", clocks}, {"stocks", stocks}, {"replay_tables", bindings}};
    const auto input_file = input_root / "input.json";
    pub::durable_bytes(input_file, input.dump(2));
    const Json config{{"schema_version", "sse340-driver-day-v1"}, {"date", day}, {"mode", "replay"},
        {"probe", {{"path", probe.string()}, {"sha256", pub::hash_file(probe).sha256},
            {"dependencies", Json::array({file_binding(core)})}}},
        {"merger", file_binding(merger)}, {"scope", file_binding(scope)}, {"runtime", file_binding(runtime)},
        {"input", file_binding(input_file)}, {"reference", file_binding(reference)},
        {"scratch_root", (work / "hot").string()}, {"artifact_root", (work / "objects").string()},
        {"store", {{"backend", "file"}, {"root", (work / "objects").string()}, {"prefix", "test"}}},
        {"resources", {{"initial_workers", 4}, {"final_workers", 16}, {"heavy_rows", 0},
            {"compute_bytes", 4 * gib}, {"graph_overrides", {{"600839", 600 * mib}}}}}};
    pub::durable_bytes(work / "day.json", config.dump(2));
}

Batch packet_factors(const fs::path& path) {
    const auto packet = arrow::Buffer::FromString(read_bytes(path, stream_max_reply));
    const auto reader = checked(arrow::ipc::RecordBatchStreamReader::Open(std::make_shared<arrow::io::BufferReader>(packet)));
    const auto outer = checked(reader->Next());
    const auto& names = static_cast<const arrow::StringArray&>(*outer->column(0));
    const auto& data = static_cast<const arrow::LargeBinaryArray&>(*outer->column(1));
    for (Integer i = 0; i < names.length(); ++i) {
        if (names.GetView(i) != "factors") continue;
        auto section = arrow::Buffer::FromString(std::string(data.GetView(i)));
        return checked(checked(arrow::ipc::RecordBatchStreamReader::Open(
            std::make_shared<arrow::io::BufferReader>(section)))->Next());
    }
    throw std::runtime_error("missing fixture factors");
}

void readback(const fs::path& path, const fs::path& pages) {
    const auto file = checked(arrow::io::ReadableFile::Open(path.string()));
    const auto parquet = checked(parquet::arrow::OpenFile(file, arrow::default_memory_pool()));
    const auto panel = checked(parquet->ReadTable());
    require(panel->num_columns() == 342 && panel->num_rows() == static_cast<Integer>(codes.size()), "merged panel extent differs");
    for (std::size_t row = 0; row < codes.size(); ++row) {
        const auto& code = codes[row];
        require(checked(panel->column(0)->GetScalar(row))->ToString() == day &&
            checked(panel->column(1)->GetScalar(row))->ToString() == code, "merged panel row identity differs");
        const auto expected = packet_factors(pages / (code + ".arrow"));
        for (int i = 0; i < expected->num_columns(); ++i) {
            const auto& name = expected->schema()->field(i)->name();
            require(panel->field(i + 2)->name() == name, "merged panel field order differs");
            const auto value = static_cast<const arrow::DoubleArray&>(*expected->column(i)).Value(0);
            const auto actual = checked(panel->column(i + 2)->GetScalar(row));
            if (std::isnan(value)) require(!actual->is_valid || std::isnan(static_cast<const arrow::DoubleScalar&>(*actual).value),
                "merged null/NaN differs: " + code + "/" + name);
            else require(actual->is_valid && std::bit_cast<std::uint64_t>(static_cast<const arrow::DoubleScalar&>(*actual).value) ==
                std::bit_cast<std::uint64_t>(value), "merged factor differs: " + code + "/" + name);
        }
    }
    std::cout << "Independent Parquet readback matched " << codes.size() * 340 << " audited factor cells\n";
}

}  // namespace
}  // namespace sse340::driver

int main(int argc, char** argv) {
    using namespace sse340::driver;
    std::signal(SIGPIPE, SIG_IGN);
    try {
        const std::string_view command(argc > 1 ? argv[1] : "");
        if (command == "stream" && argc == 5) stream_test(argv[2], argv[3], argv[4]);
        else if (command == "prepare" && argc == 9) prepare(argv[2], argv[3], argv[4], argv[5], argv[6], argv[7], argv[8]);
        else if (command == "readback" && argc == 4) readback(argv[2], argv[3]);
        else if (command == "calibrated" && argc == 4) {
            auto runtime = Json::parse(read_bytes(argv[2], 64 * mib));
            auto& structural = runtime.at("structural_calibration");
            structural["dates"] = Json::array({day});
            structural.at("parameter_groups").at("f16_priority_scales").at("values")["c_priceprio"] = 314.159;
            runtime["timing_only"] = true;
            pub::durable_bytes(argv[3], runtime.dump());
        } else throw std::invalid_argument("invalid SSE Stage 3 check command");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
