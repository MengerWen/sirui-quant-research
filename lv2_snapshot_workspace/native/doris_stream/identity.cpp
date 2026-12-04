#include "internal.hpp"

#include <openssl/evp.h>

#include <algorithm>
#include <bit>
#include <cmath>
#include <limits>
#include <unordered_map>

namespace sirui::doris_stream {
namespace {
using ShaBytes = std::array<unsigned char, 32>;

class Digest {
public:
    Digest() : context_(EVP_MD_CTX_new(), EVP_MD_CTX_free) {
        if (!context_) throw std::runtime_error("SHA-256 context allocation failed");
        reset();
    }
    void reset() {
        if (EVP_DigestInit_ex(context_.get(), EVP_sha256(), nullptr) != 1)
            throw std::runtime_error("SHA-256 initialization failed");
    }
    void update(std::string_view input) {
        if (EVP_DigestUpdate(context_.get(), input.data(), input.size()) != 1)
            throw std::runtime_error("SHA-256 update failed");
    }
    ShaBytes finish_bytes() {
        ShaBytes digest{};
        unsigned size = 0;
        if (EVP_DigestFinal_ex(context_.get(), digest.data(), &size) != 1 || size != digest.size())
            throw std::runtime_error("SHA-256 finalization failed");
        return digest;
    }
    std::string finish() {
        std::string result;
        result.reserve(64);
        for (auto byte : finish_bytes()) {
            result += "0123456789abcdef"[byte >> 4];
            result += "0123456789abcdef"[byte & 15];
        }
        return result;
    }

private:
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> context_;
};

using U64 = std::uint64_t;

U64 numeric_hash(U64 value) {
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}

// The byte-hash portion of exact_object_hash.cpp, with no CPython object ABI.
U64 string_hash(std::string_view text) {
    constexpr U64 key0 = 0x3736353433323130ULL, key1 = 0x3635343332313938ULL;
    U64 a = 0x736f6d6570736575ULL ^ key0, b = 0x646f72616e646f6dULL ^ key1;
    U64 c = 0x6c7967656e657261ULL ^ key0, d = 0x7465646279746573ULL ^ key1;
    auto round = [&] {
        a += b; b = std::rotl(b, 13) ^ a; a = std::rotl(a, 32);
        c += d; d = std::rotl(d, 16) ^ c;
        a += d; d = std::rotl(d, 21) ^ a;
        c += b; b = std::rotl(b, 17) ^ c; c = std::rotl(c, 32);
    };
    auto word_at = [&](std::size_t start, std::size_t count) {
        U64 word = 0;
        for (std::size_t byte = 0; byte < count; ++byte)
            word |= U64(static_cast<unsigned char>(text[start + byte])) << (8 * byte);
        return word;
    };
    const auto stop = text.size() - text.size() % 8;
    for (std::size_t start = 0; start < stop; start += 8) {
        const auto word = word_at(start, 8);
        d ^= word; round(); round(); a ^= word;
    }
    const auto suffix = (U64(text.size()) << 56) | word_at(stop, text.size() - stop);
    d ^= suffix; round(); round(); a ^= suffix; c ^= 255;
    for (int i = 0; i < 4; ++i) round();
    return numeric_hash(a ^ b ^ c ^ d);
}

std::string dtype_for(const StockTable& stock, const arrow::Field& field, bool infer_string) {
    if (stock.missing) return infer_string ? "str" : "object";
    const auto& name = field.name();
    if (stock.promoted_integers.count(name)) return "float64";
    switch (field.type()->id()) {
        case arrow::Type::STRING: return name == "code" ? "string" : infer_string ? "str" : "object";
        case arrow::Type::INT32: return "int32";
        case arrow::Type::INT64: return "int64";
        case arrow::Type::DOUBLE: return "float64";
        case arrow::Type::TIMESTAMP:
            if (field.type()->Equals(*arrow::timestamp(arrow::TimeUnit::NANO))) return "datetime64[ns]";
            break;
        default: break;
    }
    throw std::invalid_argument("unsupported input identity dtype for " + name);
}

std::pair<U64, bool> cell(const arrow::Array& values, std::int64_t row, bool promote,
    std::unordered_map<std::string_view, U64>& strings, bool nan_string) {
    const bool missing = values.IsNull(row);
    constexpr U64 nan = 0x7ff8000000000000ULL;
    switch (values.type_id()) {
        case arrow::Type::STRING: {
            if (missing) {
                static const auto null_hash = string_hash(R"({"kind":"null"})");
                static const auto nan_hash = string_hash(R"({"kind":"float","value":"nan"})");
                return {nan_string ? nan_hash : null_hash, true};
            }
            const auto text = static_cast<const arrow::StringArray&>(values).GetView(row);
            const auto [entry, inserted] = strings.try_emplace(text);
            if (inserted) entry->second = string_hash(Json{{"kind", "str"}, {"value", text}}.dump());
            return {entry->second, false};
        }
        case arrow::Type::INT32: {
            const auto raw = static_cast<const arrow::Int32Array&>(values).Value(row);
            if (promote)
                return {numeric_hash(missing ? nan : std::bit_cast<U64>(static_cast<double>(raw))), missing};
            if (missing) throw std::invalid_argument("integer null missing pandas promotion");
            return {numeric_hash(static_cast<std::uint32_t>(raw)), false};
        }
        case arrow::Type::INT64: {
            const auto raw = static_cast<const arrow::Int64Array&>(values).Value(row);
            if (promote)
                return {numeric_hash(missing ? nan : std::bit_cast<U64>(static_cast<double>(raw))), missing};
            if (missing) throw std::invalid_argument("integer null missing pandas promotion");
            return {numeric_hash(static_cast<U64>(raw)), false};
        }
        case arrow::Type::DOUBLE: {
            const double raw = static_cast<const arrow::DoubleArray&>(values).Value(row);
            return {numeric_hash(missing ? nan : std::bit_cast<U64>(raw)), missing || std::isnan(raw)};
        }
        case arrow::Type::TIMESTAMP: {
            const auto raw = static_cast<const arrow::TimestampArray&>(values).Value(row);
            return {numeric_hash(missing ? U64{1} << 63 : static_cast<U64>(raw)), missing};
        }
        default: throw std::invalid_argument("unsupported Arrow identity type");
    }
}

Json table_identity(const StockTable& stock, bool infer_string) {
    const auto& table = stock.table;
    if (!table || (stock.missing && table->num_rows())) throw std::invalid_argument("invalid stock table");
    const auto columns = table->ColumnNames();
    const auto header = Json(columns).dump();
    Digest values, nulls;
    values.update(header);
    nulls.update(header);
    Json dtypes = Json::object();
    for (int index = 0; index < table->num_columns(); ++index) {
        const auto& column = table->column(index);
        const auto& name = columns[index];
        const auto dtype = dtype_for(stock, *table->field(index), infer_string);
        dtypes[name] = dtype;
        auto key = name;
        key.push_back('\0');
        const auto dtype_key = key + dtype + '\0';
        values.update(dtype_key);
        nulls.update(key);
        std::string mask((table->num_rows() + 7) / 8, '\0');
        std::array<char, (32 << 10)> buffer;
        std::size_t position = 0;
        const bool promote = stock.promoted_integers.count(name) != 0;
        const bool nan_string = infer_string && name != "code";
        for (const auto& chunk : column->chunks()) {
            std::unordered_map<std::string_view, U64> strings;
            std::size_t used = 0;
            for (std::int64_t row = 0; row < chunk->length(); ++row, ++position) {
                const auto [hash, missing] = cell(*chunk, row, promote, strings, nan_string);
                if (missing) mask[position / 8] |= static_cast<char>(1U << (position % 8));
                for (unsigned byte = 0; byte < 8; ++byte)
                    buffer[used++] = static_cast<char>((hash >> (byte * 8)) & 255);
                if (used == buffer.size()) {
                    values.update({buffer.data(), used});
                    used = 0;
                }
            }
            values.update({buffer.data(), used});
        }
        nulls.update(mask);
    }
    return {{"schema_version", "formal-exactness-identity-v1"}, {"rows", table->num_rows()},
        {"columns", columns}, {"dtypes", dtypes}, {"values_sha256", values.finish()},
        {"null_mask_sha256", nulls.finish()}};
}

template <typename UInt>
void append_le(std::string& buffer, UInt value) {
    for (unsigned byte = 0; byte < sizeof(value); ++byte)
        buffer.push_back(static_cast<char>((value >> (8 * byte)) & 255));
}

void append_raw_cell(std::string& row, const arrow::Array& values, std::int64_t index) {
    if (values.IsNull(index)) {
        row.push_back('\0');
        return;
    }
    row.push_back('\1');
    switch (values.type_id()) {
        case arrow::Type::STRING: {
            const auto value = static_cast<const arrow::StringArray&>(values).GetView(index);
            append_le(row, static_cast<U64>(value.size()));
            row.append(value);
            break;
        }
        case arrow::Type::INT32:
            append_le(row, static_cast<std::uint32_t>(static_cast<const arrow::Int32Array&>(values).Value(index)));
            break;
        case arrow::Type::INT64:
            append_le(row, static_cast<U64>(static_cast<const arrow::Int64Array&>(values).Value(index)));
            break;
        case arrow::Type::DOUBLE:
            append_le(row, std::bit_cast<U64>(static_cast<const arrow::DoubleArray&>(values).Value(index)));
            break;
        case arrow::Type::TIMESTAMP:
            append_le(row, static_cast<U64>(static_cast<const arrow::TimestampArray&>(values).Value(index)));
            break;
        default: throw std::invalid_argument("unsupported Arrow identity type");
    }
}

struct ColumnCursor {
    const arrow::ChunkedArray& column;
    int chunk{};
    std::int64_t offset{};

