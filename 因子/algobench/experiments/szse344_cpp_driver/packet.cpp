#include "driver.hpp"

#include <arrow/io/api.h>
#include <openssl/evp.h>
#include <openssl/params.h>
#include <parquet/arrow/writer.h>

#include <bit>
#include <bitset>
#include <cmath>
#include <fstream>
#include <numeric>
#include <type_traits>

namespace b2 {
namespace {
constexpr std::array censoring{"nodes", "censored_nodes", "positive_count_numerator",
    "censored_positive_count_numerator"};
constexpr std::array reasons{"dependency_unknown", "book_unknown", "lag_state_unknown",
    "adjacent_order_unknown", "initial_execution_unknown", "remainder_cancel_unknown"};

using Batch = std::shared_ptr<arrow::RecordBatch>;
Batch records(const Batch& packet, const std::string& name) {
    const auto column = packet->GetColumnByName(name);
    require(column && column->type_id() == arrow::Type::LIST && !column->IsNull(0), "invalid stock list " + name);
    const auto records = std::static_pointer_cast<arrow::ListArray>(column)->value_slice(0);
    require(records->type_id() == arrow::Type::STRUCT && !records->null_count(), "invalid stock records " + name);
    return checked(arrow::RecordBatch::FromStructArray(records));
}

template<class Array>
auto field(const Batch& records, const std::string& name) {
    auto values = records->GetColumnByName(name);
    require(values && values->type_id() == Array::TypeClass::type_id && !values->null_count(),
            "invalid probe field " + name);
    return std::static_pointer_cast<Array>(std::move(values));
}

std::int64_t integer(const Batch& records, const std::string& name, std::int64_t row) {
    return field<arrow::Int64Array>(records, name)->Value(row);
}

double real(const Batch& records, const std::string& name, std::int64_t row) {
    return field<arrow::DoubleArray>(records, name)->Value(row);
}

Json number(double value) {
    require(!std::isinf(value), "infinity in a probe factor or audit");
    return std::isnan(value) ? Json(nullptr) : Json(value);
}

Json scalar(const std::shared_ptr<arrow::Array>& column, std::int64_t row) {
    require(!column->IsNull(row), "unexpected null probe audit value");
    switch (column->type_id()) {
        case arrow::Type::INT64: return static_cast<const arrow::Int64Array&>(*column).Value(row);
        case arrow::Type::DOUBLE: return number(static_cast<const arrow::DoubleArray&>(*column).Value(row));
        case arrow::Type::STRING: return static_cast<const arrow::StringArray&>(*column).GetView(row);
        default: throw std::invalid_argument("unsupported probe audit type");
    }
}

Json record(const Batch& batch, std::int64_t row, std::size_t first = 0) {
    Json out = Json::object();
    for (auto i = first; i < static_cast<std::size_t>(batch->num_columns()); ++i)
        out[batch->column_name(static_cast<int>(i))] = scalar(batch->column(static_cast<int>(i)), row);
    return out;
}

std::string old_name(std::string alias, std::int64_t side) {
    require(side == 1 || side == -1, "unregistered original factor direction");
    if (alias == "f26_aggburst_c" || alias == "f27_childseq_c") alias += "__score_v2";
    return alias + (side == 1 ? "__side_buy" : "__side_sell") + "__den_all_orders__win_0930_0935";
}

Json decode_old(const Batch& packet, const std::vector<std::string>& columns, Json& audit) {
    Json values = Json::object();
    const auto factors = records(packet, "factors");
    const auto denom = field<arrow::Int64Array>(factors, "denominator");
    require(denom->length() > 0 && denom->Value(0) >= 0, "missing original factor denominator");
    for (std::int64_t i = 1; i < denom->length(); ++i)
        require(denom->Value(i) == denom->Value(0), "original factor denominator differs");
    audit["N"] = denom->Value(0);
    for (const auto& rows : {factors, records(packet, "proxies")}) {
        const auto alias = field<arrow::StringArray>(rows, "alias");
        const auto side = field<arrow::Int64Array>(rows, "side");
        const auto value = field<arrow::DoubleArray>(rows, "value");
        for (std::int64_t i = 0; i < rows->num_rows(); ++i) {
            const auto name = old_name(alias->GetString(i), side->Value(i));
            require(!values.contains(name), "repeated original factor " + name);
            values[name] = number(value->Value(i));
        }
    }
    require(values.size() == columns.size(), "original factor count differs");
    for (const auto& name : columns) require(values.contains(name), "original factor missing: " + name);
    return values;
}

Json decode_cancel(const Batch& rows, int side, const std::vector<std::string>& names,
                   Json& audit, std::vector<std::string>& audit_names) {
    const auto first = 24 * side;
    const auto counts = field<arrow::Int64Array>(rows, "factor_index");
    const auto directions = field<arrow::Int64Array>(rows, "direction");
    const auto values = field<arrow::DoubleArray>(rows, "value");
    for (int i = 0; i < rows->num_columns(); ++i) {
        const auto name = rows->column_name(i);
        if (name == "factor_index" || name == "direction" || name == "value") continue;
        audit_names.push_back(name);
        const auto value = scalar(rows->column(i), first);
        require(value.is_number() && value >= 0, "invalid cancellation audit count " + name);
        for (int j = 1; j < 24; ++j)
            require(scalar(rows->column(i), first + j) == value, "inconsistent directional audit " + name);
        audit[name] = value;
    }
    require(audit.at("eligible_orders") >= audit.at("cancel_orders") &&
            audit.at("cancel_events") >= audit.at("cancel_orders"), "cancellation count conservation differs");
    Json panel = Json::object();
    for (int i = 0; i < 24; ++i) {
        require(counts->Value(first + i) == i && directions->Value(first + i) == side,
                "cancellation factor indices or sides differ");
        auto value = number(values->Value(first + i));
        require(audit.at("cancel_events") != 0 || value.is_null(), "empty cancellation panel must be missing");
        panel[names[i]] = value;
    }
    return panel;
}

Json decode_depth(const Batch& rows, const std::vector<std::string>& names, Json& audit,
                  std::vector<std::string>& audit_names) {
    require(rows->num_rows() == 24, "depth factor count differs");
    const auto total = integer(rows, "orders", 0);
    const std::array sides{integer(rows, "side_orders", 0), integer(rows, "side_orders", 1)};
    require(sides[0] >= 0 && sides[1] >= 0 && total >= sides[0] && total - sides[0] == sides[1],
            "depth population conservation differs");
    const auto add = [&](const std::string& name, Json value) {
        if (!audit.contains(name)) audit_names.push_back(name);
        audit[name] = std::move(value);
    };
    add("N", total);
    Json panel = Json::object();
    for (int i = 0; i < 24; ++i) {
        const auto& name = names[i];
        const auto side = i % 2 ? std::string("sell") : std::string("buy");
        const auto count = sides[i % 2];
        const auto observed = integer(rows, "observable", i);
        require(name.ends_with("_" + side) && integer(rows, "factor_index", i) == i &&
                integer(rows, "orders", i) == total && integer(rows, "side_orders", i) == count &&
                observed >= 0 && observed <= count, "depth slice or observability differs");
        const double numerator = real(rows, "numerator", i);
        const double value = real(rows, "value", i);
        const bool missing = total == 0 || (count > 0 && observed == 0);
        const double expected = total ? numerator / static_cast<double>(total) : 0.0;
        require(numerator >= 0 && numerator <= observed + 1e-12 &&
                (missing ? std::isnan(value) : value >= 0 && value <= 1 + 1e-14 &&
                 std::abs(value - expected) <= 1e-14 + 1e-12 * std::abs(expected)),
                "depth factor and numerator differ");
        panel[name] = number(value);
        add(side + "_orders", count);
        add(name + "__numerator", numerator);
        add(name + "__observable", observed);
        add(name + "__unknown", count - observed);
        add(name + "__observable_rate", count ? Json(static_cast<double>(observed) / count) : Json(nullptr));
        add(name + "__entropy", number(real(rows, "entropy", i)));
        auto remaining = count - observed;
        for (const auto* reason : reasons) {
            const auto n = integer(rows, reason, i);
            require(n >= 0 && n <= remaining, "depth missing reasons exceed missing observations");
            remaining -= n;
            add(name + "__reason__" + reason, n);
        }
        require(remaining == 0, "depth missing reason conservation differs");
    }
    for (const auto* side : {"buy", "sell"}) {
        const auto suffix = std::string("_") + side;
        const auto exact = panel.at("dm01_exact" + suffix);
        for (const auto* name : {"dm02_confirmed", "dm03_price_room", "dm04_price_cap", "dm07_fresh_match",
                                 "dm08_adaptive_repeat", "dm11_recent", "dm12_persistent"}) {
            const auto& part = panel.at(name + suffix);
            require(part.is_null() || exact.is_null() || part.get<double>() <= exact.get<double>() + 1e-14,
                    "depth factor inclusion differs");
        }
        const auto room = "dm03_price_room" + suffix;
        const auto cap = "dm04_price_cap" + suffix;
        if (audit.at(room + "__unknown") == 0 && audit.at(cap + "__unknown") == 0) {
            const auto& r = panel.at(room);
            const auto& c = panel.at(cap);
            require((exact.is_null() && (r.is_null() || c.is_null())) ||
                    (!exact.is_null() && !r.is_null() && !c.is_null() &&
                     std::abs(r.get<double>() + c.get<double>() - exact.get<double>()) <=
                        1e-14 + 1e-12 * std::abs(exact.get<double>())), "depth price room/cap partition differs");
        }
    }
    return panel;
}

Json decode_maxima(const Batch& batch, const Json& keys) {
    constexpr std::array groups{"all", "L", "P", "C", "R"};
    constexpr std::array sides{1, -1, 0};
    constexpr std::array labels{"buy", "sell", "unknown"};
    require(batch->num_rows() == 15, "opening order maxima count differs");
    Json result = Json::array();
    for (std::int64_t i = 0; i < batch->num_rows(); ++i) {
        require(integer(batch, "group", i) == i / 3 && integer(batch, "side", i) == sides[i % 3],
                "opening order maxima axes differ");
        auto row = record(batch, i, 2);
        require(row.size() == 4 && row.at("order_count") >= row.at("observable_count") &&
                row.at("observable_count") >= row.at("positive_count") && row.at("positive_count") >= 0,
                "invalid opening order maxima counts");
        const auto digest = row.at("order_winner_sha256").get<std::string>();
        ds::verify_sha256(digest, digest);
        row.update(keys);
        row["mechanism_group"] = groups[i / 3];
        row["side"] = labels[i % 3];
        result.push_back(std::move(row));
    }
    return result;
}

class Sha256 {
public:
    Sha256() {
        if (!ctx_ || EVP_DigestInit_ex(ctx_.get(), EVP_sha256(), nullptr) != 1)
            throw std::runtime_error("cannot create F40 SHA-256");
    }
    void add(std::string_view value) { add(value.data(), value.size()); }
    void add(const void* data, std::size_t size) {
        if (EVP_DigestUpdate(ctx_.get(), data, size) != 1) throw std::runtime_error("cannot hash F40 values");
    }
    std::string finish() {
        unsigned size = 0;
        std::array<unsigned char, 32> bytes{};
        if (EVP_DigestFinal_ex(ctx_.get(), bytes.data(), &size) != 1 || size != bytes.size())
            throw std::runtime_error("cannot finalize F40 identity");
        std::string hex;
        for (const auto byte : bytes) {
            hex += "0123456789abcdef"[byte >> 4];
            hex += "0123456789abcdef"[byte & 15];
        }
        return hex;
    }
private:
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> ctx_{EVP_MD_CTX_new(), EVP_MD_CTX_free};
};

std::uint64_t numeric_hash(std::uint64_t value) {
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}

std::uint64_t string_hash(const std::string& value) {
    const std::unique_ptr<EVP_MAC, decltype(&EVP_MAC_free)> algo(EVP_MAC_fetch(nullptr, "SIPHASH", nullptr), EVP_MAC_free);
    const std::unique_ptr<EVP_MAC_CTX, decltype(&EVP_MAC_CTX_free)> ctx(
        algo ? EVP_MAC_CTX_new(algo.get()) : nullptr, EVP_MAC_CTX_free);
    std::size_t length = 8;
    const auto text = Json{{"kind", "str"}, {"value", value}}.dump();
    constexpr unsigned char key[] = "0123456789123456";
    const OSSL_PARAM params[] = {OSSL_PARAM_construct_size_t("size", &length), OSSL_PARAM_construct_end()};
    std::uint64_t output = 0;
    if (!ctx || EVP_MAC_init(ctx.get(), key, sizeof(key) - 1, params) != 1 ||
            EVP_MAC_update(ctx.get(), reinterpret_cast<const unsigned char*>(text.data()), text.size()) != 1 ||
            EVP_MAC_final(ctx.get(), reinterpret_cast<unsigned char*>(&output), &length, sizeof(output)) != 1)
        throw std::runtime_error("cannot hash F40 stock/date identity");
    return numeric_hash(output);
}

Json f40_fingerprint(const Batch& edges, const std::string& day, const std::string& code, bool infer_string) {
    const std::vector<std::string> columns{"date", "code", "episode_id", "replacement_order_id", "W",
        "episode_end_seq", "replacement_submit_seq", "source_order_id"};
    const auto edge_names = edges->schema()->field_names();
    require(std::equal(columns.begin() + 2, columns.end(), edge_names.begin(), edge_names.end()),
            "F40 edge schema differs");
    const auto count = static_cast<std::size_t>(edges->num_rows());
    Sha256 values, nulls;
    const auto header = Json(columns).dump();
    values.add(header);
    nulls.add(header);
    const std::string mask((count + 7) / 8, '\0');
    Json dtypes = Json::object();
    std::array<std::uint64_t, 4096> block;
    for (std::size_t i = 0; i < columns.size(); ++i) {
        const auto& name = columns[i];
        const std::string dtype = i < 2 ? (infer_string ? "str" : "object") : name == "W" ? "float64" : "int64";
        const auto key = name + '\0';
        dtypes[name] = dtype;
        values.add(key + dtype + '\0');
        nulls.add(key);
        nulls.add(mask);
        const auto integers = i >= 2 && name != "W" ? field<arrow::Int64Array>(edges, name) : nullptr;
        const auto weights = name == "W" ? field<arrow::DoubleArray>(edges, name) : nullptr;
        if (i < 2 && count) block.fill(string_hash(i == 0 ? day : code));
        for (std::size_t start = 0; start < count; start += block.size()) {
            const auto size = std::min(count - start, block.size());
            for (std::size_t j = 0; i >= 2 && j < size; ++j) {
                const auto row = static_cast<std::int64_t>(start + j);
                if (weights) {
                    const auto weight = weights->Value(row);
                    require(std::isfinite(weight) && weight > 0, "invalid selected F40 edge weight");
                    block[j] = numeric_hash(std::bit_cast<std::uint64_t>(weight));
                } else {
                    block[j] = numeric_hash(static_cast<std::uint64_t>(integers->Value(row)));
                }
            }
            values.add(block.data(), size * sizeof(block[0]));
        }
    }
    return {{"row_count", count}, {"logical_fingerprint", ds::identities_sha256(
        {{"schema_version", "formal-exactness-identity-v1"}, {"rows", count}, {"columns", columns},
         {"dtypes", dtypes}, {"values_sha256", values.finish()}, {"null_mask_sha256", nulls.finish()}})}};
}

// Compensated partial sums with the final half-even fixup used by math.fsum.
double precise_sum(const std::vector<double>& input) {
    std::vector<double> partials;
    for (auto x : input) {
        std::size_t next = 0;
        for (auto y : partials) {
            if (std::abs(x) < std::abs(y)) std::swap(x, y);
            const double hi = x + y;
            const double lo = y - (hi - x);
            if (lo) partials[next++] = lo;
            x = hi;
        }
        partials.resize(next);
        if (x) partials.push_back(x);
    }
    if (partials.empty()) return 0.0;
    double hi = partials.back(), lo = 0;
    partials.pop_back();
    while (!partials.empty()) {
        const double x = hi, y = partials.back();
        partials.pop_back();
        hi = x + y;
        lo = y - (hi - x);
        if (lo) break;
    }
    if (!partials.empty() && ((lo < 0 && partials.back() < 0) || (lo > 0 && partials.back() > 0))) {
        const double y = lo * 2, x = hi + y;
        if (y == x - hi) hi = x;
    }
    require(std::isfinite(hi), "production censoring totals are not finite");
    return hi;
}

template<class Builder, class Value>
std::shared_ptr<arrow::Array> parquet_column(const std::string& name, const std::vector<Json>& rows) {
    Builder builder;
    checked(builder.Reserve(static_cast<std::int64_t>(rows.size())));
    for (const auto& row : rows) {
        const auto& value = row.at(name);
        if (value.is_null()) checked(builder.AppendNull());
        else checked(builder.Append(value.get<Value>()));
    }
    return checked(builder.Finish());
}

std::shared_ptr<arrow::Table> parquet_table(const std::vector<std::string>& names, const arrow::ArrayVector& arrays) {
    arrow::FieldVector fields;
    Json pandas_columns = Json::array();
    for (std::size_t i = 0; i < names.size(); ++i) {
        const auto& name = names[i];
        const auto& array = arrays[i];
        const bool text = array->type_id() == arrow::Type::STRING;
        const auto dtype = array->type_id() == arrow::Type::INT64 ? "int64" : "float64";
        pandas_columns.push_back({{"name", name}, {"field_name", name},
            {"pandas_type", text ? "unicode" : dtype}, {"numpy_type", text ? "object" : dtype},
            {"metadata", nullptr}});
        fields.push_back(arrow::field(name, array->type()));
    }
    const Json pandas{{"columns", std::move(pandas_columns)}, {"index_columns", Json::array()},
        {"column_indexes", Json::array()}, {"creator", {{"library", "szse344_driver"}, {"version", "1"}}},
        {"pandas_version", "2.3.3"}};
    auto schema = arrow::schema(std::move(fields), arrow::key_value_metadata({"pandas"}, {pandas.dump()}));
    return arrow::Table::Make(std::move(schema), arrays);
}

void write_table(const arrow::Table& table, const std::shared_ptr<arrow::io::OutputStream>& out, std::int64_t group_size) {
    const auto properties = parquet::WriterProperties::Builder().compression(parquet::Compression::SNAPPY)->build();
    const auto arrow_properties = parquet::ArrowWriterProperties::Builder().store_schema()->build();
    checked(parquet::arrow::WriteTable(table, arrow::default_memory_pool(), out, group_size, properties, arrow_properties));
}
}  // namespace

Json read_json(const fs::path& path, std::uint64_t limit) {
    require(fs::is_regular_file(path) && fs::file_size(path) <= limit, "invalid JSON file " + path_text(path));
    std::ifstream input(path, std::ios::binary);
    return Json::parse(input);
}

Batch read_packet(std::string_view bytes) {
    auto raw = std::make_shared<arrow::io::BufferReader>(arrow::Buffer::Wrap(bytes.data(), bytes.size()));
    auto reader = checked(arrow::ipc::RecordBatchStreamReader::Open(raw));
    auto batch = checked(reader->Next());
    require(batch && batch->num_rows() == 1 && !checked(reader->Next()) &&
            checked(raw->Tell()) == static_cast<std::int64_t>(bytes.size()), "invalid stock response IPC extent");
    checked(batch->ValidateFull());
    return batch;
}

double missing_factor() { return std::bit_cast<double>(UINT64_C(0x7ff8000000000000)); }

std::string factor_row_sha256(const FactorRow& row) {
    static_assert(std::endian::native == std::endian::little);
    static_assert(sizeof(FactorRow) == 344 * sizeof(double));
    return pub::hash_bytes({reinterpret_cast<const char*>(row.data()), sizeof(row)}).sha256;
}

FastDecoder::FastDecoder(const Json& manifest) {
    std::array<std::size_t, 2> cancels{};
    std::size_t depths = 0;
    for (const auto& feature : manifest.at("features")) {
        const auto index = feature.at("index").get<std::size_t>();
        require(index < FactorRow{}.size(), "fast factor index outside panel");
        const auto& source = feature.at("source");
        if (source == "old") {
            auto name = feature.at("original_column").get<std::string>();
            constexpr std::string_view suffix = "__den_all_orders__win_0930_0935";
            require(name.ends_with(suffix), "invalid original factor name");
            name.resize(name.size() - suffix.size());
            const bool buy = name.ends_with("__side_buy");
            require(buy || name.ends_with("__side_sell"), "invalid original factor direction");
            name.resize(name.size() - (buy ? std::string_view("__side_buy").size() : std::string_view("__side_sell").size()));
            if (name == "f26_aggburst_c__score_v2" || name == "f27_childseq_c__score_v2")
                name.resize(name.size() - std::string_view("__score_v2").size());
            auto& position = old_.try_emplace(name, std::array{-1, -1}).first->second[!buy];
            require(position == -1, "duplicate original factor direction");
            position = static_cast<int>(index);
        } else if (source == "depth") {
            depth_.at(depths++) = index;
        } else {
            require(source == "cancel_buy" || source == "cancel_sell", "unknown factor source");
            const unsigned side = source == "cancel_sell";
            require(cancels[side] < 24, "too many directional cancellation factors");
            cancel_[24 * side + cancels[side]++] = index;
        }
    }
    require(depths == depth_.size() && cancels[0] == 24 && cancels[1] == 24, "fast factor dimensions differ");
}

FactorRow FastDecoder::decode(std::string_view bytes) const {
    const auto packet = read_packet(bytes);
    require(packet->schema()->field_names() == std::vector<std::string>{"factors", "proxies", "cancel", "depth"},
            "production-fast four-field response differs");
    FactorRow result;
    std::bitset<344> seen;
    const auto set = [&](std::size_t index, double value) {
        require(!seen.test(index) && !std::isinf(value), "duplicate or infinite fast factor");
        seen.set(index);
        result[index] = std::isnan(value) ? missing_factor() : value;
    };
    for (const auto& rows : {records(packet, "factors"), records(packet, "proxies")}) {
        const auto alias = field<arrow::StringArray>(rows, "alias");
        const auto side = field<arrow::Int64Array>(rows, "side");
        const auto value = field<arrow::DoubleArray>(rows, "value");
        for (std::int64_t i = 0; i < rows->num_rows(); ++i) {
            const auto found = old_.find(alias->GetView(i));
            const auto direction = side->Value(i);
            require(found != old_.end() && (direction == 1 || direction == -1), "unknown original factor");
            const auto index = found->second[direction == -1];
            require(index >= 0, "unknown original factor direction");
            set(index, value->Value(i));
        }
    }
    const auto cancel = records(packet, "cancel");
    const auto depth = records(packet, "depth");
    require(cancel->num_rows() == 48 && depth->num_rows() == 24, "fast cancel or depth factor coverage differs");
    const auto cancel_index = field<arrow::Int64Array>(cancel, "factor_index");
    const auto direction = field<arrow::Int64Array>(cancel, "direction");
    const auto cancel_values = field<arrow::DoubleArray>(cancel, "value");
    const auto depth_index = field<arrow::Int64Array>(depth, "factor_index");
    const auto depth_values = field<arrow::DoubleArray>(depth, "value");
    for (std::int64_t i = 0; i < 48; ++i) {
        require(cancel_index->Value(i) == i % 24 && direction->Value(i) == i / 24,
                "fast cancellation factor axes differ");
        set(cancel_[i], cancel_values->Value(i));
    }
    for (std::int64_t i = 0; i < 24; ++i) {
        require(depth_index->Value(i) == i, "fast depth factor order differs");
        set(depth_[i], depth_values->Value(i));
    }
    require(seen.all(), "fast response omits registered factors");
    return result;
}

std::shared_ptr<arrow::Buffer> encode_panel(const std::string& day, const ds::Codes& codes,
    const std::vector<std::string>& names, std::span<const FactorRow> rows) {
    require(names.size() == FactorRow{}.size() && !codes.empty() && codes.size() == rows.size(),
            "fast panel dimensions differ");
    arrow::ArrayVector columns;
    arrow::StringBuilder dates, keys;
    for (const auto& code : codes) {
        checked(dates.Append(day));
        checked(keys.Append(code));
    }
    columns.push_back(checked(dates.Finish()));
    columns.push_back(checked(keys.Finish()));
    for (std::size_t col = 0; col < names.size(); ++col) {
        arrow::DoubleBuilder builder;
        checked(builder.Reserve(rows.size()));
        for (const auto& row : rows) {
            if (std::isnan(row[col])) builder.UnsafeAppendNull();
            else builder.UnsafeAppend(row[col]);
        }
        columns.push_back(checked(builder.Finish()));
    }
    std::vector<std::string> all_names{"date", "code"};
    all_names.insert(all_names.end(), names.begin(), names.end());
    auto stream = checked(arrow::io::BufferOutputStream::Create());
    write_table(*parquet_table(all_names, columns), stream, 1024 * 1024);
    return checked(stream->Finish());
}

Json decode_stock(std::string_view bytes, const std::string& day, const std::string& code,
                  const Columns& columns, bool infer_string) {
    const auto packet = read_packet(bytes);
    require(packet->schema()->field_names() == std::vector<std::string>{"factors", "proxies", "order_maxima",
                "matching", "f40_matching_edges", "cancel", "depth"}, "four-source stock envelope differs");
    const Json keys{{"date", day}, {"code", code}};
    Json panels, audits, schema;
    for (const auto source : pub::four_sources) {
        panels[source] = keys;
        audits[source] = keys;
    }
    panels["old"].update(decode_old(packet, columns.at("old"), audits["old"]));
    schema["old"] = {"date", "code", "N"};
    const auto cancel = records(packet, "cancel");
    require(cancel->num_rows() == 48, "cancellation factor count differs");
    for (int side = 0; side < 2; ++side) {
        const auto name = side ? "cancel_sell" : "cancel_buy";
        std::vector<std::string> order{"date", "code"};
        panels[name].update(decode_cancel(cancel, side, columns.at(name), audits[name], order));
        schema[name] = order;
    }
    std::vector<std::string> order{"date", "code"};
    panels["depth"].update(decode_depth(records(packet, "depth"), columns.at("depth"), audits["depth"], order));
    schema["depth"] = order;
    const auto matching_rows = records(packet, "matching");
    require(matching_rows->num_rows() == 1, "matching audit row count differs");
    const auto matching = record(matching_rows, 0);
    for (auto it = matching.begin(); it != matching.end(); ++it)
        require(it->is_number() && *it >= 0, "invalid matching audit " + it.key());
    require(matching.at("censored_nodes") <= matching.at("nodes") &&
            matching.at("censored_positive_count_numerator") <= matching.at("positive_count_numerator"),
            "censored population exceeds its denominator");
    const auto edges = records(packet, "f40_matching_edges");
    require(edges->num_rows() == matching.at("f40_matches"), "F40 edge count differs from selected matches");
    return {{"panels", panels}, {"audits", audits}, {"audit_columns", schema}, {"matching", matching},
            {"f40_matching_audit", f40_fingerprint(edges, day, code, infer_string)},
            {"order_maxima", decode_maxima(records(packet, "order_maxima"), keys)}};
}

Json comparable_stock(const Json& stock) {
    Json science = stock.at("result");
    auto& matching = science["matching"];
    for (auto field = matching.begin(); field != matching.end();) {
        if (field.key().ends_with("_nanoseconds")) field = matching.erase(field);
        else ++field;
    }
    science["input_tables_sha256"] = stock.at("input_tables_sha256");
    return science;
}

Json production_audit(const std::string& day, const ds::Codes& codes, const std::map<std::string, Json>& stocks) {
    Json rows = Json::array();
    std::vector<double> positive, censored_positive;
    std::int64_t no_evidence = 0, nodes = 0, censored = 0, gap_edges = 0;
    for (const auto& code : codes) {
        const auto& stock = stocks.at(code);
        const auto& matching = stock.at("result").at("matching");
        const bool available = stock.at("raw_rows") != 0;
        Json row{{"code", code}, {"availability_reason", available ? "available" : "no_evidence"}};
        for (const auto* name : censoring) row[name] = available ? matching.at(name) : Json(nullptr);
        row["special_positive_gap_edges"] = available ? matching.at("special_positive_gap_edges") : Json(nullptr);
        if (available) {
            nodes += matching.at("nodes").get<std::int64_t>();
            censored += matching.at("censored_nodes").get<std::int64_t>();
            positive.push_back(matching.at("positive_count_numerator").get<double>());
            censored_positive.push_back(matching.at("censored_positive_count_numerator").get<double>());
            gap_edges += matching.at("special_positive_gap_edges").get<std::int64_t>();
        } else {
            ++no_evidence;
        }
        rows.push_back(std::move(row));
    }
    const double numerator = precise_sum(positive);
    const double censored_numerator = precise_sum(censored_positive);
    const double nodes_fraction = nodes ? static_cast<double>(censored) / nodes : 0.0;
    const double numerator_fraction = numerator ? censored_numerator / numerator : 0.0;
    Json result{{"schema_version", "formal-production-method-audit-v1"}, {"date", day}, {"market", "XSHE"},
        {"observation", "strict_lt_fixed_3.11_seconds"}, {"message_axis", "S"},
        {"stock_keys_sha256", pub::hash_bytes(pub::canonical_json(codes)).sha256},
        {"stocks", std::move(rows)}, {"registered_source_gaps", Json::array()}, {"special_positive_gap_edges", gap_edges},
        {"special_gap_passed", true}, {"observed_stock_days", codes.size() - static_cast<std::size_t>(no_evidence)},
        {"unavailable_stock_days", {{"registered_source_gap", 0}, {"no_evidence", no_evidence}}},
        {"censoring", {{"nodes", nodes}, {"censored_nodes", censored}, {"positive_count_numerator", numerator},
            {"censored_positive_count_numerator", censored_numerator}, {"censored_node_fraction", nodes_fraction},
            {"censored_positive_numerator_fraction", numerator_fraction},
            {"passed", nodes_fraction <= 0.1 && numerator_fraction <= 0.1}}}};
    result["content_sha256"] = pub::hash_bytes(pub::canonical_json(result)).sha256;
    return result;
}

void write_parquet(const fs::path& path, const std::vector<std::string>& names,
                   const std::vector<Json>& rows, bool panel) {
    require(!rows.empty(), "cannot write an empty day table");
    std::vector<std::shared_ptr<arrow::Array>> arrays;
    for (const auto& name : names) {
        const auto& sample = rows.front().at(name);
        std::shared_ptr<arrow::Array> array;
        if (name == "date" || name == "code" || sample.is_string())
            array = parquet_column<arrow::StringBuilder, std::string>(name, rows);
        else if (!panel && sample.is_number_integer())
            array = parquet_column<arrow::Int64Builder, std::int64_t>(name, rows);
        else
            array = parquet_column<arrow::DoubleBuilder, double>(name, rows);
        arrays.push_back(std::move(array));
    }
    // The unchanged four-source merger consumes the pandas flat dtype
    // metadata to preserve the old reader's schema across the merged panel.
    auto stream = checked(arrow::io::FileOutputStream::Open(path_text(path)));
    write_table(*parquet_table(names, arrays), stream, 64 * 1024);
    checked(stream->Close());
}
}  // namespace b2
