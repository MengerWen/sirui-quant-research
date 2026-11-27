#pragma once

#include <array>
#include <cstdint>
#include <memory>
#include "page_stock_stream.hpp"

#if defined(_WIN32)
#if defined(SSE340_BUILDING)
#define SSE340_API __declspec(dllexport)
#else
#define SSE340_API __declspec(dllimport)
#endif
#else
#define SSE340_API __attribute__((visibility("default")))
#endif

extern "C" {

// Borrow input for the duration of the call. Output remains valid until release.
SSE340_API int sse340_page_run(const void* input, std::int64_t input_bytes, const char* mode,
    const char* runtime_path, const void** output, std::int64_t* output_bytes, void** lease) noexcept;
SSE340_API void sse340_page_release(void* lease) noexcept;
SSE340_API const char* sse340_page_last_error() noexcept;

}

namespace arrow { class Buffer; }

namespace sse340 {

class OpeningRuntime;
struct OpeningScoreResources;
struct PublicQvAudit;
struct OpeningMatchingProfile;
struct OpeningGraphAdmission;
using OpeningFactorRow = std::array<double, 340>;

// GNU/Linux full scorer. The stream caller shares runtime across stocks and
// passes its graph reservation and idle-worker semaphore for each admission.
SSE340_API std::shared_ptr<arrow::Buffer> opening_full_page(std::shared_ptr<arrow::Buffer> input,
    const OpeningRuntime& runtime, const OpeningScoreResources& resources, bool detailed,
    StreamTimings* timings = nullptr);
SSE340_API OpeningFactorRow opening_factor_row(std::shared_ptr<arrow::Buffer> input,
    const OpeningRuntime& runtime, const OpeningScoreResources& resources);
SSE340_API OpeningFactorRow opening_factor_row_admitted(std::shared_ptr<arrow::Buffer>, const OpeningRuntime&,
    const OpeningScoreResources&, const OpeningGraphAdmission&);
SSE340_API OpeningFactorRow opening_factor_row_admitted(std::shared_ptr<arrow::Buffer>, const OpeningRuntime&,
    const OpeningScoreResources&, const OpeningGraphAdmission&, OpeningMatchingProfile&);
SSE340_API OpeningFactorRow opening_factor_row_public_qv(std::shared_ptr<arrow::Buffer>, const OpeningRuntime&,
    const OpeningScoreResources&, const OpeningGraphAdmission*, OpeningMatchingProfile*, PublicQvAudit&);
SSE340_API std::shared_ptr<arrow::Buffer> opening_authorized_page(const void* input, std::int64_t size,
    const char* mode, const char* runtime, std::string_view expected_sha256);

}  // namespace sse340
