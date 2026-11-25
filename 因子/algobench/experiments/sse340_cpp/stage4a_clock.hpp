#pragma once

#include "driver.hpp"

namespace sse340::driver {

struct ClockRows {
    std::vector<Integer> observed, births, residuals, coincident_births, coincident_residuals;
    std::uint64_t native_window = 0, birth_window = 0, residual_window = 0, securities = 0;
    std::uint64_t coincident_birth_window = 0, coincident_residual_window = 0;
};

ClockRows collect_clock_rows(const ds::Stock& stock, const Window& window, Integer channel);
void append_clock_rows(ClockRows& channel, const ClockRows& stock);

struct BuiltClock {
    ChannelClock axis;
    Json identity;
};

BuiltClock finish_clock(ClockRows rows, Integer channel, const std::string& day, const std::string& input_sha);
std::string clock_filename(const std::string& day, Integer channel);
std::string encode_clock(const ChannelClock& clock);
ChannelClock decode_clock(std::string_view payload, Json identity, const std::string& day);

ds::Envelope encode_stock_tables(const ds::Stock& stock, std::int64_t batch_rows);
void append_clock_slice(ds::Envelope& pages, const std::string& code, const Window& window,
    const ChannelClock& clock, const std::string& phase, std::int64_t batch_rows, std::span<const Integer> sequences);

}  // namespace sse340::driver
