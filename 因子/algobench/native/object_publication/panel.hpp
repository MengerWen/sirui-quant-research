#pragma once

#include "receipt_store.hpp"

namespace sirui::publication {

struct SourcePublication {
    std::string day;
    std::string source;
    std::string attempt;
    fs::path panel;
    fs::path audit;
    std::uint64_t rows;
    Json acceptance;
    Json telemetry;
    Json scope_resources;
};

// The producer attests its scientific acceptance. Publication checks the panel
// keys, columns, and finite-or-missing values before a receipt is returned.
Json publish_source(ReceiptStore& store, const SourcePublication& input);

struct GapRegistry {
    fs::path path;
    std::string sha256;
};

struct MergeDay {
    std::string day;
    std::string attempt;
    std::vector<std::string> codes;
    fs::path scratch_root;
    fs::path merger;
    double business_wall_seconds;
    Json scope_resources;
    std::optional<GapRegistry> gap_registry;
    bool defer_completion_timing = true;
};

// Returns the merged acceptance document. Use ReceiptStore::accept, then, if
// applicable, finish_day to commit it under the existing model328 protocol.
Json merge_factor_sources(ReceiptStore& store, const MergeDay& request);

}  // namespace sirui::publication
