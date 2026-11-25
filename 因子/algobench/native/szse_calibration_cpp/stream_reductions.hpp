#pragma once

#include "calibration.hpp"

namespace szse_calibration {

struct SupportEstimate {
    Values values;
    Json quality;
};

using SupportEstimator = std::function<SupportEstimate(const std::string&, std::span<const double>)>;

class DepthReduction {
public:
    void append(const std::string& date, const std::vector<Supports>&, const std::vector<Json>&,
                const std::function<void(const std::string&, Support)>& save);
    Json finish(Json global_quality, const SupportEstimator& estimate,
                const std::function<std::size_t(const std::string&)>& eligible_dates);

private:
    using Key = std::pair<std::size_t, std::string>;
    std::map<Key, std::size_t> stock_days_;
    std::map<std::string, Json> representative_;
    Json current_ = Json::object(), history_ = Json::object();
};

Json structural_groups_from(const SupportEstimator&, const std::function<Json(Json)>& depth);
std::uint64_t temporary_support_limit(std::uint64_t spill_bytes, std::uint64_t memory_backed_bytes);

class SupportBudget {
public:
    SupportBudget(std::uint64_t resident_bytes, std::uint64_t spill_bytes)
        : resident_limit_(resident_bytes), disk_limit_(spill_bytes) {}
    SupportBudget(const SupportBudget&) = delete;
    SupportBudget& operator=(const SupportBudget&) = delete;

private:
    friend class DailySupportRuns;
    std::uint64_t resident_limit_, disk_limit_, resident_ = 0, disk_ = 0;
};

class DailySupportRuns {
public:
    explicit DailySupportRuns(SupportBudget& budget);
    ~DailySupportRuns();
    DailySupportRuns(const DailySupportRuns&) = delete;
    DailySupportRuns& operator=(const DailySupportRuns&) = delete;

    void append(const std::string& id, Support run);
    SupportEstimate finish(const std::string& id, std::span<const double> probabilities);
    std::size_t eligible_dates(const std::string& id) const;
    Json metrics() const;

private:
    struct Storage;
    std::unique_ptr<Storage> storage_;
};

class StructuralReduction {
public:
    explicit StructuralReduction(SupportBudget& budget);
    ~StructuralReduction();
    void append(const std::string& date, const std::vector<Supports>&, const std::vector<Json>&);
    Json finish();
    Json metrics() const;

private:
    struct State;
    std::unique_ptr<State> state_;
};

void merge_stock_runs(const std::vector<Supports>& stocks,
                      const std::function<void(const std::string&, Support)>& save);
Json fit_scales_file(const Json& dates, std::istream& rows);

}  // namespace szse_calibration
