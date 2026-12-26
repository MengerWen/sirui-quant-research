#pragma once
#include "evidence.hpp"

namespace execution {
// A source record must match the original snapshot, including the counters and ladder.
// The historical SQL projection has no such records or independently logged barriers.
struct Arrival {
    Snapshot frame;
    I sequence, available;
};
struct Barrier {
    I through, received, first_sequence, last_sequence, completed;
};
struct Capture {
    std::string day, market, code;
    std::map<I,Arrival> arrivals;
    std::map<I,Barrier> barriers;
};

struct RawWindow {
    std::string offsets, counts, sequences, available;
    I through{}, observed{}, completed{};
    View reason{"path_unproved"};
};

inline RawWindow raw_window(const Tape& tape, const Witness& w, View group, I d,
                            const Capture* source, I trigger_r=0) {
    RawWindow out;
    if (!w.valid_window()) return out;
    const auto stop = after_receipt(tape,d);
    const auto first = stop-w.frames;
    require(first->r == w.first_r && std::prev(stop)->r == w.last_r,"raw endpoints");
    std::ostringstream offsets, counts, sequences, available;
    I first_seq = 0, prev = 0, ready = 0;
    bool unique = true, bound = source, units = true, contiguous = true, timely = true;
    for (auto it=first; it!=stop; ++it) {
        const auto batch = tape.raw.at(it-tape.books.begin());
        offsets << batch.offset << '|';
        counts << batch.count << '|';
        unique &= batch.count==1;
        units &= it->volume%scale==0 && it->turnover%10000==0 &&
                 (!it->volume)==(!it->turnover) && it->levels[0][0].price<=10000000LL*10000;
        if (it!=first && it->volume>std::prev(it)->volume) {
            const auto& p = *std::prev(it);
            const double price = double(it->turnover-p.turnover)/(it->volume-p.volume);
            units &= price >= double(p.levels[1][0].price)/scale/2 &&
                     price <= double(p.levels[0][0].price)/scale*2;
        }
        if (!source) continue;
        const auto hit = source->arrivals.find(it->r);
        if (hit==source->arrivals.end() || hit->second.frame!=*it) { bound=false; continue; }
        const auto& a = hit->second;
        if (it==first) first_seq=a.sequence;
        contiguous &= a.sequence>0 && (it==first || a.sequence-1==prev);
        timely &= it->r<=a.available && a.available<=d;
        ready=std::max(ready,a.available);
        prev=a.sequence;
        sequences << a.sequence << '|';
        available << a.available << '|';
    }
    out.offsets=offsets.str();
    out.counts=counts.str();
    if (bound && unique && timely && contiguous) {
        out.sequences=sequences.str();
        out.available=available.str();
    }
    const bool tail = group=="tail_frame" && trigger_r==w.last_r && trigger_r>=875*minute
                      && trigger_r<=d && d<pm_auction_ns;
    if (group!="grid" && group!="anchor" && !tail) out.reason="trigger_unproved";
    else if (!unique) out.reason="same_r";
    else if (!units) out.reason="units";
    else if (!source) out.reason="no_sequence_availability_watermark_completion";
    else if (!bound) out.reason="unbound_input";
    else if (!contiguous) out.reason="sequence_gap";
    else if (!timely) out.reason="input_clock";
    else if (const auto hit=source->barriers.find(d); hit!=source->barriers.end()) {
        const auto& b=hit->second;
        // Withhold through on any failure, including for legacy consumers.
        if (b.through!=d || b.received<b.through || b.received>d ||
            b.first_sequence!=first_seq || b.last_sequence!=prev) out.reason="coverage_clock";
        else if (b.completed<ready || b.completed<b.received || b.completed>d)
            out.reason="factor_clock";
        else {
            out.through=b.through;
            out.observed=b.received;
            out.completed=b.completed;
            out.reason="ok";
        }
    } else out.reason="no_watermark";
    return out;
}

inline constexpr View raw_header =
    ",window_sequences,window_r_counts,window_through_ns,window_available_ns"
    ",window_query_offsets,window_watermark_received_ns,window_factor_completed_ns"
    ",window_input_source,window_raw_reason";

inline void emit_raw(std::ostream& os,const RawWindow& raw,bool synthetic) {
    os << ',' << raw.sequences << ',' << raw.counts << ',';
    if (raw.through) os << raw.through;
    os << ',' << raw.available << ',' << raw.offsets << ',';
    if (raw.observed) os << raw.observed;
    os << ',';
    if (raw.completed) os << raw.completed;
    os << ',' << (synthetic ? "synthetic" : "snapshot_projection") << ',' << raw.reason;
}
} // namespace execution
