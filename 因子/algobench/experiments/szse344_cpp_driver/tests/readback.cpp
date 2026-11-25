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

void compare_panels(const fs::path& audit, const fs::path& fast) {
    const auto left = parquet_table(audit), right = parquet_table(fast);
    require(left->schema()->Equals(*right->schema(), true) && left->num_columns() == 346 &&
        left->num_rows() == right->num_rows(), "fast and audit panel schema, metadata or coverage differ");
    std::size_t values = 0, missing = 0, positive_zero = 0, negative_zero = 0;
    for (int i = 0; i < left->num_columns(); ++i) {
        const auto a = left->column(i)->chunk(0);
        const auto b = right->column(i)->chunk(0);
        if (i < 2) {
            require(a->Equals(*b), "fast stock-day order differs");
            continue;
        }
        const auto& x = static_cast<const arrow::DoubleArray&>(*a);
        const auto& y = static_cast<const arrow::DoubleArray&>(*b);
        for (std::int64_t row = 0; row < a->length(); ++row) {
            require(x.IsNull(row) == y.IsNull(row), "fast factor missing mask differs");
            if (x.IsNull(row)) {
                ++missing;
                continue;
            }
            const auto bits = std::bit_cast<std::uint64_t>(x.Value(row));
            require(bits == std::bit_cast<std::uint64_t>(y.Value(row)),
                "nonzero ULP or changed bit pattern at " + left->field(i)->name() + "/" + std::to_string(row));
            ++values;
            positive_zero += bits == 0;
            negative_zero += bits == (UINT64_C(1) << 63);
        }
    }
    require(values && missing, "both finite and missing factors must be represented");
    std::cout << "0 differing bits, 344 factors, " << left->num_rows() << " rows, " << values
        << " finite values (" << positive_zero << " positive and " << negative_zero << " negative zeros), "
        << missing << " missing positions, exact Arrow schema and pandas metadata\n";
}

Json signatures(const fs::path& panel) {
    const auto table = parquet_table(panel);
    require(table->num_columns() == 346, "signed reference requires a 344-column panel");
    const auto& codes = static_cast<const arrow::StringArray&>(*table->column(1)->chunk(0));
    Json result = Json::object();
    for (std::int64_t i = 0; i < table->num_rows(); ++i) {
        FactorRow row;
        for (std::size_t j = 0; j < row.size(); ++j) {
            const auto& values = static_cast<const arrow::DoubleArray&>(*table->column(j + 2)->chunk(0));
            row[j] = values.IsNull(i) ? missing_factor() : values.Value(i);
        }
        result[codes.GetString(i)] = factor_row_sha256(row);
    }
    return result;
}

Json input_signatures(const fs::path& path) {
    const auto input = read_json(path);
    const auto plan = ds::Plan::from_json(input.at("plan"));
    std::map<std::string, fs::path> tables;
    for (const auto& table : plan.tables)
        tables[table.name] = path.parent_path() / utf8_path(input.at("replay_tables").at(table.name).get<std::string>());
    Json result = Json::object();
    ds::stream(plan, ds::replay_source(tables), [&](ds::Stock stock) {
        result[stock.code] = ds::identities_sha256(ds::input_identities(stock));
    });
    return result;
}

void signed_zero_roundtrip(const fs::path& panel) {
    std::array<FactorRow, 3> rows{};
    rows[1].fill(-0.0);
    rows[2].fill(missing_factor());
    std::vector<std::string> names;
    for (std::size_t i = 0; i < rows.front().size(); ++i) names.push_back("factor_" + std::to_string(i));
    auto data = encode_panel("2024-01-02", {"000001", "000003", "300001"}, names, rows);
    pub::durable_bytes(panel, {reinterpret_cast<const char*>(data->data()), static_cast<std::size_t>(data->size())});
    const auto observed = signatures(panel);
    const std::array codes{"000001", "000003", "300001"};
    for (std::size_t i = 0; i < codes.size(); ++i)
        require(observed.at(codes[i]).get<std::string>() == factor_row_sha256(rows[i]),
            "Parquet changed a signed zero or missing mask");
}

void verify(const fs::path& root, const Json& manifest, const Json& reference, const Json& outcome) {
    const auto day = outcome.at("date").get<std::string>();
    const auto base = root / "day_receipts" / day;
    const auto identity = read_json(root / "run_identity.json");
    require(pub::hash_bytes(pub::canonical_json(identity)).sha256 == outcome.at("run_identity_sha256").get<std::string>(),
            "independent run identity differs");
    const auto marker = [&](const std::string& source, const Json& sha) {
        const auto path = base / source / "receipt.json";
        const auto seal = read_json(base / source / "COMMIT.json");
        require(seal.at("receipt_sha256") == sha && file_sha(path) == sha.get<std::string>() &&
                seal.at("run_identity_sha256") == outcome.at("run_identity_sha256"),
                "independent COMMIT verification failed: " + source);
        const auto receipt = read_json(path);
        for (const auto& row : receipt.at("artifacts")) {
            const auto file = utf8_path(row.at("path").get<std::string>());
            require(file_sha(file) == row.at("sha256").get<std::string>() && (!row.contains("bytes") || fs::file_size(file) == row.at("bytes")),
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
        require(merged->field(position)->name() == feature.at("model_column").get<std::string>() &&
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
        if (argc == 4 && std::string_view(argv[1]) == "--compare-panels") {
            compare_panels(b2::utf8_path(argv[2]), b2::utf8_path(argv[3]));
            return 0;
        }
        if (argc == 3 && std::string_view(argv[1]) == "--panel-signatures") {
            std::cout << signatures(b2::utf8_path(argv[2])).dump() << '\n';
            return 0;
        }
        if (argc == 3 && std::string_view(argv[1]) == "--input-signatures") {
            std::cout << input_signatures(b2::utf8_path(argv[2])).dump() << '\n';
            return 0;
        }
        if (argc == 3 && std::string_view(argv[1]) == "--signed-zero") {
            signed_zero_roundtrip(b2::utf8_path(argv[2]));
            return 0;
        }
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
