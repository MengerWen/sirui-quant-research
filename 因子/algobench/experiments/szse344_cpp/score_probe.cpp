#include "score_probe.hpp"
#include <array>
#include <cstring>

// Reuse the existing scalar C++ kernel in this experiment's shared library.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wsubobject-linkage"
#include "../../native/pair_engine.cpp"
#pragma GCC diagnostic pop

namespace szse344 {
extern "C" int szse344_score_probe(
    std::int64_t rows, std::int64_t anchors, const void* signature,
    const double* input, const std::int8_t* lanes, const std::int8_t* modes,
    const std::int64_t* anchor, const std::int64_t* sequence, const std::int64_t* ids,
    double* output, std::int64_t* winners) noexcept {
    if (rows < 1 || rows > max_probe_rows || anchors < 1 || anchors > rows
        || !signature || !input || !lanes || !modes || !anchor || !sequence || !ids
        || !output || !winners) {
        return -1;
    }
    Signature spec;
    static_assert(sizeof(spec) == signature_bytes);
    std::memcpy(&spec, signature, sizeof(spec));
    std::array<const double*, score_input_columns> columns;
    for (auto column = 0; column < score_input_columns; ++column) {
        columns[column] = input + rows * column;
    }
    if (const auto status = pair_score_many(rows, 1, &spec, columns.data(), lanes, modes, output, 1)) {
        return status;
    }
    return pair_local_best(rows, anchors, anchor, output + 3 * rows, columns[0],
                           sequence, ids, winners, 0);
}
}
