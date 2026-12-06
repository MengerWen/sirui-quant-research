#pragma once
#include <string>
#include <vector>
#include <stdexcept>
namespace v4_feature_policy {
// V4-B Dev audit: each named factor passed all four registered tests for the
// matching target and had strictly positive signed specific L/S. T-1 only for
// cross-day primary; early4_return is an explicit E-clock sensitivity.
inline std::vector<std::string> approved(int target,bool early){
    switch(target){
    case 0: case 1: return {"close_vs_vwap","signed_jump","return_excess_kurtosis","amount_hhi"};
    case 2: return early?std::vector<std::string>{"return_excess_kurtosis","early4_return"}
                        :std::vector<std::string>{"return_excess_kurtosis"};
    case 3: return early?std::vector<std::string>{"close_vs_vwap","return_excess_kurtosis","early4_return"}
                        :std::vector<std::string>{"close_vs_vwap","return_excess_kurtosis"};
    default: throw std::runtime_error("Unknown V4-B target");
    }
}
}
