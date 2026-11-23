#include "pair_svml_math.hpp"

extern "C" __m512d __svml_log8_ha(__m512d);
extern "C" __m512d __svml_expm18_ha(__m512d);

extern "C" const NumpyLoop* const* pair_frozen_svml_loops() noexcept {
    using namespace algobench::svml;
    const auto* score = matching_math_loops();
    if (!score) return nullptr;
    static const NumpyLoop log{vector_unary<__svml_log8_ha, 1>, nullptr, nullptr, 0, 0};
    static const NumpyLoop expm1{vector_unary<__svml_expm18_ha, 1>, nullptr, nullptr, 0, 0};
    static const NumpyLoop* const loops[]{score[0], &log, score[2], score[3], &expm1};
    return loops;
}
