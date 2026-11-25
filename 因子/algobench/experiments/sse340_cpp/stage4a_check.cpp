#include "stage4a_clock.hpp"

#include <fstream>
#include <iostream>

namespace sse340::driver {
namespace {

const std::string day = "2024-07-22";
const std::string clock_only = "601999", unmatched_stock = "601998";
constexpr Integer extra_trade = 1'000'000, extra_add = 1'000'080, extra_cancel = 5'000'000'000;
constexpr Integer wide_trade = (Integer{1} << 53) + 3, wide_add = wide_trade + 1, unmatched_trade = wide_trade + 14;

Json json(const fs::path& path) { return Json::parse(read_bytes(path, 64 * mib)); }

Json binding(const fs::path& path) {
    return Json{{"path", path.string()}, {"sha256", pub::hash_file(path).sha256}};
}

void append_tsv(const fs::path& path, const Json& columns, const Json& values) {
    std::ofstream out(path, std::ios::app | std::ios::binary);
    bool first = true;
    for (const auto& field : columns) {
        if (!first) out << '\t';
        first = false;
        out << values.at(field.get<std::string>()).get<std::string>();
    }
    if (!(out << '\n').flush()) throw std::runtime_error("cannot extend signed A1 fixture TSV");
}

void prepare(const fs::path& root) {
    auto config = json(root / "day.json");
    auto input = signed_json(root, config.at("input"));
    auto& plan = input.at("plan");
    plan["codes"].push_back(clock_only);
    plan["codes"].push_back(unmatched_stock);
    auto securities = Json::object();
    for (const auto& [code, settings] : input.at("stocks").items()) securities[code] = settings.at("channel");
    securities[clock_only] = 6;
    securities[unmatched_stock] = 6;
    input["online_clock"] = {{"securities_basis", "all observed equity prefixes"}, {"securities", securities}};
    input.erase("clocks");
    input["resource_ledger"] = {{"path", (root / "ledger").string()}, {"workers", 16}, {"memory_bytes", 100 * gib}};
    const auto write_row = [&](const std::string& name, Integer seq, const char* time, const char* side,
        const std::string& code = clock_only, const std::string& id = "901") {
        const auto& table = input.at("replay_tables").at(name);
        const auto path = resolve(root, table, "path");
        const Json values{{"seq", std::to_string(seq)}, {"code", code}, {"channel_no", "6"},
            {"data_time", day + " " + time}, {"qty", "20"}, {"price", "12.5"}, {"side", side},
            {"order_id", id}, {"bid_id", id}, {"ask_id", id}, {"ord_type", "L"}};
        append_tsv(path, plan.at("columns_by_table").at(name), values);
        input["replay_tables"][name] = binding(path);
    };
    write_row("order", extra_add, "09:34:59.000000001", "B");
    write_row("trade", extra_trade, "09:34:58", "b");
    write_row("trade", extra_trade, "09:34:58", "B");
    write_row("cancel", extra_cancel, "09:34:59.999999999", "B");
    // Exact cutoff, deliberately conflicting with order if it leaks into the axis.
    write_row("cancel", extra_add, "09:35:00", "S");
    write_row("trade", wide_trade, "09:34:59.999999989", "S", clock_only, "905");
    write_row("order", wide_add, "09:34:59.999999990", "S", clock_only, "905");
    write_row("trade", unmatched_trade, "09:34:59.999999998", "B", unmatched_stock, "905");
    const auto path = root / "inputs/online.json";
    pub::durable_bytes(path, input.dump() + "\n");
    config["input"] = binding(path);
    for (const auto mode : {"async", "serial", "clock-fault", "source-fault"}) {
        config["scratch_root"] = (root / mode / "scratch").string();
        // The logical artifact paths are identical. Each run has its own physical object store.
        config["store"]["root"] = (root / mode / "objects").string();
        pub::durable_bytes(root / (std::string(mode) + ".json"), config.dump() + "\n");
    }
}

void clocks(const fs::path& root, const fs::path& objects, const Json& accepted) {
    const auto baseline_config = json(root / "day.json");
    const auto input = signed_json(root, baseline_config.at("input"));
    auto oracle = read_clocks(root, input.at("clocks"), day);
    auto& sixth = oracle.at(6);
    require(sixth.observed.back() < extra_trade, "fixture must place the clock-only stock after scored positions");
    sixth.observed.insert(sixth.observed.end(), {extra_trade, extra_add, extra_cancel, wide_trade, wide_add, unmatched_trade});
    sixth.births.push_back(extra_trade);
    // The unmatched trade promotes add positions to binary64 in the frozen
    // channel join. wide_trade and wide_add then compare equal.
    sixth.births.push_back(unmatched_trade);
    sixth.residuals.push_back(extra_add);
    const auto& receipts = accepted.at("clock_receipts");
    require(receipts.size() == 6, "incomplete channel publication");
    for (const auto& [channel, expected] : oracle) {
        const auto& receipt = receipts.at(std::to_string(channel));
        const auto path = objects / "test/clocks" / day / accepted.at("run_identity_sha256").get<std::string>() /
            clock_filename(day, channel);
        const auto manifest = json(fs::path(path).concat(".json"));
        const auto payload = read_bytes(path, 256 * mib);
        require(ds::sha256(payload) == receipt.at("payload").at("sha256").get<std::string>() &&
            pub::hash_file(fs::path(path).concat(".json")).sha256 == receipt.at("manifest").at("sha256").get<std::string>() &&
            manifest.at("array_encoding").get<std::string>() == "positive_deltas_v1", "incorrect channel payload or manifest signature");
        const auto axis = decode_clock(payload, manifest, day);
        require(axis.number == channel && axis.source_sha == receipt.at("clock_source_sha256").get<std::string>() &&
            axis.observed == expected.observed && axis.births == expected.births && axis.residuals == expected.residuals,
            "restored arrays differ from independent signed channel " + std::to_string(channel));
        if (channel == 6) require(manifest.at("completeness").at("securities") == 3,
            "clock-only stock or normalized duplicate handling differs");
    }
    std::cout << "Six positive_deltas_v1 payloads and three restored int64 arrays per channel matched the oracle\n";
}

void check_mode_parity(const fs::path& root) {
    const auto left = root / "async/objects/test";
    const auto right = root / "serial/objects/test";
    std::size_t files = 0;
    for (const auto& item : fs::recursive_directory_iterator(left)) {
        if (!item.is_regular_file()) continue;
        const auto relative = item.path().lexically_relative(left);
        if (relative.filename() == "completion_timing.json" || relative.filename() == "completion-timing.json" ||
            relative == fs::path("day_receipts") / day / "model328/telemetry.json") continue;
        require(pub::hash_file(item.path()) == pub::hash_file(right / relative),
            "serial/async scientific or receipt bytes differ: " + relative.string());
        ++files;
    }
    require(files >= 30, "missing mode parity assets");
    const auto timing = [&](const fs::path& store) {
        return json(store / "day_receipts" / day / "model328/completion-timing.json").at("stages");
    };
    const auto async = timing(left);
    const auto serial = timing(right);
    require(async.at("clock_score_overlap_ms") > 0.1 && async.at("clock_source_overlap_ms") > 0.1 &&
        async.at("source_parallel_overlap_ms") > 0.1 && serial.at("overlap_saved_ms") < 1e-6,
        "the pipeline did not overlap clock publication, scoring and source publication");
    for (const auto field : {"extract_ms", "clock_build_ms", "clock_encode_ms", "clock_publish_verify_ms",
         "score_ms", "source_publish_ms", "merge_ms", "final_verify_ms", "external_io_floor_ms"})
        require(async.at(field) > 0 && serial.at(field) > 0, "missing measured Stage 4A timing");
    require(async.at("external_io_includes_clock_build") == false, "I/O floor includes building");
    const auto telemetry = json(left / "day_receipts" / day / "model328/telemetry.json");
    const auto& ledger = telemetry.at("resource_ledger");
    require(ledger.at("peak_slots") == 16 && ledger.at("peak_reserved_bytes") <= 100 * gib &&
        telemetry.at("pending_packet_peak_bytes") > 0 &&
        telemetry.at("pending_packet_peak_bytes") <= 4 * gib, "pipeline resource admission differs");
    std::cout << "Account ledger peak " << ledger.at("peak_slots") << " slots / "
              << ledger.at("peak_reserved_bytes") << " reserved bytes; largest pending IPC buffer "
              << telemetry.at("pending_packet_peak_bytes") << " bytes\n";
    std::cout << "Byte parity across " << files << " compared objects including day COMMIT, clocks and Parquet audits\n"
              << "serial " << serial.dump() << "\nasync " << async.dump() << '\n';
}

}  // namespace
}  // namespace sse340::driver

int main(int argc, char** argv) {
    using namespace sse340::driver;
    try {
        const std::string_view command(argc > 1 ? argv[1] : "");
        if (command == "prepare" && argc == 3) prepare(argv[2]);
        else if (command == "clocks" && argc == 5) clocks(argv[2], argv[3], json(argv[4]));
        else if (command == "parity" && argc == 3) check_mode_parity(argv[2]);
        else throw std::invalid_argument("invalid Stage 4A check command");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
