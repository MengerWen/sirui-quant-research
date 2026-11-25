#include "driver.hpp"

#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>

#include <bit>
#include <cmath>
#include <fstream>
#include <iostream>

namespace {
using namespace b2;

std::shared_ptr<arrow::Table> parquet_table(const fs::path& path) {
    const auto input = checked(arrow::io::ReadableFile::Open(path_text(path)));
    auto reader = checked(parquet::arrow::OpenFile(input, arrow::default_memory_pool()));
    return checked(checked(reader->ReadTable())->CombineChunks());
}

std::string file_sha(const fs::path& path) {
    return pub::hash_file(path).sha256;
}

void verify(const fs::path& root, const Json& manifest, const Json& reference, const Json& outcome) {
    const auto day = outcome.at("date").get<std::string>();
    const auto base = root / "day_receipts" / day;
    const auto identity = read_json(root / "run_identity.json");
    require(pub::hash_bytes(pub::canonical_json(identity)).sha256 == outcome.at("run_identity_sha256"),
            "independent run identity differs");
    const auto marker = [&](const std::string& source, const Json& sha) {
        const auto path = base / source / "receipt.json";
        const auto seal = read_json(base / source / "COMMIT.json");
        require(seal.at("receipt_sha256") == sha && file_sha(path) == sha &&
                seal.at("run_identity_sha256") == outcome.at("run_identity_sha256"),
                "independent COMMIT verification failed: " + source);
        const auto receipt = read_json(path);
        for (const auto& row : receipt.at("artifacts")) {
            const auto file = utf8_path(row.at("path").get<std::string>());
            require(file_sha(file) == row.at("sha256") && (!row.contains("bytes") || fs::file_size(file) == row.at("bytes")),
                    "independent artifact verification failed: " + path_text(file));
        }
        return receipt;
    };
    const auto merged_receipt = marker("model328", outcome.at("day_receipt_sha256"));
    const auto load_panel = [&](const Json& receipt) {
        for (const auto& row : receipt.at("artifacts"))
            if (row.at("role") == "panel") return parquet_table(utf8_path(row.at("path").get<std::string>()));
        throw std::runtime_error("no panel after COMMIT");
    };
    const auto merged = load_panel(merged_receipt);
    require(merged->num_columns() == 346 && merged->num_rows() == 3 &&
            merged_receipt.at("source_receipts") == outcome.at("source_receipts"), "merged layer dimensions or receipts differ");
    std::map<std::string, std::shared_ptr<arrow::Table>> panels;
    std::map<std::string, std::vector<std::string>> order;
    for (const auto name : pub::four_sources) {
        const std::string source(name);
        const auto receipt = marker(source, outcome.at("source_receipts").at(source));
        panels[source] = load_panel(receipt);
        order[source] = {"date", "code"};
        require(panels.at(source)->num_rows() == merged->num_rows(), "source result lost a stock");
        if (source == "old") {
            const auto found = std::find_if(receipt.at("artifacts").begin(), receipt.at("artifacts").end(),
                [](const Json& row) {
                    return utf8_path(row.at("path").get<std::string>()).filename() == "acceptance.json";
                });
            require(found != receipt.at("artifacts").end(), "old acceptance data is missing");
            const auto acceptance = read_json(utf8_path(found->at("path").get<std::string>()));
            require(acceptance.at("production_audits").at(0).at("content_sha256") ==
                        reference.at("production_audit_sha256"), "production summary differs");
        }
    }
    const std::array<std::string, 3> stocks{"000001", "000003", "300001"};
    for (std::size_t i = 0; i < stocks.size(); ++i) {
        const auto code = std::static_pointer_cast<arrow::StringArray>(merged->column(1)->chunk(0));
        const auto date = std::static_pointer_cast<arrow::StringArray>(merged->column(0)->chunk(0));
        require(date->GetString(i) == day && code->GetString(i) == stocks[i], "ordered stock keys differ");
    }
    int position = 2;
    std::uint64_t present = 0, missing = 0;
    for (const auto& feature : manifest.at("features")) {
        const auto source = feature.at("source").get<std::string>();
        const auto original = feature.at("original_column").get<std::string>();
        order[source].push_back(original);
        const auto actual = merged->column(position);
        const auto expected = panels.at(source)->GetColumnByName(original);
        require(merged->field(position)->name() == feature.at("model_column") &&
                actual->type()->id() == arrow::Type::DOUBLE && expected && expected->type()->id() == arrow::Type::DOUBLE,
                "merged factor identity differs");
        const auto left = std::static_pointer_cast<arrow::DoubleArray>(expected->chunk(0));
        const auto right = std::static_pointer_cast<arrow::DoubleArray>(actual->chunk(0));
        for (std::int64_t row = 0; row < merged->num_rows(); ++row) {
            require(left->IsNull(row) == right->IsNull(row), "merged missing mask differs");
            if (left->IsNull(row)) ++missing;
            else {
                ++present;
                require(std::bit_cast<std::uint64_t>(left->Value(row)) == std::bit_cast<std::uint64_t>(right->Value(row)),
                        "merged factor value differs");
            }
        }
        ++position;
    }
    for (const auto& [source, table] : panels)
        require(table->ColumnNames() == order[source], "source column order differs");
    require(present && missing && present + missing == 3 * 344, "fixture lost finite or missing coverage");
    const auto f40 = read_json(root / "native_diagnostics" / day / "old-f40-matching-digests.json");
    require(f40 == reference.at("f40_matching_digests"), "frozen F40 edge counts or logical fingerprints differ");
    std::cout << "checked four source SHA-256, merged 344 columns, " << present << " finite, "
              << missing << " missing, F40 and production summary\n";
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string_view(argv[1]) == "--corrupt") {
            std::fstream file(b2::utf8_path(argv[2]), std::ios::in | std::ios::out | std::ios::binary);
            const auto first = file.get();
            b2::require(first != std::char_traits<char>::eof(), "cannot read tamper fixture");
            file.seekp(0);
            file.put(static_cast<char>(first ^ 1));
            file.close();
            b2::require(file.good(), "cannot flip tamper fixture byte");
            return 0;
        }
        b2::require(argc == 5, "expected root, manifest, frozen reference and run outcome");
        verify(b2::utf8_path(argv[1]), b2::read_json(b2::utf8_path(argv[2])),
               b2::read_json(b2::utf8_path(argv[3])), b2::read_json(b2::utf8_path(argv[4])));
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
