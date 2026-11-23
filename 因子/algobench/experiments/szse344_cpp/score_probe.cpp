#include "score_probe.hpp"
#include <array>
#include <cstring>

// Reuse the existing scalar C++ kernel in this experiment's shared library.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wsubobject-linkage"
#include "../../native/pair_engine.cpp"
#pragma GCC diagnostic pop
#include "../../native/pair_svml_math.hpp"

namespace szse344 {
extern "C" int szse344_score_probe(
    std::int64_t rows, std::int64_t anchors, std::int64_t math_backend, const void* signature,
    const double* input, const std::int8_t* lanes, const std::int8_t* modes,
    const std::int64_t* anchor, const std::int64_t* sequence, const std::int64_t* ids,
    double* output, std::int64_t* winners) noexcept {
    if (rows < 1 || rows > max_probe_rows || anchors < 1 || anchors > rows
        || (math_backend != 0 && math_backend != 1)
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
    const NumpyLoop* const* loops = math_backend == 1 ? algobench::svml::matching_math_loops() : nullptr;
    if (math_backend == 1 && !loops) {
        return -2;
    }
    const auto status = loops
        ? pair_score_many_production(rows, 1, &spec, columns.data(), lanes, modes, output, loops)
        : pair_score_many(rows, 1, &spec, columns.data(), lanes, modes, output, 1);
    if (status) {
        return status;
    }
    return pair_local_best(rows, anchors, anchor, output + 3 * rows, columns[0],
                           sequence, ids, winners, 0);
}
}
