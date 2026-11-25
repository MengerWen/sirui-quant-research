#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/ipc/api.h>
#include <json.hpp>
#include <openssl/evp.h>

#include <array>
#include <bit>
#include <cmath>
#include <fstream>
#include <iostream>
#include <map>
#include <stdexcept>
#include <string_view>

namespace {

using Json = nlohmann::json;
using Batch = std::shared_ptr<arrow::RecordBatch>;

template<class T>
T checked(arrow::Result<T> result) {
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return std::move(result).ValueUnsafe();
}

void verify(bool condition, std::string_view message) {
    if (!condition) throw std::runtime_error(std::string(message));
}

Batch read_batch(std::shared_ptr<arrow::io::InputStream> input) {
    auto reader = checked(arrow::ipc::RecordBatchStreamReader::Open(std::move(input)));
    auto first = checked(reader->Next());
    verify(first && !checked(reader->Next()), "expected one Arrow record batch");
    return first;
}

std::map<std::string_view, Batch> sections(const Batch& outer) {
    const auto& names = static_cast<const arrow::StringArray&>(*outer->column(0));
    const auto& payloads = static_cast<const arrow::LargeBinaryArray&>(*outer->column(1));
    std::map<std::string_view, Batch> result;
    for (std::int64_t i = 0; i < outer->num_rows(); ++i) {
        auto buffer = payloads.GetView(i);
        auto reader = std::make_shared<arrow::io::BufferReader>(std::make_shared<arrow::Buffer>(buffer));
        verify(result.emplace(names.GetView(i), read_batch(reader)).second, "duplicate Arrow section");
    }
    return result;
}

std::string factor_sha256(const Batch& batch, int count) {
    static_assert(std::endian::native == std::endian::little);
    verify(batch->num_rows() == 1 && batch->num_columns() == count, "factor panel shape differs");
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> digest(EVP_MD_CTX_new(), EVP_MD_CTX_free);
    verify(digest && EVP_DigestInit_ex(digest.get(), EVP_sha256(), nullptr) == 1, "SHA-256 init");
    for (int i = 0; i < count; ++i) {
        const auto& name = batch->schema()->field(i)->name();
        const auto& col = *batch->column(i);
        verify(col.type_id() == arrow::Type::DOUBLE && !col.IsNull(0), "factor values must be binary64");
        const auto value = static_cast<const arrow::DoubleArray&>(col).Value(0);
        verify(EVP_DigestUpdate(digest.get(), name.c_str(), name.size() + 1) == 1, "SHA-256 factor field");
        verify(EVP_DigestUpdate(digest.get(), &value, sizeof(value)) == 1, "SHA-256 factor bits");
    }
    std::array<unsigned char, 32> raw{};
    unsigned length = 0;
    verify(EVP_DigestFinal_ex(digest.get(), raw.data(), &length) == 1 && length == raw.size(), "SHA-256 final");
    constexpr std::string_view digits = "0123456789abcdef";
    std::string output;
    for (auto b : raw) {
        output += digits[b >> 4];
        output += digits[b & 15];
    }
    return output;
}

template<class Column>
const Column& field(const Batch& batch, std::string_view name) {
    const auto column = batch->GetColumnByName(std::string(name));
    verify(column != nullptr, name);
    return static_cast<const Column&>(*column);
}

void check_result(const std::map<std::string_view, Batch>& output, const Json& expected, bool detailed) {
    constexpr std::array sizes{std::pair{"factors", 340}, std::pair{"old", 272}, std::pair{"cancel_buy", 24},
        std::pair{"cancel_sell", 24}, std::pair{"depth", 20}, std::pair{"proxies", 142}};
    for (const auto& [name, count] : sizes)
        verify(factor_sha256(output.at(name), count) == expected.at("factors").at(name).get<std::string>(),
            std::string(name) + " field order or binary64 values differ from FormalFactorEngine");
    const auto& summary = output.at("order_audit_summary");
    verify(field<arrow::StringArray>(summary, "content_sha256").GetView(0) == expected.at("content_sha256").get<std::string>(),
        "verify_in_memory_order_audits content_sha256 differs");
    const auto receipt = Json::parse(field<arrow::StringArray>(summary, "verification_json").GetView(0));
    verify(receipt.at("content_sha256") == expected.at("content_sha256") && receipt.at("passed") == true,
        "order verification payload differs");
    const auto& digests = output.at("order_audit_fingerprints");
    const auto& names = field<arrow::StringArray>(digests, "kind");
    const auto& counts = field<arrow::Int64Array>(digests, "row_count");
    const auto& hashes = field<arrow::StringArray>(digests, "logical_fingerprint");
    verify(digests->num_rows() == 4, "missing audit table fingerprints");
    for (std::int64_t row = 0; row < digests->num_rows(); ++row) {
        const auto name = names.GetView(row);
        const auto& audit = expected.at("tables").at(name);
        verify(counts.Value(row) == audit.at("row_count").get<std::int64_t>()
            && hashes.GetView(row) == audit.at("logical_fingerprint").get<std::string>(),
            std::string(name) + " differs from frozen Python ordered audit table");
        if (detailed) verify(output.at(name)->num_rows() == counts.Value(row), "detailed audit row coverage differs");
    }
    verify(output.at("order_maxima")->num_rows() == expected.at("tables").at("raw_consensus_orders").at("row_count").get<std::int64_t>(),
        "order_maxima row coverage differs");
    const auto& matching = output.at("matching");
    const auto& reference = expected.at("matching");
    for (auto it = reference.begin(); it != reference.end(); ++it) {
        const bool same = it->is_number_float()
            ? std::bit_cast<std::uint64_t>(field<arrow::DoubleArray>(matching, it.key()).Value(0))
                == std::bit_cast<std::uint64_t>(it->get<double>())
            : field<arrow::Int64Array>(matching, it.key()).Value(0) == it->get<std::int64_t>();
        verify(same, it.key() + " differs from frozen matching telemetry");
    }
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 5) throw std::invalid_argument("stage2d_check OUTPUT EXPECTED.json CODE MODE");
        const auto batch = read_batch(checked(arrow::io::ReadableFile::Open(argv[1])));
        const auto output = sections(batch);
        if (std::string_view(argv[4]) == "excluded") {
            verify(field<arrow::StringArray>(output.at("audits"), "status").GetView(0) == "excluded",
                "phase exclusion did not propagate");
            const auto& factors = output.at("factors");
            verify(factors->num_columns() == 340, "excluded stock must preserve full schema");
            for (const auto& column : factors->columns())
                verify(std::bit_cast<std::uint64_t>(static_cast<const arrow::DoubleArray&>(*column).Value(0))
                    == 0x7ff8000000000000ULL, "excluded stock must emit canonical missing factors");
            verify(!output.contains("order_audit_summary"), "excluded stock has a scientific verification receipt");
        } else {
            std::ifstream file(argv[2]);
            const auto expected = Json::parse(file);
            check_result(output, expected.at(argv[3]), std::string_view(argv[4]) == "detailed");
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
