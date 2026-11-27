#pragma once

#include "sse_clock_map.hpp"

#include <cstddef>

extern "C" {

int sse_clock_strict_sequence(const sse340::Integer*, std::size_t) noexcept;
int sse_clock_support_v1(std::size_t, std::size_t, const sse340::Integer*,
    const sse340::Integer*, const sse340::Integer*, std::size_t, const sse340::Integer*,
    const sse340::Integer*, const sse340::Integer*, std::uint8_t*, std::uint8_t*) noexcept;
int sse_event_order(sse340::Integer, const sse340::Integer*, const sse340::Integer*,
    sse340::Integer*) noexcept;

int sse_order_ledger_v3(sse340::Integer, sse340::Integer, sse340::Integer, const std::int8_t*,
    const std::int8_t*, const std::uint8_t*, const sse340::Integer* const*,
    const sse340::Integer*, sse340::Integer, int, sse340::Integer*, std::int8_t*,
    std::int8_t*, sse340::Integer*, sse340::Integer*, std::int8_t*) noexcept;
int sse_order_ledger_aggressiveness_v1(sse340::Integer, sse340::Integer, sse340::Integer,
    const std::int8_t*, const std::int8_t*, const std::uint8_t*, const sse340::Integer* const*,
    const sse340::Integer*, sse340::Integer, int, sse340::Integer*, std::int8_t*, std::int8_t*,
    sse340::Integer*, sse340::Integer*, std::int8_t*, sse340::Integer*) noexcept;
int sse_fifo_prestate(sse340::Integer, sse340::Integer, sse340::Integer, const std::int8_t*,
    const std::int8_t*, const sse340::Integer* const*, const std::int8_t*, sse340::Integer*) noexcept;
sse340::Integer sse_public_depth_rows(sse340::Integer, sse340::Integer,
    const sse340::Integer*, const sse340::Integer*, const std::int8_t*, const sse340::Integer*,
    const std::int8_t*, sse340::Integer, sse340::Integer, sse340::Integer*) noexcept;
sse340::Integer sse_public_depth_rows_v2(sse340::Integer, sse340::Integer,
    const sse340::Integer*, const sse340::Integer*, const std::int8_t*, const sse340::Integer*,
    const std::int8_t*, sse340::Integer, sse340::Integer, sse340::Integer*, int,
    sse340::Integer*) noexcept;
int sse_public_level_before(std::size_t, const sse340::Integer* const*, const std::int8_t*,
    std::size_t, const sse340::Integer* const*, const std::int8_t*, std::size_t,
    const sse340::Integer* const*, const std::int8_t*, sse340::Integer*) noexcept;

int opening_cancel_phase_reduce_v1(std::size_t, const sse340::Integer*, const sse340::Integer*,
    sse340::Integer, double*, sse340::Integer*) noexcept;

}
