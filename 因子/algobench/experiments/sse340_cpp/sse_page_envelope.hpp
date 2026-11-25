#pragma once

#include "sse_clock_map.hpp"

#include <memory>
#include <string>

namespace arrow { class Buffer; }

namespace sse340 {

inline constexpr std::string_view envelope_magic = "SHPAGES1";
inline constexpr Integer max_envelope_bytes = 256 * 1024 * 1024;
inline constexpr Integer max_stock_rows = 2'000'000;
inline constexpr Integer max_clock_rows = 16'000'000;

struct StockPage {
    std::string code;
    Window window;
    Integer channel = 0;
    std::vector<Event> source;
    std::vector<ClockPosition> clock;
    std::string clock_source_sha;
    bool phase_present = false;
    bool phase_excluded = false;
};

StockPage decode_page(std::shared_ptr<arrow::Buffer> buffer, bool contract);
std::string read_frozen_runtime(const char* path, std::string* verified_bytes = nullptr);

}  // namespace sse340
