#include "driver.hpp"
#include "opening_scored_orders.hpp"
#include "sse_page_envelope.hpp"

#include <parquet/arrow/writer.h>

#include <bit>
#include <cmath>
#include <cstring>
#include <fstream>

namespace sse340::driver {

std::string read_bytes(const fs::path& path, std::size_t limit) {
    std::ifstream stream(path, std::ios::binary | std::ios::ate);
    const auto size = stream.tellg();
    if (size < 0 || static_cast<std::uint64_t>(size) > limit)
        throw std::runtime_error("invalid file extent: " + path.string());
    std::string bytes(size, '\0');
    stream.seekg(0);
    if (!stream.read(bytes.data(), size) || stream.peek() != std::char_traits<char>::eof())
        throw std::runtime_error("file extent changed: " + path.string());
    return bytes;
}

fs::path resolve(const fs::path& directory, const Json& object, const char* field) {
    const auto value = object.at(field).get<std::string>();
    require(!value.empty(), std::string("empty path: ") + field);
    return fs::weakly_canonical(directory / value);
}

fs::path signed_path(const fs::path& directory, const Json& binding) {
    const auto path = resolve(directory, binding, "path");
    ds::verify_sha256(pub::hash_file(path).sha256, binding.at("sha256").get<std::string>());
    return path;
}

Json signed_json(const fs::path& directory, const Json& binding) {
    const auto bytes = read_bytes(resolve(directory, binding, "path"), 64 * mib);
    ds::verify_sha256(ds::sha256(bytes), binding.at("sha256").get<std::string>());
    return Json::parse(bytes);
}

std::string digest(const Json& value) {
    return ds::sha256(pub::canonical_json(value));
}

namespace {

Batch read_batch(std::string_view bytes) {
    const auto reader = std::make_shared<arrow::io::BufferReader>(std::make_shared<arrow::Buffer>(bytes));
    auto options = arrow::ipc::IpcReadOptions::Defaults();
    options.ensure_alignment = arrow::ipc::Alignment::kDataTypeSpecificAlignment;
    options.use_threads = false;
    const auto ipc = checked(arrow::ipc::RecordBatchStreamReader::Open(reader, options));
    auto batch = checked(ipc->Next());
    require(batch && !checked(ipc->Next()) && checked(reader->Tell()) == static_cast<Integer>(bytes.size()),
        "expected one complete Arrow batch");
    check(batch->ValidateFull());
    return batch;
}

template<class T>
const T& field(const Batch& batch, std::string_view name) {
    const auto col = batch->GetColumnByName(std::string(name));
    const auto* result = dynamic_cast<const T*>(col.get());
    require(result && !result->null_count(), "missing packet column " + std::string(name));
    return *result;
}

std::map<std::string, std::string_view, std::less<>> sections(const Batch& outer) {
    require(outer->num_columns() == 2 && outer->num_rows() <= 64, "invalid outer packet schema");
    const auto& names = field<arrow::StringArray>(outer, "section");
    const auto& data = field<arrow::LargeBinaryArray>(outer, "ipc");
    std::map<std::string, std::string_view, std::less<>> result;
    for (Integer i = 0; i < outer->num_rows(); ++i)
        require(result.emplace(names.GetView(i), data.GetView(i)).second, "duplicate Arrow packet section");
    return result;
}

Json scalar_row(const Batch& batch) {
    require(batch->num_rows() == 1, "stock audit must have one row");
    Json result = Json::object();
    for (const auto& field : batch->schema()->fields()) {
        const auto& name = field->name();
        const auto source = batch->GetColumnByName(name);
        require(source && !source->IsNull(0), "missing stock audit field " + name);
        switch (source->type_id()) {
        case arrow::Type::STRING: result[name] = static_cast<const arrow::StringArray&>(*source).GetView(0); break;
        case arrow::Type::INT64: result[name] = static_cast<const arrow::Int64Array&>(*source).Value(0); break;
        case arrow::Type::DOUBLE: result[name] = static_cast<const arrow::DoubleArray&>(*source).Value(0); break;
        default: throw std::invalid_argument("unsupported stock audit field " + name);
        }
    }
    return result;
}

using FactorBits = std::map<std::string, std::uint64_t>;
Json factor_row(const Batch& batch, const std::vector<std::string>& names, FactorBits& seen, bool compare,
    std::string& hash) {
    require(batch->num_rows() == 1 && batch->schema()->field_names() == names, "stock factor axis differs");
    std::string signed_bytes;
    Json values = Json::array();
    for (const auto& name : names) {
        const auto value = field<arrow::DoubleArray>(batch, name).Value(0);
        const auto bits = std::bit_cast<std::uint64_t>(value);
        require(!std::isinf(value), "stock factor contains infinity");
        if (compare) require(seen.at(name) == bits, "merged factor differs from source " + name);
        else require(seen.emplace(name, bits).second, "source factor overlaps another bank");
        signed_bytes.append(name).push_back('\0');
        signed_bytes.append(reinterpret_cast<const char*>(&bits), sizeof(bits));
        values.push_back(std::isnan(value) ? Json(nullptr) : Json(value));
    }
    hash = ds::sha256(signed_bytes);
    return values;
}

Json verification(const Batch& summary, const Batch& fingerprints, const Batch& maxima, const std::string& code,
    const std::string& day) {
    require(summary->num_rows() == 1 && fingerprints->num_rows() == 4, "incomplete order audit receipt");
    auto receipt = Json::parse(field<arrow::StringArray>(summary, "verification_json").GetView(0));
    const auto sha = receipt.at("content_sha256").get<std::string>();
    require(sha == field<arrow::StringArray>(summary, "content_sha256").GetView(0) && receipt.at("passed") == true &&
        receipt.at("code").get<std::string>() == code && receipt.at("date").get<std::string>() == day &&
        receipt.at("schema_version").get<std::string>() == "formal-order-audit-memory-verification-v1", "order receipt identity differs");
    receipt.erase("content_sha256");
    ds::verify_sha256(digest(receipt), sha);
    receipt["content_sha256"] = sha;
    const auto& names = field<arrow::StringArray>(fingerprints, "kind");
    const auto& hashes = field<arrow::StringArray>(fingerprints, "logical_fingerprint");
    const auto& rows = field<arrow::Int64Array>(fingerprints, "row_count");
    std::set<std::string> expected{"raw_consensus_orders", "f63_scale_comparison", "response_template_winners", "f40_matching_edges"};
    for (Integer i = 0; i < fingerprints->num_rows(); ++i) {
        const std::string name(names.GetView(i));
        const auto& table = receipt.at("tables").at(name);
        require(expected.erase(name) == 1 && rows.Value(i) >= 0 && rows.Value(i) == table.at("row_count") &&
            rows.Value(i) == receipt.at("row_counts").at(name) && table.at("passed") == true &&
            table.at("logical_fingerprint").get<std::string>() == hashes.GetView(i), "order audit fingerprint differs");
    }
    require(maxima->num_rows() == receipt.at("row_counts").at("raw_consensus_orders"), "order maxima row coverage differs");
    return receipt;
}

std::shared_ptr<arrow::Schema> panel_schema(const arrow::FieldVector& fields) {
    Json columns = Json::array();
    for (const auto& field : fields) {
        const bool text = field->type()->id() == arrow::Type::STRING;
        columns.push_back({{"name", field->name()}, {"field_name", field->name()},
            {"pandas_type", text ? "unicode" : "float64"}, {"numpy_type", text ? "object" : "float64"},
            {"metadata", nullptr}});
    }
    const Json metadata{{"columns", columns}, {"index_columns", Json::array()}, {"column_indexes", Json::array()},
        {"creator", {{"library", "sse340_driver"}, {"version", "1"}}}, {"pandas_version", "3.0.3"}};
    return arrow::schema(fields, arrow::key_value_metadata({"pandas"}, {metadata.dump()}));
}

void append_keys(const std::string& day, const ds::Codes& codes, arrow::ArrayVector& arrays) {
    arrow::StringBuilder dates, symbols;
    for (const auto& code : codes) {
        check(dates.Append(day));
        check(symbols.Append(code));
    }
    arrays.push_back(checked(dates.Finish()));
    arrays.push_back(checked(symbols.Finish()));
}

}  // namespace

std::shared_ptr<arrow::Buffer> contiguous_stock(const ds::Envelope& pages) {
    require(pages.size > 0 && pages.size <= max_envelope_bytes, "invalid SHPAGES1 stock size");
    auto data = checked(arrow::AllocateBuffer(static_cast<std::int64_t>(pages.size)));
    std::size_t offset = 0;
    for (const auto& segment : pages.segments) {
        const auto size = static_cast<std::size_t>(segment->size());
        require(size <= pages.size - offset, "SHPAGES1 segment exceeds total size");
        std::memcpy(data->mutable_data() + offset, segment->data(), size);
        offset += size;
    }
    require(offset == pages.size, "SHPAGES1 segment coverage differs");
    return std::shared_ptr<arrow::Buffer>(std::move(data));
}

std::string factor_row_sha(const OpeningFactorRow& row, const std::vector<std::string>& columns) {
    require(columns.size() == row.size(), "fast factor axis differs");
    std::string bytes;
    for (std::size_t i = 0; i < row.size(); ++i) {
        const auto bits = std::bit_cast<std::uint64_t>(row[i]);
        require(!std::isinf(row[i]), "stock factor contains infinity");
        bytes.append(columns[i]).push_back('\0');
        bytes.append(reinterpret_cast<const char*>(&bits), sizeof(bits));
    }
    return ds::sha256(bytes);
}

OpeningFactorRow decode_factor_row(std::string_view bytes, const Columns& columns, const std::string& code,
    const Window& window, Integer channel, const std::string& clock_sha) {
    const auto packet = read_batch(bytes);
    const auto parts = sections(packet);
    const auto audit = scalar_row(read_batch(parts.at("audits")));
    require(audit.at("code").get<std::string>() == code && audit.at("day_ns") == window.day &&
        audit.at("channel_no") == channel && audit.at("clock_source_sha256").get<std::string>() == clock_sha &&
        audit.at("runtime_sha256").get<std::string>() == frozen_runtime_sha256, "fast subprocess stock identity differs");
    const auto batch = read_batch(parts.at("factors"));
    const auto& names = columns.at("factors");
    OpeningFactorRow row;
    require(names.size() == row.size() && batch->num_rows() == 1 &&
        batch->schema()->field_names() == names, "fast subprocess factor axis differs");
    for (std::size_t i = 0; i < row.size(); ++i)
        row[i] = field<arrow::DoubleArray>(batch, names[i]).Value(0);
    return row;
}

Json decode_stock(std::string_view bytes, const Columns& columns, const std::string& code,
    const Window& window, Integer channel, const std::string& clock_sha) {
    const auto packet = read_batch(bytes);
    const auto parts = sections(packet);
    const auto audits = scalar_row(read_batch(parts.at("audits")));
    require(audits.at("code").get<std::string>() == code && audits.at("day_ns") == window.day && audits.at("channel_no") == channel &&
        audits.at("clock_source_sha256").get<std::string>() == clock_sha && audits.at("runtime_sha256").get<std::string>() == frozen_runtime_sha256,
        "stock response date, symbol, runtime or channel identity differs");
    Json result{{"audit", audits}, {"matching", scalar_row(read_batch(parts.at("matching")))}};
    std::string sha;
    FactorBits seen;
    for (const auto source : pub::four_sources) {
        const std::string name(source);
        result["panels"][name] = factor_row(read_batch(parts.at(name)), columns.at(name), seen, false, sha);
        result["factors"][name] = sha;
    }
    (void)factor_row(read_batch(parts.at("factors")), columns.at("factors"), seen, true, sha);
    result["factors"]["factors"] = sha;
    const auto& old = columns.at("old");
    (void)factor_row(read_batch(parts.at("proxies")),
        {old.begin() + 2 * opening_base_ids.size(), old.end()}, seen, true, sha);
    result["factors"]["proxies"] = sha;
    if (parts.contains("order_audit_summary")) {
        result["verification"] = verification(read_batch(parts.at("order_audit_summary")),
            read_batch(parts.at("order_audit_fingerprints")), read_batch(parts.at("order_maxima")),
            code, opening_date(window.day));
    } else {
        require(!parts.contains("order_audit_fingerprints") && !parts.contains("order_maxima"),
            "partial order audit summary");
        result["verification"] = nullptr;
    }
    return result;
}

void write_parquet(const fs::path& path, const std::string& day, const ds::Codes& codes,
    const std::map<std::string, Json>& stocks, std::string_view source,
    const std::vector<std::string>& factor_columns, bool audit) {
    arrow::ArrayVector arrays;
    arrow::FieldVector fields{arrow::field("date", arrow::utf8()), arrow::field("code", arrow::utf8())};
    append_keys(day, codes, arrays);
    if (audit) {
        arrow::StringBuilder evidence;
        for (const auto& code : codes) {
            const auto& result = stocks.at(code).at("result");
            Json item = result.at("audit");
            item["factor_sha256"] = result.at("factors").at(source);
            if (source == "old") {
                item["matching"] = result.at("matching");
                item["verification"] = result.at("verification");
            }
            check(evidence.Append(item.dump()));
        }
        fields.push_back(arrow::field("evidence_json", arrow::utf8()));
        arrays.push_back(checked(evidence.Finish()));
    } else {
        for (std::size_t i = 0; i < factor_columns.size(); ++i) {
            arrow::DoubleBuilder values;
            for (const auto& code : codes) {
                const auto& value = stocks.at(code).at("result").at("panels").at(source).at(i);
                if (value.is_null()) check(values.AppendNull());
                else check(values.Append(value.get<double>()));
            }
            fields.push_back(arrow::field(factor_columns[i], arrow::float64()));
            arrays.push_back(checked(values.Finish()));
        }
    }
    const auto file = checked(arrow::io::FileOutputStream::Open(path.string()));
    // A2's unchanged merger reads flat pandas dtype metadata from Parquet.
    // Emit the metadata directly through Arrow with no pandas runtime.
    const auto table = arrow::Table::Make(panel_schema(fields), arrays);
    const auto properties = parquet::WriterProperties::Builder().compression(parquet::Compression::SNAPPY)->build();
    const auto arrow_properties = parquet::ArrowWriterProperties::Builder().store_schema()->build();
    check(parquet::arrow::WriteTable(*table, arrow::default_memory_pool(), file, 64 * 1024, properties, arrow_properties));
    check(file->Close());
}

std::shared_ptr<arrow::Buffer> fast_parquet(const std::string& day, const ds::Codes& codes,
    const std::vector<std::string>& columns, const std::vector<OpeningFactorRow>& rows,
    std::span<const PublicQvAudit> public_audits) {
    require(codes.size() == rows.size() && columns.size() == OpeningFactorRow{}.size()
        && (public_audits.empty() || public_audits.size() == rows.size()), "invalid fast panel dimensions");
    arrow::ArrayVector arrays;
    arrow::FieldVector fields{arrow::field("date", arrow::utf8()), arrow::field("code", arrow::utf8())};
    append_keys(day, codes, arrays);
    const auto append = [&](const std::string& name, const auto& input, const auto& project) {
        arrow::DoubleBuilder values;
        check(values.Reserve(rows.size()));
        for (const auto& row : input) {
            const double value = project(row);
            require(!std::isinf(value), "stock factor contains infinity");
            if (std::isnan(value)) values.UnsafeAppendNull();
            else values.UnsafeAppend(value);
        }
        fields.push_back(arrow::field(name, arrow::float64()));
        arrays.push_back(checked(values.Finish()));
    };
    for (std::size_t i = 0; i < columns.size(); ++i)
        append(columns[i], rows, [&](const auto& row) { return row[i]; });
    if (!public_audits.empty()) {
        append("pure_t_orders", public_audits, [](const auto& row) { return row.depth.pure_t_orders; });
        append("pure_t_exhausted_orders", public_audits, [](const auto& row) { return row.depth.pure_t_exhausted_orders; });
        for (std::size_t i = 0; i < PublicAggressiveness::names.size(); ++i) {
            for (std::size_t side = 0; side < 2; ++side) {
                append("public_aggressiveness_" + std::string(PublicAggressiveness::names[i]) + (side ? "_sell" : "_buy"),
                    public_audits, [&](const auto& row) { return row.aggressiveness.side[side][i]; });
            }
        }
    }
    const auto table = arrow::Table::Make(panel_schema(fields), arrays);
    auto sink = checked(arrow::io::BufferOutputStream::Create());
    const auto properties = parquet::WriterProperties::Builder().compression(parquet::Compression::SNAPPY)->build();
    const auto arrow_properties = parquet::ArrowWriterProperties::Builder().store_schema()->build();
    check(parquet::arrow::WriteTable(*table, arrow::default_memory_pool(), sink, 1024 * 1024, properties, arrow_properties));
    return checked(sink->Finish());
}

}  // namespace sse340::driver
