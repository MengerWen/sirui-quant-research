#pragma once

#include "market.hpp"

namespace n04::v2 {
class Calibrator {
public:
    explicit Calibrator(CalibrationConfig config) : config_(config) {}
    void update(double score, const SettledLabel& label, DecisionTime decision);
    std::optional<double> alpha_bp(double score, DecisionTime decision);
private:
    struct Bucket { Sum weight, returns; };
    struct Level { double upper_score, weight, returns; };
    void advance(DecisionTime decision);
    void fit();

    CalibrationConfig config_;
    std::map<double, Bucket> samples_;
    std::vector<Level> levels_;
    std::string last_date_;
    Row last_clock_ = -1, last_day_ = 0;
    Row samples_count_ = 0;
    double weight_scale_ = 1.;
    bool dirty_ = false;
};

struct ImpactSegment { Row shares; double marginal_bp, price; };
std::vector<ImpactSegment> impact_curve(const Snapshot& prior, DecisionTime decision, const DayPrice& profile,
                                       Row side, const AllocationConfig& config, double min_price, double max_price,
                                       double execution_depth_fraction = 1.);
}
