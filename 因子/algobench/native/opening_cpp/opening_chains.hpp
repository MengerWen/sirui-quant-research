#pragma once

#include <cmath>
#include <span>

namespace opening_cpp {

inline double chain_saturation(double value, double scale) {
    return 1.0 - std::exp(-value / scale);
}

template<class Index>
Index chain_root(std::span<Index> parent, Index slot) {
    while (parent[slot] != slot) {
        parent[slot] = parent[parent[slot]];
        slot = parent[slot];
    }
    return slot;
}

}  // namespace opening_cpp
