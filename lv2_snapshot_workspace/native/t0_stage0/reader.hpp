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
                    "cancel_buy_money","cancel_sell_money","ask_total_qty","bid_total_qty",
                    "total_turnover","total_volume"});
        for (auto side : {"ask","bid"}) for (auto field : {"price","qty"})
            for (int k=1; k<=10; ++k)
                cols.push_back(std::string(side)+"_"+field+"_"+std::to_string(k));
    } else if (table == "snapshot_panel_flow") {
        cols.insert(cols.end(),{"source_receive_time","last_price","open_price",
                    "cancel_buy_money","cancel_sell_money","ask_total_qty","bid_total_qty",
                    "total_turnover","total_volume","ask_price_1","ask_qty_1","bid_price_1","bid_qty_1"});
    } else if (table == "snapshot_panel_book") {
        cols.insert(cols.end(),{"source_receive_time","ask_total_qty","bid_total_qty"});
        for (auto side : {"ask","bid"}) for (auto field : {"price","qty"})
            for (int k=1; k<=10; ++k)
                cols.push_back(std::string(side)+"_"+field+"_"+std::to_string(k));
    } else if (table == "snapshot_clock") {
        cols.insert(cols.end(),{"source_receive_time","cancel_buy_money","cancel_sell_money",
                    "total_turnover","total_volume","source_time_basis"});
    } else if (table == "snapshot_book") {
        cols.insert(cols.end(),{"ask_total_qty","bid_total_qty"});
        for (auto side : {"ask","bid"}) for (auto field : {"price","qty"})
            for (int k=1; k<=10; ++k)
                cols.push_back(std::string(side)+"_"+field+"_"+std::to_string(k));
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

inline bool is_virtual_snapshot_table(View table) {
    return table == "snapshot_clock" || table == "snapshot_book" ||
           table == "snapshot_panel" || table == "snapshot_panel_flow" ||
           table == "snapshot_panel_book";
}

inline Json spec(const std::string& day, View table, Pool stocks, int from, int to) {
    validate_day(day);
    require(!stocks.empty() && from >= start/sec && to <= close/sec+1 && from < to, "bad L2 page");
    std::vector<std::string> codes;
    for (const auto& stock : stocks) codes.push_back(stock.code);
    const View physical = is_virtual_snapshot_table(table) ? View("snapshot") : table;
    Json intervals;
    if (table == "snapshot_book" && from == start/sec && to == close/sec+1) {
        intervals = cutoff_windows(day, 0, cutoffs.size());
    } else {
        intervals = Json::array({{{"start_inclusive",day+" "+clock_text(from)},{"end_exclusive",day+" "+clock_text(to)}}});
    }
    return {{"date",day},{"table",physical},{"columns",projection(table)},{"codes",codes},
            {"code_range",{codes.front(),codes.back()}},{"data_time_intervals",intervals}};
}

inline Json spec_intervals(const std::string& day, View table, Pool stocks,
                           std::span<const std::pair<int, int>> sec_intervals) {
    validate_day(day);
    require(!stocks.empty() && !sec_intervals.empty(), "bad L2 interval page");
    std::vector<std::string> codes;
    for (const auto& stock : stocks) codes.push_back(stock.code);
    const View physical = is_virtual_snapshot_table(table) ? View("snapshot") : table;
    Json arr = Json::array();
    int prev_end = 0;
    for (const auto& [from, to] : sec_intervals) {
        require(from >= start/sec && to <= close/sec+1 && from < to && from >= prev_end,
                "invalid or unsorted L2 second interval");
        arr.push_back({{"start_inclusive", day + " " + clock_text(from)},
                       {"end_exclusive", day + " " + clock_text(to)}});
        prev_end = to;
    }
    return {{"date",day},{"table",physical},{"columns",projection(table)},{"codes",codes},
            {"code_range",{codes.front(),codes.back()}},{"data_time_intervals",arr}};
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
    for (auto& n : s.cancel) n = decimal(cells.take());
    for (auto& n : s.total_qty) n = decimal(cells.take());
    s.turnover = decimal(cells.take());
    s.volume = decimal(cells.take());
    for (auto& side : s.levels) {
        for (auto& level : side) level.price = decimal(cells.take());
        for (auto& level : side) level.qty = decimal(cells.take());
    }
    return s;
}

inline PanelFlowRow read_panel_flow(Cells& cells, I e, View day) {
    PanelFlowRow s{};
    s.e = e;
    s.r = timestamp(cells.take(), day, true);
    s.last = decimal(cells.take());
    s.open = decimal(cells.take());
    for (auto& n : s.cancel) n = decimal(cells.take());
    for (auto& n : s.total_qty) n = decimal(cells.take());
    s.turnover = decimal(cells.take());
    s.volume = decimal(cells.take());
    s.ask1.price = decimal(cells.take());
    s.ask1.qty = decimal(cells.take());
    s.bid1.price = decimal(cells.take());
    s.bid1.qty = decimal(cells.take());
    return s;
}

inline PanelBookRow read_panel_book(Cells& cells, I e, View day) {
    PanelBookRow s{};
    s.e = e;
    s.r = timestamp(cells.take(), day, true);
    for (auto& n : s.total_qty) n = decimal(cells.take());
    for (auto& side : s.levels) {
        for (auto& level : side) level.price = decimal(cells.take());
        for (auto& level : side) level.qty = decimal(cells.take());
    }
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
        else if constexpr (std::is_same_v<Row,PanelFlowRow>) rows[pos].push_back(read_panel_flow(cells,e,day));
        else if constexpr (std::is_same_v<Row,PanelBookRow>) rows[pos].push_back(read_panel_book(cells,e,day));
        else if constexpr (std::is_same_v<Row,SnapshotClock>) rows[pos].push_back(read_snapshot_clock(cells,e,day));
        else if constexpr (std::is_same_v<Row,SnapshotBook>) rows[pos].push_back(read_snapshot_book(cells,e));
        else rows[pos].push_back(read_event(cells,e,day,table));
        require(cells.text.empty(), "unexpected L2 column");
    }
    return rows;
}

