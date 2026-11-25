#include "opening_attribution.hpp"
#include "../../native/opening_cpp/opening_math.hpp"

#include <arrow/api.h>
#include <json.hpp>
#include <openssl/core_names.h>
#include <openssl/evp.h>
#include <openssl/params.h>

#include <algorithm>
#include <bit>
#include <charconv>
#include <cmath>
#include <cstdio>
#include <numeric>
#include <set>
#include <tuple>

namespace sse340 {
namespace {

using Json = nlohmann::json;
namespace math = opening_cpp::opening_math;
using Batch = std::shared_ptr<arrow::RecordBatch>;
static_assert(std::endian::native == std::endian::little);

void checked(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

struct AuditColumns {
    AuditColumns(Integer rows, std::string_view date, std::string_view code) : count(rows) {
        add<arrow::StringBuilder>("date", [&](auto) { return date; });
        add<arrow::StringBuilder>("code", [&](auto) { return code; });
    }

    template<class Builder, class Function>
    void add(std::string name, Function value, bool null_nan = false) {
        Builder builder;
        checked(builder.Reserve(count));
        for (Integer i = 0; i < count; ++i) {
            const auto cell = value(i);
            if constexpr (std::is_same_v<Builder, arrow::DoubleBuilder>) {
                if (null_nan && std::isnan(cell)) {
                    checked(builder.AppendNull());
                    continue;
                }
            }
            checked(builder.Append(cell));
        }
        append(std::move(name), builder);
    }

    template<class Builder>
    void append(std::string name, Builder& builder) {
        std::shared_ptr<arrow::Array> column;
        checked(builder.Finish(&column));
        fields.push_back(arrow::field(std::move(name), column->type()));
        columns.push_back(std::move(column));
    }

    Batch finish() const { return arrow::RecordBatch::Make(arrow::schema(fields), count, columns); }

    Integer count;
    std::vector<std::shared_ptr<arrow::Field>> fields;
    std::vector<std::shared_ptr<arrow::Array>> columns;
};

std::string hex(std::span<const unsigned char> bytes) {
    constexpr std::string_view digits = "0123456789abcdef";
    std::string result;
    result.reserve(bytes.size() * 2);
    for (auto byte : bytes) {
        result.push_back(digits[byte >> 4]);
        result.push_back(digits[byte & 15]);
    }
    return result;
}

class Sha256 {
public:
    Sha256() {
        if (!ctx_ || EVP_DigestInit_ex(ctx_.get(), EVP_sha256(), nullptr) != 1)
            throw std::runtime_error("cannot initialize opening audit SHA-256");
    }
    void update(const void* data, std::size_t size) {
        if (size && EVP_DigestUpdate(ctx_.get(), data, size) != 1)
            throw std::runtime_error("cannot update opening audit SHA-256");
    }
    void update(std::string_view value) { update(value.data(), value.size()); }
    std::string finish() {
        std::array<unsigned char, 32> result{};
        unsigned length = 0;
        if (EVP_DigestFinal_ex(ctx_.get(), result.data(), &length) != 1 || length != result.size())
            throw std::runtime_error("cannot finalize opening audit SHA-256");
        return hex(result);
    }
private:
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> ctx_{EVP_MD_CTX_new(), EVP_MD_CTX_free};
};

std::uint64_t mix_hash(std::uint64_t value) {
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}

class CanonicalObjectHash {
public:
    std::uint64_t operator()(std::string_view token) const {
        static constexpr std::string_view key = "0123456789123456";
        std::size_t size = sizeof(std::uint64_t), output = 0;
        std::uint64_t hash{};
        OSSL_PARAM params[]{OSSL_PARAM_construct_size_t(OSSL_MAC_PARAM_SIZE, &size), OSSL_PARAM_construct_end()};
        if (!context_ || EVP_MAC_init(context_.get(), reinterpret_cast<const unsigned char*>(key.data()), key.size(), params) != 1
            || EVP_MAC_update(context_.get(), reinterpret_cast<const unsigned char*>(token.data()), token.size()) != 1
            || EVP_MAC_final(context_.get(), reinterpret_cast<unsigned char*>(&hash), &output, size) != 1 || output != size)
            throw std::runtime_error("cannot hash canonical opening audit string/list");
        return mix_hash(hash);
    }
private:
    std::unique_ptr<EVP_MAC, decltype(&EVP_MAC_free)> mac_{EVP_MAC_fetch(nullptr, "SIPHASH", nullptr), EVP_MAC_free};
    std::unique_ptr<EVP_MAC_CTX, decltype(&EVP_MAC_CTX_free)> context_{
        mac_ ? EVP_MAC_CTX_new(mac_.get()) : nullptr, EVP_MAC_CTX_free};
};

std::string canonical_list(const arrow::ListArray& array, Integer index) {
    const auto& values = static_cast<const arrow::Int64Array&>(*array.values());
    const auto begin = array.value_offset(index);
    const auto size = array.value_length(index);
    std::string out = "{\"dtype\":\"int64\",\"kind\":\"array\",\"shape\":[" + std::to_string(size) + "],\"value\":[";
    for (Integer i = 0; i < size; ++i) {
        if (i) out += ',';
        out += "{\"kind\":\"int\",\"value\":" + std::to_string(values.Value(begin + i)) + "}";
    }
    return out + "]}";
}

std::uint64_t canonical_cell(const arrow::Array& column, Integer index,
    const CanonicalObjectHash& objects) {
    switch (column.type_id()) {
    case arrow::Type::INT8:
        return mix_hash(static_cast<std::uint8_t>(static_cast<const arrow::Int8Array&>(column).Value(index)));
    case arrow::Type::INT16:
        return mix_hash(static_cast<std::uint16_t>(static_cast<const arrow::Int16Array&>(column).Value(index)));
    case arrow::Type::INT64:
        return mix_hash(static_cast<const arrow::Int64Array&>(column).Value(index));
    case arrow::Type::UINT64:
        return mix_hash(static_cast<const arrow::UInt64Array&>(column).Value(index));
    case arrow::Type::BOOL:
        return mix_hash(static_cast<const arrow::BooleanArray&>(column).Value(index));
    case arrow::Type::DOUBLE: {
        const auto value = column.IsNull(index) ? opening_missing : static_cast<const arrow::DoubleArray&>(column).Value(index);
        return mix_hash(std::bit_cast<std::uint64_t>(value));
    }
    case arrow::Type::STRING:
        return objects(Json{{"kind", "str"},
            {"value", static_cast<const arrow::StringArray&>(column).GetView(index)}}.dump());
    case arrow::Type::LIST:
        return objects(canonical_list(static_cast<const arrow::ListArray&>(column), index));
    default: throw std::logic_error("unhandled opening audit dtype");
    }
}

std::string_view dtype_name(const arrow::Array& values) {
    switch (values.type_id()) {
    case arrow::Type::INT8: return "int8";
    case arrow::Type::INT16: return "int16";
    case arrow::Type::INT64: return "int64";
    case arrow::Type::UINT64: return "uint64";
    case arrow::Type::BOOL: return "bool";
    case arrow::Type::DOUBLE: return "float64";
    case arrow::Type::STRING: return "str";
    case arrow::Type::LIST: return "object";
    default: throw std::logic_error("unhandled opening audit dtype");
    }
}

Json frame_identity(const arrow::RecordBatch& rows, int skip = 0) {
    auto names = rows.schema()->field_names();
    names.erase(names.begin(), names.begin() + skip);
    const auto header = Json(names).dump();
    Sha256 data, nulls;
    data.update(header);
    nulls.update(header);
    const CanonicalObjectHash objects;
    const std::string_view separator("\0", 1);
    Json dtypes = Json::object();
    std::vector<std::uint8_t> mask((rows.num_rows() + 7) / 8);
    std::vector<std::uint64_t> hashes(rows.num_rows());
    for (int i = skip; i < rows.num_columns(); ++i) {
        const auto& column = *rows.column(i);
        const auto& name = names[i - skip];
        const auto dtype = dtype_name(column);
        dtypes[name] = dtype;
        data.update(name);
        data.update(separator);
        data.update(dtype);
        data.update(separator);
        std::fill(mask.begin(), mask.end(), 0);
        for (Integer row = 0; row < rows.num_rows(); ++row) {
            hashes[row] = canonical_cell(column, row, objects);
            const bool missing = column.IsNull(row) || (column.type_id() == arrow::Type::DOUBLE
                && std::isnan(static_cast<const arrow::DoubleArray&>(column).Value(row)));
            mask[row / 8] |= static_cast<std::uint8_t>(missing << (row % 8));
        }
        data.update(hashes.data(), hashes.size() * sizeof(hashes.front()));
        nulls.update(name);
        nulls.update(separator);
        nulls.update(mask.data(), mask.size());
    }
    return Json{{"schema_version", "formal-exactness-identity-v1"}, {"rows", rows.num_rows()},
        {"columns", names}, {"dtypes", dtypes}, {"values_sha256", data.finish()}, {"null_mask_sha256", nulls.finish()}};
}

Batch maxima(const OpeningScoredStock& stock, std::span<const std::size_t> ordered,
    std::string_view date, std::string_view code) {
    struct Maximum {
        Integer order;
        std::int8_t group, side;
        std::uint64_t tied = 0;
        double value = -std::numeric_limits<double>::infinity();
        double runner = -std::numeric_limits<double>::infinity();
        std::int16_t observed = 0;
    };
    const auto slots = [] {
        std::array<std::size_t, opening_mechanism_members.size()> result{};
        for (std::size_t i = 0; i < result.size(); ++i)
            result[i] = std::find(opening_base_ids.begin(), opening_base_ids.end(), opening_mechanism_members[i])
                - opening_base_ids.begin();
        return result;
    }();
    std::vector<Maximum> values;
    values.reserve(ordered.size() * (opening_mechanism_end.size() + 1));
    for (std::size_t group = 0; group <= opening_mechanism_end.size(); ++group) {
        const auto start = group > 1 ? opening_mechanism_end[group - 2] : 0;
        const auto stop = group ? opening_mechanism_end[group - 1] : slots.size();
        for (const auto row : ordered) {
            const auto& order = stock.orders[row];
            Maximum out{order.id, static_cast<std::int8_t>(group), static_cast<std::int8_t>(order.side)};
            for (auto member = start; member < stop; ++member) {
                const auto slot = slots[member];
                if (!order.observed[slot]) continue;
                const auto score = order.values[slot];
                const auto bit = std::uint64_t{1} << (member - start);
                ++out.observed;
                if (score > out.value) {
                    out.runner = out.value;
                    out.tied = bit;
                } else {
                    out.runner = std::max(out.runner, score);
                    if (score == out.value) out.tied |= bit;
                }
                out.value = std::max(out.value, score);
            }
            if (!out.observed) out.value = opening_missing;
            if (out.observed < 2) out.runner = opening_missing;
            values.push_back(out);
        }
    }
    AuditColumns out(values.size(), date, code);
    out.add<arrow::Int8Builder>("mechanism_group", [&](auto i) { return values[i].group; });
    out.add<arrow::Int64Builder>("order_id", [&](auto i) { return values[i].order; });
    out.add<arrow::Int8Builder>("side_code", [&](auto i) { return values[i].side; });
    out.add<arrow::UInt64Builder>("tied_member_bits", [&](auto i) { return values[i].tied; });
    out.add<arrow::DoubleBuilder>("maximum", [&](auto i) { return values[i].value; }, true);
    out.add<arrow::DoubleBuilder>("runner_up", [&](auto i) { return values[i].runner; }, true);
    out.add<arrow::Int16Builder>("observed_member_count", [&](auto i) { return values[i].observed; });
    return out.finish();
}

Batch f63(const OpeningScoredStock& stock, std::span<const std::size_t> ordered,
    std::string_view date, std::string_view code) {
    AuditColumns out(ordered.size(), date, code);
    const auto row = [&](Integer i) -> const auto& { return stock.f63_evidence.at(ordered[i]); };
    const auto mechanism = [&](Integer i) -> const auto& { return stock.mechanisms.at(ordered[i]); };
    out.add<arrow::Int64Builder>("order_id", [&](auto i) { return row(i).order_id; });
    out.add<arrow::Int8Builder>("side_code", [&](auto i) { return static_cast<std::int8_t>(row(i).side); });
    out.add<arrow::DoubleBuilder>("old_context", [&](auto i) { return row(i).old_context; });
    out.add<arrow::DoubleBuilder>("new_context", [&](auto i) { return row(i).new_context; });
    out.add<arrow::DoubleBuilder>("old_marketability", [&](auto i) { return row(i).old_marketability; }, true);
    out.add<arrow::DoubleBuilder>("new_marketability", [&](auto i) { return row(i).new_marketability; }, true);
    out.add<arrow::BooleanBuilder>("old_coverage", [&](auto i) { return row(i).coverage; });
    out.add<arrow::BooleanBuilder>("new_coverage", [&](auto i) { return row(i).coverage; });
    out.add<arrow::BooleanBuilder>("near_touch", [&](auto i) { return row(i).near_touch; });
    out.add<arrow::DoubleBuilder>("signed_gap_ticks", [&](auto i) { return row(i).signed_gap_ticks; }, true);
    out.add<arrow::Int8Builder>("order_type_code", [](auto) { return 1; });
    out.add<arrow::DoubleBuilder>("mechanism", [&](auto i) { return mechanism(i).strength(); });
    out.add<arrow::BooleanBuilder>("mechanism_observed", [&](auto i) { return mechanism(i).observed.any(); });
    out.add<arrow::DoubleBuilder>("old_contribution", [&](auto i) {
        return row(i).coverage && mechanism(i).observed.any() ? mechanism(i).strength() * row(i).old_context : 0.0;
    });
    out.add<arrow::DoubleBuilder>("new_contribution", [&](auto i) {
        return row(i).coverage && mechanism(i).observed.any() ? mechanism(i).strength() * row(i).new_context : 0.0;
    });
    return out.finish();
}

Batch matched_icebergs(const OpeningScoredStock& stock, std::string_view date, std::string_view code) {
    AuditColumns out(stock.f40_edges.size(), date, code);
    out.add<arrow::Int64Builder>("episode_id", [&](auto i) { return stock.f40_edges[i].episode_id; });
    out.add<arrow::Int64Builder>("replacement_order_id", [&](auto i) { return stock.f40_edges[i].replacement_order_id; });
    out.add<arrow::DoubleBuilder>("W", [&](auto i) { return stock.f40_edges[i].weight; });
    out.add<arrow::Int64Builder>("episode_end_seq", [&](auto i) { return stock.f40_edges[i].episode_end_seq; });
    out.add<arrow::Int64Builder>("replacement_submit_seq", [&](auto i) { return stock.f40_edges[i].replacement_submit_seq; });
    out.add<arrow::Int64Builder>("source_order_id", [&](auto i) { return stock.f40_edges[i].source_order_id; });
    return out.finish();
}

std::string_view template_branch(const OpeningTemplateWinner& row) {
    const auto profile = row.evidence.profile;
    const bool retreat = profile == TemplateProfile::retreat;
    const auto side = static_cast<int>(row.evidence.action.side);
    const auto& event = row.evidence.event;
    if (row.factor == 0) return retreat ? "retreat" : "aggressive";
    if (row.factor == 1) return retreat ? "toward" : "away";
    if (row.factor == 19 || row.factor == 20) {
        const auto bid = (row.factor == 19) == (side == 1);
        const bool positive = side * (bid ? event.after_bid - event.before_bid : event.after_ask - event.before_ask) > 0.0;
        return row.factor == 19 ? (positive ? "aggressive" : "retreat") : (positive ? "away" : "toward");
    }
    if (row.factor == 2 || row.factor == 4 || row.factor == 5 || row.factor == 7) return "matched";
    return retreat ? "opposed" : "aligned";
}

Batch responses(const OpeningScoredStock& stock, std::string_view date, std::string_view code) {
    constexpr std::array predicates{
        "own_bbo_single_side_tick_change_v1", "opponent_bbo_single_side_tick_change_v1",
        "surviving_old_order_qty_ahead_strict_increase_v1", "trade_normal_qty_or_same_side_top5_depletion_v1",
        "complete_bbo_spread_strict_narrowing_v1", "complete_bbo_spread_strict_widening_v1",
        "observable_top5_imbalance_strict_sign_flip_v1", "microprice_sigma4_strict_gt_sigma32_complete32_v1",
        "ofi8_online_state_increment_aligned_v1", "ofi8_online_state_increment_opposed_v1",
        "ofi32_online_state_increment_aligned_v1", "ofi32_online_state_increment_opposed_v1",
        "tradeflow8_event_position_state_increment_aligned_v1", "tradeflow8_event_position_state_increment_opposed_v1",
        "microprice_trend8_online_state_increment_aligned_v1", "microprice_trend8_online_state_increment_opposed_v1",
        "microprice_trend32_online_state_increment_aligned_v1", "microprice_trend32_online_state_increment_opposed_v1",
        "adjacent_observable_microprice_jump_ge_one_tick_v1",
        "own_bbo_single_side_tick_change_v1", "opponent_bbo_single_side_tick_change_v1"};
    constexpr std::array profiles{"chase", "priority", "active_priority", "retreat", "target_repair_own", "target_repair_opp"};
    constexpr std::array kinds{"order", "trade", "cancel"};
    constexpr std::string_view registry_hash = "96703957f5e24ef27fb9fe968b3b1faf630010c3fb3cdd31a7170d4b66fd4585";
    std::vector<const OpeningTemplateWinner*> rows;
    for (const auto& winner : stock.template_winners) rows.push_back(&winner);
    std::sort(rows.begin(), rows.end(), [](const auto* a, const auto* b) {
        return std::tie(a->factor, a->lifecycle_slot) < std::tie(b->factor, b->lifecycle_slot);
    });
    const auto event = [&](Integer i) -> const auto& { return rows[i]->evidence.event; };
    const auto action = [&](Integer i) -> const auto& { return rows[i]->evidence.action; };
    const auto evidence = [&](Integer i) -> const auto& { return rows[i]->evidence; };
    AuditColumns out(rows.size(), date, code);
    out.add<arrow::StringBuilder>("factor_id", [&](auto i) { return opening_template_ids[rows[i]->factor]; });
    out.add<arrow::StringBuilder>("specification_id", [&](auto i) {
        std::string id(opening_template_ids[rows[i]->factor]);
        id.resize(id.size() - 2);
        return id + "_v1";
    });
    out.add<arrow::StringBuilder>("response_registry_hash", [&](auto) { return registry_hash; });
    out.add<arrow::StringBuilder>("event_predicate_id", [&](auto i) { return predicates[rows[i]->factor]; });
    out.add<arrow::Int64Builder>("response_order_id", [&](auto i) { return rows[i]->owner; });
    out.add<arrow::Int64Builder>("old_order_id", [&](auto i) { return action(i).old_id; });
    out.add<arrow::Int8Builder>("side_code", [&](auto i) { return static_cast<std::int8_t>(action(i).side); });
    out.add<arrow::Int64Builder>("event_seq", [&](auto i) { return event(i).sequence; });
    out.add<arrow::Int64Builder>("event_ts_ns", [&](auto i) { return event(i).timestamp; });
    out.add<arrow::StringBuilder>("event_type", [&](auto i) { return kinds[static_cast<std::size_t>(event(i).kind)]; });
    out.add<arrow::StringBuilder>("event_branch", [&](auto i) { return template_branch(*rows[i]); });
    auto ids = std::make_shared<arrow::Int64Builder>();
    arrow::ListBuilder list(arrow::default_memory_pool(), ids);
    for (Integer i = 0; i < out.count; ++i) {
        checked(list.Append());
        if (event(i).first_trigger > 0) checked(ids->Append(event(i).first_trigger));
        if (event(i).second_trigger > 0 && event(i).second_trigger != event(i).first_trigger)
            checked(ids->Append(event(i).second_trigger));
    }
    out.append("trigger_order_ids", list);
    out.add<arrow::Int64Builder>("action_seq", [&](auto i) { return action(i).sequence; });
    out.add<arrow::Int64Builder>("action_ts_ns", [&](auto i) { return action(i).timestamp; });
    out.add<arrow::StringBuilder>("action_kind", [&](auto i) { return action(i).replacement ? "replace" : "cancel"; });
    out.add<arrow::StringBuilder>("action_profile", [&](auto i) { return profiles[static_cast<unsigned>(evidence(i).profile) - 1]; });
    out.add<arrow::DoubleBuilder>("wall_seconds", [&](auto i) { return static_cast<double>(action(i).timestamp - event(i).timestamp) / 1e9; });
    out.add<arrow::Int64Builder>("event_distance", [&](auto i) { return action(i).sequence - event(i).sequence; });
    out.add<arrow::DoubleBuilder>("pair_quality", [&](auto i) { return action(i).quality; });
    out.add<arrow::DoubleBuilder>("profile_strength", [&](auto i) { return evidence(i).strength; });
    out.add<arrow::DoubleBuilder>("score", [&](auto i) { return evidence(i).score; });
    out.add<arrow::DoubleBuilder>("channel_chase", [&](auto i) { return action(i).chase; });
    out.add<arrow::DoubleBuilder>("channel_active", [&](auto i) { return action(i).active; });
    out.add<arrow::DoubleBuilder>("channel_active_priority", [&](auto i) { return action(i).active_priority; });
    out.add<arrow::DoubleBuilder>("channel_retreat", [&](auto i) { return action(i).retreat; });
    out.add<arrow::DoubleBuilder>("channel_shrink", [&](auto i) { return action(i).replacement ? opening_missing : action(i).retreat; });
    out.add<arrow::DoubleBuilder>("pair_wall_seconds", [&](auto i) { return action(i).pair_seconds; });
    out.add<arrow::DoubleBuilder>("channel_queue", [&](auto i) {
        const auto before = action(i).new_ahead + event(i).trigger_quantity;
        return evidence(i).profile == TemplateProfile::priority
            ? std::clamp((before - action(i).new_ahead) / std::max(before, 1.0), 0.0, 1.0) : opening_missing;
    });
    out.add<arrow::DoubleBuilder>("channel_target_repair", [&](auto i) {
        const auto profile = evidence(i).profile;
        return (profile == TemplateProfile::repair_own || profile == TemplateProfile::repair_opposite)
            ? evidence(i).strength : opening_missing;
    });
    out.add<arrow::DoubleBuilder>("pair_event_distance", [&](auto i) { return action(i).pair_events; });
    out.add<arrow::DoubleBuilder>("replacement_quantity", [&](auto i) { return action(i).quantity; });
    out.add<arrow::DoubleBuilder>("remaining_quantity", [&](auto i) { return action(i).remaining; });
    out.add<arrow::DoubleBuilder>("residual_log_quantity_distance", [&](auto i) { return action(i).residual_log_distance; });
    out.add<arrow::DoubleBuilder>("symmetric_quantity_distance", [&](auto i) {
        const auto q = action(i).quantity, r = action(i).remaining;
        return action(i).replacement ? std::max(q, r) / std::min(q, r) - 1.0 : opening_missing;
    });
    out.add<arrow::Int64Builder>("old_submit_seq", [&](auto i) { return action(i).old_submit_sequence; });
    out.add<arrow::Int64Builder>("old_terminal_seq", [&](auto i) { return action(i).old_terminal_sequence; });
    return out.finish();
}

// Python's JSON encoder uses the shortest round-tripping decimal, fixed
// notation through exponent 15, and a signed, two-digit scientific exponent.
void canonical_json(const Json& value, std::string& out) {
    if (value.is_object()) {
        out += '{';
        bool first = true;
        for (auto it = value.begin(); it != value.end(); ++it) {
            if (!first) out += ',';
            first = false;
            out += Json(it.key()).dump();
            out += ':';
            canonical_json(*it, out);
        }
        out += '}';
    } else if (value.is_array()) {
        out += '[';
        bool first = true;
        for (const auto& child : value) {
            if (!first) out += ',';
            first = false;
            canonical_json(child, out);
        }
        out += ']';
    } else if (value.is_number_float()) {
        const auto number = value.get<double>();
        if (!std::isfinite(number)) throw std::logic_error("nonfinite number in opening audit receipt");
        std::array<char, 64> buffer{};
        auto converted = std::to_chars(buffer.data(), buffer.data() + buffer.size(), number, std::chars_format::scientific);
        if (converted.ec != std::errc{}) throw std::logic_error("cannot encode opening audit binary64");
        const std::string_view scientific(buffer.data(), converted.ptr - buffer.data());
        const auto mark = scientific.find('e');
        const auto magnitude = std::stoi(std::string(scientific.substr(mark + 1)));
        if (magnitude >= -4 && magnitude < 16) {
            converted = std::to_chars(buffer.data(), buffer.data() + buffer.size(), number, std::chars_format::fixed);
            if (converted.ec != std::errc{}) throw std::logic_error("cannot encode opening audit binary64");
            const std::string_view fixed(buffer.data(), converted.ptr - buffer.data());
            out += fixed;
            if (fixed.find('.') == fixed.npos) out += ".0";
        } else {
            out += scientific;
        }
    } else {
        out += value.dump();
    }
}

std::string json_hash(const Json& payload) {
    std::string bytes;
    canonical_json(payload, bytes);
    Sha256 digest;
    digest.update(bytes);
    return digest.finish();
}

Json value_summary(std::vector<double> values) {
    std::erase_if(values, [](double value) { return !std::isfinite(value); });
    std::sort(values.begin(), values.end());
    constexpr std::array probabilities{0.0, 0.25, 0.5, 0.75, 0.9, 0.99, 1.0};
    constexpr std::array names{"0.0", "0.25", "0.5", "0.75", "0.9", "0.99", "1.0"};
    auto quantiles = Json::object();
    if (!values.empty()) {
        for (std::size_t i = 0; i < probabilities.size(); ++i) {
            const auto position = static_cast<double>(values.size() - 1) * probabilities[i];
            const auto left = static_cast<std::size_t>(position);
            const auto right = std::min(left + 1, values.size() - 1);
            const auto fraction = position - static_cast<double>(left);
            const auto distance = values[right] - values[left];
            quantiles[names[i]] = fraction < 0.5 ? values[left] + distance * fraction
                : values[right] - distance * (1.0 - fraction);
        }
    }
    return {{"count", values.size()}, {"total", 0.0 + math::numpy_pairwise_sum(values)}, {"quantiles", quantiles}};
}

template<class Array>
const Array& column(const arrow::RecordBatch& rows, std::string_view field) {
    const auto index = rows.schema()->GetFieldIndex(std::string(field));
    if (index < 0) throw std::logic_error("missing opening audit field");
    return static_cast<const Array&>(*rows.column(index));
}

constexpr std::array sides{std::pair{"buy", 1}, std::pair{"sell", -1}, std::pair{"unknown", 0}};

Json mechanism_summary(const arrow::RecordBatch& rows, const OpeningScoredStock& stock) {
    const auto& group_values = column<arrow::Int8Array>(rows, "mechanism_group");
    const auto& side_values = column<arrow::Int8Array>(rows, "side_code");
    const auto& ids = column<arrow::Int64Array>(rows, "order_id");
    const auto& bits = column<arrow::UInt64Array>(rows, "tied_member_bits");
    const auto& maxima = column<arrow::DoubleArray>(rows, "maximum");
    const auto& runners = column<arrow::DoubleArray>(rows, "runner_up");
    const auto& observed = column<arrow::Int16Array>(rows, "observed_member_count");
    constexpr auto invalid = -std::numeric_limits<double>::infinity();
    auto directional = Json::object(), inventory = Json::array(), counts = Json::object();
    const auto group_size = static_cast<Integer>(stock.orders.size());
    for (std::size_t group = 0; group <= opening_mechanism_ids.size(); ++group) {
        const auto name = group ? opening_mechanism_ids[group - 1] : std::string_view("all");
        inventory.push_back(name);
        const auto start = group > 1 ? opening_mechanism_end[group - 2] : 0;
        const auto stop = group ? opening_mechanism_end[group - 1] : opening_mechanism_members.size();
        const auto members = std::span(opening_mechanism_members).subspan(start, stop - start);
        std::vector<Integer> family_wins(members.size());
        auto by_side = Json::object();
        const auto begin = static_cast<Integer>(group) * group_size;
        for (const auto& [side, code] : sides) {
            std::map<std::uint64_t, Integer> tie_counts;
            std::vector<Integer> order_ids, histogram(members.size() + 1), canonical(members.size());
            std::vector<std::uint64_t> winner_bits;
            std::vector<double> maximum, runner, gap;
            Integer observable = 0, positive = 0;
            for (Integer i = begin; i < begin + group_size; ++i) {
                if (group_values.Value(i) != static_cast<std::int8_t>(group))
                    throw std::logic_error("opening attribution group order differs");
                if (side_values.Value(i) != code) continue;
                const auto ties = bits.Value(i);
                const auto first = maxima.IsNull(i) ? invalid : maxima.Value(i);
                const auto second = runners.IsNull(i) ? invalid : runners.Value(i);
                const auto count = observed.Value(i);
                if (count < 0 || count > static_cast<Integer>(members.size()) || (ties >> members.size())
                    || (ties != 0) != (count > 0) || std::isfinite(first) != (count > 0)
                    || std::isfinite(second) != (count > 1) || second > first)
                    throw std::logic_error("invalid opening maximum/runner-up evidence");
                order_ids.push_back(ids.Value(i));
                winner_bits.push_back(ties);
                maximum.push_back(first);
                runner.push_back(second);
                ++histogram[count];
                if (!count) continue;
                ++observable;
                ++tie_counts[ties];
                const auto winner = std::countr_zero(ties);
                ++canonical[winner];
                if (first > 0.0) {
                    ++positive;
                    ++family_wins[winner];
                }
                if (count > 1) gap.push_back(first - second);
            }
            Sha256 trace;
            trace.update(order_ids.data(), order_ids.size() * sizeof(Integer));
            trace.update(winner_bits.data(), winner_bits.size() * sizeof(std::uint64_t));
            trace.update(maximum.data(), maximum.size() * sizeof(double));
            trace.update(runner.data(), runner.size() * sizeof(double));
            auto ties = Json::array(), winners = Json::object();
            for (const auto& [pattern, count] : tie_counts) {
                std::array<char, 17> buffer{};
                std::snprintf(buffer.data(), buffer.size(), "%016llx", static_cast<unsigned long long>(pattern));
                ties.push_back({{"member_bits", buffer.data()}, {"count", count}});
            }
            for (std::size_t i = 0; i < members.size(); ++i) winners[members[i]] = canonical[i];
            by_side[side] = {{"order_count", order_ids.size()}, {"observable_count", observable}, {"positive_count", positive},
                {"canonical_winner_counts", winners}, {"tied_member_sets", ties}, {"observed_member_count_histogram", histogram},
                {"maximum", value_summary(std::move(maximum))}, {"runner_up", value_summary(std::move(runner))},
                {"winner_gap", value_summary(std::move(gap))}, {"order_winner_sha256", trace.finish()}};
        }
        if (group)
            for (std::size_t i = 0; i < members.size(); ++i) counts[members[i]] = family_wins[i];
        directional[name] = {{"canonical_members", members}, {"tied_member_set_encoding", "canonical_hex_bitmap_v1"},
            {"by_side", by_side}};
    }
    const auto covered = std::count_if(stock.mechanisms.begin(), stock.mechanisms.end(),
        [](const auto& row) { return row.observed.any(); });
    return {{"definition", "sse-visible-v3"}, {"winner_counts", counts}, {"member_count", opening_mechanism_members.size()},
        {"coverage", group_size ? static_cast<double>(covered) / group_size : 0.0}, {"directional_maxima", directional},
        {"order_audit_group_order", inventory}, {"audit_universe", "all_valid_deduplicated_new_orders_in_factor_window"}};
}

Json f63_summary(const arrow::RecordBatch& rows, double scale) {
    // Frozen x06 registry entry from factor_preregister_intraday_open5m_raw_bank_v7.yaml.
    const auto specification = Json::parse(R"({
        "id":"x06_passive_neartouch","factor_id":"f63_algo_passive_neartouch","layer":"L3",
        "formula":"x06_passive_neartouch","signed":false,"specification_id":"f63_algo_passive_neartouch_score_v2",
        "score_version":"score_v2","marketability_scale_binding":"theta_marketability_ticks","scale_comparison":{
            "reference_specification_id":"f63_algo_passive_neartouch_score_v2_marketability_1tick",
            "reference_scale_ticks":1.0,"effective_price":{"L":"submit_price","U":"same_side_bbo_before_submit","M":"not_applicable"},
            "marketability":"exp_minus_positive_opponent_gap_over_frozen_scale",
            "near_touch":"absolute_effective_price_minus_same_bbo_at_most_one_tick",
            "coverage":"L_U_require_valid_effective_price_and_bbo_M_is_observed_zero",
            "purpose":"same_input_same_algorithm_evidence_scale_comparison_only"}})");
    const Json reference{{"specification", specification}, {"specification_id",
        specification["scale_comparison"]["reference_specification_id"]}, {"scale_ticks", 1.0}};
    const Json current{{"specification", specification}, {"specification_id", specification["specification_id"]},
        {"scale_ticks", scale}};
    const auto& codes = column<arrow::Int8Array>(rows, "side_code");
    const auto& old_context = column<arrow::DoubleArray>(rows, "old_context");
    const auto& new_context = column<arrow::DoubleArray>(rows, "new_context");
    const auto& old_value = column<arrow::DoubleArray>(rows, "old_contribution");
    const auto& new_value = column<arrow::DoubleArray>(rows, "new_contribution");
    const auto& covers = column<arrow::BooleanArray>(rows, "old_coverage");
    const auto& mechanisms = column<arrow::BooleanArray>(rows, "mechanism_observed");
    auto by_side = Json::object();
    const auto max_abs = [](std::span<const double> values) {
        double result = 0.0;
        for (auto value : values) result = std::max(result, std::abs(value));
        return result;
    };
    const auto changes = [](std::span<const double> values) {
        return std::count_if(values.begin(), values.end(), [](double value) { return value != 0.0; });
    };
    for (const auto& [side, code] : sides) {
        std::vector<double> numeric, contexts, old_contribution, new_contribution;
        Integer orders = 0, context_increase = 0, context_decrease = 0, increase = 0, decrease = 0;
        for (Integer i = 0; i < rows.num_rows(); ++i) {
            if (codes.Value(i) != code) continue;
            ++orders;
            if (!covers.Value(i)) continue;
            const auto a = old_context.Value(i), b = new_context.Value(i);
            contexts.push_back(b - a);
            context_increase += a == 0 && b > 0;
            context_decrease += a > 0 && b == 0;
            if (!mechanisms.Value(i)) continue;
            const auto c = old_value.Value(i), d = new_value.Value(i);
            old_contribution.push_back(c);
            new_contribution.push_back(d);
            numeric.push_back(d - c);
            increase += c == 0 && d > 0;
            decrease += c > 0 && d == 0;
        }
        by_side[side] = {{"order_count", orders}, {"observed_count", numeric.size()}, {"changed_count", changes(numeric)},
            {"difference", value_summary(numeric)}, {"max_absolute_difference", max_abs(numeric)},
            {"context_changed_count", changes(contexts)}, {"context_difference", value_summary(contexts)},
            {"context_max_absolute_difference", max_abs(contexts)}, {"coverage_changed_count", 0},
            {"context_zero_to_positive", context_increase}, {"context_positive_to_zero", context_decrease},
            {"old_contribution", value_summary(std::move(old_contribution))},
            {"new_contribution", value_summary(std::move(new_contribution))},
            {"zero_to_positive", increase}, {"positive_to_zero", decrease}};
    }
    return {{"order_count", rows.num_rows()}, {"reference", reference}, {"current", current},
        {"reference_spec_hash", json_hash(reference)}, {"current_spec_hash", json_hash(current)},
        {"frame_identity", frame_identity(rows, 2)}, {"by_side", by_side}};
}

Json response_summary(const arrow::RecordBatch& rows, const TemplateOptions& options) {
    const auto& factor = column<arrow::StringArray>(rows, "factor_id");
    const auto& sides_column = column<arrow::Int8Array>(rows, "side_code");
    const auto& owner = column<arrow::Int64Array>(rows, "response_order_id");
    const auto& action = column<arrow::StringArray>(rows, "action_kind");
    const auto& event_distance = column<arrow::Int64Array>(rows, "event_distance");
    const auto& residual = column<arrow::DoubleArray>(rows, "residual_log_quantity_distance");
    const auto& symmetric = column<arrow::DoubleArray>(rows, "symmetric_quantity_distance");
    constexpr std::array fields{"wall_seconds", "event_distance", "pair_quality", "profile_strength", "score",
        "channel_chase", "channel_active", "channel_active_priority", "channel_retreat", "channel_shrink",
        "channel_queue", "channel_target_repair"};
    std::map<std::pair<std::string_view, int>, std::vector<Integer>> groups;
    std::set<std::pair<std::string_view, Integer>> seen;
    Integer unverifiable = 0;
    for (Integer i = 0; i < rows.num_rows(); ++i) {
        const auto name = factor.GetView(i);
        if (!seen.emplace(name, owner.Value(i)).second)
            throw std::logic_error("duplicate opening response winner");
        groups[{name, sides_column.Value(i)}].push_back(i);
        if (action.GetView(i) == "replace" && !(std::isfinite(residual.Value(i)) && std::isfinite(symmetric.Value(i))))
            ++unverifiable;
    }
    auto counts = Json::object(), by_side = Json::array();
    for (const auto& [key, positions] : groups) {
        const auto& [name, side] = key;
        if (!counts.contains(name)) counts[name] = 0;
        counts[name] = counts[name].get<Integer>() + positions.size();
        Json row{{"factor_id", name}, {"side_code", side}, {"order_count", positions.size()}};
        for (const std::string_view field : fields) {
            std::vector<double> selected;
            selected.reserve(positions.size());
            if (field == "event_distance") {
                for (auto position : positions) selected.push_back(event_distance.Value(position));
            } else {
                const auto& source = column<arrow::DoubleArray>(rows, field);
                for (auto position : positions) selected.push_back(source.Value(position));
            }
            row[field] = value_summary(std::move(selected));
        }
        by_side.push_back(std::move(row));
    }
    if (unverifiable) throw std::logic_error("opening response winner lacks quantity evidence");
    return {{"schema_version", "response_template_winners_v1"}, {"order_count", rows.num_rows()},
        {"nonzero_order_count", counts}, {"theta_wall_seconds", options.wall_scale}, {"theta_events", options.event_scale},
        {"tie_order", {"score_desc", "event_seq_desc", "action_seq_asc", "action_order_id_asc"}},
        {"identity", frame_identity(rows, 2)}, {"by_factor_side", by_side}, {"quantity_gate_unverifiable", unverifiable}};
}

}  // namespace

OpeningAttribution opening_attribution(const OpeningScoredStock& stock, std::string_view date, std::string_view code,
    const OpeningScoreParameters& parameters) {
    std::vector<std::size_t> ordered(stock.orders.size());
    std::iota(ordered.begin(), ordered.end(), 0);
    std::sort(ordered.begin(), ordered.end(), [&](auto a, auto b) { return stock.orders[a].id < stock.orders[b].id; });
    std::array tables{OpeningAuditTable{"raw_consensus_orders", maxima(stock, ordered, date, code), {}},
        OpeningAuditTable{"f63_scale_comparison", f63(stock, ordered, date, code), {}},
        OpeningAuditTable{"response_template_winners", responses(stock, date, code), {}},
        OpeningAuditTable{"f40_matching_edges", matched_icebergs(stock, date, code), {}}};
    std::set<Integer> episode_ids, replacements;
    for (const auto& edge : stock.f40_edges) {
        if (!(edge.weight > 0.0) || !std::isfinite(edge.weight) || !episode_ids.insert(edge.episode_id).second
            || !replacements.insert(edge.replacement_order_id).second)
            throw std::logic_error("invalid one-to-one opening F40 match");
    }
    constexpr std::string_view token = "win_0930_0935";
    auto summaries = Json::object(), counts = Json::object();
    for (auto& table : tables) {
        table.logical_fingerprint = json_hash(frame_identity(*table.rows));
        counts[table.name] = table.rows->num_rows();
        summaries[table.name] = {{"row_count", table.rows->num_rows()}, {"logical_fingerprint", table.logical_fingerprint},
            {"passed", true}, {"anomaly_count", 0}};
    }
    const auto partition = [&](std::string_view field, Json value) {
        return Json{{code, {{field, std::move(value)}}}};
    };
    const Json stocks{{"raw_consensus_orders", partition("mechanism_audit", mechanism_summary(*tables[0].rows, stock))},
        {"f63_scale_comparison", partition("f63_scale_comparison", f63_summary(*tables[1].rows, parameters.context.marketability_scale))},
        {"response_template_winners", partition("response_template_winners", response_summary(*tables[2].rows, parameters.templates))},
        {"f40_matching_edges", partition("f40_matching", Json::array({{{"matched_edge_count", tables[3].rows->num_rows()}}}))}};
    Json receipt{{"schema_version", "formal-order-audit-memory-verification-v1"}, {"date", date}, {"code", code},
        {"factor_window_token", token}, {"row_counts", counts}, {"tables", summaries}, {"passed", true},
        {"evidence_sha256", json_hash(Json{{"date", date}, {"factor_window_token", token}, {"stocks", stocks}})}};
    const auto digest = json_hash(receipt);
    receipt["content_sha256"] = digest;
    std::string bytes;
    canonical_json(receipt, bytes);
    return {std::move(tables), std::move(bytes), digest};
}

}  // namespace sse340
