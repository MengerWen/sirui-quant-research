#pragma once
#include <cstdint>

namespace szse344 {
constexpr std::int64_t max_probe_rows = 262144;
constexpr std::int64_t score_input_columns = 8;
constexpr std::int64_t score_output_columns = 4;
constexpr std::int64_t signature_bytes = 104;

// Column-major float64 input and output. All identity axes use exact int64.
extern "C" int szse344_score_probe(
    std::int64_t rows, std::int64_t anchors, std::int64_t math_backend, const void* signature,
    const double* input, const std::int8_t* lanes, const std::int8_t* modes,
    const std::int64_t* anchor, const std::int64_t* sequence, const std::int64_t* ids,
    double* output, std::int64_t* winners) noexcept;
}