inline std::size_t width(Pool pool, View table) {
    // Snapshot density is mostly clock-driven. Give high-volume stocks a
    // larger weight, but never divide by the width of an empty numeric gap.
    const U budget = table=="order" ? 390000 :
                     table=="trade" ? 560000 :
                     table=="cancel" ? 1150000 :
                     table=="snapshot_clock" ? 54ULL*1024*1024 :
                     table=="snapshot_panel_flow" ? 50ULL*1024*1024 :
                     (table=="snapshot_book" || table=="snapshot_panel_book") ? 50ULL*1024*1024 : 48ULL*1024*1024;
    const std::size_t cap = table=="snapshot_book" ? 300 :
                            table=="cancel" ? 160 :
                            table=="snapshot_clock" ? 128 :
                            (table=="order" || table=="trade") ? 96 :
                            (table=="snapshot_panel_flow" || table=="snapshot_panel_book") ? 80 :
                            table=="snapshot_panel" ? 32 : 64;
    U sum = 0;
    std::size_t i = 0;
    for (const auto& stock : pool) {
        const U load = table=="snapshot_clock" ? 4200*128 + stock.trades :
                       table=="snapshot_book" ? 270*580 + stock.trades :
                       table=="snapshot_panel_flow" ? 4300*175 + 2*stock.trades :
                       table=="snapshot_panel_book" ? 450*560 + stock.trades :
                       table=="snapshot_panel" ? 4300*480 + 4*stock.trades :
                       table=="snapshot" ? 5400*560 + 4*stock.trades : std::max<U>(stock.trades,2000);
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

template<class Row, class Gateway>
void load_intervals(const Gateway& gateway, const std::string& day, View table, Pool pool,
                    std::span<std::vector<Row>> destination, Metrics& metrics, int workers,
                    std::span<const std::pair<int, int>> sec_intervals,
                    std::size_t row_limit = max_stock_rows_limit) {
    if (sec_intervals.empty()) return;
    const auto page = gateway.read(spec_intervals(day, table, pool, sec_intervals), metrics.sql);
    if (page.exceeded) {
        ++metrics.splits;
        if (pool.size() > 1) {
            const auto k = pool.size() / 2;
            load_intervals<Row>(gateway, day, table, pool.first(k), destination.first(k),
                                metrics, workers, sec_intervals, row_limit);
            load_intervals<Row>(gateway, day, table, pool.subspan(k), destination.subspan(k),
                                metrics, workers, sec_intervals, row_limit);
        } else if (sec_intervals.size() > 1) {
            const auto k = sec_intervals.size() / 2;
            load_intervals<Row>(gateway, day, table, pool, destination,
                                metrics, workers, sec_intervals.first(k), row_limit);
            load_intervals<Row>(gateway, day, table, pool, destination,
                                metrics, workers, sec_intervals.subspan(k), row_limit);
        } else {
            const auto [from, to] = sec_intervals.front();
            require(to - from > 1, "single-second L2 interval page exceeds budget");
            const int cut = (from + to) / 2;
            const std::array<std::pair<int, int>, 1> left{{{from, cut}}};
            const std::array<std::pair<int, int>, 1> right{{{cut, to}}};
            load_intervals<Row>(gateway, day, table, pool, destination, metrics, workers, left, row_limit);
            load_intervals<Row>(gateway, day, table, pool, destination, metrics, workers, right, row_limit);
        }
        return;
    }
    const auto clock = Time::now();
    const auto data = page.view();
    std::vector<std::future<Buffers<Row>>> parts;
    const int lanes = data.size() < 1024 * 1024 ? 1 : workers;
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
