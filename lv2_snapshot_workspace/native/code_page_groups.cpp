#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <new>
#include <vector>

#ifdef _WIN32
#define EXPORT extern "C" __declspec(dllexport)
#else
#define EXPORT extern "C" __attribute__((visibility("default")))
#endif
#define STR_INNER(x) #x
#define STR(x) STR_INNER(x)

EXPORT const char* code_page_group_source() noexcept { return STR(PAGE_GROUP_HASH); }

namespace {
template<class Id>
int group(const Id* ids, std::size_t rows, const std::int32_t* mapping, std::size_t dictionary,
          std::size_t groups, std::int64_t* offsets, std::int64_t* permutation) noexcept {
    if (!offsets || (rows && (!ids || !permutation)) || (dictionary && !mapping) ||
        rows > static_cast<std::size_t>(std::numeric_limits<std::int64_t>::max())) return 1;
    try {
        std::fill(offsets,offsets+groups+1,0);
        for (std::size_t d=0; d<dictionary; ++d)
            if (mapping[d]<-1 || (mapping[d]>=0 && static_cast<std::size_t>(mapping[d])>=groups)) return 1;
        for (std::size_t i=0; i<rows; ++i) {
            if (ids[i]<0 || static_cast<std::size_t>(ids[i])>=dictionary) return 1;
            const auto dest=mapping[ids[i]];
            if (dest>=0) ++offsets[dest+1];
        }
        for (std::size_t g=1; g<=groups; ++g) offsets[g]+=offsets[g-1];
        std::vector<std::int64_t> cursor(offsets,offsets+groups);
        for (std::size_t i=0; i<rows; ++i) {
            const auto dest=mapping[ids[i]];
            if (dest>=0) permutation[cursor[dest]++]=static_cast<std::int64_t>(i);
        }
        return 0;
    } catch (const std::bad_alloc&) { return 2; }
    catch (...) { return 3; }
}
}
EXPORT int code_page_group32(const std::int32_t* ids, std::size_t rows, const std::int32_t* mapping,
    std::size_t dictionary, std::size_t groups, std::int64_t* offsets, std::int64_t* permutation) noexcept {
    return group(ids,rows,mapping,dictionary,groups,offsets,permutation);
}
EXPORT int code_page_group64(const std::int64_t* ids, std::size_t rows, const std::int32_t* mapping,
    std::size_t dictionary, std::size_t groups, std::int64_t* offsets, std::int64_t* permutation) noexcept {
    return group(ids,rows,mapping,dictionary,groups,offsets,permutation);
}
