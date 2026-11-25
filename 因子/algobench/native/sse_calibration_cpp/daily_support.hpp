#pragma once

#include "calibration.hpp"

#include <fstream>

namespace sse_calibration {

struct SupportEstimate {
    Values quantiles;
    Json quality;
};

// One compaction per date, followed by a bounded merge in canonical date order.
class DailySupports {
public:
    explicit DailySupports(std::uint64_t disk_limit, std::uint64_t memory_limit = 1ULL << 30,
                           std::uint64_t tmpfs_limit = UINT64_MAX);
    ~DailySupports();
    DailySupports(const DailySupports&) = delete;
    DailySupports& operator=(const DailySupports&) = delete;

    void add(const std::string& key, szse_calibration::Support);
    SupportEstimate estimate(const std::string& key, std::span<const double> probabilities, bool with_quality);
    std::size_t dates(const std::string& key) const;
    std::uint64_t peak_bytes() const { return peak_; }
    std::uint64_t resident_peak_bytes() const { return memory_peak_; }

private:
    struct Run {
        std::uint64_t offset;
        std::int64_t count, eligible;
        double weight;
        szse_calibration::Support memory;
    };
    struct DiskRuns {
        fs::path path;
        std::ofstream file;
        std::uint64_t bytes = 0;
    };
    fs::path next_path();
    void reserve(std::uint64_t bytes);
    void release(const fs::path&, std::uint64_t bytes);

    fs::path root_;
    std::map<std::string, std::vector<Run>> runs_;
    std::map<std::string, DiskRuns> files_;
    std::uint64_t limit_, used_ = 0, peak_ = 0, sequence_ = 0;
    std::uint64_t memory_limit_, memory_used_ = 0, memory_peak_ = 0;
};

}  // namespace sse_calibration
