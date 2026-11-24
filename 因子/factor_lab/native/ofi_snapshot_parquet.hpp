#pragma once

#include <array>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <string>
#include <vector>

namespace arrow {
class Table;
class TimestampType;
}

namespace factor_lab {
struct SnapshotRow {
    std::int64_t ns, ticks;
    std::int32_t day;
    double bid, bq, ask, aq, mid, micro;
    std::int64_t segment = 0;
    double factor = 0.;
};

struct StockSnapshots {
    std::string code;
    std::shared_ptr<arrow::TimestampType> clock;
    std::vector<SnapshotRow> rows;
};

std::size_t add_snapshot(StockSnapshots& stock, const std::filesystem::path& input,
                         std::int64_t price_scale, const std::array<int, 4>& session);

std::shared_ptr<arrow::Table> build_ofi_panel(const StockSnapshots& stock, std::int64_t delta,
    std::int64_t window, const std::vector<std::int64_t>& horizons, bool shift_base);
} // namespace factor_lab