    void append(std::string& row) {
        while (offset == column.chunk(chunk)->length()) {
            ++chunk;
            offset = 0;
        }
        append_raw_cell(row, *column.chunk(chunk), offset++);
    }
};

Json table_multiset_identity(const StockTable& stock) {
    const auto& table = stock.table;
    if (!table || (stock.missing && table->num_rows())) throw std::invalid_argument("invalid stock table");
    auto fields = Json::array();
    std::vector<ColumnCursor> columns;
    columns.reserve(table->num_columns());
    for (int i = 0; i < table->num_columns(); ++i) {
        const auto field = table->field(i);
        fields.push_back({field->name(), field->type()->ToString()});
        columns.push_back({*table->column(i)});
    }
    Json identity{{"schema_version", "doris-arrow-row-multiset-v1"}, {"rows", table->num_rows()},
                  {"fields", std::move(fields)}, {"missing", stock.missing}};
    std::vector<ShaBytes> hashes;
    hashes.reserve(table->num_rows());
    std::string row;
    Digest digest;
    for (std::int64_t i = 0; i < table->num_rows(); ++i) {
        row.clear();
        for (auto& column : columns) column.append(row);
        digest.reset();
        digest.update(row);
        hashes.push_back(digest.finish_bytes());
    }
    std::sort(hashes.begin(), hashes.end());
    digest.reset();
    digest.update(identity.dump());
    digest.update(std::string_view("\0", 1));
    if (!hashes.empty())
        digest.update({reinterpret_cast<const char*>(hashes.data()), hashes.size() * sizeof(ShaBytes)});
    identity["sha256"] = digest.finish();
    return identity;
}
}

std::string sha256(std::string_view value) {
    Digest digest;
    digest.update(value);
    return digest.finish();
}

Json input_identities(const Stock& stock, bool infer_string) {
    Json result = Json::object();
    for (const auto& [name, table] : stock.tables) result[name] = table_identity(table, infer_string);
    return result;
}

Json input_multiset_identities(const Stock& stock) {
    Json result = Json::object();
    for (const auto& [name, table] : stock.tables) result[name] = table_multiset_identity(table);
    return result;
}

std::string identities_sha256(const Json& identities) {
    return sha256(identities.dump());
}

std::string sse_input_sha256(const Stock& stock, const Json& phase, bool infer_string, const Json& recovery) {
    Json value{{"date", stock.date}, {"code", stock.code}, {"phase", phase},
               {"frames", input_identities(stock, infer_string)}};
    if (!recovery.is_null()) value["input_recovery"] = recovery;
    return sha256(value.dump());
}

void verify_sha256(const std::string& observed, const std::string& expected) {
    if (expected.size() != 64 || expected.find_first_not_of("0123456789abcdef") != expected.npos)
        throw std::invalid_argument("expected SHA-256 must have 64 lowercase hex digits");
    if (observed != expected) throw std::runtime_error("input SHA-256 mismatch");
}
}
