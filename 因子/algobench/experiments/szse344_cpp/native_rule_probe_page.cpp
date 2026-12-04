#include "native_rule_probes.hpp"

#include <arrow/api.h>

#include <stdexcept>
#include <string>

namespace szse344 {
namespace {

void checked(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

class ProbePage {
public:
    explicit ProbePage(const NativeProbeResult& result) : result_(result) {}

    template<class Builder, class Value>
    void add(const char* name, Value value) {
        Builder builder;
        for (std::size_t side = 0; side < result_.sides.size(); ++side) {
            const auto& row = result_.sides[side];
            for (std::size_t binding = 0; binding < row.cage.size(); ++binding) {
                checked(value(builder, side, binding, row));
            }
        }
        std::shared_ptr<arrow::Array> array;
        checked(builder.Finish(&array));
        fields_.push_back(arrow::field(name, array->type()));
        arrays_.push_back(std::move(array));
    }

    template<class Value>
    void sweep_count(const char* name, Value value) {
        add<arrow::Int64Builder>(name, [value](auto& builder, auto, auto binding, const auto& row) {
            return binding == 0 ? builder.Append(value(row.sweep)) : builder.AppendNull();
        });
    }

    template<class Value>
    void sweep_mean(const char* name, Value value) {
        add<arrow::DoubleBuilder>(name, [value](auto& builder, auto, auto binding, const auto& row) {
            if (binding != 0) return builder.AppendNull();
            const auto [numerator, denominator] = value(row.sweep);
            return ratio(builder, numerator, denominator);
        });
    }

    template<class Value>
    void cage_count(const char* name, Value value) {
        add<arrow::Int64Builder>(name, [value](auto& builder, auto, auto binding, const auto& row) {
            return builder.Append(value(row.cage[binding]));
        });
    }

    template<class Value>
    void cage_mean(const char* name, Value value) {
        add<arrow::DoubleBuilder>(name, [value](auto& builder, auto, auto binding, const auto& row) {
            const auto [numerator, denominator] = value(row.cage[binding]);
            return ratio(builder, numerator, denominator);
        });
    }

    std::shared_ptr<arrow::RecordBatch> finish(std::shared_ptr<arrow::KeyValueMetadata> metadata) {
        const auto length = arrays_.front()->length();
        return arrow::RecordBatch::Make(arrow::schema(std::move(fields_), std::move(metadata)), length, std::move(arrays_));
    }

private:
    template<class Numerator, class Denominator>
    static arrow::Status ratio(arrow::DoubleBuilder& builder, Numerator numerator, Denominator denominator) {
        return denominator > 0 ? builder.Append(static_cast<double>(numerator) / static_cast<double>(denominator))
                               : builder.AppendNull();
    }

    const NativeProbeResult& result_;
    std::vector<std::shared_ptr<arrow::Field>> fields_;
    std::vector<std::shared_ptr<arrow::Array>> arrays_;
};

}  // namespace

std::shared_ptr<arrow::RecordBatch> encode_native_probe_result(const NativeProbeResult& result,
    std::string_view code, std::int64_t day, const NativeProbeOptions& options) {
    ProbePage page(result);
    page.add<arrow::StringBuilder>("side", [](auto& builder, auto side, auto, const auto&) {
        return builder.Append(side == 0 ? "buy" : "sell");
    });
    page.add<arrow::StringBuilder>("cage_binding", [](auto& builder, auto, auto binding, const auto&) {
        constexpr std::array names{"all", "ten_ticks", "proportion", "tie"};
        return builder.Append(names[binding]);
    });
    page.sweep_count("original_limit_orders", [](const auto& s) { return s.raw_orders; });
    page.sweep_count("sweep_eligible_orders", [](const auto& s) { return s.eligible; });
    page.sweep_count("sweep_missing_bbo_orders", [](const auto& s) { return s.raw_orders - s.eligible; });
    page.sweep_count("sweep_exposed_orders", [](const auto& s) { return s.exposed; });
    page.sweep_mean("sweep_exposed_share", [](const auto& s) { return std::pair{s.exposed, s.eligible}; });
    page.sweep_mean("sweep_amount_weighted_ticks", [](const auto& s) {
        return std::pair{s.weighted_distance, s.submitted_amount};
    });
    page.sweep_mean("sweep_mean_visible_levels", [](const auto& s) {
        return std::pair{s.sweepable_levels, s.eligible};
    });
    page.sweep_count("sweep_gap_observed_orders", [](const auto& s) { return s.gap_observed; });
    page.sweep_count("sweep_gap_censored_orders", [](const auto& s) { return s.eligible - s.gap_observed; });
    page.sweep_count("sweep_zero_fill_orders", [](const auto& s) { return s.zero_fill; });
    page.sweep_mean("sweep_mean_actual_levels", [](const auto& s) { return std::pair{s.actual_levels, s.gap_observed}; });
    page.sweep_mean("sweep_mean_gap_levels", [](const auto& s) { return std::pair{s.gap_levels, s.gap_observed}; });
    page.cage_count("cage_eligible_orders", [](const auto& s) { return s.eligible; });
    page.cage_count("cage_outside_orders", [](const auto& s) { return s.outside; });
    page.cage_count("cage_opposite_reference_orders", [](const auto& s) { return s.references[0]; });
    page.cage_count("cage_own_reference_orders", [](const auto& s) { return s.references[1]; });
    page.cage_count("cage_trade_reference_orders", [](const auto& s) { return s.references[2]; });
    page.cage_count("cage_previous_close_reference_orders", [](const auto& s) { return s.references[3]; });
    for (std::size_t k = 0; k <= 2; ++k) {
        const auto count = "cage_cluster_orders_0_to_" + std::to_string(k);
        const auto share = "cage_cluster_share_0_to_" + std::to_string(k);
        page.cage_count(count.c_str(), [k](const auto& s) { return s.clustered[k]; });
        page.cage_mean(share.c_str(), [k](const auto& s) { return std::pair{s.clustered[k], s.eligible}; });
    }
    page.cage_count("cage_visible_depth_ns", [](const auto& s) { return s.depth_ns; });
    page.cage_mean("cage_visible_time_coverage", [&](const auto& s) { return std::pair{s.depth_ns, result.continuous_ns}; });
    page.cage_mean("cage_outside_visible_share", [](const auto& s) { return std::pair{s.outside_share_ns, s.depth_ns}; });
    page.cage_mean("cage_reference_blocked_share", [](const auto& s) {
        return std::pair{s.reference_blocked_share_ns, s.depth_ns};
    });
    return page.finish(arrow::key_value_metadata(
        {"schema_version", "code", "board", "day_ns", "cut_seconds", "rules_edition", "continuous_ns",
         "previous_close_cents", "reference_shares"},
        {"szse-native-rule-probes-v1", std::string(code), code.starts_with("30") ? "chinext" : "main",
         std::to_string(day), std::to_string(options.cut_seconds), std::to_string(probe_rule_edition(day)),
         std::to_string(result.continuous_ns), std::to_string(options.previous_close_cents),
         std::to_string(options.reference_shares)}));
}

}  // namespace szse344
