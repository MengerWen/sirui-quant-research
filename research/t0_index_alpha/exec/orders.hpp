#pragma once
#include "replay.hpp"

namespace execution {
struct Intent {
    Request q;
    I trigger, exit;
    Pair active{}, passive{};
    std::string event_id{}, model_id{};
    View rejection{};
    I mark_cents{}, mark_r{};
};

inline I exit_time(I d) {
    const I end = end_of_session(d);
    if (!end || end-d <= 17*sec) return never;
    return std::min(d+3*minute,end-7*sec);
}

inline void replay(std::vector<Intent>& rows, const Tape& tape, bool star) {
    // An intent's close is eligible only after the final opening acknowledgement.
    std::vector<std::tuple<I,int,I,size_t>> schedule;
    std::set<I> ids;
    for (size_t i = 0; i < rows.size(); ++i) {
        auto& row = rows[i];
        const auto& q = row.q;
        require(ids.insert(q.id).second, "duplicate order id");
        require(q.side == 0 || q.side == 1, "side");
        const I end = end_of_session(q.decision);
        if (!end || !row.exit || row.exit <= q.decision+10*sec || row.exit > end-7*sec)
            row.rejection = "no_exit_window";
        else if (!q.proven()) row.rejection = "unproved";
        else if (q.shares <= 0 || q.shares > 10000000 || q.shares != closing_size(q.shares,star))
            row.rejection = "invalid_lot";
        if (!row.rejection.empty()) {
            row.exit = never;
            for (auto* p : {&row.active,&row.passive}) {
                p->open.requested = q.shares;
                p->open.reason = row.rejection;
                p->open.final_ns = q.decision;
            }
            continue;
        }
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
            } else if (p.open.shares) {
                const I n = closing_size(p.open.shares,star);
                if (p.open.ack() > t) p.close.reason = "ack_pending";
                else if (!n) p.close.reason = "odd_lot";
                else p.close = acct.execute({t,n,1-q.side,id,p.open.ack(),p.open.ack()});
            } else p.close.reason = "not_open";
            require(p.pending() >= 0, "position conservation");
        };
        apply(row.active, active, false);
        apply(row.passive, passive, true);
    }

    // The terminal mark is only for reporting unmatched inventory after replay.
    if (!tape.books.empty()) {
        const auto& b = tape.books.back();
        for (auto& row : rows) if (row.active.pending() || row.passive.pending()) {
            const auto level = b.levels[1-row.q.side][0];
            if (valid(level) && b.r >= row.q.decision && b.r >= pm_open_ns) {
                row.mark_cents = level.price / 10000;
                row.mark_r = b.r;
            }
        }
    }
}

inline void check_clock(I d, I slot, I trigger, I feature, I l2) {
    require(end_of_session(d) && slot == nearest_diurnal_slot(d), "slot/decision mismatch");
    require(trigger >= 0 && trigger <= 63 && (!trigger) == (decision_cutoffs.at(slot) == d),
            "grid/trigger mismatch");
    require(feature <= d && l2 <= d, "future observation");
}
} // namespace execution
