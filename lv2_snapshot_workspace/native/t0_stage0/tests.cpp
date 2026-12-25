#include "cutoff_l2.hpp"
#include "columns.hpp"
#include <cstdio>
#include <iostream>
#include <numeric>
#include <random>
#include <set>

extern "C" const char* doris_select(const char*,std::size_t,int*) noexcept;

namespace {
using namespace t0;
const std::string day = "2024-06-03";
const Stock stock{"600001","XSHG.main.other",100,99*scale,90*scale,false};

template<class F> void rejects(F f) {
    try { f(); } catch (const std::exception&) { return; }
    throw std::runtime_error("negative control incorrectly accepted");
}

void time_contract() {
    require(cutoffs.size()==90 && bin(start)==0 && bin(560*minute)==1 &&
        bin(565*minute)==2 && bin(570*minute)==3 && bin(t0::close)==89,"cutoff boundary");
    require(timestamp(day+" 09:15:00.001000",day) == start+ms,"fractional clock");
    require(timestamp("2024-06-02 23:59:59.999",day,true)==-ms,"prior day");
    rejects([]{validate_day("2024-02-30");});
    rejects([]{validate_day("2025-10-01");});
    rejects([]{timestamp("2024-06-04 09:15:00",day);});
    rejects([]{bin(t0::close+1);});
    Clock c;
    for (std::size_t i=0; i+1<limits.size(); ++i) c.sample(start,start+limits[i]);
    c.sample(start,start+3600*sec+1);
    c.sample(start,missing);
    c.sample(start,-ms);
    c.sample(start,start-ms);
    c.sample(start,86400*sec);
    require(c.rows==27 && c.r_null==1 && c.early==2 && c.other_day==2 && c.equal==1
            && c.causal==23 && std::all_of(c.latency.begin(),c.latency.end(),[](U n){return n==1;}),
            "clock histogram differs");
}

void book_contract() {
    Snapshot s;
    s.e = 570*minute;
    s.r = s.e + ms;
    s.official = true;
    s.cancel = {10*scale,30*scale};
    s.levels[0][0] = {101*scale,500*scale};
    s.levels[0][1] = {102*scale,10000*scale};
    s.levels[1][0] = {99*scale,500*scale};
    s.levels[1][1] = {98*scale,10000*scale};
    auto later = s;
    later.e += ms;
    later.r += ms;
    later.cancel = {12*scale,0};
    std::vector<Snapshot> rows{later,s};
    auto result = snapshots(stock,rows)[3];
    std::vector<SnapshotClock> sc;
    std::vector<SnapshotBook> sb;
    for (const auto& r : rows) {
        sc.push_back({r.e, r.r, r.cancel, r.turnover, r.volume, r.official});
        sb.push_back({r.e, r.total_qty, r.levels});
    }
    require(flatten(snapshots(stock,rows)) == flatten(snapshots_split(stock,sc,sb)),
            "split snapshot parity");
    const auto& buy = result.book.sides[0];
    require(result.clock.same_second==1 && result.clock.same_10ms==1 &&
            result.delta[0]==2*scale && result.reset[1]==1,"pulse or delta");
    require(buy.cost[0]==100*scale && result.book.half_spread==100*scale &&
            buy.cost[1]==U(std::llround((100000.L/(500+49500.L/102)/100-1)*10000*scale)) &&
            buy.count[4]==1 && std::is_sorted(buy.cost.begin(),buy.cost.end()) &&
            buy.matched_cost==buy.cost,"cash sweep");
    s.levels[0]={};
    rows={s};
    result=snapshots(stock,rows)[3];
    require(!result.book.valid && result.book.sides[0].locked==1 &&
            result.book.sides[0].insufficient[0]==1 && !result.book.sides[1].count[0],"lock");
    s.total_qty[0]=scale;
    rows={s};
    require(snapshots(stock,rows)[3].book.sides[0].unknown==1,"phantom lock");
    s.levels[0][0]={missing,missing};
    rows={s};
    require(snapshots(stock,rows)[3].book.sides[0].unknown==1,"null side");
    later.e = s.e;
    rows={s,later};
    require(snapshots(stock,rows)[3].book.ambiguous==1,"equal E conflict");
    std::mt19937 gen(41);
    for (int k=0; k<1000; ++k) {
        for (int j=0; j<10; ++j) for (int d=0; d<2; ++d)
            s.levels[d][j] = {(10000+(d?-1:1)*(j+1))*10000,(I(gen()%3000)+1)*scale};
        rows={s};
        const auto b = snapshots(stock,rows)[3].book;
        for (const auto& side : b.sides) {
            require(std::is_sorted(side.insufficient.begin(),side.insufficient.end()),"depth");
            U prev=0;
            for (std::size_t j=0; j<5; ++j) {
                require(side.count[j]+side.insufficient[j]==1,"coverage");
                if (side.count[j]) {
                    require(side.cost[j]>=prev && side.cost[j]>=b.half_spread,"monotonicity");
                    prev=side.cost[j];
                }
            }
        }
    }
}

void sse_contract() {
    const I t=570*minute;
    std::vector<Event> data;
    auto add = [&](I lag,Kind kind,I id,int side,I qty,I ask=0) {
        data.push_back({t+lag,t+lag,1,I(data.size()+1),qty,100*scale,id,ask,kind,side});
    };
    add(0,Kind::order,1,1,5000);
    add(ms,Kind::trade,2,0,300,1);
    add(ms,Kind::trade,2,0,100,1);
    add(ms,Kind::order,2,0,100);
    add(1001*ms,Kind::cancel,2,0,100);
    add(1001*ms,Kind::order,3,0,100);
    add(2000*ms,Kind::trade,4,0,100,1);
    add(2001*ms,Kind::order,5,0,100);
    add(2501*ms,Kind::order,6,0,100);
    data.push_back(data.back());
    std::reverse(data.begin(),data.end());
    auto stats=events(data)[3];
    const auto& b=stats.sides[0];
    require(b.submissions==5 && b.active_trades==3 && b.active_money==50000*scale &&
        b.observed_money==90000*scale && b.residual_money==40000*scale &&
        b.cancel_money==10000*scale && b.ages[2]==1 && b.opened[1]==1 &&
        b.live[0]==3 && b.live[1]==0 && stats.sides[1].live[3]==1 &&
        b.pairs_1s==1 && b.pairs_1500ms==2 && stats.duplicate==1 &&
        std::accumulate(stats.gaps.begin(),stats.gaps.end(),U{})==8, "SSE reconstruction");
    data.back().qty=101;
    rejects([&]{events(data);});
    data.clear();
    for (I dt : {0LL,100000000LL,1000000000LL,1500000000LL,3110000000LL,10000000000LL}) {
        add(0,Kind::order,10,0,1);
        add(dt,Kind::cancel,10,2,1);
        const auto a=events(data)[3].sides[0].ages;
        const std::array<I,6> bounds{0,100*ms,sec,1500*ms,3110*ms,10*sec};
        require(a[std::find(bounds.begin(),bounds.end(),dt)-bounds.begin()]==1,"age endpoints");
        data.clear();
    }
    // STAR Market 2% price-cage deferred order released into active sweep + passive residual fill.
    add(0,Kind::order,100,0,258);
    add(10*ms,Kind::order,101,1,200);
    add(20*ms,Kind::order,102,1,50);
    add(90*sec,Kind::trade,100,0,200,101);
    add(90*sec,Kind::trade,100,0,50,102);
    add(90*sec+ms,Kind::trade,100,1,8,103);
    const auto cage = events(data);
    require(cage[3].sides[0].submissions==1 && cage[4].sides[0].active_trades==2 &&
            cage[4].sides[0].ended[0]==1 && cage[4].sides[0].live[0]==0, "STAR price-cage conservation");
    data.clear();
}

struct SplitGateway {
    doris::Page read(const Json& spec,doris::QueryMetrics& m) const {
        ++m.query_count;
        if (m.query_count<=2) return {{},0,true};
        require(spec.at("codes").size()==1,"missing split");
        return {std::make_unique<char[]>(1),0,false};
    }
};

struct FixedPageGateway {
    std::string body;
    doris::Page read(const Json&,doris::QueryMetrics& m) const {
        ++m.query_count;
        auto buf = std::make_unique<char[]>(body.size()+1);
        std::copy(body.begin(),body.end(),buf.get());
        buf[body.size()] = '\0';
        return {std::move(buf),body.size(),false};
    }
};

void reader_contract() {
    require(max_stock_rows_limit >= 32'000'000 && sizeof(Event) == 72, "row limit or Event size contract");
    std::array<Stock,2> pool{stock,stock};
    pool[1].code="605999";
    const auto query=spec(day,"snapshot",pool,start/sec,t0::close/sec+1);
    require(query["columns"].size()==50 && width(pool,"snapshot")==2,"projection or sparse pool");
    const auto input=query.dump();
    int rc=1;
    const std::string sql=doris_select(input.data(),input.size(),&rc);
    require(!rc && sql.find("source_event_time")!=sql.npos && sql.find("15:00:01")!=sql.npos
        && sql.find("ORDER BY")==sql.npos && sql.find(" IN ")==sql.npos,"SQL shape");
    const auto book_q=spec(day,"snapshot_book",pool,start/sec,t0::close/sec+1).dump();
    int rc_book=1;
    const std::string sql_book=doris_select(book_q.data(),book_q.size(),&rc_book);
    require(!rc_book && sql_book.size() < 16384 && sql_book.find("09:19:45")!=sql_book.npos
        && sql_book.find("15:00:01")!=sql_book.npos,"90-window book SQL contract");
    Metrics m;
    Buffers<Snapshot> slots(2);
    load<Snapshot>(SplitGateway{},day,"snapshot",pool,slots,m,2);
    require(m.splits==2 && m.sql.query_count==5,"gateway bisection");
    std::string line=stock.code+"\t"+day+" 15:00:00\tNULL\t0\t0\t0\t0\t0\t0\tOFFICIAL_MDDATE_MDTIME";
    for (int i=0; i<40; ++i) line+="\t0.000000";
    line+="\n";
    auto data=parse<Snapshot>(line+stock.code+"\t"+day+" 15:00:00.001\n",day,"snapshot",pool);
    require(data[0].size()==1 && data[0][0].r==missing && data[1].empty(),"t0::close bound");
    const auto sample=stock.code+"\t"+day+" 09:15:00\t\\N\t1\t2\t100\tB\t7\t10.01\n";
    auto adds=parse<Event>(sample,day,"order",pool);
    require(adds[0].size()==1 && adds[0][0].price==10010000,"order decode");
    rejects([&]{parse<Event>(sample.substr(0,sample.size()-1),day,"order",pool);});
    Buffers<Event> bounded(2);
    Metrics bm;
    load<Event>(FixedPageGateway{sample+sample},day,"order",pool,bounded,bm,1,start/sec,t0::close/sec+1,2);
    require(bounded[0].size()==2 && bm.max_stock_rows==2,"exact row limit allowed");
    bool caught=false;
    try {
        load<Event>(FixedPageGateway{sample},day,"order",pool,bounded,bm,1,start/sec,t0::close/sec+1,2);
    } catch (const std::runtime_error& err) {
        caught=true;
        const std::string msg=err.what();
        require(msg.find("date=2024-06-03")!=std::string::npos &&
                msg.find("table=order")!=std::string::npos &&
                msg.find("current_rows=2")!=std::string::npos &&
                msg.find("add_rows=1")!=std::string::npos &&
                msg.find("limit=2")!=std::string::npos &&
                msg.find(stock.code)==std::string::npos &&
                msg.find(pool[1].code)==std::string::npos,
                "admission diagnostic leaked code or missed fields");
    }
    require(caught && bounded[0].size()==2,"row limit fail-closed");
    const auto schema=names<EventStats>();
    require(std::set<std::string>(schema.begin(),schema.end()).size()==schema.size(),"schema");
    require(flatten(events(adds[0])).size()==schema.size()*intervals,"shape");
}

void panel_contract() {
    // 1. Single-pass sequential snapshot_panel SQL & width contract (09:15:00..14:57:00, zero OR/IN/ORDER BY)
    std::array<Stock, 2> pool{
        Stock{"000001", "XSHE.main", 1000, 11 * scale, 9 * scale, false},
        Stock{"301001", "XSHE.chinext", 200, 120 * scale, 80 * scale, false},
    };
    require(encode_market_board("600001") == 0 && encode_market_board("688001") == 1 &&
            encode_market_board("000001") == 2 && encode_market_board("300750") == 3 &&
            encode_market_board("301001") == 3, "dual-market board encoding including 301xxx");
    rejects([] { (void)encode_market_board("159915"); });
    rejects([] { (void)encode_market_board("510300"); });
    rejects([] { (void)encode_market_board("200001"); });

    const auto p_spec = spec(day, "snapshot_panel", pool,
                             static_cast<int>(panel_fetch_start / sec),
                             static_cast<int>(pm_auction_ns / sec));
    require(p_spec["columns"].size() == 49, "snapshot_panel v2 column count (dead cancel_* dropped)");
    const auto p_json = p_spec.dump();
    int rc = 1;
    const std::string p_sql = doris_select(p_json.data(), p_json.size(), &rc);
    require(!rc && p_sql.find("FROM snapshot") != std::string::npos &&
            p_sql.find("09:15:00") != std::string::npos &&
            p_sql.find("14:57:00") != std::string::npos &&
            p_sql.find("ORDER BY") == std::string::npos &&
            p_sql.find(" IN ") == std::string::npos &&
            p_sql.find(" OR ") == std::string::npos, "single-pass snapshot_panel v2 SQL contract");

    // Verify etf_snapshot SQL contract (A4: dedicated reference-only query on l2.etf_snapshot)
    std::array<Stock, 2> etf_pool{
        Stock{"159915", "XSHE.ref_etf", 1000, missing, missing, false},
        Stock{"159919", "XSHE.ref_etf", 1000, missing, missing, false},
    };
    const auto etf_spec = spec(day, "etf_snapshot", etf_pool,
                               static_cast<int>(auc_seg2_end_ns / sec),
                               static_cast<int>(pm_auction_ns / sec)).dump();
    int rc_etf = 1;
    const std::string etf_sql = doris_select(etf_spec.data(), etf_spec.size(), &rc_etf);
    require(!rc_etf && etf_sql.find("FROM etf_snapshot") != std::string::npos &&
            etf_sql.find("159915") != std::string::npos &&
            etf_sql.find("ORDER BY") == std::string::npos &&
            etf_sql.find(" OR ") == std::string::npos, "etf_snapshot SQL contract");

    // Verify snapshot_panel width budget (calibrated to real Doris decimal(30,6) wire width, <= 64 MiB/page)
    std::vector<Stock> dense_pool;
    for (int i = 0; i < 80; ++i) {
        char buf[8];
        std::snprintf(buf, sizeof(buf), "00%04d", i);
        dense_pool.push_back(Stock{buf, "XSHE.main", 5000, 11 * scale, 9 * scale, false});
    }
    const auto w_panel = width(dense_pool, "snapshot_panel");
    require(w_panel >= 16 && w_panel <= 32, "snapshot_panel width batch sizing");

    // 2. Exit clock transition contract across 6 horizons (+3m, +5m, +15m, +30m, +60m, session_end)
    require(n_decision_cutoffs == 18 && n_exit_horizons == 6 && pm_wake_max_ns <= 895 * minute,
            "v2 cutoff/horizon/pm_wake constants");
    require(n_decision_cutoffs_v5 == 19 && decision_cutoffs_v5[opening_anchor_slot_v5_id] == open5m_timely_cutoff_ns,
            "v5 19-slot grid places 09:35:05 at slot 2");
    for (std::size_t k = 1; k < n_decision_cutoffs_v5; ++k) {
        require(decision_cutoffs_v5[k - 1] < decision_cutoffs_v5[k], "v5 decision cutoffs strictly monotonic");
    }
    require(nearest_diurnal_slot_v5(open5m_timely_cutoff_ns) == opening_anchor_slot_v5_id,
            "v5 diurnal slot maps 09:35:05 to opening anchor slot 2");
    require(nearest_diurnal_slot_v5(open5m_timely_cutoff_ns - sec) == 1,
            "v5 diurnal slot maps 09:35:04 to locked 09:35:00 slot 1");
    require(exit_decision_ns(571 * minute, 0) == 574 * minute, "09:31 +3m");
    require(exit_decision_ns(571 * minute, 1) == 576 * minute, "09:31 +5m");
    require(exit_decision_ns(571 * minute, 2) == 586 * minute, "09:31 +15m");
    require(exit_decision_ns(635 * minute, 4) == 785 * minute, "10:35 +60m crosses lunch to 13:05");
    require(exit_decision_ns(680 * minute, 2) == 785 * minute, "11:20 +15m crosses lunch to 13:05");
    require(exit_decision_ns(674 * minute + 30 * sec, 2) == 689 * minute, "11:14:30 +15m clamps to 11:29");
    require(exit_decision_ns(890 * minute, 0) == 893 * minute, "14:50 +3m == 14:53");
    require(exit_decision_ns(890 * minute, 1) == 895 * minute, "14:50 +5m == 14:55");
    require(exit_decision_ns(890 * minute, 2) == 896 * minute, "14:50 +15m clamps to 14:56");
    require(exit_decision_ns(575 * minute, 5) == 689 * minute, "AM session_end == 11:29");
    require(exit_decision_ns(785 * minute, 5) == 896 * minute, "PM session_end == 14:56");
    for (I t_sample : {571 * minute, 575 * minute, 680 * minute, 685 * minute,
                       785 * minute, 875 * minute, 885 * minute, 890 * minute, pm_wake_max_ns}) {
        for (std::size_t h = 0; h < n_exit_horizons; ++h) {
            if (t_sample < pm_wake_max_ns) {
                require(t_sample + 60 * sec < exit_decision_ns(t_sample, h), "five-timestamp strict inequality");
            } else {
                require(t_sample + 60 * sec == exit_decision_ns(t_sample, h), "14:55:00 non-overlapping 14:56:00 boundary");
            }
        }
    }

    // 2b. Causal backward diurnal slot assignment across 18 cutoffs (incl. 14:45 -> 16, 14:50 -> 17)
    require(nearest_diurnal_slot((9 * 60 + 30) * minute) == 0, "09:30 clamps to slot 0");
    require(nearest_diurnal_slot((9 * 60 + 34) * minute + 59 * sec) == 0, "09:34:59 maps to 09:31");
    require(nearest_diurnal_slot((9 * 60 + 35) * minute) == 1, "09:35 exact maps to slot 1");
    require(nearest_diurnal_slot((14 * 60 + 44) * minute + 59 * sec) == 15, "14:44:59 maps to 14:35");
    require(nearest_diurnal_slot((14 * 60 + 45) * minute) == 16, "14:45 exact maps to slot 16");
    require(nearest_diurnal_slot((14 * 60 + 50) * minute) == 17, "14:50 exact maps to slot 17");
    require(nearest_diurnal_slot((14 * 60 + 54) * minute) == 17, "14:54 maps to 14:50");

    // 3. R-clock causality, 09:15-09:25 virtual auction isolation, 159xxx ETF causal lead-lag,
    //    dual-clock causal_next_snap_taker sweep, 14:57:00 closing auction wall, wakeup & future truncation.
    auto make_snap = [](I e, I r, double bid1, double ask1, double step_bp, double level_qty,
                        double turnover_rmb, double vol_sh) {
        PanelSnapshot s{};
        s.e = e;
        s.r = r;
        s.open = 100 * scale;
        s.last = static_cast<I>(std::llround(0.5 * (bid1 + ask1) * scale));
        s.total_qty = {static_cast<I>(std::llround(level_qty * 20.0 * scale)),
                       static_cast<I>(std::llround(level_qty * 30.0 * scale))};
        s.turnover = static_cast<I>(std::llround(turnover_rmb * scale));
        s.volume = static_cast<I>(std::llround(vol_sh * scale));
        for (int k = 0; k < 10; ++k) {
            const double mult_a = 1.0 + (k * step_bp) * 1e-4;
            const double mult_b = 1.0 - (k * step_bp) * 1e-4;
            s.levels[0][k] = {static_cast<I>(std::llround(ask1 * mult_a * scale)),
                              static_cast<I>(std::llround(level_qty * scale))};
            s.levels[1][k] = {static_cast<I>(std::llround(bid1 * mult_b * scale)),
                              static_cast<I>(std::llround(level_qty * 1.5 * scale))};
        }
        return s;
    };

    auto make_virtual_auc = [](I e, I r, double iev_px, double matched_qty, double unm_bid, double unm_ask) {
        PanelSnapshot s{};
        s.e = e;
        s.r = r;
        s.levels[0][0] = {static_cast<I>(std::llround(iev_px * scale)),
                          static_cast<I>(std::llround(matched_qty * scale))};
        s.levels[1][0] = {static_cast<I>(std::llround(iev_px * scale)),
                          static_cast<I>(std::llround(matched_qty * scale))};
        s.levels[0][1] = {0, static_cast<I>(std::llround(unm_ask * scale))};
        s.levels[1][1] = {0, static_cast<I>(std::llround(unm_bid * scale))};
        return s;
    };

    // Build causal 159xxx reference ETF context (strictly is_reference_etf=true)
    std::vector<EtfSnapshot> etf_raw{
        {573 * minute + 55 * sec, 573 * minute + 55 * sec + 10 * ms, 1000500, 999500, 1000 * scale, 1000 * scale},
        {574 * minute + 40 * sec, 574 * minute + 40 * sec + 10 * ms, 1001500, 1000500, 1000 * scale, 1000 * scale},
        {574 * minute + 55 * sec, 574 * minute + 55 * sec + 10 * ms, 1003500, 1002500, 1000 * scale, 1000 * scale},
        // Future ETF shock after 09:35:00 (must NOT affect 09:35:00 ETF lead-lag!)
        {575 * minute + 1 * sec, 575 * minute + 1 * sec + 10 * ms, 1100500, 1099500, 1000 * scale, 1000 * scale},
    };
    EtfRefContext etf_ctx;
    auto etf_s = build_etf_ref_series("159915", etf_raw);
    etf_ctx.broad_chinext.push_back(etf_s);
    etf_ctx.by_code.emplace("159915", etf_s);

    const Stock chi_stock{"300750", "XSHE.chinext", 500, 120 * scale, 80 * scale, false};
    std::vector<PanelSnapshot> stream;
    // 09:15-09:25 virtual opening call auction frames (strictly isolated from continuous L2)
    stream.push_back(make_virtual_auc(555 * minute + 3 * sec, 555 * minute + 3 * sec + 20 * ms, 100.0, 5000, 1000, 0));
    stream.push_back(make_virtual_auc(559 * minute + 57 * sec, 559 * minute + 57 * sec + 20 * ms, 101.0, 6000, 1500, 0));
    stream.push_back(make_virtual_auc(564 * minute + 57 * sec, 564 * minute + 57 * sec + 20 * ms, 100.5, 7000, 2000, 1000));

    double cum_turn = 100'000.0, cum_vol = 1'000.0;
    for (I t = 570 * minute; t <= 575 * minute; t += 3 * sec) {
        cum_turn += 5'000.0;
        cum_vol += 50.0;
        stream.push_back(make_snap(t, t + 20 * ms, 99.95, 100.05, 5.0, 1000.0, cum_turn, cum_vol));
    }
    // R=NULL snapshot right before 09:35:00 with absurd quotes (must be discarded)
    stream.push_back(make_snap(574 * minute + 59 * sec, missing, 50.0, 150.0, 50.0, 10.0, cum_turn, cum_vol));
    // A7 TRAP: Delayed old-book snapshot with e=09:34:59.500 <= 09:35:00, r=09:35:00.500 > 09:35:00.
    // Must be excluded BOTH from pre-09:35 features AND from post-09:35 causal_next_snap_taker!
    stream.push_back(make_snap(574 * minute + 59 * sec + 500 * ms, 575 * minute + 500 * ms,
                               95.0, 105.0, 80.0, 50.0, cum_turn + 1'000.0, cum_vol + 10.0));
    // True first post-09:35 next_snap strictly satisfying e > 09:35:00 && r > 09:35:00:
    // Ask1 = 100.00 (500 sh = 50,000 RMB), Ask2 = 101.00 (1000 sh = 101,000 RMB) -> 100,000 RMB buy sweep!
    // Buy shares = 500 + 50000/101 = 995.049505 -> VWAP = 100.497512 -> extra_bp = +49.7512 bp!
    {
        auto nx = make_snap(575 * minute + 3 * sec, 575 * minute + 3 * sec + 30 * ms,
                            99.90, 100.00, 100.0, 1000.0, cum_turn + 20'000.0, cum_vol + 200.0);
        nx.levels[0][0] = {100 * scale, 500 * scale};
        nx.levels[0][1] = {101 * scale, 1000 * scale};
        stream.push_back(nx);
    }
    const double turn_at_0935_e = cum_turn;
    const double vol_at_0935_e = cum_vol;
    stream.push_back(make_snap(575 * minute + 30 * sec, 575 * minute + 30 * sec + 10 * ms,
                               101.20, 101.30, 5.0, 1000.0, turn_at_0935_e + 202'500.0, vol_at_0935_e + 2'000.0));
    cum_turn = turn_at_0935_e + 902'500.0;
    cum_vol = vol_at_0935_e + 7'000.0;
    stream.push_back(make_snap(576 * minute + ms, 576 * minute + 10 * ms,
                               140.0, 140.10, 5.0, 1000.0, cum_turn, cum_vol));
    stream.push_back(make_snap(577 * minute + 9 * sec, 577 * minute + 9 * sec + 20 * ms,
                               101.0, 101.10, 5.0, 1000.0, cum_turn + 10'000.0, cum_vol + 100.0));
    const I t_wake_expected = 577 * minute + 12 * sec + 50 * ms;
    stream.push_back(make_snap(577 * minute + 12 * sec, t_wake_expected,
                               101.15, 101.25, 5.0, 1000.0, cum_turn + 650'000.0, cum_vol + 6'400.0));

    // A8 TRAP: Add continuous 14:56:57 frame AND closing call auction 14:57:00.000 virtual zero-spread frame!
    stream.push_back(make_snap(896 * minute, 896 * minute + 10 * ms,
                               102.00, 102.10, 5.0, 1000.0, cum_turn + 700'000.0, cum_vol + 6'900.0));
    stream.push_back(make_snap(896 * minute + 57 * sec, 896 * minute + 57 * sec + 10 * ms,
                               102.10, 102.20, 5.0, 1000.0, cum_turn + 802'150.0, cum_vol + 7'900.0));
    {
        auto closing_auc = make_virtual_auc(pm_auction_ns, pm_auction_ns + 10 * ms, 119.0, 50000, 0, 0);
        closing_auc.turnover = static_cast<I>(std::llround((cum_turn + 9'999'999.0) * scale));
        closing_auc.volume = static_cast<I>(std::llround((cum_vol + 99'999.0) * scale));
        stream.push_back(closing_auc);
    }

    std::vector<PanelRow> full_rows;
    PanelDiag diag_full{};
    extract_stock_panel(chi_stock, 7, false, stream, full_rows, diag_full, &etf_ctx, "159915");
    require(diag_full.r_null_dropped == 1 && diag_full.stale_oop_dropped >= 1, "R=null and out-of-order dropped");
    require(diag_full.grid_rows == 18 && diag_full.wakeup_rows == 1 &&
            diag_full.wakeup_turnover == 1 && diag_full.wakeup_cancel == 0,
            "18 grid rows + 1 turnover wakeup + wakeup_cancel permanently disabled");
    require(diag_full.closing_auction_frames_excluded == 1, "14:57:00.000 closing auction frame hard excluded");
    require(diag_full.max_cont_exec_e_ns < pm_auction_ns && diag_full.max_next_snap_e_ns < pm_auction_ns,
            "A8 continuous exec and next_snap strictly < 14:57:00.000");
    require(diag_full.auc_virtual_frames_used == 3, "3 opening auction virtual frames parsed");
    require(diag_full.next_snap_e_le_tdec_skipped >= 1, "A7 delayed e<=t_dec<r packet explicitly skipped");
    require(diag_full.next_snap_min_e_minus_tdec_ns > 0 && diag_full.next_snap_min_r_minus_tdec_ns > 0,
            "A7 strict e_next > t_dec && r_next > t_dec invariant");

    // Verify 09:35 row (slot 1)
    auto it_0935 = std::find_if(full_rows.begin(), full_rows.end(),
                                [](const PanelRow& r) { return r.trigger_kind == trig_grid && r.slot_id == 1; });
    require(it_0935 != full_rows.end(), "found 09:35 row");
    require(it_0935->max_feature_available_at_ns == 574 * minute + 57 * sec + 20 * ms,
            "09:35 strictly excluded R=09:35:00.020 and delayed R=09:35:00.500");
    require(std::abs(it_0935->pre_bid1 - 99.95f) < 1e-4f && std::abs(it_0935->pre_ask1 - 100.05f) < 1e-4f,
            "09:35 pre quotes ignored R=null and delayed packets");
    // Auction features: seg1 = (101/100 - 1)*1e4 = +100 bp; seg2 = (100.5/101 - 1)*1e4 = -49.505 bp
    require(std::abs(it_0935->auc_0915_0920_virtual_drift_bp - 100.0f) < 1e-2f, "auction seg1 drift exact");
    require(std::abs(it_0935->auc_0920_0925_irrevocable_drift_bp - (-49.50495f)) < 1e-2f, "auction seg2 drift exact");
    require(std::abs(it_0935->auc_two_seg_divergence_bp - (-149.50495f)) < 2e-2f, "auction divergence exact");
    require(std::abs(it_0935->auc_0925_unmatched_imbalance_ratio - 0.09999f) < 1e-3f, "auction unmatched imb exact");
    // ETF causal lead-lag at 09:35:00: 15s = (1.003/1.001 - 1)*1e4 = +19.98 bp, 60s = (1.003/1.000 - 1)*1e4 = +30.0 bp
    require(std::abs(it_0935->etf_159_broad_rclock_lead_15s_bp - 19.98002f) < 5e-2f, "ETF 15s causal lead exact");
    require(std::abs(it_0935->etf_159_broad_rclock_lead_60s_bp - 30.0f) < 5e-2f, "ETF 60s causal lead exact");
    require(std::abs(it_0935->etf_159_sector_rclock_lead_60s_bp - 30.0f) < 5e-2f, "sector ETF 60s causal lead exact");
    // Dual-clock causal_next_snap_taker at 09:35:00: skipped e=09:34:59.500 (ask1=105), hit e=09:35:03 (ask1=100.00)!
    require(it_0935->entry_next_snap_avail_ns == 575 * minute + 3 * sec + 30 * ms, "next_snap avail_ns exact");
    require(std::abs(it_0935->entry_next_snap_ask1 - 100.0f) < 1e-4f &&
            std::abs(it_0935->entry_next_snap_bid1 - 99.90f) < 1e-4f, "next_snap L1 exact (delayed packet skipped)");
    require((it_0935->state_flags & (flag_entry_next_buy_locked | flag_entry_next_sell_locked)) == 0,
            "next_snap 100k RMB sweep unlocked on both sides");
    require(std::abs(it_0935->entry_buy_sweep_extra_bp - 49.75124f) < 0.05f, "next_snap 100k RMB buy sweep extra_bp exact");

    // Verify 14:56 exit window excluded the 14:57:00.000 closing auction frame (VWAP = 102.15, NOT 119!)
    auto it_1450 = std::find_if(full_rows.begin(), full_rows.end(),
                                [](const PanelRow& r) { return r.trigger_kind == trig_grid && r.slot_id == 17; });
    require(it_1450 != full_rows.end(), "found 14:50 row (slot 17)");
    require(std::abs(it_1450->exit_vwap_1m[5] - 102.15f) < 0.05f,
            "14:56 session_end 1m VWAP strictly excluded 14:57:00.000 closing auction frame");

    // 4a. Thin valid book (0 < d10 < 100,000 RMB) MUST remain unlocked with exact partial-depth VWAP extra_bp > 0.
    {
        const Stock thin_s{"000002", "XSHE.main", 1000, 110 * scale, 90 * scale, false};
        // 10 shares per level at 10.00..10.09 (step=10bp) -> ~1,004.5 RMB << 100,000 RMB on a valid ladder.
        auto thin_pre = make_snap(575 * minute, 575 * minute, 9.99, 10.00, 10.0, 10.0, 1e5, 1e4);
        auto thin_nx = make_snap(575 * minute + 3 * sec, 575 * minute + 3 * sec + 10 * ms,
                                 9.99, 10.00, 10.0, 10.0, 1.1e5, 1.1e4);
        std::vector<PanelRow> r_thin;
        PanelDiag d_thin{};
        extract_stock_panel(thin_s, 0, false, {thin_pre, thin_nx}, r_thin, d_thin);
        require((r_thin[1].state_flags & (flag_entry_next_buy_locked | flag_entry_next_sell_locked)) == 0,
                "R1-CPP-1 valid thin book (<100k RMB) must NOT be physically locked");
        require(r_thin[1].entry_buy_sweep_extra_bp > 40.0f && r_thin[1].entry_sell_sweep_extra_bp > 40.0f,
                "R1-CPP-1 valid thin book must compute exact partial VWAP extra_bp > 0 (never 0.0f)");
        require(d_thin.thin_book_unlocked_buy_entries == 1 && d_thin.thin_book_unlocked_sell_entries == 1 &&
                d_thin.thin_book_unlocked_nonzero_extra_bp == 2,
                "R1-CPP-1 thin book diagnostics recorded");
    }

    // 4b. True physical empty sides lock next_snap AND verify uint32_t exit_lock_flags bits 14..27 cleanly.
    {
        const Stock lim_s{"000002", "XSHE.main", 1000, 110 * scale, 90 * scale, false};
        PanelSnapshot empty_nx{};
        empty_nx.e = 575 * minute + 3 * sec;
        empty_nx.r = 575 * minute + 3 * sec + 10 * ms;
        empty_nx.open = 100 * scale;
        empty_nx.last = 100 * scale;
        empty_nx.turnover = static_cast<I>(1.1e5 * scale);
        empty_nx.volume = static_cast<I>(1.1e3 * scale);
        std::vector<PanelRow> r_lock;
        PanelDiag d_lock{};
        extract_stock_panel(lim_s, 0, false, {empty_nx}, r_lock, d_lock);
        require((r_lock[1].state_flags & flag_entry_next_buy_locked) != 0 &&
                (r_lock[1].state_flags & flag_entry_next_sell_locked) != 0,
                "physically empty ask/bid side must lock next_snap");
        for (std::size_t h = 0; h < n_exit_horizons; ++h) {
            require((r_lock[1].exit_lock_flags & exit_next_buy_bit(h)) != 0 &&
                    (r_lock[1].exit_lock_flags & exit_next_sell_bit(h)) != 0,
                    "A9 uint32_t exit_lock_flags bit set cleanly for all 6 horizons");
        }
        require((r_lock[1].exit_lock_flags & close_1456_next_buy_bit) != 0 &&
                (r_lock[1].exit_lock_flags & close_1456_next_sell_bit) != 0,
                "A9 uint32_t close_1456 next_snap lock bits set cleanly (bits 26..27)");
    }

    // 4c. Quiet continuous-auction stock (20s with no new snapshot) MUST stay unlocked via LOCF resting book;
    //     only truly empty bid side (limit-down) sets sell_locked.
    {
        const Stock star_s{"688001", "XSHG.star", 1000, 120 * scale, 80 * scale, false};
        auto resting = make_snap(635 * minute - 2 * sec, 635 * minute - 2 * sec + 20 * ms,
                                 99.90, 100.00, 1000.0, 1000.0, 2e5, 2e4);
        auto later_20s = make_snap(635 * minute + 20 * sec, 635 * minute + 20 * sec + 20 * ms,
                                   99.95, 100.05, 1000.0, 1000.0, 2.2e5, 2.2e4);
        std::vector<PanelRow> r_quiet;
        PanelDiag d_quiet{};
        extract_stock_panel(star_s, 0, false, {resting, later_20s}, r_quiet, d_quiet);
        const auto it_1035 = std::find_if(r_quiet.begin(), r_quiet.end(), [](const PanelRow& r) {
            return r.trigger_kind == trig_grid && r.decision_at_ns == 635 * minute;
        });
        require(it_1035 != r_quiet.end(), "10:35 grid row exists for quiet STAR test");
        require((it_1035->state_flags & (flag_entry_next_buy_locked | flag_entry_next_sell_locked)) == 0,
                "20s quiet resting book must NOT be flagged as limit-locked");
        require(std::abs(it_1035->entry_next_snap_bid1 - 99.90f) < 1e-4f &&
                std::abs(it_1035->entry_next_snap_ask1 - 100.00f) < 1e-4f,
                "20s quiet resting book falls back to causal LOCF L1 prices");

        // Limit-down empty bid side with resting ask only -> sell_locked MUST be true, buy_locked false.
        PanelSnapshot ld_snap{};
        ld_snap.e = 635 * minute - 2 * sec;
        ld_snap.r = 635 * minute - 2 * sec + 20 * ms;
        ld_snap.open = 90 * scale;
        ld_snap.last = 80 * scale;
        ld_snap.turnover = static_cast<I>(2e5 * scale);
        ld_snap.volume = static_cast<I>(2.5e3 * scale);
        ld_snap.levels[0][0] = Level{80 * scale, 5000 * scale};
        ld_snap.total_qty[0] = 5000 * scale;
        std::vector<PanelRow> r_ld;
        PanelDiag d_ld{};
        extract_stock_panel(star_s, 0, false, {ld_snap}, r_ld, d_ld);
        const auto it_ld_1035 = std::find_if(r_ld.begin(), r_ld.end(), [](const PanelRow& r) {
            return r.trigger_kind == trig_grid && r.decision_at_ns == 635 * minute;
        });
        require(it_ld_1035 != r_ld.end(), "10:35 grid row exists for limit-down test");
        require((it_ld_1035->state_flags & flag_entry_next_sell_locked) != 0 &&
                (it_ld_1035->state_flags & flag_entry_next_buy_locked) == 0,
                "limit-down empty bid side locks sell while ask side remains unlocked");
    }

    // 5. Real L10 imbalance wakeup when L1 is flat (0.0) & max_wakeups=12 / 180s cooldown
    std::vector<PanelSnapshot> l10_stream;
    double lt = 100'000.0, lv = 1'000.0;
    for (I t = 570 * minute; t <= 576 * minute; t += 3 * sec) {
        lt += 1'000.0;
        lv += 10.0;
        auto s = make_snap(t, t + 10 * ms, 99.95, 100.05, 5.0, 1000.0, lt, lv);
        for (int k = 0; k < 10; ++k) {
            s.levels[0][k].qty = 1000 * scale;
            s.levels[1][k].qty = 1000 * scale;
        }
        s.total_qty = {10000 * scale, 10000 * scale};
        l10_stream.push_back(s);
    }
    {
        I t = 576 * minute + 3 * sec;
        auto s = make_snap(t, t + 10 * ms, 99.95, 100.05, 5.0, 1000.0, lt + 1'000.0, lv + 10.0);
        s.levels[0][0].qty = 1000 * scale;
        s.levels[1][0].qty = 1000 * scale;
        for (int k = 1; k < 10; ++k) {
            s.levels[0][k].qty = 50 * scale;
            s.levels[1][k].qty = 5000 * scale;
        }
        s.total_qty = {1450 * scale, 46000 * scale};
        l10_stream.push_back(s);
    }
    std::vector<PanelRow> l10_rows;
    PanelDiag l10_diag{};
    extract_stock_panel(chi_stock, 2, false, l10_stream, l10_rows, l10_diag);
    require(l10_diag.wakeup_l10_imb == 1 && l10_diag.wakeup_rows == 1,
            "real L10 imbalance wakeup must fire even when L1 is flat");

    // 6. Future truncation bit-identity across all 27 causal features (20 base + 4 auction + 3 ETF)
    std::vector<PanelSnapshot> trunc_stream;
    for (const auto& s : stream) {
        if (s.r != missing && std::max(s.e, s.r) <= 575 * minute) trunc_stream.push_back(s);
    }
    std::vector<EtfSnapshot> trunc_etf;
    for (const auto& e : etf_raw) {
        if (std::max(e.e, e.r) <= 575 * minute) trunc_etf.push_back(e);
    }
    EtfRefContext trunc_etf_ctx;
    auto trunc_etf_s = build_etf_ref_series("159915", trunc_etf);
    trunc_etf_ctx.broad_chinext.push_back(trunc_etf_s);
    trunc_etf_ctx.by_code.emplace("159915", trunc_etf_s);

    std::vector<PanelRow> trunc_rows;
    PanelDiag diag_trunc{};
    extract_stock_panel(chi_stock, 7, false, trunc_stream, trunc_rows, diag_trunc, &trunc_etf_ctx, "159915");
    auto it_0935_tr = std::find_if(trunc_rows.begin(), trunc_rows.end(),
                                   [](const PanelRow& r) { return r.trigger_kind == trig_grid && r.slot_id == 1; });
    require(it_0935_tr != trunc_rows.end(), "truncated 09:35 row present");
    require(it_0935_tr->max_feature_available_at_ns == it_0935->max_feature_available_at_ns &&
            it_0935_tr->pre_bid1 == it_0935->pre_bid1 &&
            it_0935_tr->pre_ask1 == it_0935->pre_ask1 &&
            std::memcmp(&it_0935_tr->snap_l1_imb, &it_0935->snap_l1_imb, 27 * sizeof(float)) == 0,
            "future truncation bit-identity on all 27 causal features (base + auction + ETF)");
}

void cutoff_l2_contract() {
    // 1. Verify Phase 2 SQL uses CASE filter with ZERO OR clauses, single outer range, zero ORDER BY/IN
    std::array<Stock, 2> pool{
        Stock{"000001", "XSHE.main", 1000, 11 * scale, 9 * scale, false},
        Stock{"300750", "XSHE.chinext", 2000, 220 * scale, 180 * scale, false},
    };
    const auto q_ord = spec(day, "cutoff_order", pool,
                            static_cast<int>(decision_cutoffs.front() / sec) - 75,
                            static_cast<int>(decision_cutoffs.back() / sec)).dump();
    int rc = 1;
    const std::string sql_ord = doris_select(q_ord.data(), q_ord.size(), &rc);
    require(!rc && sql_ord.find("FROM `order`") != std::string::npos &&
            sql_ord.find("ord_type") != std::string::npos &&
            sql_ord.find("CASE WHEN") != std::string::npos &&
            sql_ord.find("09:29:45") != std::string::npos &&
            sql_ord.find("14:50:00") != std::string::npos &&
            sql_ord.find(" OR ") == std::string::npos &&
            sql_ord.find("ORDER BY") == std::string::npos &&
            sql_ord.find(" IN ") == std::string::npos,
            "Phase 2 cutoff_order SQL uses CASE filter with ZERO OR clauses");

    // 2. Test (channel_no, order_id) isolation, ord_type!='L'/price<=0 & FAK stripping,
    //    [cutoff-75s, cutoff) >10s cancel closure, late received_time dropping, & future truncation!
    const Stock sz{"000001", "XSHE.main", 1000, 11 * scale, 9 * scale, false};
    const I t_cut = decision_cutoffs[1]; // 09:35:00
    std::vector<CutoffL2Event> orders, trades, cancels;

    // Order A (channel 1011, id 100): pure limit BUY placed at t_cut - 72s (inside [c-75s, c-60s) left-extension!),
    // canceled at t_cut - 59s -> exact age = 13s (>= 10s)!
    orders.push_back(CutoffL2Event{t_cut - 72 * sec, t_cut - 72 * sec + 5 * ms, 1011, 100, 0, 10 * scale, 5000, Kind::order, 0, 'L'});
    cancels.push_back(CutoffL2Event{t_cut - 59 * sec, t_cut - 59 * sec + 5 * ms, 1011, 100, 0, missing, 5000, Kind::cancel, 0, 'L'});

    // Order B (channel 1012, SAME id 100!): pure limit BUY placed at t_cut - 30s, canceled 200ms later (NO trade -> pure <1s spoof!)
    orders.push_back(CutoffL2Event{t_cut - 30 * sec, t_cut - 30 * sec + 5 * ms, 1012, 100, 0, 10 * scale, 8000, Kind::order, 0, 'L'});
    cancels.push_back(CutoffL2Event{t_cut - 30 * sec + 200 * ms, t_cut - 30 * sec + 210 * ms, 1012, 100, 0, missing, 8000, Kind::cancel, 0, 'L'});

    // Order C (channel 1011, id 200): MARKET order (ord_type='M', price=0) canceled in 5ms -> MUST BE STRIPPED!
    orders.push_back(CutoffL2Event{t_cut - 20 * sec, t_cut - 20 * sec + 5 * ms, 1011, 200, 0, 0, 50000, Kind::order, 0, 'M'});
    cancels.push_back(CutoffL2Event{t_cut - 20 * sec + 5 * ms, t_cut - 20 * sec + 10 * ms, 1011, 200, 0, missing, 50000, Kind::cancel, 0, 'M'});

    // Order D (channel 1011, id 300): FAK limit order partially traded at +1ms then residual canceled at +5ms -> MUST BE STRIPPED!
    orders.push_back(CutoffL2Event{t_cut - 15 * sec, t_cut - 15 * sec + 5 * ms, 1011, 300, 0, 10 * scale, 10000, Kind::order, 0, 'L'});
    trades.push_back(CutoffL2Event{t_cut - 15 * sec + 1 * ms, t_cut - 15 * sec + 6 * ms, 1011, 300, 50, 10 * scale, 4000, Kind::trade, 0, 'L'});
    cancels.push_back(CutoffL2Event{t_cut - 15 * sec + 5 * ms, t_cut - 15 * sec + 10 * ms, 1011, 300, 0, missing, 6000, Kind::cancel, 0, 'L'});

    // Pre-window resting SELL cancel (order_id 9 not in [c-75s, c), hence age > 15s > 10s!)
    cancels.push_back(CutoffL2Event{t_cut - 10 * sec, t_cut - 10 * sec + 5 * ms, 1011, 9, 0, missing, 15000, Kind::cancel, 1, 'L'});

    // Multi-level aggressive BUY sweep (bid_id 500 sweeps 10.00 and 10.02)
    trades.push_back(CutoffL2Event{t_cut - 8 * sec, t_cut - 8 * sec + 5 * ms, 1011, 500, 60, 10 * scale, 3000, Kind::trade, 0, 'L'});
    trades.push_back(CutoffL2Event{t_cut - 8 * sec + 1 * ms, t_cut - 8 * sec + 6 * ms, 1011, 500, 61, 10020000, 3000, Kind::trade, 0, 'L'});

    // LATE-ARRIVING event: e = t_cut - 1s < t_cut, r = t_cut + 50ms > t_cut -> MUST BE DROPPED!
    orders.push_back(CutoffL2Event{t_cut - 1 * sec, t_cut + 50 * ms, 1011, 999, 0, 10 * scale, 999999, Kind::order, 1, 'L'});

    std::vector<CutoffL2Row> l2_rows;
    CutoffL2Diag l2_diag{};
    extract_stock_cutoff_l2(sz, 0, false, orders, trades, cancels, l2_rows, l2_diag);
    require(l2_rows.size() == n_decision_cutoffs, "emits 18 cutoff_l2 rows per stock");
    require(l2_diag.r_late_dropped == 1, "late received_time > cutoff strictly dropped");
    require(l2_diag.non_limit_orders_stripped == 1, "market ord_type='M' price<=0 order stripped");
    require(l2_diag.fak_or_market_cancels_stripped == 2, "market cancel + FAK partial-trade cancel both stripped");
    require(l2_diag.lt1s_limit_spoof_cancels == 1, "only pure unfilled limit <1s cancel counted (channel 1012 id 100)");
    require(l2_diag.matched_gt10s_cancels == 1, "[cutoff-75s, cutoff) closed 13s cancel on channel 1011 id 100");
    require(l2_diag.prewindow_gt15s_cancels == 1, "pre-window >15s resting cancel counted");
    require(l2_diag.active_sweeps_count == 1, "multi-level aggressive buy sweep detected");

    const auto& r1 = l2_rows[1];
    require(r1.valid_mask == 1 && r1.max_l2_available_at_ns <= t_cut, "valid_mask and causality");
    require(r1.l2_pre60s_parent_order_net_buy_ratio > 0.5f, "large buy parent net buy ratio positive");
    require(r1.l2_pre60s_cancel_age_lt1s_limit_spoof_share > 0.3f &&
            r1.l2_pre60s_cancel_age_lt1s_limit_spoof_share < 0.5f, "exact pure-limit spoof share");
    // gt10s sell_qty = 15000, buy_qty = 5000 -> (15000 - 5000) / (20000 + 100) = +0.4975
    require(std::abs(r1.l2_pre60s_cancel_age_gt10s_collapse_asym - 0.49751f) < 1e-3f,
            "gt10s resting wall collapse asym exact");
    require(r1.l2_pre60s_active_sweep_minus_passive_asym > 0.5f, "active buy sweep asym positive");
    require(l2_rows[0].valid_mask == 0 && std::isnan(l2_rows[0].l2_pre60s_parent_order_net_buy_ratio),
            "uncovered cutoff emits valid_mask=0 and NaN");

    // Future truncation bit-identity: add future events after t_cut -> slot 1 bit-identical
    auto ord_fut = orders;
    ord_fut.push_back(CutoffL2Event{decision_cutoffs[2] - 10 * sec, decision_cutoffs[2] - 10 * sec + 5 * ms,
                                    1011, 777, 0, 10 * scale, 500000, Kind::order, 1, 'L'});
    std::vector<CutoffL2Row> l2_rows_fut;
    CutoffL2Diag l2_diag_fut{};
    extract_stock_cutoff_l2(sz, 0, false, ord_fut, trades, cancels, l2_rows_fut, l2_diag_fut);
    require(std::memcmp(&l2_rows[1], &l2_rows_fut[1], sizeof(CutoffL2Row)) == 0,
            "Phase 2 cutoff L2 future truncation bit-identity");
}

void xshg_cutoff_l2_contract() {
    // 1. SQL contract & board-isolated pagination width for XSHG.main (60*) and XSHG.star (688*).
    std::array<Stock, 2> xshg_pool{
        Stock{"600001", "XSHG.main", 1500, 11 * scale, 9 * scale, false},
        Stock{"688001", "XSHG.star", 1200, 120 * scale, 80 * scale, false},
    };
    const auto q_ord = spec(day, "cutoff_order", xshg_pool,
                            static_cast<int>(decision_cutoffs.front() / sec) - 75,
                            static_cast<int>(decision_cutoffs.back() / sec)).dump();
    int rc = 1;
    const std::string sql_ord = doris_select(q_ord.data(), q_ord.size(), &rc);
    require(!rc && sql_ord.find("FROM `order`") != std::string::npos &&
            sql_ord.find("ord_type") != std::string::npos &&
            sql_ord.find("CASE WHEN") != std::string::npos &&
            sql_ord.find(" OR ") == std::string::npos &&
            sql_ord.find("ORDER BY") == std::string::npos &&
            sql_ord.find(" IN ") == std::string::npos,
            "XSHG cutoff_order SQL uses CASE filter with zero OR/ORDER BY/IN");
    require(width(xshg_pool, "cutoff_order") == 1,
            "XSHG cutoff_order width must never mix 60* and 688* in one code range");

    // 2. Full causal & feature contract on BOTH XSHG.main (600001) and XSHG.star (688001).
    const I t_cut = decision_cutoffs[1]; // 09:35:00
    for (std::size_t idx = 0; idx < xshg_pool.size(); ++idx) {
        const Stock& s = xshg_pool[idx];
        std::vector<CutoffL2Event> orders, trades, cancels;

        // Resting pure-limit BUY placed inside [c-75s, c-60s), canceled at c-59s -> age 13s (>=10s).
        orders.push_back(CutoffL2Event{t_cut - 72 * sec, t_cut - 72 * sec + 5 * ms, 1, 100, 0, 10 * scale, 6000, Kind::order, 0, 'L'});
        cancels.push_back(CutoffL2Event{t_cut - 59 * sec, t_cut - 59 * sec + 5 * ms, 1, 100, 0, missing, 6000, Kind::cancel, 0, 'L'});

        // Pure-limit BUY spoof (<1s unfilled cancel).
        orders.push_back(CutoffL2Event{t_cut - 30 * sec, t_cut - 30 * sec + 5 * ms, 2, 100, 0, 10 * scale, 7000, Kind::order, 0, 'L'});
        cancels.push_back(CutoffL2Event{t_cut - 30 * sec + 250 * ms, t_cut - 30 * sec + 260 * ms, 2, 100, 0, missing, 7000, Kind::cancel, 0, 'L'});

        // FAK partial-fill residual cancel (<1s after trade) -> MUST be stripped from spoof count.
        orders.push_back(CutoffL2Event{t_cut - 15 * sec, t_cut - 15 * sec + 5 * ms, 1, 300, 0, 10 * scale, 10000, Kind::order, 0, 'L'});
        trades.push_back(CutoffL2Event{t_cut - 15 * sec + 1 * ms, t_cut - 15 * sec + 6 * ms, 1, 300, 50, 10 * scale, 4000, Kind::trade, 0, 'L'});
        cancels.push_back(CutoffL2Event{t_cut - 15 * sec + 5 * ms, t_cut - 15 * sec + 10 * ms, 1, 300, 0, missing, 6000, Kind::cancel, 0, 'L'});

        // Pre-window resting SELL cancel (age > 15s).
        cancels.push_back(CutoffL2Event{t_cut - 10 * sec, t_cut - 10 * sec + 5 * ms, 1, 9, 0, missing, 18000, Kind::cancel, 1, 'L'});

        // Multi-level aggressive BUY sweep.
        trades.push_back(CutoffL2Event{t_cut - 8 * sec, t_cut - 8 * sec + 5 * ms, 1, 500, 60, 10 * scale, 3000, Kind::trade, 0, 'L'});
        trades.push_back(CutoffL2Event{t_cut - 8 * sec + 1 * ms, t_cut - 8 * sec + 6 * ms, 1, 500, 61, 10020000, 3000, Kind::trade, 0, 'L'});

        // Late-arriving event (r > t_cut) -> MUST be dropped.
        orders.push_back(CutoffL2Event{t_cut - 1 * sec, t_cut + 20 * ms, 1, 999, 0, 10 * scale, 999999, Kind::order, 1, 'L'});

        std::vector<CutoffL2Row> rows;
        CutoffL2Diag diag{};
        extract_stock_cutoff_l2(s, static_cast<std::uint32_t>(idx), false, orders, trades, cancels, rows, diag);
        require(rows.size() == n_decision_cutoffs, "XSHG emits 18 cutoff_l2 rows");
        require(diag.r_late_dropped == 1, "XSHG late received_time dropped");
        require(diag.non_limit_orders_stripped == 0, "XSHG normalized 'L' orders retained");
        require(diag.fak_or_market_cancels_stripped == 1, "XSHG FAK partial-trade cancel stripped");
        require(diag.matched_limit_cancels == 3, "XSHG matched_limit_cancels exact");
        require(diag.lt1s_limit_spoof_cancels == 1, "XSHG pure-limit <1s spoof cancel exact");
        require(diag.matched_gt10s_cancels == 1, "XSHG [c-75s, c-60s) >=10s cancel exact");
        require(diag.prewindow_gt15s_cancels == 1, "XSHG pre-window >15s cancel exact");
        require(diag.active_sweeps_count == 1, "XSHG multi-level aggressive sweep exact");
        require(rows[1].valid_mask == 1 && rows[1].max_l2_available_at_ns <= t_cut,
                "XSHG causal slot 1 valid");
        require(rows[0].valid_mask == 0 && std::isnan(rows[0].l2_pre60s_parent_order_net_buy_ratio),
                "XSHG empty slot 0 emits valid_mask=0/NaN");

        // Future truncation bit-identity.
        auto ord_fut = orders;
        ord_fut.push_back(CutoffL2Event{decision_cutoffs[2] - 10 * sec, decision_cutoffs[2] - 10 * sec + 5 * ms,
                                        1, 777, 0, 10 * scale, 500000, Kind::order, 1, 'L'});
        std::vector<CutoffL2Row> rows_fut;
        CutoffL2Diag diag_fut{};
        extract_stock_cutoff_l2(s, static_cast<std::uint32_t>(idx), false, ord_fut, trades, cancels, rows_fut, diag_fut);
        require(std::memcmp(&rows[1], &rows_fut[1], sizeof(CutoffL2Row)) == 0,
                "XSHG cutoff L2 future truncation bit-identity");

        // Halted stock emits all valid_mask=0 and NaN.
        std::vector<CutoffL2Row> rows_h;
        CutoffL2Diag diag_h{};
        extract_stock_cutoff_l2(s, static_cast<std::uint32_t>(idx), true, orders, trades, cancels, rows_h, diag_h);
        require(diag_h.valid_slot_rows == 0 && diag_h.empty_slot_rows == n_decision_cutoffs &&
                rows_h[1].valid_mask == 0 && std::isnan(rows_h[1].l2_pre60s_parent_order_net_buy_ratio),
                "XSHG halted stock emits empty NaN rows");
    }

    // 3. Unsupported XSHG codes (CDR 689009 and ETF 510300) must be rejected immediately.
    rejects([&] {
        std::vector<CutoffL2Row> out;
        CutoffL2Diag dg{};
        extract_stock_cutoff_l2(Stock{"689009", "XSHG.star", 10, 50 * scale, 30 * scale, false},
                                0, false, {}, {}, {}, out, dg);
    });
    rejects([&] {
        std::vector<CutoffL2Row> out;
        CutoffL2Diag dg{};
        extract_stock_cutoff_l2(Stock{"510300", "XSHG.etf", 10, 5 * scale, 4 * scale, false},
                                0, false, {}, {}, {}, out, dg);
    });
}

void panel_v3_contract() {
    // 1. ABI invariant: PanelRow stays 400B, PanelRowV3 is 416B with exact appended float32 offsets.
    static_assert(sizeof(PanelRow) == 400);
    static_assert(sizeof(PanelRowV3) == 416);
    static_assert(offsetof(PanelRowV3, pre_d10_ask_rmb) == 400);
    static_assert(offsetof(PanelRowV3, pre_d10_bid_rmb) == 404);
    static_assert(offsetof(PanelRowV3, entry_next_d10_ask_rmb) == 408);
    static_assert(offsetof(PanelRowV3, entry_next_d10_bid_rmb) == 412);
    require(trig_offensive_mask == 0x07u && trig_defensive_mask == 0x38u &&
            trig_def_near_limit == 8u && trig_def_adverse_30s == 16u &&
            trig_def_depth_collapse == 32u,
            "Snap v3 trigger bitmask contract");

    auto make_flat_snap = [](I e, I r, double bid1, double ask1, double ask_qty, double bid_qty,
                             double cum_turn, double cum_vol) {
        PanelSnapshot s{};
        s.e = e;
        s.r = r;
        s.open = 100 * scale;
        s.last = static_cast<I>(std::llround(0.5 * (bid1 + ask1) * scale));
        s.turnover = static_cast<I>(std::llround(cum_turn * scale));
        s.volume = static_cast<I>(std::llround(cum_vol * scale));
        double tot_a = 0.0, tot_b = 0.0;
        for (int k = 0; k < 10; ++k) {
            const double ap = ask1 + k * 0.01;
            const double bp = bid1 - k * 0.01;
            if (ask_qty > 0.0) {
                s.levels[0][k] = {static_cast<I>(std::llround(ap * scale)),
                                  static_cast<I>(std::llround(ask_qty * scale))};
                tot_a += ask_qty;
            }
            if (bid_qty > 0.0 && bp > 0.0) {
                s.levels[1][k] = {static_cast<I>(std::llround(bp * scale)),
                                  static_cast<I>(std::llround(bid_qty * scale))};
                tot_b += bid_qty;
            }
        }
        s.total_qty = {static_cast<I>(std::llround(tot_a * scale)),
                       static_cast<I>(std::llround(tot_b * scale))};
        return s;
    };

    auto sum_expected_d10 = [](double l1_px, double qty, bool is_ask) {
        double s = 0.0;
        for (int k = 0; k < 10; ++k) s += (is_ask ? (l1_px + k * 0.01) : (l1_px - k * 0.01)) * qty;
        return static_cast<float>(s);
    };

    // 2. Exact pre_d10 / entry_next_d10 with dual-clock rejection of delayed e<=t_dec<r, plus XSHG + 159 ETF.
    {
        const Stock sh_s{"600001", "XSHG.main", 1000, 110 * scale, 90 * scale, false};
        std::vector<EtfSnapshot> etf_raw{
            {573 * minute + 55 * sec, 573 * minute + 55 * sec + 10 * ms, 1000500, 999500, 1000 * scale, 1000 * scale},
            {574 * minute + 55 * sec, 574 * minute + 55 * sec + 10 * ms, 1002500, 1001500, 1000 * scale, 1000 * scale},
        };
        EtfRefContext etf_ctx;
        auto es = build_etf_ref_series("159922", etf_raw);
        etf_ctx.broad_main.push_back(es);
        etf_ctx.by_code.emplace("159922", es);

        std::vector<PanelSnapshot> stream;
        double ct = 100'000.0, cv = 1'000.0;
        for (I t = 570 * minute; t < 575 * minute; t += 3 * sec) {
            ct += 1'000.0;
            cv += 10.0;
            stream.push_back(make_flat_snap(t, t + 20 * ms, 99.95, 100.05, 50.0, 60.0, ct, cv));
        }
        // Delayed old-book frame (e <= 09:35 < r) must NOT be chosen as entry_next_d10!
        stream.push_back(make_flat_snap(574 * minute + 59 * sec, 575 * minute + 500 * ms,
                                        99.95, 100.05, 999.0, 999.0, ct + 100.0, cv + 1.0));
        // True first dual-clock post-09:35 frame (e > 09:35 && r > 09:35)
        stream.push_back(make_flat_snap(575 * minute + 3 * sec, 575 * minute + 3 * sec + 25 * ms,
                                        99.95, 100.05, 120.0, 80.0, ct + 500.0, cv + 5.0));

        std::vector<PanelRowV3> rows;
        PanelDiag dg{};
        extract_stock_panel_v3(sh_s, 0, false, stream, rows, dg, &etf_ctx, "159922");
        auto it = std::find_if(rows.begin(), rows.end(),
                               [](const PanelRowV3& r) { return r.trigger_kind == trig_grid && r.slot_id == 1; });
        require(it != rows.end(), "v3 09:35 row present");
        require(std::abs(it->pre_d10_ask_rmb - sum_expected_d10(100.05, 50.0, true)) < 1.0f &&
                std::abs(it->pre_d10_bid_rmb - sum_expected_d10(99.95, 60.0, false)) < 1.0f,
                "v3 pre_d10 ask/bid RMB exact");
        require(std::abs(it->entry_next_d10_ask_rmb - sum_expected_d10(100.05, 120.0, true)) < 1.0f &&
                std::abs(it->entry_next_d10_bid_rmb - sum_expected_d10(99.95, 80.0, false)) < 1.0f,
                "v3 entry_next_d10 strictly dual-clock (delayed packet skipped)");
        require(std::abs(it->etf_159_broad_rclock_lead_60s_bp - 20.0f) < 0.05f &&
                std::abs(it->etf_159_sector_rclock_lead_60s_bp - 20.0f) < 0.05f,
                "v3 XSHG causally populates 159xxx ETF lead-lag");

        // Future truncation bit-identity on PanelRowV3 causal fields including pre_d10_*
        std::vector<PanelSnapshot> trunc_stream;
        for (const auto& s : stream) {
            if (std::max(s.e, s.r) <= 575 * minute) trunc_stream.push_back(s);
        }
        std::vector<PanelRowV3> rows_tr;
        PanelDiag dg_tr{};
        extract_stock_panel_v3(sh_s, 0, false, trunc_stream, rows_tr, dg_tr, &etf_ctx, "159922");
        auto it_tr = std::find_if(rows_tr.begin(), rows_tr.end(),
                                  [](const PanelRowV3& r) { return r.trigger_kind == trig_grid && r.slot_id == 1; });
        require(it_tr != rows_tr.end() &&
                it_tr->pre_d10_ask_rmb == it->pre_d10_ask_rmb &&
                it_tr->pre_d10_bid_rmb == it->pre_d10_bid_rmb &&
                std::memcmp(&it_tr->snap_l1_imb, &it->snap_l1_imb, 27 * sizeof(float)) == 0,
                "v3 future truncation bit-identity including pre_d10_*");
    }

    // 3. Invalid/locked/conflict side produces pre_d10_* == 0.0f (never NaN).
    {
        const Stock s0{"000001", "XSHE.main", 1000, 110 * scale, 90 * scale, false};
        auto empty_ask = make_flat_snap(574 * minute + 57 * sec, 574 * minute + 57 * sec + 10 * ms,
                                        100.00, 100.05, 0.0, 100.0, 1e5, 1e3);
        std::vector<PanelRowV3> rows;
        PanelDiag dg{};
        extract_stock_panel_v3(s0, 0, false, {empty_ask}, rows, dg);
        require(rows[1].pre_d10_ask_rmb == 0.0f && rows[1].pre_d10_bid_rmb > 0.0f,
                "v3 empty ask side emits pre_d10_ask_rmb == 0.0");
    }

    // 4a. Edge+worsening near_limit danger ring, >450bp reset during cooldown, 180s normal vs 15s urgent cooldown.
    {
        const Stock lim_s{"000002", "XSHE.main", 1000, 110 * scale, 90 * scale, false};
        const Stock nolim_s{"000003", "XSHE.main", 1000, missing, missing, false};
        std::vector<PanelSnapshot> stream;
        double ct = 100'000.0, cv = 1'000.0;
        for (I t = 570 * minute; t <= 576 * minute; t += 3 * sec) {
            ct += 1'000.0;
            cv += 10.0;
            stream.push_back(make_flat_snap(t, t + 10 * ms, 99.95, 100.05, 50.0, 50.0, ct, cv));
        }
        // 09:36:03 -> mid=107.00 (d_up=280.37bp < 300, worsening 719.6bp, ret_30s=+700bp) -> FIRES lim | adv
        const I t_ring1 = 576 * minute + 3 * sec + 10 * ms;
        stream.push_back(make_flat_snap(576 * minute + 3 * sec, t_ring1, 106.95, 107.05, 50.0, 50.0, ct + 1000.0, cv + 10.0));
        // Flat pinned near limit through 09:39:03 (+180s) -> must NOT re-fire!
        for (I t = 576 * minute + 33 * sec; t <= 579 * minute + 3 * sec; t += 30 * sec) {
            ct += 1'000.0;
            cv += 10.0;
            stream.push_back(make_flat_snap(t, t + 10 * ms, 106.95, 107.05, 50.0, 50.0, ct + 1000.0, cv + 10.0));
        }
        // 09:39:33 -> mid=107.40 (d_up=242.09bp, step from best=280.37 is 38.3bp < 60bp) -> must NOT fire!
        stream.push_back(make_flat_snap(579 * minute + 33 * sec, 579 * minute + 33 * sec + 10 * ms,
                                        107.35, 107.45, 50.0, 50.0, ct + 2000.0, cv + 20.0));
        // 09:40:03 -> mid=108.00 (d_up=185.19bp, worsening 56.9bp >= 20, step 95.2bp >= 60, ret_30s=+55.9bp < 110) -> FIRES lim ONLY
        const I t_ring2 = 580 * minute + 3 * sec + 10 * ms;
        stream.push_back(make_flat_snap(580 * minute + 3 * sec, t_ring2, 107.95, 108.05, 50.0, 50.0, ct + 3000.0, cv + 30.0));
        // 09:40:33 (+30s, inside 180s cooldown) -> mid=100.00 (d_up=1000bp > 450bp) -> RESETS best ring to 300!
        for (I t = 580 * minute + 33 * sec; t <= 582 * minute + 33 * sec; t += 30 * sec) {
            ct += 1'000.0;
            cv += 10.0;
            stream.push_back(make_flat_snap(t, t + 10 * ms, 99.95, 100.05, 50.0, 50.0, ct + 4000.0, cv + 40.0));
        }
        // 09:43:03 (+180s from t_ring2) -> mid=107.20 (d_up=261.19bp, NOT <= 185.19-60, but reset worked!) -> FIRES lim | adv
        const I t_ring3 = 583 * minute + 3 * sec + 10 * ms;
        stream.push_back(make_flat_snap(583 * minute + 3 * sec, t_ring3, 107.15, 107.25, 50.0, 50.0, ct + 5000.0, cv + 50.0));
        // 09:43:33 (+30s inside 180s normal cooldown, d_up=147.60 >= 120) moves to 108.40, then stays flat through 09:49:15.
        for (I t = 583 * minute + 33 * sec; t <= 589 * minute; t += 30 * sec) {
            ct += 1'000.0;
            cv += 10.0;
            stream.push_back(make_flat_snap(t, t + 10 * ms, 108.35, 108.45, 50.0, 50.0, ct + 6000.0, cv + 60.0));
        }
        // 09:49:15 baseline at 108.40 so 09:49:45's 30s lookback is 108.40 (d_up=147.60bp)
        stream.push_back(make_flat_snap(589 * minute + 15 * sec, 589 * minute + 15 * sec + 10 * ms,
                                        108.35, 108.45, 50.0, 50.0, ct + 7000.0, cv + 70.0));
        // 09:49:30 -> mid=108.80 (d_up=110.29bp < 120bp urgent zone, worsening 37.3bp, step 150.9bp >= 60, ret_30s=+36.9bp) -> FIRES lim ONLY
        const I t_urg1 = 589 * minute + 30 * sec + 10 * ms;
        stream.push_back(make_flat_snap(589 * minute + 30 * sec, t_urg1, 108.75, 108.85, 50.0, 50.0, ct + 8000.0, cv + 80.0));
        // 09:49:42 (+12s < 15s urgent cooldown) -> mid=109.50 (d_up=45.66bp) -> BLOCKED!
        stream.push_back(make_flat_snap(589 * minute + 42 * sec, 589 * minute + 42 * sec + 10 * ms,
                                        109.45, 109.55, 50.0, 50.0, ct + 9000.0, cv + 90.0));
        // 09:49:45 (+15s >= 15s urgent cooldown) -> mid=109.50 (worsening 101.9bp vs 09:49:15, step 64.6bp >= 60, ret_30s=+101.5bp < 110) -> FIRES lim ONLY
        const I t_urg2 = 589 * minute + 45 * sec + 10 * ms;
        stream.push_back(make_flat_snap(589 * minute + 45 * sec, t_urg2, 109.45, 109.55, 50.0, 50.0, ct + 10000.0, cv + 100.0));

        std::vector<PanelRowV3> rows;
        PanelDiag dg{};
        extract_stock_panel_v3(lim_s, 0, false, stream, rows, dg);
        auto find_t = [&](I t) {
            return std::find_if(rows.begin(), rows.end(),
                                [t](const PanelRowV3& r) { return r.decision_at_ns == t; });
        };
        require(dg.wakeup_def_only_rows == 5 && dg.wakeup_def_near_limit == 5 &&
                dg.wakeup_def_adverse_30s == 2 && dg.wakeup_def_depth_collapse == 0,
                "v3 v1.1 near_limit ring, >450bp reset, and 180s/15s cooldown exact");
        require(find_t(t_ring1) != rows.end() &&
                find_t(t_ring1)->trigger_kind == (trig_def_near_limit | trig_def_adverse_30s) &&
                find_t(t_ring2) != rows.end() &&
                find_t(t_ring2)->trigger_kind == trig_def_near_limit &&
                find_t(t_ring3) != rows.end() &&
                find_t(t_ring3)->trigger_kind == (trig_def_near_limit | trig_def_adverse_30s) &&
                find_t(t_urg1) != rows.end() &&
                find_t(t_urg1)->trigger_kind == trig_def_near_limit &&
                find_t(t_urg2) != rows.end() &&
                find_t(t_urg2)->trigger_kind == trig_def_near_limit,
                "v3 v1.1 exact emission timestamps & bitmasks for near_limit ring");

        // Negative control: stock without price limits never fires trig_def_near_limit
        std::vector<PanelRowV3> rows_nl;
        PanelDiag dg_nl{};
        extract_stock_panel_v3(nolim_s, 0, false, stream, rows_nl, dg_nl);
        require(dg_nl.wakeup_def_near_limit == 0, "v3 no-limit stock never fires near_limit");
    }

    // 4b. Board-heterogeneous 30s adverse move thresholds: 10% boards >110bp, 20% boards >160bp.
    {
        const Stock s10_sh{"600001", "XSHG.main", 1000, 150 * scale, 50 * scale, false};
        const Stock s10_sz{"000001", "XSHE.main", 1000, 150 * scale, 50 * scale, false};
        const Stock s20_sh{"688001", "XSHG.star", 1000, 150 * scale, 50 * scale, false};
        const Stock s20_sz{"300001", "XSHE.chinext", 1000, 150 * scale, 50 * scale, false};
        std::vector<PanelSnapshot> stream;
        double ct = 100'000.0, cv = 1'000.0;
        for (I t = 570 * minute; t <= 576 * minute; t += 3 * sec) {
            ct += 1'000.0;
            cv += 10.0;
            stream.push_back(make_flat_snap(t, t + 10 * ms, 99.95, 100.05, 50.0, 50.0, ct, cv));
        }
        stream.push_back(make_flat_snap(576 * minute + 3 * sec, 576 * minute + 3 * sec + 10 * ms,
                                        101.00, 101.10, 50.0, 50.0, ct + 1000.0, cv + 10.0)); // +105bp
        const I t_120 = 576 * minute + 6 * sec + 10 * ms;
        stream.push_back(make_flat_snap(576 * minute + 6 * sec, t_120,
                                        101.15, 101.25, 50.0, 50.0, ct + 2000.0, cv + 20.0)); // +120bp
        stream.push_back(make_flat_snap(576 * minute + 9 * sec, 576 * minute + 9 * sec + 10 * ms,
                                        101.35, 101.45, 50.0, 50.0, ct + 3000.0, cv + 30.0)); // +140bp
        const I t_175 = 576 * minute + 12 * sec + 10 * ms;
        stream.push_back(make_flat_snap(576 * minute + 12 * sec, t_175,
                                        101.70, 101.80, 50.0, 50.0, ct + 4000.0, cv + 40.0)); // +175bp

        for (const Stock* sp : {&s10_sh, &s10_sz}) {
            std::vector<PanelRowV3> rows;
            PanelDiag dg{};
            extract_stock_panel_v3(*sp, 0, false, stream, rows, dg);
            auto it = std::find_if(rows.begin(), rows.end(),
                                   [t_120](const PanelRowV3& r) { return r.decision_at_ns == t_120; });
            require(dg.wakeup_def_adverse_30s == 1 && it != rows.end() &&
                    it->trigger_kind == trig_def_adverse_30s,
                    "v3 10%-board adverse_30s fires at +120bp (>110bp) and ignores +105bp");
        }
        for (const Stock* sp : {&s20_sh, &s20_sz}) {
            std::vector<PanelRowV3> rows;
            PanelDiag dg{};
            extract_stock_panel_v3(*sp, 0, false, stream, rows, dg);
            auto it = std::find_if(rows.begin(), rows.end(),
                                   [t_175](const PanelRowV3& r) { return r.decision_at_ns == t_175; });
            require(dg.wakeup_def_adverse_30s == 1 && it != rows.end() &&
                    it->trigger_kind == trig_def_adverse_30s,
                    "v3 20%-board adverse_30s fires at +175bp (>160bp) and ignores +120/+140bp");
        }
    }

    // 4c. Directional protective-cushion depth_collapse: reject calm/wrong-dir/small-base/high-floor/weak-ratio; accept ask+ret and bid+near_limit.
    {
        const Stock lim_s{"000002", "XSHE.main", 1000, 110 * scale, 90 * scale, false};
        // Small-base (<300k) negative control
        std::vector<PanelSnapshot> small_base;
        double ct = 100'000.0, cv = 1'000.0;
        for (I t = 570 * minute; t <= 576 * minute; t += 3 * sec) {
            ct += 1'000.0; cv += 10.0;
            small_base.push_back(make_flat_snap(t, t + 10 * ms, 99.95, 100.05, 250.0, 250.0, ct, cv));
        }
        small_base.push_back(make_flat_snap(576 * minute + 3 * sec, 576 * minute + 3 * sec + 10 * ms,
                                            100.45, 100.55, 50.0, 250.0, ct + 1000.0, cv + 10.0));
        {
            std::vector<PanelRowV3> rows_sb;
            PanelDiag dg_sb{};
            extract_stock_panel_v3(lim_s, 0, false, small_base, rows_sb, dg_sb);
            require(dg_sb.wakeup_def_depth_collapse == 0, "v3 depth_collapse rejects prior_30s < 300k RMB");
        }

        // Deep-base (~350k >= 300k) controls + positive ask-ret and bid-near-limit triggers
        std::vector<PanelSnapshot> stream;
        ct = 100'000.0; cv = 1'000.0;
        for (I t = 570 * minute; t <= 576 * minute; t += 3 * sec) {
            ct += 1'000.0; cv += 10.0;
            stream.push_back(make_flat_snap(t, t + 10 * ms, 99.95, 100.05, 350.0, 350.0, ct, cv));
        }
        // Neg 1: calm ask drop 350->80 (ret=0bp, d_up=1000bp)
        stream.push_back(make_flat_snap(576 * minute + 3 * sec, 576 * minute + 3 * sec + 10 * ms,
                                        99.95, 100.05, 80.0, 350.0, ct + 1000.0, cv + 10.0));
        // Neg 2: wrong-dir ask drop 350->80 (ret=-50bp)
        stream.push_back(make_flat_snap(576 * minute + 6 * sec, 576 * minute + 6 * sec + 10 * ms,
                                        99.45, 99.55, 80.0, 350.0, ct + 2000.0, cv + 20.0));
        // Neg 3: ask drop 350->130 (>=120k floor) with ret=+50bp
        stream.push_back(make_flat_snap(576 * minute + 9 * sec, 576 * minute + 9 * sec + 10 * ms,
                                        100.45, 100.55, 130.0, 350.0, ct + 3000.0, cv + 30.0));
        // Neg 4: ask drop 350->95 (>=0.25*350k=87.5k ratio) with ret=+50bp
        stream.push_back(make_flat_snap(576 * minute + 12 * sec, 576 * minute + 12 * sec + 10 * ms,
                                        100.45, 100.55, 95.0, 350.0, ct + 4000.0, cv + 40.0));
        // Pos 1: ask vacuum 350->80 (<0.25x & <120k) with ret=+50bp (>=+40bp)
        const I t_ask_vac = 576 * minute + 15 * sec + 10 * ms;
        stream.push_back(make_flat_snap(576 * minute + 15 * sec, t_ask_vac,
                                        100.45, 100.55, 80.0, 350.0, ct + 5000.0, cv + 50.0));
        // Calm at mid=93.00 (d_dn=322.58bp < 350bp, >= 300bp so no near_limit) with bid_qty=350 (depth~325k >= 300k)
        for (I t = 579 * minute; t <= 581 * minute + 30 * sec; t += 30 * sec) {
            ct += 1'000.0; cv += 10.0;
            stream.push_back(make_flat_snap(t, t + 10 * ms, 92.95, 93.05, 350.0, 350.0, ct + 6000.0, cv + 60.0));
        }
        // Pos 2: bid vacuum 350->80 (~74k < 0.25*325k & < 120k) with ret=0bp & d_dn=322.6bp < 350bp
        const I t_bid_vac = 582 * minute + 10 * ms;
        stream.push_back(make_flat_snap(582 * minute, t_bid_vac,
                                        92.95, 93.05, 350.0, 80.0, ct + 7000.0, cv + 70.0));

        std::vector<PanelRowV3> rows;
        PanelDiag dg{};
        extract_stock_panel_v3(lim_s, 0, false, stream, rows, dg);
        auto it1 = std::find_if(rows.begin(), rows.end(),
                                [t_ask_vac](const PanelRowV3& r) { return r.decision_at_ns == t_ask_vac; });
        auto it2 = std::find_if(rows.begin(), rows.end(),
                                [t_bid_vac](const PanelRowV3& r) { return r.decision_at_ns == t_bid_vac; });
        require(dg.wakeup_def_depth_collapse == 2 && dg.wakeup_def_only_rows == 2 &&
                it1 != rows.end() && it1->trigger_kind == trig_def_depth_collapse &&
                it2 != rows.end() && it2->trigger_kind == trig_def_depth_collapse,
                "v3 v1.1 directional depth_collapse negative controls and positives exact");
    }

    // 5. Same-eff_k offensive + defensive OR merge produces ONE row (zero duplicates) & independent quotas (12 off + 5 def).
    {
        const Stock s_q{"300750", "XSHE.chinext", 5000, 110 * scale, 90 * scale, false};
        std::vector<PanelSnapshot> stream;
        double ct = 100'000.0, cv = 1'000.0;
        for (I t = 570 * minute; t < 576 * minute; t += 3 * sec) {
            ct += 1'000.0;
            cv += 10.0;
            stream.push_back(make_flat_snap(t, t + 10 * ms, 99.95, 100.05, 50.0, 50.0, ct, cv));
        }
        // At 09:36:03: simultaneous turnover spike (>600k) AND near_limit/adverse_30s (20% board: +800bp > 160bp) -> OR merge!
        ct += 700'000.0;
        cv += 6'500.0;
        const I t_merge = 576 * minute + 3 * sec + 10 * ms;
        stream.push_back(make_flat_snap(576 * minute + 3 * sec, t_merge, 107.95, 108.05, 50.0, 50.0, ct, cv));
        // Alternate mid between 108.00 and 105.00 every 185s so def fires on 30s jump >160bp at tb-3s and off fires on turnover spike at tb.
        for (int i = 1; i <= 14; ++i) {
            const I tb = 576 * minute + 3 * sec + i * 185 * sec;
            if (tb > 684 * minute) break;
            const double px_b = (i % 2 == 1) ? 105.0 : 108.0;
            ct += 10'000.0;
            cv += 90.0;
            stream.push_back(make_flat_snap(tb - 3 * sec, tb - 3 * sec + 10 * ms,
                                            px_b - 0.05, px_b + 0.05, 50.0, 50.0, ct, cv));
            ct += 700'000.0;
            cv += 6'500.0;
            stream.push_back(make_flat_snap(tb, tb + 10 * ms,
                                            px_b - 0.05, px_b + 0.05, 50.0, 50.0, ct, cv));
        }
        std::vector<PanelRowV3> rows;
        PanelDiag dg{};
        extract_stock_panel_v3(s_q, 3, false, stream, rows, dg);
        auto it_m = std::find_if(rows.begin(), rows.end(),
                                 [t_merge](const PanelRowV3& r) { return r.decision_at_ns == t_merge; });
        require(it_m != rows.end() &&
                it_m->trigger_kind == (trig_wake_turnover | trig_def_near_limit | trig_def_adverse_30s),
                "v3 same eff_k merges offensive + defensive bitmask via OR");
        // i=0 (t_merge) merges off+def (1 row); i=1..4 fire def-only at tb-3s and off-only at tb; i=5..11 fire off-only.
        require(dg.wakeup_off_rows == 12 && dg.wakeup_def_rows == 5 &&
                dg.wakeup_merged_off_def_rows == 1 && dg.wakeup_def_only_rows == 4 &&
                dg.wakeup_rows == 16,
                "v3 v1.1 independent quotas (12 off + 5 def) merged cleanly without crowding out");
        for (std::size_t i = 1; i < rows.size(); ++i) {
            require(rows[i].decision_at_ns > rows[i - 1].decision_at_ns,
                    "v3 zero duplicate (decision_at_ns, code_idx)");
        }
    }
}
void panel_v4_contract() {
    // 1. Exact 448B ABI & field offsets matching route1_three_track_interface_contract.json
    static_assert(sizeof(PanelRowV4) == 448);
    static_assert(offsetof(PanelRowV4, pre_d10_ask_rmb) == 400);
    static_assert(offsetof(PanelRowV4, pre_buy_sweep_25k_bp) == 416);
    static_assert(offsetof(PanelRowV4, pre_buy_sweep_100k_bp) == 420);
    static_assert(offsetof(PanelRowV4, pre_sell_sweep_25k_bp) == 424);
    static_assert(offsetof(PanelRowV4, pre_sell_sweep_100k_bp) == 428);
    static_assert(offsetof(PanelRowV4, open_gap_rclock_bp) == 432);
    static_assert(offsetof(PanelRowV4, rclock_5m_upper_wick_ratio) == 436);
    static_assert(offsetof(PanelRowV4, rclock_5m_lower_wick_ratio) == 440);
    static_assert(offsetof(PanelRowV4, rclock_5m_turn_surge_ratio) == 444);
    require(encode_market_board("302132") == 3, "302xxx ChiNext maps to board 3");
    require(flag_open5m_rclock_timely == 128u && trig_wake_price_pulse == 2u &&
            trig_offensive_mask == 0x07u && trig_defensive_mask == 0x38u &&
            pm_wake_max_ns == 53'700'000'000'000LL, "v4 ABI constants mismatch");

    auto make_2lvl_snap = [](I e, I r, double open_px, double bid1, double ask1,
                             double ask1_q, double ask2_px, double ask2_q,
                             double bid1_q, double bid2_px, double bid2_q,
                             double cum_turn, double cum_vol) {
        PanelSnapshot s{};
        s.e = e;
        s.r = r;
        s.open = open_px > 0.0 ? static_cast<I>(std::llround(open_px * scale)) : missing;
        s.last = static_cast<I>(std::llround(0.5 * (bid1 + ask1) * scale));
        s.turnover = static_cast<I>(std::llround(cum_turn * scale));
        s.volume = static_cast<I>(std::llround(cum_vol * scale));
        if (ask1_q > 0.0) s.levels[0][0] = {static_cast<I>(std::llround(ask1 * scale)), static_cast<I>(std::llround(ask1_q * scale))};
        if (ask2_q > 0.0) s.levels[0][1] = {static_cast<I>(std::llround(ask2_px * scale)), static_cast<I>(std::llround(ask2_q * scale))};
        if (bid1_q > 0.0) s.levels[1][0] = {static_cast<I>(std::llround(bid1 * scale)), static_cast<I>(std::llround(bid1_q * scale))};
        if (bid2_q > 0.0) s.levels[1][1] = {static_cast<I>(std::llround(bid2_px * scale)), static_cast<I>(std::llround(bid2_q * scale))};
        s.total_qty = {static_cast<I>(std::llround((ask1_q + ask2_q) * scale)),
                       static_cast<I>(std::llround((bid1_q + bid2_q) * scale))};
        return s;
    };

    // 2. Thin book (60k < 100k), pre sweeps (25k & 100k), open_gap_rclock_bp, wick ratios, turn surge & flag bit 7.
    {
        const Stock s{"000001", "XSHE.main", 1000, 11 * scale, 9 * scale, false};
        const PanelV4StockPriors priors{10.0, 120'000.0}; // prev_close=10.0, prior_t3m=120k RMB
        std::vector<PanelSnapshot> stream;
        // 09:30..09:34:57 open=10.20 (+200bp gap), mid swings from 10.00 -> 10.50 (high) -> 9.80 (low) -> 10.10 (close at 09:35)
        // Ask side: 2000 sh @ 10.00 (20k) + 4000 sh @ 10.10 (40.4k) -> total d10 = 60.4k RMB (<100k!)
        //   25k sweep: 2000 + 5000/10.10 = 2495.0495 sh -> vwap = 10.01984 -> extra = +19.84 bp
        //   100k sweep (capped at 60.4k): 6000 sh -> vwap = 60400/6000 = 10.06667 -> extra = +66.67 bp
        double ct = 0.0, cv = 0.0;
        stream.push_back(make_2lvl_snap(570 * minute, 570 * minute + 10 * ms, 10.20, 9.99, 10.01,
                                        2000, 10.11, 4000, 2000, 9.89, 4000, ct, cv));
        ct += 100'000.0; cv += 10'000.0;
        stream.push_back(make_2lvl_snap(571 * minute, 571 * minute + 10 * ms, 10.20, 10.49, 10.51,
                                        2000, 10.61, 4000, 2000, 10.39, 4000, ct, cv));
        ct += 100'000.0; cv += 10'000.0;
        stream.push_back(make_2lvl_snap(573 * minute, 573 * minute + 10 * ms, 10.20, 9.79, 9.81,
                                        2000, 9.91, 4000, 2000, 9.69, 4000, ct, cv));
        ct += 100'000.0; cv += 10'000.0;
        stream.push_back(make_2lvl_snap(574 * minute + 57 * sec, 574 * minute + 57 * sec + 10 * ms, 10.20, 9.99, 10.00,
                                        2000, 10.10, 4000, 2000, 9.89, 4000, ct, cv));
        // Post-09:35 thin frame (60.4k RMB < 100k RMB) -> MUST stay unlocked with exact extra_bp = +66.67bp!
        stream.push_back(make_2lvl_snap(575 * minute + 3 * sec, 575 * minute + 3 * sec + 10 * ms, 10.20, 9.99, 10.00,
                                        2000, 10.10, 4000, 2000, 9.89, 4000, ct + 5000.0, cv + 500.0));

        std::vector<PanelRowV4> rows;
        PanelDiag dg{};
        extract_stock_panel_v4(s, 0, false, stream, rows, dg, nullptr, {}, &priors);
        auto it_0931 = std::find_if(rows.begin(), rows.end(), [](const PanelRowV4& r) { return r.trigger_kind == trig_grid && r.slot_id == 0; });
        auto it_0935 = std::find_if(rows.begin(), rows.end(), [](const PanelRowV4& r) { return r.trigger_kind == trig_grid && r.slot_id == 1; });
        auto it_0940 = std::find_if(rows.begin(), rows.end(), [](const PanelRowV4& r) { return r.trigger_kind == trig_grid && r.slot_id == 2; });
        require(it_0931 != rows.end() && it_0935 != rows.end() && it_0940 != rows.end(), "v4 grid rows present");

        // Bit 7 MUST be 0 on < 09:35:05 (including 09:35:00) and 1 on >= 09:35:05 when timely!
        require((it_0931->state_flags & flag_open5m_rclock_timely) == 0 &&
                (it_0935->state_flags & flag_open5m_rclock_timely) == 0 &&
                (it_0940->state_flags & flag_open5m_rclock_timely) != 0,
                "v4 flag_open5m_rclock_timely bit 7 gating exact");

        // Thin-book next-snap unlocked + exact extra_bp + pre sweeps + open_gap
        require((it_0935->state_flags & (flag_entry_next_buy_locked | flag_entry_next_sell_locked)) == 0,
                "v4 60k thin book unlocked");
        require(std::abs(it_0935->entry_buy_sweep_extra_bp - 66.66667f) < 0.1f,
                "v4 60k thin book exact partial VWAP extra_bp");
        require(std::abs(it_0935->pre_buy_sweep_25k_bp - 19.84127f) < 0.1f &&
                std::abs(it_0935->pre_buy_sweep_100k_bp - 66.66667f) < 0.1f &&
                it_0935->pre_buy_sweep_25k_bp < it_0935->pre_buy_sweep_100k_bp,
                "v4 pre_buy_sweep 25k/100k exact");
        require(std::abs(it_0935->pre_d10_ask_rmb - 60400.0f) < 1.0f &&
                std::abs(it_0935->entry_next_d10_ask_rmb - 60400.0f) < 1.0f,
                "v4 inherits PanelRowV3 pre_d10/entry_next_d10 fields");
        require(std::abs(it_0935->open_gap_rclock_bp - 200.0f) < 0.1f, "v4 open_gap_rclock_bp exact");

        // 5m wick ratios at 09:35: o=10.00, c=9.995, hi=10.50, lo=9.80, rng=0.70
        // upper = (10.50 - 10.00) / 0.70 = 0.7143; lower = (9.995 - 9.80) / 0.70 = 0.2786
        require(std::abs(it_0935->rclock_5m_upper_wick_ratio - 0.71429f) < 0.01f &&
                std::abs(it_0935->rclock_5m_lower_wick_ratio - 0.27857f) < 0.01f,
                "v4 rclock_5m wick ratios exact");
        // turn_5m = 300k, base_5m = 120k * 5/3 = 200k -> surge = 1.5
        require(std::abs(it_0935->rclock_5m_turn_surge_ratio - 1.5f) < 0.02f,
                "v4 rclock_5m_turn_surge_ratio exact");

        // Future truncation bit-identity across all 8 appended v4 columns & state_flags!
        std::vector<PanelSnapshot> trunc_stream;
        for (const auto& sn : stream) {
            if (std::max(sn.e, sn.r) <= 575 * minute) trunc_stream.push_back(sn);
        }
        std::vector<PanelRowV4> rows_tr;
        PanelDiag dg_tr{};
        extract_stock_panel_v4(s, 0, false, trunc_stream, rows_tr, dg_tr, nullptr, {}, &priors);
        auto it_0935_tr = std::find_if(rows_tr.begin(), rows_tr.end(), [](const PanelRowV4& r) { return r.trigger_kind == trig_grid && r.slot_id == 1; });
        require(it_0935_tr != rows_tr.end() &&
                std::memcmp(&it_0935_tr->pre_buy_sweep_25k_bp, &it_0935->pre_buy_sweep_25k_bp, 8 * sizeof(float)) == 0,
                "v4 future truncation bit-identity on all 8 appended cols");

        // Congestion day: all [09:30, 09:35] arrive after 09:35:05 -> bit 7 MUST stay 0!
        std::vector<PanelSnapshot> late_stream{
            make_2lvl_snap(570 * minute, 575 * minute + 10 * sec, 10.20, 9.99, 10.01, 2000, 10.11, 4000, 2000, 9.89, 4000, 0.0, 0.0)
        };
        std::vector<PanelRowV4> rows_late;
        PanelDiag dg_late{};
        extract_stock_panel_v4(s, 0, false, late_stream, rows_late, dg_late, nullptr, {}, &priors);
        auto it_late_0940 = std::find_if(rows_late.begin(), rows_late.end(), [](const PanelRowV4& r) { return r.trigger_kind == trig_grid && r.slot_id == 2; });
        require(it_late_0940 != rows_late.end() && (it_late_0940->state_flags & flag_open5m_rclock_timely) == 0 &&
                dg_late.open5m_untimely_stocks == 1,
                "v4 congested [09:30,09:35] keeps bit 7 == 0");

        // r_null drop inside [09:30, 09:35] -> bit 7 MUST stay 0!
        std::vector<PanelSnapshot> drop_stream = stream;
        drop_stream.push_back(make_2lvl_snap(572 * minute, missing, 10.20, 9.99, 10.01, 2000, 10.11, 4000, 2000, 9.89, 4000, 1e5, 1e4));
        std::vector<PanelRowV4> rows_drop;
        PanelDiag dg_drop{};
        extract_stock_panel_v4(s, 0, false, drop_stream, rows_drop, dg_drop, nullptr, {}, &priors);
        auto it_drop_0940 = std::find_if(rows_drop.begin(), rows_drop.end(), [](const PanelRowV4& r) { return r.trigger_kind == trig_grid && r.slot_id == 2; });
        require(it_drop_0940 != rows_drop.end() && (it_drop_0940->state_flags & flag_open5m_rclock_timely) == 0,
                "v4 r_null in [09:30,09:35] keeps bit 7 == 0");

        // Unopened stock (open_px missing) -> open_gap_rclock_bp is NaN!
        PanelSnapshot unopen = make_2lvl_snap(574 * minute, 574 * minute + 10 * ms, 0.0, 9.99, 10.01, 2000, 10.11, 4000, 2000, 9.89, 4000, 0.0, 0.0);
        unopen.open = missing;
        std::vector<PanelRowV4> rows_uo;
        PanelDiag dg_uo{};
        extract_stock_panel_v4(s, 0, true, {unopen}, rows_uo, dg_uo, nullptr, {}, &priors);
        require(std::isnan(rows_uo[0].open_gap_rclock_bp) &&
                std::isnan(rows_uo[0].rclock_5m_upper_wick_ratio) &&
                std::isnan(rows_uo[0].rclock_5m_turn_surge_ratio),
                "v4 halted/unopened emits NaN for gap and 5m metrics");
    }

    // 3. R1-CPP-2 v1.1: 14:55:00 PM bound, 3s-normalized (15.0, 1.00, 100k, 30s) turnover, 65/95bp pulse, isolated cooldowns, 64/32 caps.
    {
        auto make_flat = [](I e, I r, double mid, double ct, double cv,
                            double ask_q = 1000.0, double bid_q = 1000.0) {
            PanelSnapshot s{};
            s.e = e; s.r = r; s.open = 100 * scale;
            s.last = static_cast<I>(std::llround(mid * scale));
            s.turnover = static_cast<I>(std::llround(ct * scale));
            s.volume = static_cast<I>(std::llround(cv * scale));
            for (int k = 0; k < 10; ++k) {
                s.levels[0][k] = {static_cast<I>(std::llround((mid + 0.05 + k * 0.01) * scale)),
                                  static_cast<I>(std::llround(ask_q * scale))};
                s.levels[1][k] = {static_cast<I>(std::llround((mid - 0.05 - k * 0.01) * scale)),
                                  static_cast<I>(std::llround(bid_q * scale))};
            }
            s.total_qty = {static_cast<I>(std::llround(10.0 * ask_q * scale)),
                           static_cast<I>(std::llround(10.0 * bid_q * scale))};
            return s;
        };

        // 3a. Tightened (15.0, 1.00, 100k, 30s) boundaries + 14:55:00 PM upper bound + large-cap quiet.
        const Stock s_small{"000001", "XSHE.main", 1000, 110 * scale, 90 * scale, false};
        const Stock s_large{"600001", "XSHG.main", 5000, 110 * scale, 90 * scale, false};
        const PanelV4StockPriors p_80k{100.0, 80'000.0};
        const PanelV4StockPriors p_120k{100.0, 120'000.0};
        const PanelV4StockPriors p_600k{100.0, 600'000.0};
        const PanelV4StockPriors p_small{100.0, 100'000.0};
        const PanelV4StockPriors p_large{100.0, 5'000'000.0};

        auto run_turn_spike = [&](const Stock& st, const PanelV4StockPriors& pr,
                                  double step_ct, double spike_ct) {
            std::vector<PanelSnapshot> stream;
            double ct = 0.0, cv = 0.0;
            for (I t = 570 * minute; t <= 576 * minute; t += 3 * sec) {
                ct += step_ct; cv += step_ct / 100.0;
                stream.push_back(make_flat(t, t + 10 * ms, 100.0, ct, cv));
            }
            stream.push_back(make_flat(576 * minute + 3 * sec, 576 * minute + 3 * sec + 10 * ms,
                                       100.0, ct + spike_ct, cv + spike_ct / 100.0));
            std::vector<PanelRowV4> rows;
            PanelDiag dg{};
            extract_stock_panel_v4(st, 0, false, stream, rows, dg, nullptr, {}, &pr);
            return dg;
        };

        // prior_t3m=80k (<100k floor): 99k blocked, 100.1k fires.
        require(run_turn_spike(s_small, p_80k, 2'000.0, 99'000.0).wakeup_turnover == 0 &&
                run_turn_spike(s_small, p_80k, 2'000.0, 100'100.0).wakeup_turnover == 1,
                "v4 abs_floor=100k boundary exact");
        // prior_t3m=600k (1.00 * prior_t3m dominates): 599k blocked, 601k fires.
        require(run_turn_spike(s_small, p_600k, 2'000.0, 599'000.0).wakeup_turnover == 0 &&
                run_turn_spike(s_small, p_600k, 2'000.0, 601'000.0).wakeup_turnover == 1,
                "v4 prior_t3m_frac=1.00 boundary exact");
        // base_turn_3s=20k (15.0 * 20k = 300k dominates 100k): 290k blocked, 305k fires.
        require(run_turn_spike(s_small, p_small, 20'000.0, 290'000.0).wakeup_turnover == 0 &&
                run_turn_spike(s_small, p_small, 20'000.0, 305'000.0).wakeup_turnover == 1,
                "v4 rate_mult=15.0 boundary exact");
        // Large-cap prior_t3m=5M stays quiet at 650k.
        require(run_turn_spike(s_large, p_large, 2'000.0, 650'000.0).wakeup_turnover == 0,
                "v4 large-cap 650k stays quiet under prior_t3m=5M");
        // PM 14:55:00 upper bound fires with spike >= 120k (for prior_t3m=120k).
        {
            std::vector<PanelSnapshot> sm_stream;
            double ct = 0.0, cv = 0.0;
            for (I t = 570 * minute; t <= 576 * minute; t += 3 * sec) {
                ct += 2000.0; cv += 20.0;
                sm_stream.push_back(make_flat(t, t + 10 * ms, 100.0, ct, cv));
            }
            sm_stream.push_back(make_flat(576 * minute + 3 * sec, 576 * minute + 3 * sec + 10 * ms,
                                          100.0, ct + 125'000.0, cv + 1250.0));
            sm_stream.push_back(make_flat(895 * minute - 3 * sec - 10 * ms, 895 * minute - 3 * sec,
                                          100.0, ct + 130'000.0, cv + 1300.0));
            sm_stream.push_back(make_flat(895 * minute, 895 * minute,
                                          100.0, ct + 255'000.0, cv + 2550.0));
            std::vector<PanelRowV4> sm_rows;
            PanelDiag sm_dg{};
            extract_stock_panel_v4(s_small, 0, false, sm_stream, sm_rows, sm_dg, nullptr, {}, &p_120k);
            require(sm_dg.wakeup_turnover == 2 && sm_dg.wakeup_off_rows == 2,
                    "v4 125k spike wakes up AND 14:55:00 PM bound fires");
        }

        // 3b. Board-stratified 3s price pulse: +75bp fires on 10% board (65bp) and NOT on 20% board (95bp); +100bp fires on 20%.
        const Stock s_20{"688001", "XSHG.star", 1000, 120 * scale, 80 * scale, false};
        std::vector<PanelSnapshot> p_stream;
        double ct = 0.0, cv = 0.0;
        for (I t = 570 * minute; t <= 576 * minute; t += 3 * sec) {
            ct += 1000.0; cv += 10.0;
            p_stream.push_back(make_flat(t, t + 10 * ms, 100.0, ct, cv));
        }
        p_stream.push_back(make_flat(576 * minute + 3 * sec, 576 * minute + 3 * sec + 10 * ms, 100.75, ct + 1000.0, cv + 10.0));
        std::vector<PanelRowV4> r10, r20;
        PanelDiag d10{}, d20{};
        extract_stock_panel_v4(s_small, 0, false, p_stream, r10, d10, nullptr, {}, &p_small);
        extract_stock_panel_v4(s_20, 0, false, p_stream, r20, d20, nullptr, {}, &p_small);
        require(d10.wakeup_price_pulse == 1 && d20.wakeup_price_pulse == 0,
                "v4 +75bp 3s pulse fires on 10% board and NOT on 20% board");
        p_stream.push_back(make_flat(576 * minute + 6 * sec, 576 * minute + 6 * sec + 10 * ms, 101.80, ct + 2000.0, cv + 20.0));
        r20.clear(); d20 = {};
        extract_stock_panel_v4(s_20, 0, false, p_stream, r20, d20, nullptr, {}, &p_small);
        require(d20.wakeup_price_pulse == 1, "v4 +100bp 3s pulse fires on 20% board");

        // 3c. 15s debounce & 64 offensive safety cap
        std::vector<PanelSnapshot> cap_stream;
        ct = 0.0; cv = 0.0;
        for (I t = 570 * minute; t <= 575 * minute; t += 3 * sec) {
            ct += 1000.0; cv += 10.0;
            cap_stream.push_back(make_flat(t, t + 10 * ms, 100.0, ct, cv));
        }
        for (int i = 0; i < 80; ++i) {
            const I tb = 576 * minute + 3 * sec + i * 18 * sec;
            ct += 1000.0; cv += 10.0;
            cap_stream.push_back(make_flat(tb - 3 * sec, tb - 3 * sec + 10 * ms, 100.0, ct, cv));
            ct += 1000.0; cv += 10.0;
            cap_stream.push_back(make_flat(tb, tb + 10 * ms, 100.80, ct, cv));
            // Revert -79.4bp at +6s (inside 15s debounce): must be suppressed!
            ct += 1000.0; cv += 10.0;
            cap_stream.push_back(make_flat(tb + 6 * sec, tb + 6 * sec + 10 * ms, 100.0, ct, cv));
        }
        std::vector<PanelRowV4> cap_rows;
        PanelDiag cap_dg{};
        extract_stock_panel_v4(s_small, 0, false, cap_stream, cap_rows, cap_dg, nullptr, {}, &p_small);
        require(cap_dg.wakeup_off_rows == 64 && cap_dg.wakeup_price_pulse == 64 && cap_dg.wakeup_turnover == 0,
                "v4 offensive wakeup cap == 64 with 15s debounce");

        // 3d. 6s r-jitter window normalization: 150k / 5.995s -> 75.06k (<100k, quiet); 210k / 5.995s -> 105.09k (>=100k, fires).
        auto run_jitter = [&](double step1_rmb, double step2_rmb) {
            std::vector<PanelSnapshot> jstream;
            double jct = 0.0, jcv = 0.0;
            for (I t = 570 * minute; t <= 575 * minute + 57 * sec; t += 3 * sec) {
                jct += 2000.0; jcv += 20.0;
                jstream.push_back(make_flat(t, t + 10 * ms, 100.0, jct, jcv));
            }
            jct += step1_rmb; jcv += step1_rmb / 100.0;
            jstream.push_back(make_flat(576 * minute, 576 * minute + 10 * ms, 100.0, jct, jcv));
            // 5ms earlier receipt pushes eff_k - eff_{k-1} to 2.995s -> k_3s falls back to 09:35:57.010 (dt_s = 5.995s).
            jct += step2_rmb; jcv += step2_rmb / 100.0;
            jstream.push_back(make_flat(576 * minute + 3 * sec, 576 * minute + 3 * sec + 5 * ms, 100.0, jct, jcv));
            std::vector<PanelRowV4> jrows;
            PanelDiag jdg{};
            extract_stock_panel_v4(s_small, 0, false, jstream, jrows, jdg, nullptr, {}, &p_small);
            return jdg;
        };
        require(run_jitter(75'000.0, 75'000.0).wakeup_turnover == 0,
                "v4 6s r-jitter window normalizes 150k/5.995s to 75.1k and stays quiet");
        require(run_jitter(90'000.0, 120'000.0).wakeup_turnover == 1,
                "v4 6s r-jitter window normalizes 210k/5.995s to 105.1k and fires");

        // 3e. Independent per-channel cooldown: turnover=30s isolated from price_pulse/l10_imb=15s.
        {
            std::vector<PanelSnapshot> iso;
            double ict = 0.0, icv = 0.0;
            for (I t = 570 * minute; t <= 576 * minute; t += 3 * sec) {
                ict += 1000.0; icv += 10.0;
                iso.push_back(make_flat(t, t + 10 * ms, 100.0, ict, icv));
            }
            const I t0 = 576 * minute + 3 * sec;
            // t0: turnover spike -> fires turnover ONLY.
            ict += 150'000.0; icv += 1500.0;
            iso.push_back(make_flat(t0, t0 + 10 * ms, 100.0, ict, icv));
            // t0 + 18s (<30s): turnover spike + +75bp pulse -> fires price_pulse ONLY (turnover suppressed).
            ict += 150'000.0; icv += 1500.0;
            iso.push_back(make_flat(t0 + 18 * sec, t0 + 18 * sec + 10 * ms, 100.75, ict, icv));
            // t0 + 21s: revert mid to 100.0 inside 15s pulse cooldown so 30s adverse move stays < 110bp.
            ict += 1000.0; icv += 10.0;
            iso.push_back(make_flat(t0 + 21 * sec, t0 + 21 * sec + 10 * ms, 100.0, ict, icv));
            // t0 + 27s (27s < 30s turn, 9s < 15s pulse): BOTH blocked.
            ict += 150'000.0; icv += 1500.0;
            iso.push_back(make_flat(t0 + 27 * sec, t0 + 27 * sec + 10 * ms, 100.75, ict, icv));
            // t0 + 30s (30s >= 30s turn, 12s < 15s pulse): turnover fires independently!
            ict += 150'000.0; icv += 1500.0;
            iso.push_back(make_flat(t0 + 30 * sec, t0 + 30 * sec + 10 * ms, 100.0, ict, icv));
            // t0 + 36s (18s >= 15s pulse, 6s < 30s turn): l10_imb (+0.90) fires independently while turnover blocked!
            ict += 150'000.0; icv += 1500.0;
            iso.push_back(make_flat(t0 + 36 * sec, t0 + 36 * sec + 10 * ms, 100.0, ict, icv, 100.0, 1900.0));

            std::vector<PanelRowV4> irows;
            PanelDiag idg{};
            extract_stock_panel_v4(s_small, 0, false, iso, irows, idg, nullptr, {}, &p_small);
            auto find_at = [&](I t) {
                return std::find_if(irows.begin(), irows.end(),
                                    [t](const PanelRowV4& r) { return r.decision_at_ns == t; });
            };
            const auto r_t0 = find_at(t0 + 10 * ms);
            const auto r_t18 = find_at(t0 + 18 * sec + 10 * ms);
            const auto r_t27 = find_at(t0 + 27 * sec + 10 * ms);
            const auto r_t30 = find_at(t0 + 30 * sec + 10 * ms);
            const auto r_t36 = find_at(t0 + 36 * sec + 10 * ms);
            require(r_t0 != irows.end() && r_t0->trigger_kind == trig_wake_turnover &&
                    r_t18 != irows.end() && r_t18->trigger_kind == trig_wake_price_pulse &&
                    r_t27 == irows.end() &&
                    r_t30 != irows.end() && r_t30->trigger_kind == trig_wake_turnover &&
                    r_t36 != irows.end() && r_t36->trigger_kind == trig_wake_l10_imb &&
                    idg.wakeup_turnover == 2 && idg.wakeup_price_pulse == 1 && idg.wakeup_l10_imb == 1 &&
                    idg.wakeup_off_rows == 4,
                    "v4 per-channel cooldown isolates 30s turnover from 15s pulse/l10_imb");
        }
    }
}

void l2_v3_contract() {
    // 1. Verify spec_with_intervals & merge_time_intervals_sec never bridge lunch and stay <= 48 intervals.
    std::vector<TimeIntervalSec> raw_ivs;
    for (int i = 0; i < 40; ++i) {
        raw_ivs.push_back({34200 + i * 150, 34200 + i * 150 + 75}); // AM sparse
    }
    raw_ivs.push_back({41325, 41400}); // 11:28:45..11:30:00
    raw_ivs.push_back({46725, 46860}); // 12:58:45..13:01:00 (must NOT merge across lunch!)
    for (int i = 0; i < 30; ++i) {
        raw_ivs.push_back({47100 + i * 180, 47100 + i * 180 + 75}); // PM sparse
    }
    raw_ivs.push_back({53625, 53700}); // 14:53:45..14:55:00
    const auto merged = merge_time_intervals_sec(raw_ivs, 48);
    require(!merged.empty() && merged.size() <= 48, "merged intervals bounded <= 48");
    for (std::size_t i = 0; i + 1 < merged.size(); ++i) {
        require(!(merged[i].end_s > 41400 && merged[i].start_s < 46725), "lunch gap preserved");
        require(merged[i].end_s <= merged[i + 1].start_s, "merged intervals sorted & non-overlapping");
    }
    std::array<Stock, 1> sh_pool{Stock{"600001", "XSHG.main", 1000, 11 * scale, 9 * scale, false}};
    const auto q_v3 = spec_with_intervals(day, "cutoff_order", sh_pool, 34125, 53700, merged).dump();
    int rc = 1;
    const std::string sql_v3 = doris_select(q_v3.data(), q_v3.size(), &rc);
    require(!rc && sql_v3.size() < 16384 && sql_v3.find("CASE WHEN") != std::string::npos &&
            sql_v3.find("14:55:00") != std::string::npos &&
            sql_v3.find(" OR ") == std::string::npos &&
            sql_v3.find("ORDER BY") == std::string::npos &&
            sql_v3.find(" IN ") == std::string::npos, "l2_v3 SQL shape valid and covers 14:55:00");

    // 2. XSHG 300ms cushion vs XSHE 0ms, XSHG active parent reconstruction, overlapping 15s windows, & outage NaN.
    const I t1 = 575 * minute;             // 09:35:00
    const I t2 = 575 * minute + 15 * sec;  // 09:35:15 (overlaps [t1-75s, t1))
    const I t3 = 895 * minute;             // 14:55:00 (outage/empty test)
    const std::array<L2DecisionTarget, 3> tgts{
        L2DecisionTarget{t1, 1, trig_grid},
        L2DecisionTarget{t2, 1, trig_wake_turnover},
        L2DecisionTarget{t3, 17, trig_grid},
    };
    const Stock sh{"600001", "XSHG.main", 1000, 11 * scale, 9 * scale, false};
    const Stock sz{"000001", "XSHE.main", 1000, 11 * scale, 9 * scale, false};

    std::vector<CutoffL2Event> orders, trades, cancels;
    // Event at t1 - 200ms (e == r): DROPPED on XSHG by 300ms cushion, KEPT on XSHE!
    // Use 10.01 so XSHE parent bucket stays distinct from id=502's 30k @ 10.00 in the same second.
    orders.push_back(CutoffL2Event{t1 - 200 * ms, t1 - 200 * ms, 1, 900, 0,
                                   static_cast<I>(std::llround(10.01 * scale)), 20000, Kind::order, 0, 'L'});
    // Active BUY order 500 on XSHG at t1 - 350ms (e == r, passes 300ms cushion -> avail = t1 - 50ms <= t1):
    //   Immediate full fill of 4000 sh @ 10.00 = 40,000 RMB (NO l2.order!) + partial fill 2000 sh @ 10.00 (20,000 RMB)
    //   Wait: use TWO active orders:
    //     id=501: trades ONLY (no l2.order), 6000 sh @ 10.00 = 60,000 RMB (>= 50k large BUY parent!)
    trades.push_back(CutoffL2Event{t1 - 5 * sec, t1 - 5 * sec, 1, 501, 10, 10 * scale, 6000, Kind::trade, 0, 'L'});
    //     id=502: partial trade 3000 sh @ 10.00 (30k) + residual pure-limit l2.order 3000 sh @ 10.00 (30k) = 60k large SELL? No, make BUY 60k!
    trades.push_back(CutoffL2Event{t1 - 350 * ms, t1 - 350 * ms, 1, 502, 11, 10 * scale, 3000, Kind::trade, 0, 'L'});
    orders.push_back(CutoffL2Event{t1 - 350 * ms, t1 - 350 * ms, 1, 502, 0, 10 * scale, 3000, Kind::order, 0, 'L'});
    //     Unfilled resting limit SELL spoof: 1000 sh @ 10.00 (10k), canceled in 200ms (NO trade!)
    orders.push_back(CutoffL2Event{t1 - 10 * sec, t1 - 10 * sec, 1, 600, 0, 10 * scale, 1000, Kind::order, 1, 'L'});
    cancels.push_back(CutoffL2Event{t1 - 10 * sec + 200 * ms, t1 - 10 * sec + 200 * ms, 1, 600, 0, missing, 1000, Kind::cancel, 1, 'L'});
    //     Residual FAK cancel on id=502 at +10ms (had_trade_before == true!) -> MUST NOT count as <1s spoof!
    cancels.push_back(CutoffL2Event{t1 - 340 * ms, t1 - 340 * ms, 1, 502, 0, missing, 3000, Kind::cancel, 0, 'L'});

    std::vector<CutoffL2Row> sh_rows, sz_rows;
    CutoffL2Diag sh_dg{}, sz_dg{};
    extract_stock_l2_windows(sh, 0, false, tgts, orders, trades, cancels, sh_rows, sh_dg);
    extract_stock_l2_windows(sz, 0, false, tgts, orders, trades, cancels, sz_rows, sz_dg);

    require(sh_rows.size() == 3 && sz_rows.size() == 3, "emits 1 row per target");
    require(sh_rows[1].trigger_kind == trig_wake_turnover, "trigger_kind preserved at byte 22");
    require(sh_dg.xshg_cushion_dropped >= 1 && sz_dg.xshg_cushion_dropped == 0,
            "XSHG 300ms cushion drops t1-200ms order while XSHE keeps it");
    require(sh_rows[0].max_l2_available_at_ns == t1 - 40 * ms &&
            sh_rows[0].max_l2_available_at_ns <= t1,
            "XSHG max_l2_available_at_ns includes +300ms cushion");
    require(sh_dg.xshg_active_parents_reconstructed >= 2, "XSHG active parents reconstructed");
    // On XSHG at t1: large_buy = 60k (id 501) + 60k (id 502) = 120k; large_sell = 0 -> ratio = 120k / 130k = 0.9231!
    // total_limit_order_rmb = 120k + 10k (id 600) = 130k; spoof_rmb = 10k (id 502 cancel stripped!) -> 10k/140k = 0.0714!
    require(std::abs(sh_rows[0].l2_pre60s_parent_order_net_buy_ratio - (120000.0f / 130000.0f)) < 1e-3f,
            "XSHG parent_order_net_buy_ratio exact with zero double counting");
    require(std::abs(sh_rows[0].l2_pre60s_cancel_age_lt1s_limit_spoof_share - (10000.0f / 140000.0f)) < 1e-3f,
            "XSHG <1s spoof excludes FAK traded residual");
    require(sh_dg.lt1s_limit_spoof_cancels == 2, "only unfilled id 600 counted as spoof across t1 & t2");
    // On XSHE at t1: id 900 (200.2k BUY @ 10.01) IS included (no 300ms cushion), id 501 (trades only) NOT reconstructed as limit order.
    require(std::abs(sz_rows[0].l2_pre60s_parent_order_net_buy_ratio - (200200.0f / 210200.0f)) < 1e-3f,
            "XSHE does not double-count active trades as limit orders");
    // Outage / empty target t3 -> valid_mask=0 and NaN
    require(sh_rows[2].valid_mask == 0 && std::isnan(sh_rows[2].l2_pre60s_parent_order_net_buy_ratio),
            "empty/outage L2 v3 target emits valid_mask=0 and NaN");

    // Future truncation bit-identity on t1
    auto ord_fut = orders;
    ord_fut.push_back(CutoffL2Event{t1 + 5 * sec, t1 + 5 * sec, 1, 777, 0, 10 * scale, 50000, Kind::order, 1, 'L'});
    std::vector<CutoffL2Row> sh_fut;
    CutoffL2Diag sh_dg_fut{};
    extract_stock_l2_windows(sh, 0, false, tgts, ord_fut, trades, cancels, sh_fut, sh_dg_fut);
    require(std::memcmp(&sh_rows[0], &sh_fut[0], sizeof(CutoffL2Row)) == 0,
            "L2 v3 future truncation bit-identity on t1");
}

void panel_v5_opening_anchor_093505_contract() {
    Stock st{"300750", "XSHE.chinext", 5000, 120 * scale, 80 * scale, false};
    auto mk_snap = [&](I e, I r, double bid1, double ask1, std::int64_t vol_sh) {
        PanelSnapshot s{};
        s.e = e; s.r = r;
        s.open = static_cast<I>(std::llround(100.0 * scale));
        s.last = static_cast<I>(std::llround(0.5 * (bid1 + ask1) * scale));
        s.volume = vol_sh * scale;
        s.turnover = static_cast<I>(std::llround(s.last * static_cast<double>(vol_sh)));
        s.total_qty[0] = 5000 * scale;
        s.total_qty[1] = 5000 * scale;
        for (int k = 0; k < 10; ++k) {
            s.levels[0][k] = Level{static_cast<I>(std::llround((ask1 + 0.01 * k) * scale)), 500 * scale};
            s.levels[1][k] = Level{static_cast<I>(std::llround((bid1 - 0.01 * k) * scale)), 500 * scale};
        }
        return s;
    };
    std::vector<PanelSnapshot> raw{
        mk_snap(570 * minute, 570 * minute + 500 * ms, 99.99, 100.01, 1000),
        mk_snap(574 * minute + 59 * sec, 575 * minute + 1 * sec, 100.09, 100.11, 5000),
        mk_snap(575 * minute + 4 * sec, 575 * minute + 5 * sec, 100.19, 100.21, 6000),
        mk_snap(575 * minute + 8 * sec, 575 * minute + 9 * sec, 100.29, 100.31, 7000),
    };
    std::vector<PanelRowV4> out;
    PanelDiag dg{};
    PanelV4StockPriors priors{1'000'000.0, 100.0};
    extract_stock_panel_v5(st, 0, false, raw, out, dg, nullptr, {}, &priors);
    require(out.size() >= n_decision_cutoffs_v5, "v5 emits at least 19 grid rows");
    require(out[1].decision_at_ns == 575 * minute && out[1].slot_id == 1, "slot 1 is 09:35:00");
    require((out[1].state_flags & flag_open5m_rclock_timely) == 0, "09:35:00 does NOT carry open5m timely flag");
    require(out[2].decision_at_ns == open5m_timely_cutoff_ns && out[2].slot_id == opening_anchor_slot_v5_id,
            "slot 2 is 09:35:05");
    require((out[2].state_flags & flag_open5m_rclock_timely) != 0, "09:35:05 carries open5m timely flag");
    require(std::abs(out[2].pre_bid1 - 100.19f) < 1e-2f, "09:35:05 uses causal <=09:35:05 bid1");
    require(out[2].entry_next_snap_avail_ns >= 575 * minute + 8 * sec, "09:35:05 entry taker uses >=09:35:08 snapshot");
    require(std::abs(out[2].entry_next_snap_ask1 - 100.31f) < 1e-2f, "09:35:05 entry taker ask1 matches 09:35:08");
}

}
int main() {
    time_contract();
    book_contract();
    sse_contract();
    reader_contract();
    panel_contract();
    cutoff_l2_contract();
    xshg_cutoff_l2_contract();
    panel_v3_contract();
    panel_v4_contract();
    l2_v3_contract();
    panel_v5_opening_anchor_093505_contract();
    std::cout<<"clock, book (1000 random ladders), SSE, gateway, fullday panel v2/v3/v4/v5 and cutoff L2 v2/v3 (XSHE+XSHG) contracts passed\n";
}
