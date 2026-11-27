#pragma once

#include "calibrator.hpp"

namespace n04::v2 {
struct MarginalLots { Row lots; double net_bp; };
struct AllocationCandidate {
    double score, lot_cash;
    std::vector<MarginalLots> curve;
    std::vector<double> exposure_per_lot;
    double reference_notional = nan;
};
struct ExposureBox { double lower, upper; };
struct Allocation {
    std::vector<Row> lots;
    double cash = 0., net_yuan = 0.;
    Row search_nodes = 0;
    bool feasible = false;
};

std::vector<double> score_weights(std::span<const double> scores, const AllocationConfig& config);
std::vector<MarginalLots> lot_curve(std::span<const ImpactSegment> impact, Row lot, Row max_lots,
                                    double alpha_bp, double fees_bp, double min_net_bp);
Allocation allocate(std::span<const AllocationCandidate> candidates, double cash,
                    std::span<const ExposureBox> risk_boxes, Row search_nodes);
}
