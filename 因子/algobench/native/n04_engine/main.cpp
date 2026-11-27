#include "replay.hpp"

#include <array>
#include <fstream>
#include <iostream>

namespace {
using namespace n04;
constexpr Text input_schema = "n04-offline-input-v1";
constexpr Text receipt_schema = "n04-offline-receipt-v1";
constexpr std::array artifacts{"events", "orders", "positions", "daily", "market", "costs"};

Json signed_json(const fs::path& path, Text hash) {
    const auto size = fs::file_size(path);
    require(size > 0 && size <= (1ULL << 20), "Manifest or receipt exceeds 1 MiB");
    const auto data = signed_payload(path, hash, size);
    return Json::parse(data->data(), data->data() + data->size());
}

Json artifact_records(const fs::path& directory) {
    Json records = Json::object();
    for (auto name : artifacts) {
        const auto path = directory / (std::string(name) + ".parquet");
        records[name] = {{"bytes", fs::file_size(path)}, {"sha256", sha256(path)}};
    }
    return records;
}

Json check_receipt(const fs::path& out, const std::string& hash) {
    const auto receipt = signed_json(out / "receipt.json", hash);
    require(receipt.at("schema").get_ref<const std::string&>() == receipt_schema, "Unknown receipt schema");
    require(receipt.at("artifacts") == artifact_records(out), "Receipt artifact identity differs");
    require(receipt.at("audit") == verify(out), "Receipt audit differs");
    return receipt;
}

template<class MakeReceipt>
Json publish(const fs::path& out, MakeReceipt make_receipt) {
    require(out.has_filename() && !fs::exists(out), "Output directory must be new");
    auto staging = out;
    staging += ".staging";
    require(fs::create_directory(staging), "Output staging directory already exists");
    try {
        const auto receipt = make_receipt(staging);
        const auto path = staging / "receipt.json";
        std::ofstream output(path, std::ios::binary);
        output << receipt.dump() << '\n';
        output.close();
        require(output.good(), "Cannot persist audit receipt");
        const auto receipt_hash = sha256(path);
        require(signed_json(path, receipt_hash) == receipt, "Cannot read back audit receipt");
        require(!fs::exists(out), "Output already exists");
        fs::rename(staging, out);
        return {{"receipt_sha256", receipt_hash}, {"receipt", receipt}};
    } catch (...) {
        std::error_code error;
        fs::remove_all(staging, error);
        if (error) std::cerr << "Staging retained: " << path_text(staging) << '\n';
        throw;
    }
}

void run(const fs::path& input, Text hash, const fs::path& out) {
    const auto manifest = signed_json(input, hash);
    require(manifest.at("schema").get_ref<const std::string&>() == input_schema, "Unknown offline input schema");
    const auto result = publish(out, [&](const fs::path& staging) {
        const auto reference_audit = replay(manifest, input.parent_path(), staging);
        const auto audit = verify(staging);
        const Json records = artifact_records(staging);
        std::size_t bytes = 0;
        for (const auto& file : records) bytes += file.at("bytes").get<std::size_t>();
        require(bytes <= (256ULL << 20), "Ledger exceeds the 256 MiB output envelope");
        return Json{{"schema", receipt_schema}, {"input_sha256", hash}, {"audit", audit},
                    {"reference_audit", reference_audit}, {"artifacts", records}};
    });
    std::cout << Json{{"receipt_sha256", result.at("receipt_sha256")},
                     {"audit", result.at("receipt").at("audit")}}.dump() << '\n';
}

void run_simulation(const fs::path& input, Text hash, const fs::path& config_path, const fs::path& out) {
    const auto manifest = signed_json(input, hash);
    const auto config_hash = sha256(config_path);
    const auto config = signed_json(config_path, config_hash);
    const auto result = publish(out, [&](const fs::path& staging) {
        auto receipt = simulate(manifest, input.parent_path(), config, staging);
        receipt["schema"] = "n04-six-axis-receipt-v2";
        receipt["input_sha256"] = hash;
        receipt["config_sha256"] = config_hash;
        receipt["configuration"] = config;
        receipt["audit"] = verify_v2(staging, receipt);
        return receipt;
    });
    std::cout << Json{{"receipt_sha256", result.at("receipt_sha256")}}.dump() << '\n';
}
}  // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv)
#else
int main(int argc, char** argv)
#endif
{
    try {
        if (argc == 5 && path_text(argv[1]) == "replay") {
            run(argv[2], path_text(argv[3]), argv[4]);
        } else if (argc == 6 && path_text(argv[1]) == "simulate") {
            run_simulation(argv[2], path_text(argv[3]), argv[4], argv[5]);
        } else if ((argc == 3 || argc == 4) && path_text(argv[1]) == "verify") {
            const fs::path root(argv[2]);
            const auto hash = argc == 4 ? path_text(argv[3]) : sha256(root / "receipt.json");
            const auto receipt = check_receipt(root, hash);
            std::cout << Json{{"receipt_sha256", hash}, {"audit", receipt.at("audit")}}.dump() << '\n';
        } else if ((argc == 3 || argc == 4) && path_text(argv[1]) == "verify-v2") {
            const fs::path root(argv[2]);
            const auto hash = argc == 4 ? path_text(argv[3]) : sha256(root / "receipt.json");
            const auto receipt = signed_json(root / "receipt.json", hash);
            const auto audit = verify_v2(root, receipt);
            require(receipt.at("audit") == audit, "Receipt v2 audit differs");
            std::cout << Json{{"receipt_sha256", hash}, {"audit", audit}}.dump() << '\n';
        } else {
            throw std::invalid_argument("usage: n04_engine replay MANIFEST SHA256 NEW_OUTPUT | verify OUTPUT [SHA256]"
                                        " | simulate MANIFEST SHA256 CONFIG NEW_OUTPUT | verify-v2 OUTPUT [SHA256]");
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "n04_engine: " << error.what() << '\n';
        return 1;
    }
}
