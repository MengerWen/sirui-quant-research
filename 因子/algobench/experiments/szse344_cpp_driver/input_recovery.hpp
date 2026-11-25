#pragma once

#include "driver.hpp"

namespace b2 {
inline constexpr std::uint64_t certificate_limit = mib;
inline constexpr std::uint64_t recovery_rows = 65536;

struct InputRecoveryOutcome {
    bool certificate = false;
    bool canonical_reorder = false;
    bool ordered_reread = false;
};

class InputRecovery {
public:
    void bind(const ds::Plan& plan, const Json& stock_hashes, const Json& stock_tables);
    void add_certificate(const Json& certificate, const std::string& reference_sha256);
    Json verify(ds::Stock& stock, bool infer_string, const std::function<ds::Stock()>& reread = {},
                InputRecoveryOutcome* outcome = nullptr) const;
    void check(const std::string& code, const Json& identities) const;
    bool signed_input() const { return !hashes_.empty(); }

private:
    struct Certificate {
        std::vector<std::size_t> ranks;
        Json ordered, multiset;
    };
    std::string date_;
    Json hashes_, tables_;
    std::map<std::string, std::map<std::string, Certificate>> certificates_;
};
}  // namespace b2
