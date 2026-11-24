#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <memory>
#include <stdexcept>
#include <vector>

namespace {

class PriceWindowCounts {
public:
    explicit PriceWindowCounts(const double* quotes, std::int64_t length) {
        if (!quotes || length <= 0 || length > std::numeric_limits<std::uint16_t>::max()) return;
        quotes_.assign(quotes,quotes+length);
        if (!std::all_of(quotes_.begin(),quotes_.end(),[](double value) { return std::isfinite(value); }))
            throw std::invalid_argument("non-finite quote");
        std::sort(quotes_.begin(),quotes_.end());
        quotes_.erase(std::unique(quotes_.begin(),quotes_.end()),quotes_.end());
        size_ = static_cast<std::uint32_t>(length);
        constexpr auto max_entries = std::uint64_t{4} * 1024 * 1024 / sizeof(std::uint16_t);
        const auto entries = quotes_.size() * (length + 1);
        if (entries > max_entries) return;
        prefix_.resize(entries);
        // Each prefix answers counts at or below one distinct observed price.
        for (std::size_t tick = 0; tick < quotes_.size(); ++tick) {
            auto* prefix = prefix_.data() + tick * (length + 1);
            for (std::int64_t i = 0; i < length; ++i) {
                prefix[i + 1] = prefix[i] + (quotes[i] <= quotes_[tick]);
            }
        }
    }

    bool usable() const { return !prefix_.empty(); }

    std::int64_t count(std::int64_t start,std::int64_t stop,double threshold,bool above) const {
        if (start<0 || stop<0 || start>size_ || stop>size_ || !std::isfinite(threshold))
            throw std::invalid_argument("invalid price window");
        if (start>=stop) return 0;
        const auto bound=above ? std::upper_bound(quotes_.begin(),quotes_.end(),threshold)
                               : std::lower_bound(quotes_.begin(),quotes_.end(),threshold);
        const auto rank=static_cast<std::size_t>(bound-quotes_.begin());
        if (!rank) return above ? stop-start : 0;
        if (rank==quotes_.size()) return above ? 0 : stop-start;
        const auto* prefix=prefix_.data()+(rank-1)*(size_+1);
        const auto below=prefix[stop]-prefix[start];
        return above ? stop-start-below : below;
    }

private:
    std::vector<double> quotes_;
    std::vector<std::uint16_t> prefix_;
    std::uint32_t size_=0;
};
}

#if defined(_WIN32)
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

extern "C" EXPORT const void* pair_bbo_price_window_create(const double* quotes,std::int64_t length) noexcept {
    try {
        auto index=std::make_unique<PriceWindowCounts>(quotes,length);
        return index->usable() ? index.release() : nullptr;
    } catch (...) { return nullptr; }
}

extern "C" EXPORT int pair_bbo_price_window_query(const void* index,std::int64_t queries,
        const std::int64_t* starts,const std::int64_t* stops,const double* prices,int buy,std::int64_t* out) noexcept {
    if (!index || queries < 0 || (queries && (!starts || !stops || !prices || !out))) return 1;
    const auto& engine=*static_cast<const PriceWindowCounts*>(index);
    try {
        for (std::int64_t i=0;i<queries;++i) out[i]=engine.count(starts[i],stops[i],prices[i],buy!=0);
        return 0;
    } catch (...) { return 1; }
}

extern "C" EXPORT void pair_bbo_price_window_destroy(const void* index) noexcept {
    delete static_cast<const PriceWindowCounts*>(index);
}
