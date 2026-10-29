#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>

extern "C" std::int64_t audit_summary_abi() { return 1; }

extern "C" void audit_sorted_summary(std::int64_t count, std::int64_t stride,
    const double* values, double* sorted, double* quantiles, std::int64_t* counts) {
    auto* data=reinterpret_cast<const char*>(values);
    std::int64_t finite=0;
    counts[1]=0;
    for (std::int64_t row=0;row<count;++row) {
        const double value=*reinterpret_cast<const double*>(data+row*stride);
        if (std::isfinite(value)) {
            if ((value==0 && std::signbit(value))
                || std::abs(value)>std::numeric_limits<double>::max()/4.) counts[1]=1;
            sorted[finite++]=value;
        }
    }
    counts[0]=finite;
    if (!finite || counts[1]) return;
    std::sort(sorted,sorted+finite);
    constexpr double probabilities[]={0.,.25,.5,.75,.9,.99,1.};
    for (std::int64_t column=0;column<7;++column) {
        const double virtual_index=static_cast<double>(finite-1)*probabilities[column];
        auto previous=static_cast<std::int64_t>(std::floor(virtual_index));
        auto following=previous+1;
        if (virtual_index>=static_cast<double>(finite-1)) previous=following=-1;
        const double fraction=virtual_index-static_cast<double>(previous);
        const double left=sorted[previous<0 ? finite-1 : previous];
        const double right=sorted[following<0 ? finite-1 : following];
        const double difference=right-left;
        quantiles[column]=fraction>=.5 ? right-difference*(1.-fraction) : left+difference*fraction;
    }
}
