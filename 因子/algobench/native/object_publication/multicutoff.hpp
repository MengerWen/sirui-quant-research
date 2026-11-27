#pragma once

#include "receipt_store.hpp"

namespace sirui::publication {

struct CutoffPanel {
    std::int64_t cutoff_index;
    std::int64_t cutoff_ts_ns;
    fs::path panel;
};

struct MulticutoffOptions {
    std::string key_prefix;
    std::string run_identity_sha256;
    fs::path scratch_root;
    std::uint64_t maximum_bytes = 4ull * 1024 * 1024 * 1024;
};

class MulticutoffDayStore {
public:
    MulticutoffDayStore(ObjectStore& storage, MulticutoffOptions options);

    AcceptedReceipt publish(std::string_view date, const std::vector<std::string>& columns,
                            const std::vector<CutoffPanel>& cutoffs);
    std::optional<AcceptedReceipt> verify_day(std::string_view date);
    std::optional<AcceptedReceipt> recover(std::string_view date);

    // Indices are zero-based. The upper bound is exclusive. The destination
    // must be new and is made visible only after slice verification.
    std::optional<AcceptedReceipt> read_slice(std::string_view date, std::int64_t first,
                                             std::int64_t end, const fs::path& destination);

private:
    std::optional<AcceptedReceipt> verify_or_recover(std::string_view date, bool recover_prepared);
    ObjectStore& storage_;
    MulticutoffOptions options_;
};

}  // namespace sirui::publication
