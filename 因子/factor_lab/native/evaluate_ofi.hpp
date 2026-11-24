#pragma once

#include <arrow/api.h>
#include <cstdint>
#include <iosfwd>
#include <memory>
#include <string>
#include <vector>

namespace factor_lab {

std::shared_ptr<arrow::Table> preprocess(const std::vector<std::shared_ptr<arrow::Table>>& stocks,
    double winsor_low, double winsor_high, int zscore_minutes);

void write_metrics_header(std::ostream& output);
void write_metrics(std::ostream& output, const arrow::Table& panel, std::int64_t delta,
    std::int64_t window, const std::vector<std::int64_t>& horizons,
    const std::vector<std::string>& labels, int min_xs_names, double cost_bps);

} // namespace factor_lab
