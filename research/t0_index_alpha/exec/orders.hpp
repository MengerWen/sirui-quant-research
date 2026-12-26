#pragma once
#include "replay.hpp"

namespace execution {
struct Intent {
    Request q;
    I trigger, exit;
    Pair active{}, passive{};
};

inline void replay(std::vector<Intent>& rows, const Tape& tape, bool star) {
    // An intent's close is eligible only after the final opening acknowledgement.
    std::vector<std::tuple<I,int,I,size_t>> schedule;
    std::set<I> ids;
    for (size_t i = 0; i < rows.size(); ++i) {
        const auto& row = rows[i];
        require(ids.insert(row.q.id).second && row.exit > row.q.decision, "intent key");
        require(row.q.shares == closing_size(row.q.shares, star), "invalid lot");
        schedule.emplace_back(row.q.decision, 1, row.q.id, i);
        schedule.emplace_back(row.exit, 0, row.q.id, i);
    }
    std::sort(schedule.begin(), schedule.end());
    Account active(tape), passive(tape);
    for (auto [t, opening, id, i] : schedule) {
        auto& row = rows[i];
        auto apply = [&](Pair& p, Account& acct, bool post) {
            const auto& q = row.q;
            if (opening) {
                p.open = acct.execute(q, post);
            } else if (p.open.shares && p.open.ack() <= t) {
                I n = closing_size(p.open.shares, star);
                if (n) p.close = acct.execute({t,n,1-q.side,id,p.open.ack(),p.open.ack()});
            }
            require(p.pending() >= 0, "position conservation");
        };
        apply(row.active, active, false);
        apply(row.passive, passive, true);
    }
}

inline I exit_time(I d) {
    return std::min(d + 3 * minute, end_of_session(d) - 7 * sec) > d + 10 * sec
        ? std::min(d + 3 * minute, end_of_session(d) - 7 * sec) : d + 3 * minute;
}

inline void check_clock(I d, I slot, I trigger, I feature, I l2) {
    require(end_of_session(d) && slot == nearest_diurnal_slot(d), "slot/decision mismatch");
    require(trigger || decision_cutoffs.at(slot) == d, "off-grid decision");
    require(feature <= d && l2 <= d, "future observation");
}
} // namespace execution
