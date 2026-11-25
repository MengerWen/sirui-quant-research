#pragma once

#include "opening_scored_orders.hpp"

namespace arrow { class RecordBatch; }

namespace sse340 {

struct OpeningAuditTable {
    std::string_view name;
    std::shared_ptr<arrow::RecordBatch> rows;
    std::string logical_fingerprint;
};

struct OpeningAttribution {
    std::array<OpeningAuditTable, 4> tables;
    std::string verification_json;
    std::string content_sha256;
};

OpeningAttribution opening_attribution(const OpeningScoredStock& stock,
    std::string_view date, std::string_view code, const OpeningScoreParameters& parameters);

}  // namespace sse340
