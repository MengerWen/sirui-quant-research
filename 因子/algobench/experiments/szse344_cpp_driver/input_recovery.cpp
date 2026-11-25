#include "input_recovery.hpp"

#include <arrow/compute/api.h>
#include <openssl/core_names.h>
#include <openssl/evp.h>

#include <algorithm>
#include <bit>
#include <numeric>
#include <unordered_map>

namespace b2 {
namespace {
constexpr std::array table_names{"order", "trade", "cancel"};
using Indices = std::vector<std::size_t>;

void check_sha(const Json& value) {
    const auto sha = value.get<std::string>();
    ds::verify_sha256(sha, sha);
}

void check_identity(const Json& value, std::string_view schema) {
    require(value.is_object() && value.at("schema_version") == schema &&
        value.at("rows").is_number_integer() && value.at("rows") >= 0 &&
        value.at("columns").is_array() && value.at("dtypes").is_object(),
        "invalid signed table identity");
    check_sha(value.at("values_sha256"));
    check_sha(value.at("null_mask_sha256"));
}

Json table_identity(const std::string& name, const ds::StockTable& table, bool infer_string) {
    return ds::input_identities({"", "", {{name, table}}}, infer_string).at(name);
}

ds::StockTable take(const ds::StockTable& source, const Indices& positions) {
    arrow::Int64Builder builder;
    checked(builder.Reserve(positions.size()));
    for (const auto position : positions) builder.UnsafeAppend(position);
    auto result = source;
    result.table = checked(arrow::compute::Take(source.table, checked(builder.Finish()),
        arrow::compute::TakeOptions::NoBoundsCheck())).table();
    return result;
}

std::vector<std::int64_t> keys(const ds::StockTable& source, const char* name) {
    const auto column = source.table->GetColumnByName(name);
    require(column && !column->null_count(), "signed input ordering requires non-null sequence keys");
    std::vector<std::int64_t> result;
    result.reserve(column->length());
    for (const auto& chunk : column->chunks()) {
        if (chunk->type_id() == arrow::Type::INT32) {
            const auto& values = static_cast<const arrow::Int32Array&>(*chunk);
            for (std::int64_t i = 0; i < values.length(); ++i) result.push_back(values.Value(i));
        } else {
            require(chunk->type_id() == arrow::Type::INT64, "invalid signed input sequence key type");
            const auto& values = static_cast<const arrow::Int64Array&>(*chunk);
            for (std::int64_t i = 0; i < values.length(); ++i) result.push_back(values.Value(i));
        }
    }
    return result;
}

std::uint64_t numeric_hash(std::uint64_t value) {
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}

// A1 exposes the ordered identity. For the historical certificate's NumPy
// lexsort, derive its row keys, then use A1 to hash the reordered Arrow table.
class StringHash {
public:
    std::uint64_t operator()(const std::string& value) const {
        constexpr std::string_view key = "0123456789123456";
        std::size_t size = 8;
        OSSL_PARAM parameters[]{OSSL_PARAM_construct_size_t(OSSL_MAC_PARAM_SIZE, &size), OSSL_PARAM_construct_end()};
        require(mac_ != nullptr, "cannot initialize signed input multiset hash");
        std::unique_ptr<EVP_MAC_CTX, decltype(&EVP_MAC_CTX_free)> ctx(EVP_MAC_CTX_new(mac_.get()), EVP_MAC_CTX_free);
        std::array<unsigned char, 8> bytes{};
        require(ctx && EVP_MAC_init(ctx.get(), reinterpret_cast<const unsigned char*>(key.data()), key.size(), parameters) &&
            EVP_MAC_update(ctx.get(), reinterpret_cast<const unsigned char*>(value.data()), value.size()) &&
            EVP_MAC_final(ctx.get(), bytes.data(), &size, bytes.size()) && size == bytes.size(),
            "cannot hash signed input multiset key");
        std::uint64_t word = 0;
        for (std::size_t i = 0; i < bytes.size(); ++i) word |= std::uint64_t(bytes[i]) << (8 * i);
        return numeric_hash(word);
    }

private:
    std::unique_ptr<EVP_MAC, decltype(&EVP_MAC_free)> mac_{EVP_MAC_fetch(nullptr, "SIPHASH", nullptr), EVP_MAC_free};
};

Json multiset(const std::string& name, const ds::StockTable& table, bool infer_string) {
    const auto& source = *table.table;
    std::vector<std::vector<std::uint64_t>> hashes;
    StringHash string_hash;
    for (int index = 0; index < source.num_columns(); ++index) {
        auto& result = hashes.emplace_back();
        result.reserve(source.num_rows());
        const auto& field = source.field(index)->name();
        const bool promoted = table.promoted_integers.contains(field);
        std::unordered_map<std::string_view, std::uint64_t> strings;
        for (const auto& chunk : source.column(index)->chunks()) {
            for (std::int64_t i = 0; i < chunk->length(); ++i) {
                const bool missing = chunk->IsNull(i);
                constexpr std::uint64_t nan = 0x7ff8000000000000ULL;
                std::uint64_t bits;
                switch (chunk->type_id()) {
                    case arrow::Type::STRING: {
                        if (missing) {
                            result.push_back(string_hash(infer_string && field != "code"
                                ? R"({"kind":"float","value":"nan"})" : R"({"kind":"null"})"));
                        } else {
                            const auto value = static_cast<const arrow::StringArray&>(*chunk).GetView(i);
                            const auto [entry, inserted] = strings.try_emplace(value);
                            if (inserted) entry->second = string_hash(Json{{"kind", "str"}, {"value", value}}.dump());
                            result.push_back(entry->second);
                        }
                        continue;
                    }
                    case arrow::Type::INT32: {
                        const auto value = static_cast<const arrow::Int32Array&>(*chunk).Value(i);
                        bits = promoted ? (missing ? nan : std::bit_cast<std::uint64_t>(double(value))) : std::uint32_t(value);
                        break;
                    }
                    case arrow::Type::INT64: {
                        const auto value = static_cast<const arrow::Int64Array&>(*chunk).Value(i);
                        bits = promoted ? (missing ? nan : std::bit_cast<std::uint64_t>(double(value))) : std::uint64_t(value);
                        break;
                    }
                    case arrow::Type::DOUBLE:
                        bits = missing ? nan : std::bit_cast<std::uint64_t>(static_cast<const arrow::DoubleArray&>(*chunk).Value(i));
                        break;
                    case arrow::Type::TIMESTAMP:
                        bits = missing ? std::uint64_t{1} << 63 :
                            std::uint64_t(static_cast<const arrow::TimestampArray&>(*chunk).Value(i));
                        break;
                    default: throw std::invalid_argument("unsupported signed input multiset column");
                }
                result.push_back(numeric_hash(bits));
            }
        }
    }
    Indices positions(source.num_rows());
    std::iota(positions.begin(), positions.end(), 0);
    std::stable_sort(positions.begin(), positions.end(), [&](auto a, auto b) {
        for (const auto& column : hashes)
            if (column[a] != column[b]) return column[a] < column[b];
        return false;
    });
    auto identity = table_identity(name, take(table, positions), infer_string);
    identity["schema_version"] = "formal-input-row-multiset-v1";
    return identity;
}
}  // namespace

void InputRecovery::bind(const ds::Plan& plan, const Json& stock_hashes, const Json& stock_tables) {
    date_ = plan.date;
    hashes_ = stock_hashes;
    tables_ = stock_tables;
    require(hashes_.is_object() && tables_.is_object(), "input signatures must be stock-keyed objects");
    if (!hashes_.empty())
        require(hashes_.size() == plan.codes.size(), "input signature coverage differs");
    for (const auto& [code, sha] : hashes_.items()) {
        require(std::binary_search(plan.codes.begin(), plan.codes.end(), code), "input signature for foreign stock " + code);
        check_sha(sha);
    }
    for (const auto& [code, identities] : tables_.items()) {
        require(hashes_.contains(code) && identities.is_object() && identities.size() == table_names.size(),
            "signed table identities have no matching stock signature: " + code);
        for (const auto* name : table_names) check_identity(identities.at(name), "formal-exactness-identity-v1");
        ds::verify_sha256(ds::identities_sha256(identities), hashes_.at(code).get<std::string>());
    }
}

void InputRecovery::add_certificate(const Json& document, const std::string& reference_sha256) {
    const auto schema = document.at("schema_version");
    require(schema == "szse344-signed-order-permutation-v1" || schema == "szse344-signed-stock-table-permutation-v2",
        "invalid signed permutation schema");
    const auto name = schema == "szse344-signed-order-permutation-v1" ? "order" : document.at("table").get<std::string>();
    const auto code = document.at("code").get<std::string>();
    require(std::find(table_names.begin(), table_names.end(), name) != table_names.end() &&
        !reference_sha256.empty() && document.at("date") == date_ &&
        document.at("reference_sha256") == reference_sha256 && hashes_.contains(code) &&
        document.at("expected_input_sha256") == hashes_.at(code), "signed permutation is outside its frozen stock scope");
    const auto& ranks = document.at("canonical_ranks");
    const auto& identities = document.at("identities");
    require(ranks.is_array() && !ranks.empty() && ranks.size() <= recovery_rows, "signed permutation row count out of range");
    Certificate certificate{{}, identities.at("ordered"), identities.at("multiset")};
    check_identity(certificate.ordered, "formal-exactness-identity-v1");
    check_identity(certificate.multiset, "formal-input-row-multiset-v1");
    require(certificate.ordered.at("rows") == ranks.size() && certificate.multiset.at("rows") == ranks.size() &&
        certificate.ordered.at("dtypes") == certificate.multiset.at("dtypes") &&
        certificate.ordered.at("columns") == certificate.multiset.at("columns") &&
        (!tables_.contains(code) || tables_.at(code).at(name) == certificate.ordered),
        "signed permutation table identity differs");
    std::vector<bool> seen(ranks.size());
    for (const auto& rank : ranks) {
        require(rank.is_number_integer() && rank >= 0 && rank < ranks.size(), "signed permutation rank out of range");
        const auto position = rank.get<std::size_t>();
        require(!seen[position], "signed permutation repeats a row");
        seen[position] = true;
        certificate.ranks.push_back(position);
    }
    require(certificates_[code].try_emplace(name, std::move(certificate)).second, "duplicate signed table permutation");
}

void InputRecovery::check(const std::string& code, const Json& identities) const {
    if (hashes_.empty()) return;
    const auto observed = ds::identities_sha256(identities);
    const auto expected = hashes_.at(code).get<std::string>();
    if (observed == expected) return;
    std::string message = "input SHA-256 mismatch (expected " + expected + ", observed " + observed + ")";
    for (const auto* name : table_names) {
        const Json* target = nullptr;
        if (tables_.contains(code)) target = &tables_.at(code).at(name);
        else if (const auto certs = certificates_.find(code); certs != certificates_.end() && certs->second.contains(name))
            target = &certs->second.at(name).ordered;
        const auto& actual = identities.at(name);
        if (target && *target == actual) continue;
        message += "; " + std::string(name) + " expected SHA-256 " +
            (target ? ds::identities_sha256(*target) : "unavailable (aggregate-only reference)") +
            ", observed SHA-256 " + ds::identities_sha256(actual);
    }
    throw std::runtime_error(message);
}

Json InputRecovery::verify(ds::Stock& stock, bool infer_string, const std::function<ds::Stock()>& reread,
        InputRecoveryOutcome* outcome) const {
    if (outcome) *outcome = {};
    const auto observed = ds::input_identities(stock, infer_string);
    if (hashes_.empty() || ds::identities_sha256(observed) == hashes_.at(stock.code).get<std::string>()) return observed;
    enum class Method { original, certificate, canonical_reorder };
    struct Candidate {
        std::string name;
        ds::StockTable table;
        Json identity;
        Method method = Method::original;
    };
    std::array<std::vector<Candidate>, table_names.size()> alternatives;
    const auto certs = certificates_.find(stock.code);
    for (std::size_t i = 0; i < table_names.size(); ++i) {
        const std::string name = table_names[i];
        const auto& source = stock.tables.at(name);
        auto& choices = alternatives[i];
        choices.push_back({name, source, observed.at(name)});
        if (tables_.contains(stock.code) && tables_.at(stock.code).at(name) == observed.at(name)) continue;
        if (certs != certificates_.end() && certs->second.contains(name)) {
            const auto& cert = certs->second.at(name);
            if (source.table->num_rows() != static_cast<std::int64_t>(cert.ranks.size()) ||
                    multiset(name, source, infer_string) != cert.multiset) continue;
            const auto channel = keys(source, "channel_no");
            const auto sequence = keys(source, "seq");
            const auto key = [&](std::size_t row) { return std::pair(channel[row], sequence[row]); };
            Indices canonical(sequence.size());
            std::iota(canonical.begin(), canonical.end(), 0);
            std::sort(canonical.begin(), canonical.end(), [&](auto a, auto b) { return key(a) < key(b); });
            if (std::adjacent_find(canonical.begin(), canonical.end(),
                    [&](auto a, auto b) { return key(a) == key(b); }) != canonical.end()) continue;
            Indices positions;
            positions.reserve(cert.ranks.size());
            for (auto rank : cert.ranks) positions.push_back(canonical[rank]);
            auto restored = take(source, positions);
            auto identity = table_identity(name, restored, infer_string);
            if (identity == cert.ordered)
                choices.push_back({name, std::move(restored), std::move(identity), Method::certificate});
        }
        const auto sequence_column = source.table->GetColumnByName("seq");
        if (sequence_column->null_count()) continue;
        const auto sequence = keys(source, "seq");
        if (std::is_sorted(sequence.begin(), sequence.end())) continue;
        Indices positions(sequence.size());
        std::iota(positions.begin(), positions.end(), 0);
        std::stable_sort(positions.begin(), positions.end(), [&](auto a, auto b) { return sequence[a] < sequence[b]; });
        auto sorted = take(source, positions);
        auto identity = table_identity(name, sorted, infer_string);
        choices.push_back({name, std::move(sorted), std::move(identity), Method::canonical_reorder});
    }
    for (const auto& order : alternatives[0])
        for (const auto& trade : alternatives[1])
            for (const auto& cancel : alternatives[2]) {
                const Json identities{{order.name, order.identity}, {trade.name, trade.identity}, {cancel.name, cancel.identity}};
                if (ds::identities_sha256(identities) == hashes_.at(stock.code).get<std::string>()) {
                    stock.tables[order.name] = order.table;
                    stock.tables[trade.name] = trade.table;
                    stock.tables[cancel.name] = cancel.table;
                    if (outcome) {
                        for (const auto method : {order.method, trade.method, cancel.method}) {
                            outcome->certificate |= method == Method::certificate;
                            outcome->canonical_reorder |= method == Method::canonical_reorder;
                        }
                    }
                    return identities;
                }
            }
    // Retry only a bounded stock. A second read may supply a different order,
    // but cannot replace rows missing from or altered in the original read.
    std::uint64_t rows = 0;
    for (const auto& [name, identity] : observed.items()) {
        if (tables_.contains(stock.code) && identity.at("rows") != tables_.at(stock.code).at(name).at("rows"))
            check(stock.code, observed);
        rows += identity.at("rows").get<std::uint64_t>();
    }
    if (reread && rows <= recovery_rows) {
        auto second = reread();
        require(second.code == stock.code && second.date == stock.date, "ordered reread returned a foreign stock");
        for (const auto* name : table_names) {
            const auto& first = stock.tables.at(name);
            const auto& next = second.tables.at(name);
            if (first.table->num_rows() != next.table->num_rows() ||
                multiset(name, first, infer_string) != multiset(name, next, infer_string))
                check(stock.code, observed);
        }
        auto identities = verify(second, infer_string, {}, outcome);
        stock.tables = std::move(second.tables);
        if (outcome) outcome->ordered_reread = true;
        return identities;
    }
    check(stock.code, observed);
    throw std::logic_error("signed input recovery lost a matching identity");
}
}  // namespace b2
