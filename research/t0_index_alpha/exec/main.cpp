#include "orders.hpp"
#include "t0_stage0/reader.hpp"
#include <fstream>
#include <iostream>
#include <iomanip>

namespace execution {
using Inputs = std::map<I,std::array<I,3>>;
using Counts = std::map<std::string,I>;

void emit(std::ostream& os, const Leg& l, int side) {
    os << ',' << l.requested << ',' << l.arrival << ',' << l.e << ',' << l.r << ',' << l.price
       << ',' << l.ahead << ',' << l.shares << ',' << l.cash << ',' << l.impact << ',' << l.fee(side)
       << ',' << l.fill << ',' << l.ack() << ',' << l.prints;
}

void process(std::ostream& os, const Stock& stock, Inputs& times, const Tape& tape, Counts& audit) {
    const bool star = stock.code.starts_with("688");
    ++audit["stocks"];
    audit["book_rows"] += tape.raw_books;
    audit["usable_books"] += tape.books.size();
    audit["ambiguous_frames"] += tape.ambiguous;
    audit["trade_rows"] += tape.raw_ticks;
    audit["trade_equal_clock"] += tape.equal_r;
    audit["trade_invalid"] += tape.invalid_ticks;
    audit["trade_duplicate"] += tape.duplicates;
    audit["usable_trades"] += tape.trades.size();
    times.try_emplace(anchor, std::array<I,3>{-1,0,0});
    // Cover the gap from the final panel trigger to continuous close.
    for (const auto& b : tape.books) {
        if (b.r > pm_wake_max_ns) times.try_emplace(b.r, std::array<I,3>{-2,0,0});
    }

    std::vector<Intent> rows;
    for (auto [d, attrs] : times) {
        const auto [trigger, feature, l2] = attrs;
        const I r = tape.observed(d);
        const I available = std::max({r,feature,l2});
        const bool eligible = r && (trigger < 0 || feature > 0);
        audit["unproved"] += !eligible;
        audit["anchor_received"] += d == anchor && r > 0;
        audit["tail"] += d >= 875 * minute;
        audit["dynamic"] += trigger > 0;
        // Both directions alternate deterministically on the clock. No quote-dependent rank.
        const I side = (d / sec + (stock.code.back() - '0')) % 2;
        const I n = star ? 501 : 500;
        rows.push_back({{d,n,side,d,eligible ? r : 0,available},trigger,exit_time(d)});
    }
    replay(rows,tape,star);
    for (const auto& row : rows) {
        const auto& q = row.q;
        ++audit["intents"];
        os << stock.code << ',' << q.decision << ',' << row.trigger << ',' << q.side << ','
           << q.received << ',' << q.available << ',' << row.exit;
        const auto pre = std::upper_bound(tape.books.begin(),tape.books.end(),q.decision,
            [](I t, const Snapshot& b){ return t < b.r; });
        const Snapshot empty{};
        const auto& seen = q.received ? *std::prev(pre) : empty;
        os << ',' << seen.e;
        for (auto& ladder : seen.levels)
            os << ',' << (valid(ladder[0]) ? ladder[0].price / 10000 : 0);
        for (bool post : {false,true}) {
            const Pair& p = post ? row.passive : row.active;
            const std::string prefix = post ? "passive_" : "active_";
            audit[prefix+"open_shares"] += p.open.shares;
            audit[prefix+"close_shares"] += p.close.shares;
            audit[prefix+"carry_shares"] += p.pending();
            audit[prefix+"zero"] += !p.open.shares;
            audit[prefix+"partial"] += p.open.shares && p.open.shares < q.shares;
            audit[prefix+"multilevel"] += p.open.impact > 0 || p.close.impact > 0;
            audit[prefix+"open_cents"] += p.open.cash;
            audit[prefix+"matched_open_cents"] += p.matched_cash();
            audit[prefix+"both_cents"] += p.open.cash + p.close.cash;
            emit(os,p.open,q.side);
            emit(os,p.close,1-q.side);
        }
        os << ',' << opportunity(row.active,row.passive,q.side) << '\n';
    }
}

void run(const std::string& day, const std::string& market, const std::string& path) {
    validate_day(day);
    const bool sh = market == "XSHG";
    require(sh || market == "XSHE", "unknown market");
    std::vector<Stock> stocks;
    std::vector<Inputs> requests;
    std::string code;
    I d,slot,trigger,feature,l2;
    while (std::cin >> code) {
        require(bool(std::cin >> d >> slot >> trigger >> feature >> l2), "incomplete request");
        require(code.size() == 6 && code.find_first_not_of("0123456789") == std::string::npos,
                "bad code");
        auto board = code.substr(0,2);
        require(sh ? board == "60" || code.starts_with("688") : board == "00" || board == "30",
                "wrong exchange");
        check_clock(d,slot,trigger,feature,l2);
        if (stocks.empty() || stocks.back().code != code) {
            require(stocks.empty() || stocks.back().code < code, "unordered stocks");
            stocks.push_back({code,board,40000});
            requests.emplace_back();
        }
        require(requests.back().emplace(d,std::array<I,3>{trigger,feature,l2}).second, "duplicate event");
    }
    require(std::cin.eof() && !stocks.empty(), "empty input");
    std::ofstream os(path);
    os.exceptions(std::ios::badbit | std::ios::failbit);
    os << std::setprecision(16) << "code,decision_ns,trigger,side,source_received_ns,feature_available_ns,"
        "exit_ns,pre_event_ns,pre_ask_cents,pre_bid_cents";
    for (auto arm : {"active","passive"}) for (auto leg : {"open","close"})
        for (auto name : {"requested","arrival_ns","event_ns","received_ns","price_cents","ahead",
                          "shares","cash_cents","impact_cents","fee_micro","fill_ns","ack_ns","prints"})
            os << ',' << arm << '_' << leg << '_' << name;
    os << ",d04_matched_rmb\n";
    const doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json",2);
    Metrics snap, tick;
    auto started = Time::now();
    std::map<std::string,Counts> audit;
    double compute = 0;
    for (size_t base = 0; base < stocks.size();) {
        auto pool = Pool(stocks).subspan(base);
        const auto n = std::min(width(pool,"snapshot"),width(pool,"trade"));
        pool = pool.first(n);
        std::vector<std::vector<Snapshot>> books(n);
        std::vector<std::vector<Event>> trades(n);
        auto f = std::async(std::launch::async,[&] {
            load<Snapshot>(gateway,day,"snapshot",pool,books,snap,4,am_open_ns/sec,pm_auction_ns/sec);
        });
        load<Event>(gateway,day,"trade",pool,trades,tick,4,am_open_ns/sec,pm_auction_ns/sec);
        f.get();
        auto t = Time::now();
        for (size_t j = 0; j < n; ++j) {
            Tape tape(std::move(books[j]),std::move(trades[j]),sh);
            process(os,pool[j],requests[base+j],tape,audit[pool[j].group]);
        }
        compute += elapsed(t);
        base += n;
        if (base == n || base % 250 < n)
            std::cerr << day << ' ' << market << ' ' << base << '/' << stocks.size()
                      << " elapsed=" << elapsed(started) << '\n';
    }
    os.close();
    Json report = {{"date",day},{"market",market},{"boards",audit},
                   {"wall_s",elapsed(started)},{"compute_s",compute}};
    auto metrics = [](const Metrics& m) {
        return Json{{"queries",m.sql.query_count},{"bytes",m.sql.bytes_read},{"rows",m.retained},
                    {"parse_s",m.parse_s},{"splits",m.splits},{"max_bytes",m.sql.max_completed_query_bytes},
                    {"max_rows",m.sql.max_completed_query_rows},{"sql_wait_s",m.sql.sql_lock_wait_seconds}};
    };
    report["snapshot"] = metrics(snap);
    report["trade"] = metrics(tick);
    std::cout << report.dump() << '\n';
}
}

int main(int argc, char** argv) try {
    t0::require(argc == 4, "usage: replay DAY MARKET OUTPUT");
    execution::run(argv[1],argv[2],argv[3]);
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
