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

class DailySupportRuns {
public:
    DailySupportRuns(std::uint64_t resident_bytes, std::uint64_t spill_bytes);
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
    StructuralReduction(std::uint64_t resident_bytes, std::uint64_t spill_bytes);
    ~StructuralReduction();
    void append(const std::string& date, const std::vector<Supports>&, const std::vector<Json>&);
    Json finish();
    Json metrics() const;

private:
    struct State;
    std::unique_ptr<State> state_;
};

Supports merge_stock_runs(const std::vector<Supports>& stocks);
Json fit_scales_file(const Json& dates, std::istream& rows);

}  // namespace szse_calibration
