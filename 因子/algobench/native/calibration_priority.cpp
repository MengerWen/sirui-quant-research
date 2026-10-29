#include <cmath>
#include <cstdint>
#include <exception>
#include <functional>
#include <limits>
#include <string>
#include <unordered_map>

namespace {
thread_local std::string error;
struct Key {
    double order, sequence;
    bool operator==(const Key& other) const noexcept {
        return order == other.order && sequence == other.sequence;
    }
};
struct Hash {
    std::size_t operator()(const Key& key) const noexcept {
        const auto a=std::hash<double>{}(key.order), b=std::hash<double>{}(key.sequence);
        return a ^ (b + 0x9e3779b97f4a7c15ULL + (a << 6) + (a >> 2));
    }
};
}

extern "C" {
int calibration_priority_abi() noexcept { return 1; }
const char* calibration_priority_error() noexcept { return error.c_str(); }
int calibration_priority(std::int64_t cancel_count, std::int64_t order_count, std::int64_t rows,
    const double* const* input, double* old, double* replacement, double* queue,
    double* price, std::uint8_t* observable) noexcept {
    try {
        std::unordered_map<Key,double,Hash> cancels;
        std::unordered_map<double,double> orders;
        cancels.reserve(cancel_count);
        orders.reserve(order_count);
        for (std::int64_t i=0;i<cancel_count;++i)
            if (!std::isnan(input[0][i]) && !std::isnan(input[1][i]))
                cancels[{input[0][i],input[1][i]}]=input[2][i];
        for (std::int64_t i=0;i<order_count;++i)
            if (!std::isnan(input[3][i])) orders[input[3][i]]=input[4][i];
        const auto missing=std::numeric_limits<double>::quiet_NaN();
        for (std::int64_t i=0;i<rows;++i) {
            old[i]=replacement[i]=queue[i]=price[i]=missing;
            if (!std::isnan(input[5][i]) && !std::isnan(input[6][i])) {
                const auto found=cancels.find({input[5][i],input[6][i]});
                if (found!=cancels.end()) old[i]=found->second;
            }
            if (!std::isnan(input[7][i])) {
                const auto found=orders.find(input[7][i]);
                if (found!=orders.end()) replacement[i]=found->second;
            }
            const auto directed=input[8][i];
            const bool valid=std::isfinite(old[i]) && old[i]>=0. &&
                std::isfinite(replacement[i]) && replacement[i]>=0. && std::isfinite(directed);
            observable[i]=valid;
            if (valid && directed==0. && old[i]>0. && replacement[i]<old[i])
                queue[i]=(old[i]-replacement[i])/old[i];
            if (valid && directed>0.) price[i]=directed;
        }
        error.clear();
        return 0;
    } catch (const std::exception& value) { error=value.what(); return 1; }
    catch (...) { error="priority primitive failure"; return 2; }
}
}
