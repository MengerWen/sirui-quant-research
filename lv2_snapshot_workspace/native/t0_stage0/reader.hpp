#pragma once
#include "panel.hpp"
#include "doris_research_page.hpp"
#include <future>

namespace t0 {
using Json = doris::Json;
using Time = doris::Clock;
using Pool = std::span<const Stock>;

inline double elapsed(Time::time_point start_time) {
    return std::chrono::duration<double>(Time::now()-start_time).count();
}

// Phase 2 narrow L2 tick event decoded for cutoff pre-60s/75s streaming extraction.
struct CutoffL2Event {
    I e{}, r{};
    I channel{}, id{}, ask{};
    I price{missing}, qty{};
    Kind kind{};
    std::uint8_t side{};     // 0=B, 1=S, 2=N/unknown
    char ord_type{'L'};      // 'L'=limit, 'M'=market, 'U'=own-best, etc.
};

inline std::vector<std::string> projection(View table) {
    std::vector<std::string> cols{"code","data_time"};
    if (table == "snapshot") {
        cols.insert(cols.end(),{"source_receive_time","cancel_buy_money","cancel_sell_money",
                    "ask_total_qty","bid_total_qty","total_turnover","total_volume","source_time_basis"});
        for (auto side : {"ask","bid"}) for (auto field : {"price","qty"})
            for (int k=1; k<=10; ++k)
                cols.push_back(std::string(side)+"_"+field+"_"+std::to_string(k));
    } else if (table == "snapshot_panel") {
        cols.insert(cols.end(),{"source_receive_time","last_price","open_price",
                    "ask_total_qty","bid_total_qty","total_turnover","total_volume"});
        for (auto side : {"ask","bid"}) for (auto field : {"price","qty"})
            for (int k=1; k<=10; ++k)
                cols.push_back(std::string(side)+"_"+field+"_"+std::to_string(k));
    } else if (table == "etf_snapshot") {
        cols.insert(cols.end(),{"source_receive_time","ask_price_1","bid_price_1","ask_qty_1","bid_qty_1"});
    } else if (table == "snapshot_clock") {
        cols.insert(cols.end(),{"source_receive_time","cancel_buy_money","cancel_sell_money",
                    "total_turnover","total_volume","source_time_basis"});
    } else if (table == "snapshot_book") {
        cols.insert(cols.end(),{"ask_total_qty","bid_total_qty"});
        for (auto side : {"ask","bid"}) for (auto field : {"price","qty"})
            for (int k=1; k<=10; ++k)
                cols.push_back(std::string(side)+"_"+field+"_"+std::to_string(k));
    } else if (table == "cutoff_order") {
        cols.insert(cols.end(),{"received_time","channel_no","order_id","side","ord_type","price","qty"});
    } else if (table == "cutoff_trade") {
        cols.insert(cols.end(),{"received_time","channel_no","bid_id","ask_id","side","price","qty"});
    } else if (table == "cutoff_cancel") {
        cols.insert(cols.end(),{"received_time","channel_no","order_id","side","qty"});
    } else {
        cols.insert(cols.end(),{"received_time","channel_no","seq","qty","side"});
        if (table == "trade") cols.insert(cols.end(),{"bid_id","ask_id","price"});
        else if (table == "order") cols.insert(cols.end(),{"order_id","price"});
        else if (table == "cancel") cols.push_back("order_id");
        else throw std::runtime_error("bad L2 family");
    }
    return cols;
}

inline Json cutoff_windows(const std::string& day, std::size_t k_begin, std::size_t k_end) {
    Json arr = Json::array();
    for (std::size_t k = k_begin; k < k_end; ++k) {
        const int end_sec = static_cast<int>(cutoffs[k]/sec) + (k + 1 == cutoffs.size() ? 1 : 0);
        const int start_sec = static_cast<int>(cutoffs[k]/sec) - 15;
        arr.push_back({{"start_inclusive",day+" "+clock_text(start_sec)},
                       {"end_exclusive",day+" "+clock_text(end_sec)}});
    }
    return arr;
}

inline Json decision_cutoff_l2_windows(const std::string& day, int lookback_s, int from_s, int to_s) {
    Json arr = Json::array();
    for (std::size_t k = 0; k < n_decision_cutoffs; ++k) {
        const int end_s = static_cast<int>(decision_cutoffs[k] / sec);
        const int start_s = end_s - lookback_s;
        const int clamped_s = std::max(start_s, from_s);
        const int clamped_e = std::min(end_s, to_s);
        if (clamped_s < clamped_e) {
            arr.push_back({{"start_inclusive", day + " " + clock_text(clamped_s)},
                           {"end_exclusive", day + " " + clock_text(clamped_e)}});
        }
    }
    return arr;
}

inline bool is_virtual_snapshot_table(View table) {
    return table == "snapshot_clock" || table == "snapshot_book" || table == "snapshot_panel";
}

inline bool is_cutoff_l2_table(View table) {
    return table == "cutoff_order" || table == "cutoff_trade" || table == "cutoff_cancel";
}

inline View physical_table_name(View table) {
    if (is_virtual_snapshot_table(table)) return "snapshot";
    if (table == "cutoff_order") return "order";
    if (table == "cutoff_trade") return "trade";
    if (table == "cutoff_cancel") return "cancel";
    return table;
}

struct TimeIntervalSec {
    int start_s{};
    int end_s{};
    bool operator==(const TimeIntervalSec&) const = default;
};

// Merge overlapping/touching [start_s, end_s) intervals while never bridging the 11:30..13:00 lunch gap.
// Collapses a half-session to its enclosing span when coverage >= 85%, and greedily merges smallest
// same-half gaps if needed to stay <= max_intervals (well under the 16 KiB prepared SQL ceiling).
inline std::vector<TimeIntervalSec> merge_time_intervals_sec(std::vector<TimeIntervalSec> raw,
                                                             std::size_t max_intervals = 48) {
    constexpr int am_end_limit_s = 690 * 60;          // 11:30:00
    constexpr int pm_start_floor_s = 780 * 60 - 75;   // 12:58:45 (allows 75s order lookback before 13:00)
    auto is_am_iv = [](const TimeIntervalSec& iv) { return iv.end_s <= am_end_limit_s; };
    auto same_half = [&](const TimeIntervalSec& a, const TimeIntervalSec& b) {
        return (is_am_iv(a) && is_am_iv(b)) || (a.start_s >= pm_start_floor_s && b.start_s >= pm_start_floor_s);
    };

    raw.erase(std::remove_if(raw.begin(), raw.end(),
                             [](const TimeIntervalSec& iv) { return iv.start_s >= iv.end_s; }),
              raw.end());
    if (raw.empty()) return {};

    std::sort(raw.begin(), raw.end(), [](const TimeIntervalSec& a, const TimeIntervalSec& b) {
        return std::tie(a.start_s, a.end_s) < std::tie(b.start_s, b.end_s);
    });

    std::vector<TimeIntervalSec> merged;
    merged.reserve(raw.size());
    for (const auto& iv : raw) {
        if (!merged.empty() && iv.start_s <= merged.back().end_s && same_half(merged.back(), iv)) {
            merged.back().end_s = std::max(merged.back().end_s, iv.end_s);
        } else {
            merged.push_back(iv);
        }
    }

    auto collapse_half_if_dense = [](std::vector<TimeIntervalSec>& vec, std::size_t lo, std::size_t hi) {
        if (hi - lo <= 1) return;
        const int span = vec[hi - 1].end_s - vec[lo].start_s;
        if (span <= 0) return;
        long long cov = 0;
        for (std::size_t i = lo; i < hi; ++i) cov += (vec[i].end_s - vec[i].start_s);
        if (cov * 100LL >= static_cast<long long>(span) * 85LL) {
            const TimeIntervalSec enclosing{vec[lo].start_s, vec[hi - 1].end_s};
            vec.erase(vec.begin() + static_cast<std::ptrdiff_t>(lo) + 1,
                      vec.begin() + static_cast<std::ptrdiff_t>(hi));
            vec[lo] = enclosing;
        }
    };

    std::size_t am_end_idx = 0;
    while (am_end_idx < merged.size() && is_am_iv(merged[am_end_idx])) ++am_end_idx;
    if (am_end_idx < merged.size()) {
        collapse_half_if_dense(merged, am_end_idx, merged.size());
    }
    collapse_half_if_dense(merged, 0, am_end_idx);

    while (merged.size() > max_intervals) {
        std::size_t best_i = merged.size();
        int best_gap = std::numeric_limits<int>::max();
        for (std::size_t i = 0; i + 1 < merged.size(); ++i) {
            if (!same_half(merged[i], merged[i + 1])) continue;
            const int gap = merged[i + 1].start_s - merged[i].end_s;
            if (gap < best_gap) {
                best_gap = gap;
                best_i = i;
            }
        }
        if (best_i == merged.size()) break;
        merged[best_i].end_s = std::max(merged[best_i].end_s, merged[best_i + 1].end_s);
        merged.erase(merged.begin() + static_cast<std::ptrdiff_t>(best_i) + 1);
    }
    return merged;
}

inline std::vector<TimeIntervalSec> clamp_time_intervals_sec(std::span<const TimeIntervalSec> intervals,
                                                             int from, int to) {
    std::vector<TimeIntervalSec> out;
    out.reserve(intervals.size());
    for (const auto& iv : intervals) {
        const int s = std::max(iv.start_s, from);
        const int e = std::min(iv.end_s, to);
        if (s < e) out.push_back(TimeIntervalSec{s, e});
    }
    return out;
}

inline Json spec_with_intervals(const std::string& day, View table, Pool stocks, int from, int to,
                                std::span<const TimeIntervalSec> custom_intervals) {
    validate_day(day);
    require(!stocks.empty() && from >= start/sec && to <= close/sec+1 && from < to, "bad L2 page");
    const auto clamped = clamp_time_intervals_sec(custom_intervals, from, to);
    require(!clamped.empty(), "empty clamped L2 intervals");
    std::vector<std::string> codes;
    codes.reserve(stocks.size());
    for (const auto& stock : stocks) codes.push_back(stock.code);
    const View physical = physical_table_name(table);
    Json intervals = Json::array();
    for (const auto& iv : clamped) {
        intervals.push_back({{"start_inclusive", day + " " + clock_text(iv.start_s)},
                             {"end_exclusive", day + " " + clock_text(iv.end_s)}});
    }
    Json out = {{"date", day}, {"table", physical}, {"columns", projection(table)}, {"codes", codes},
                {"code_range", {codes.front(), codes.back()}}, {"data_time_intervals", intervals}};
    if (intervals.size() >= 2) out["interval_case_filter"] = true;
    return out;
}

inline Json spec(const std::string& day, View table, Pool stocks, int from, int to) {
    validate_day(day);
    require(!stocks.empty() && from >= start/sec && to <= close/sec+1 && from < to, "bad L2 page");
    std::vector<std::string> codes;
    codes.reserve(stocks.size());
    for (const auto& stock : stocks) codes.push_back(stock.code);
    const View physical = physical_table_name(table);
    Json intervals;
    bool use_case_filter = false;
    if (table == "snapshot_book" && from == start/sec && to == close/sec+1) {
        intervals = cutoff_windows(day, 0, cutoffs.size());
    } else if (is_cutoff_l2_table(table)) {
        const int lookback_s = (table == "cutoff_order") ? 75 : 60;
        intervals = decision_cutoff_l2_windows(day, lookback_s, from, to);
        if (intervals.empty()) {
            intervals = Json::array({{{"start_inclusive",day+" "+clock_text(from)},
                                      {"end_exclusive",day+" "+clock_text(to)}}});
        } else if (intervals.size() >= 2) {
            use_case_filter = true;
        }
    } else {
        intervals = Json::array({{{"start_inclusive",day+" "+clock_text(from)},{"end_exclusive",day+" "+clock_text(to)}}});
    }
    Json out = {{"date",day},{"table",physical},{"columns",projection(table)},{"codes",codes},
                {"code_range",{codes.front(),codes.back()}},{"data_time_intervals",intervals}};
    if (use_case_filter) out["interval_case_filter"] = true;
    return out;
}

struct Cells {
    View text;
    View take() {
        const auto n = text.find('\t');
        require(!text.empty(), "short L2 row");
        const auto cell = text.substr(0,n);
        text.remove_prefix(n == View::npos ? text.size() : n+1);
        require(!cell.empty() && (n == View::npos || !text.empty()), "bad L2 cell");
        return cell;
    }
};

inline Snapshot read_snapshot(Cells& cells, I e, View day) {
    Snapshot s{};
    s.e = e;
    s.r = timestamp(cells.take(),day,true);
    for (auto& n : s.cancel) n = decimal(cells.take());
    for (auto& n : s.total_qty) n = decimal(cells.take());
    s.turnover = decimal(cells.take());
    s.volume = decimal(cells.take());
    s.official = cells.take() == "OFFICIAL_MDDATE_MDTIME";
    for (auto& side : s.levels) {
        for (auto& level : side) level.price = decimal(cells.take());
        for (auto& level : side) level.qty = decimal(cells.take());
    }
    return s;
}

inline PanelSnapshot read_panel_snapshot(Cells& cells, I e, View day) {
    PanelSnapshot s{};
    s.e = e;
    s.r = timestamp(cells.take(), day, true);
    s.last = decimal(cells.take());
    s.open = decimal(cells.take());
    for (auto& n : s.total_qty) n = decimal(cells.take());
    s.turnover = decimal(cells.take());
    s.volume = decimal(cells.take());
    for (auto& side : s.levels) {
        for (auto& level : side) level.price = decimal(cells.take());
        for (auto& level : side) level.qty = decimal(cells.take());
    }
    return s;
}

inline EtfSnapshot read_etf_snapshot(Cells& cells, I e, View day) {
    EtfSnapshot s{};
    s.e = e;
    s.r = timestamp(cells.take(), day, true);
    s.ask1 = decimal(cells.take());
    s.bid1 = decimal(cells.take());
    s.ask1_qty = decimal(cells.take());
    s.bid1_qty = decimal(cells.take());
    return s;
}

inline SnapshotClock read_snapshot_clock(Cells& cells, I e, View day) {
    SnapshotClock s{};
    s.e = e;
    s.r = timestamp(cells.take(),day,true);
    for (auto& n : s.cancel) n = decimal(cells.take());
    s.turnover = decimal(cells.take());
    s.volume = decimal(cells.take());
    s.official = cells.take() == "OFFICIAL_MDDATE_MDTIME";
    return s;
}

inline SnapshotBook read_snapshot_book(Cells& cells, I e) {
    SnapshotBook s{};
    s.e = e;
    for (auto& n : s.total_qty) n = decimal(cells.take());
    for (auto& side : s.levels) {
        for (auto& level : side) level.price = decimal(cells.take());
        for (auto& level : side) level.qty = decimal(cells.take());
    }
    return s;
}

inline Event read_event(Cells& cells, I e, View day, View table) {
    Event x{};
    x.e = e;
    x.r = timestamp(cells.take(),day,true);
    x.channel = integer(cells.take());
    x.seq = integer(cells.take());
    x.qty = integer(cells.take());
    const auto side = cells.take();
    require(side == "B" || side == "S" || side == "N" || null(side), "bad event side");
    x.side = side == "B" ? 0 : side == "S" ? 1 : 2;
    x.id = integer(cells.take());
    x.kind = table == "trade" ? Kind::trade : table == "order" ? Kind::order : Kind::cancel;
    if (x.kind == Kind::trade) x.ask = integer(cells.take());
    if (x.kind != Kind::cancel) x.price = decimal(cells.take());
    return x;
}

inline CutoffL2Event read_cutoff_l2_event(Cells& cells, I e, View day, View table) {
    CutoffL2Event x{};
    x.e = e;
    x.r = timestamp(cells.take(), day, true);
    x.channel = integer(cells.take());
    if (table == "cutoff_order") {
        x.kind = Kind::order;
        x.id = integer(cells.take());
        const auto side = cells.take();
        require(side == "B" || side == "S" || side == "N" || null(side), "bad cutoff_order side");
        x.side = side == "B" ? 0 : side == "S" ? 1 : 2;
        const auto ot = cells.take();
        x.ord_type = (null(ot) || ot.empty()) ? '?' : ot[0];
        const auto raw_px = cells.take();
        if (x.ord_type != 'L' && !null(raw_px) && raw_px.size() > 1 && raw_px.front() == '-' &&
            !null(raw_px.substr(1))) {
            (void)decimal(raw_px.substr(1));
            x.price = missing;
        } else {
            x.price = decimal(raw_px);
        }
        x.qty = integer(cells.take());
    } else if (table == "cutoff_trade") {
        x.kind = Kind::trade;
        x.id = integer(cells.take());   // bid_id
        x.ask = integer(cells.take());  // ask_id
        const auto side = cells.take();
        require(side == "B" || side == "S" || side == "N" || null(side), "bad cutoff_trade side");
        x.side = side == "B" ? 0 : side == "S" ? 1 : 2;
        x.price = decimal(cells.take());
        x.qty = integer(cells.take());
    } else if (table == "cutoff_cancel") {
        x.kind = Kind::cancel;
        x.id = integer(cells.take());
        const auto side = cells.take();
        require(side == "B" || side == "S" || side == "N" || null(side), "bad cutoff_cancel side");
        x.side = side == "B" ? 0 : side == "S" ? 1 : 2;
        x.qty = integer(cells.take());
    } else {
        throw std::runtime_error("unexpected cutoff_l2 table");
    }
    return x;
}

template<class Row>
using Buffers = std::vector<std::vector<Row>>;

template<class Row>
Buffers<Row> parse(View data, View day, View table, Pool pool) {
    Buffers<Row> rows(pool.size());
    std::size_t pos = pool.size();
    while (!data.empty()) {
        const auto n = data.find('\n');
        require(n != View::npos, "incomplete page");
        Cells cells{data.substr(0,n)};
        data.remove_prefix(n+1);
        const auto code = cells.take();
        if (pos >= pool.size() || pool[pos].code != code) {
            const auto it = std::lower_bound(pool.begin(),pool.end(),code,
                [](const Stock& stock,View key){ return stock.code < key; });
            if (it == pool.end() || it->code != code) continue;
            pos = it-pool.begin();
        }
        const I e = timestamp(cells.take(),day);
        if (e < start || e > close) continue;
        if constexpr (std::is_same_v<Row,Snapshot>) rows[pos].push_back(read_snapshot(cells,e,day));
        else if constexpr (std::is_same_v<Row,PanelSnapshot>) rows[pos].push_back(read_panel_snapshot(cells,e,day));
        else if constexpr (std::is_same_v<Row,EtfSnapshot>) rows[pos].push_back(read_etf_snapshot(cells,e,day));
        else if constexpr (std::is_same_v<Row,SnapshotClock>) rows[pos].push_back(read_snapshot_clock(cells,e,day));
        else if constexpr (std::is_same_v<Row,SnapshotBook>) rows[pos].push_back(read_snapshot_book(cells,e));
        else if constexpr (std::is_same_v<Row,CutoffL2Event>) rows[pos].push_back(read_cutoff_l2_event(cells,e,day,table));
        else rows[pos].push_back(read_event(cells,e,day,table));
        require(cells.text.empty(), "unexpected L2 column");
    }
    return rows;
}

inline std::size_t width(Pool pool, View table) {
    // Snapshot density is mostly clock-driven; Phase 2 cutoff windows carry ~9.5% of full-day tick volume.
    const U budget = table=="order" ? 390000 :
                     table=="trade" ? 560000 :
                     table=="cancel" ? 1150000 :
                     table=="cutoff_order" ? 3'550'000ULL :
                     table=="cutoff_trade" ? 6'200'000ULL :
                     table=="cutoff_cancel" ? 17'500'000ULL :
                     table=="etf_snapshot" ? 52ULL*1024*1024 :
                     table=="snapshot_clock" ? 54ULL*1024*1024 :
                     table=="snapshot_book" ? 50ULL*1024*1024 :
                     table=="snapshot_panel" ? 58ULL*1024*1024 : 48ULL*1024*1024;
    const std::size_t cap = table=="snapshot_book" ? 300 :
                            table=="cutoff_cancel" ? 1600 :
                            table=="cutoff_trade" ? 900 :
                            table=="cutoff_order" ? 600 :
                            table=="etf_snapshot" ? 64 :
                            table=="cancel" ? 160 :
                            table=="snapshot_clock" ? 128 :
                            (table=="order" || table=="trade") ? 96 : 64;
    U sum = 0;
    std::size_t i = 0;
    for (const auto& stock : pool) {
        const U load = table=="snapshot_clock" ? 4200*128 + stock.trades :
                       table=="snapshot_book" ? 270*580 + stock.trades :
                       table=="etf_snapshot" ? 4800*96 + stock.trades :
                       table=="snapshot_panel" ? 4600*570 + 2*stock.trades :
                       table=="snapshot" ? 5400*560 + 4*stock.trades :
                       (table=="cutoff_order" || table=="cutoff_trade" || table=="cutoff_cancel")
                           ? std::max<U>(stock.trades, 4000)
                           : std::max<U>(stock.trades, 2000);
        if (i && (sum+load > budget || i >= cap || stock.code.substr(0,2) != pool.front().code.substr(0,2)))
            break;
        sum += load;
        ++i;
    }
    return i;
}

inline constexpr std::size_t max_stock_rows_limit = 32'000'000;

inline void check_stock_row_limit(View day, View table, std::size_t current_rows,
                                  std::size_t add_rows,
                                  std::size_t limit = max_stock_rows_limit) {
    static_assert(sizeof(Event) == 72, "Event layout budget changed");
    if (add_rows > limit || current_rows > limit - add_rows) {
        throw std::runtime_error(
            "stock requires additional memory admission (date=" + std::string(day) +
            ", table=" + std::string(table) +
            ", current_rows=" + std::to_string(current_rows) +
            ", add_rows=" + std::to_string(add_rows) +
            ", limit=" + std::to_string(limit) + ")");
    }
}

struct Metrics {
    doris::QueryMetrics sql;
    double parse_s{}, reduce_s{};
    U splits{}, retained{}, max_stock_rows{};
};

template<class Row, class Gateway>
void load(const Gateway& gateway, const std::string& day, View table, Pool pool,
          std::span<std::vector<Row>> destination, Metrics& metrics, int workers,
          int from = start/sec, int to = close/sec+1,
          std::size_t row_limit = max_stock_rows_limit) {
    const auto page = gateway.read(spec(day,table,pool,from,to),metrics.sql);
    if (page.exceeded) {
        ++metrics.splits;
        if (pool.size()>1) {
            const auto k = pool.size()/2;
            load<Row>(gateway,day,table,pool.first(k),destination.first(k),metrics,workers,from,to,row_limit);
            load<Row>(gateway,day,table,pool.subspan(k),destination.subspan(k),metrics,workers,from,to,row_limit);
        } else {
            require(to-from > 1, "single-second L2 page exceeds budget");
            const int cut = (from+to)/2;
            load<Row>(gateway,day,table,pool,destination,metrics,workers,from,cut,row_limit);
            load<Row>(gateway,day,table,pool,destination,metrics,workers,cut,to,row_limit);
        }
        return;
    }
    const auto clock = Time::now();
    const auto data = page.view();
    std::vector<std::future<Buffers<Row>>> parts;
    const int lanes = data.size() < 1024*1024 ? 1 : workers;
    for (int i=0; i<lanes; ++i) {
        auto boundary = [&](int j) {
            if (!j) return std::size_t{0};
            const auto nl = data.find('\n',data.size()*j/lanes);
            return nl == View::npos ? data.size() : nl+1;
        };
        const auto begin = boundary(i), end = boundary(i+1);
        parts.emplace_back(std::async(lanes == 1 ? std::launch::deferred : std::launch::async,
                                      parse<Row>,data.substr(begin,end-begin),View(day),table,pool));
    }
    for (auto& part : parts) {
        auto rows = part.get();
        for (std::size_t i=0; i<rows.size(); ++i) {
            auto& to_stock = destination[i];
            const auto add_rows = rows[i].size();
            check_stock_row_limit(day, table, to_stock.size(), add_rows, row_limit);
            metrics.retained += add_rows;
            if (to_stock.empty()) to_stock.swap(rows[i]);
            else to_stock.insert(to_stock.end(),rows[i].begin(),rows[i].end());
            metrics.max_stock_rows = std::max<U>(metrics.max_stock_rows,to_stock.size());
        }
    }
    metrics.parse_s += elapsed(clock);
}

template<class Row, class Gateway, class IntervalFn>
void load_with_intervals(const Gateway& gateway, const std::string& day, View table,
                         std::size_t base_off, Pool pool,
                         std::span<std::vector<Row>> destination, Metrics& metrics, int workers,
                         int from, int to, IntervalFn&& interval_fn,
                         std::size_t row_limit = max_stock_rows_limit) {
    if (pool.empty() || from >= to) return;
    const auto raw_iv = interval_fn(base_off, pool.size());
    const auto clamped = clamp_time_intervals_sec(raw_iv, from, to);
    if (clamped.empty()) return;
    const auto page = gateway.read(spec_with_intervals(day, table, pool, from, to, clamped), metrics.sql);
    if (page.exceeded) {
        ++metrics.splits;
        if (pool.size() > 1) {
            const auto k = pool.size() / 2;
            load_with_intervals<Row>(gateway, day, table, base_off, pool.first(k),
                                     destination.first(k), metrics, workers, from, to, interval_fn, row_limit);
            load_with_intervals<Row>(gateway, day, table, base_off + k, pool.subspan(k),
                                     destination.subspan(k), metrics, workers, from, to, interval_fn, row_limit);
        } else {
            require(to - from > 1, "single-second L2 page exceeds budget");
            const int cut = (from + to) / 2;
            load_with_intervals<Row>(gateway, day, table, base_off, pool,
                                     destination, metrics, workers, from, cut, interval_fn, row_limit);
            load_with_intervals<Row>(gateway, day, table, base_off, pool,
                                     destination, metrics, workers, cut, to, interval_fn, row_limit);
        }
        return;
    }
    const auto clock = Time::now();
    const auto data = page.view();
    std::vector<std::future<Buffers<Row>>> parts;
    const int lanes = data.size() < 1024*1024 ? 1 : workers;
    for (int i = 0; i < lanes; ++i) {
        auto boundary = [&](int j) {
            if (!j) return std::size_t{0};
            const auto nl = data.find('\n', data.size() * j / lanes);
            return nl == View::npos ? data.size() : nl + 1;
        };
        const auto begin = boundary(i), end = boundary(i + 1);
        parts.emplace_back(std::async(lanes == 1 ? std::launch::deferred : std::launch::async,
                                      parse<Row>, data.substr(begin, end - begin), View(day), table, pool));
    }
    for (auto& part : parts) {
        auto rows = part.get();
        for (std::size_t i = 0; i < rows.size(); ++i) {
            auto& to_stock = destination[i];
            const auto add_rows = rows[i].size();
            check_stock_row_limit(day, table, to_stock.size(), add_rows, row_limit);
            metrics.retained += add_rows;
            if (to_stock.empty()) to_stock.swap(rows[i]);
            else to_stock.insert(to_stock.end(), rows[i].begin(), rows[i].end());
            metrics.max_stock_rows = std::max<U>(metrics.max_stock_rows, to_stock.size());
        }
    }
    metrics.parse_s += elapsed(clock);
}
} // namespace t0
