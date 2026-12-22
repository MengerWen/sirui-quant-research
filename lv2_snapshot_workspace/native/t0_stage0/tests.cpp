#include "reader.hpp"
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
    // 1. Single-pass sequential snapshot_panel SQL & width contract (zero OR intervals, zero split queries)
    std::array<Stock, 2> pool{stock, Stock{"688001", "XSHG.star.other", 200, 120 * scale, 80 * scale, false}};
    const auto p_spec = spec(day, "snapshot_panel", pool, static_cast<int>(panel_fetch_start / sec), t0::close / sec + 1);
    require(p_spec["columns"].size() == 51, "snapshot_panel column count");
    const auto p_json = p_spec.dump();
    int rc = 1;
    const std::string p_sql = doris_select(p_json.data(), p_json.size(), &rc);
    require(!rc && p_sql.find("FROM snapshot") != std::string::npos &&
            p_sql.find("09:24:00") != std::string::npos &&
            p_sql.find("ORDER BY") == std::string::npos &&
            p_sql.find(" IN ") == std::string::npos &&
            p_sql.find(" OR ") == std::string::npos, "single-pass snapshot_panel SQL contract");

    // Verify snapshot_panel width budget (calibrated to real 580 B/row Doris decimal(30,6) wire width, <= 64 MiB/page)
    std::vector<Stock> dense_pool;
    for (int i = 0; i < 80; ++i) {
        char buf[8];
        std::snprintf(buf, sizeof(buf), "60%04d", i);
        dense_pool.push_back(Stock{buf, "XSHG.main", 5000, 11 * scale, 9 * scale, false});
    }
    const auto w_panel = width(dense_pool, "snapshot_panel");
    require(w_panel >= 16 && w_panel <= 32, "snapshot_panel width batch sizing");

    // 2. Exit clock transition contract across AM, 11:29 clamp, lunch break, and 14:56 cap
    require(exit_decision_ns(571 * minute, 0) == 586 * minute, "09:31 +15m");
    require(exit_decision_ns(635 * minute, 2) == 785 * minute, "10:35 +60m crosses lunch to 13:05");
    require(exit_decision_ns(680 * minute, 0) == 785 * minute, "11:20 +15m crosses lunch to 13:05");
    require(exit_decision_ns(674 * minute + 30 * sec, 0) == 689 * minute, "11:14:30 +15m clamps to 11:29");
    require(exit_decision_ns(855 * minute, 2) == 896 * minute, "14:15 +60m caps at 14:56");
    require(exit_decision_ns(575 * minute, 3) == 689 * minute, "AM session exit == 11:29");
    require(exit_decision_ns(785 * minute, 3) == 896 * minute, "PM session exit == 14:56");
    for (I t_sample : {571 * minute, 575 * minute, 680 * minute, 685 * minute, 785 * minute, 875 * minute, 890 * minute}) {
        for (std::size_t h = 0; h < n_exit_horizons; ++h) {
            require(t_sample + 60 * sec < exit_decision_ns(t_sample, h), "five-timestamp strict inequality");
        }
    }

    // 2b. Causal backward diurnal slot assignment (R1-2: strictly <= t_dec, 09:30..09:31 clamped to 0)
    require(nearest_diurnal_slot((9 * 60 + 30) * minute) == 0, "09:30 clamps to slot 0");
    require(nearest_diurnal_slot((9 * 60 + 34) * minute + 59 * sec) == 0, "09:34:59 maps to 09:31");
    require(nearest_diurnal_slot((9 * 60 + 35) * minute) == 1, "09:35 exact maps to slot 1");
    require(nearest_diurnal_slot((10 * 60 + 13) * minute) == 5, "10:13 strictly backward to 10:05 (not 10:20)");
    require(nearest_diurnal_slot((10 * 60 + 19) * minute + 59 * sec) == 5, "10:19:59 strictly backward to 10:05");
    require(nearest_diurnal_slot((10 * 60 + 20) * minute) == 6, "10:20 exact maps to slot 6");
    require(nearest_diurnal_slot((13 * 60 + 2) * minute) == 10, "13:02 strictly backward to 11:20");
    require(nearest_diurnal_slot((14 * 60 + 49) * minute) == 15, "14:49 strictly backward to 14:35");

    // 3. R-clock causality, book slope monotonicity, (t, t+60s] VWAP, wakeup & future truncation bit-identity.
    auto make_snap = [](I e, I r, double bid1, double ask1, double step_bp, double level_qty,
                        double turnover_rmb, double vol_sh, double cbuy_rmb, double csell_rmb) {
        PanelSnapshot s{};
        s.e = e;
        s.r = r;
        s.open = 100 * scale;
        s.last = static_cast<I>(std::llround(0.5 * (bid1 + ask1) * scale));
        s.cancel = {static_cast<I>(std::llround(cbuy_rmb * scale)),
                    static_cast<I>(std::llround(csell_rmb * scale))};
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

    const Stock star_stock{"688001", "XSHG.star.other", 500, 120 * scale, 80 * scale, false};
    std::vector<PanelSnapshot> stream;
    double cum_turn = 100'000.0, cum_vol = 1'000.0, cum_cb = 10'000.0, cum_cs = 10'000.0;
    for (I t = 570 * minute; t <= 575 * minute; t += 3 * sec) {
        cum_turn += 5'000.0;
        cum_vol += 50.0;
        cum_cb += 500.0;
        cum_cs += 1'500.0;
        stream.push_back(make_snap(t, t + 20 * ms, 99.95, 100.05, 5.0, 1000.0, cum_turn, cum_vol, cum_cb, cum_cs));
    }
    // R=NULL snapshot right before 09:35:00 with absurd quotes (must be discarded)
    stream.push_back(make_snap(574 * minute + 59 * sec, missing, 50.0, 150.0, 50.0, 10.0, cum_turn, cum_vol, cum_cb, cum_cs));
    // Delayed snapshot with E <= 09:35:00, R = 09:35:00.500 > 09:35:00 (must NOT be visible at 09:35:00)
    stream.push_back(make_snap(574 * minute + 59 * sec + 500 * ms, 575 * minute + 500 * ms,
                               95.0, 105.0, 80.0, 50.0, cum_turn + 1'000.0, cum_vol + 10.0, cum_cb, cum_cs));
    const double turn_at_0935_e = cum_turn;
    const double vol_at_0935_e = cum_vol;
    stream.push_back(make_snap(575 * minute + 30 * sec, 575 * minute + 30 * sec + 10 * ms,
                               101.20, 101.30, 5.0, 1000.0, turn_at_0935_e + 202'500.0, vol_at_0935_e + 2'000.0, cum_cb, cum_cs));
    cum_turn = turn_at_0935_e + 902'500.0;
    cum_vol = vol_at_0935_e + 7'000.0;
    stream.push_back(make_snap(576 * minute + ms, 576 * minute + 10 * ms,
                               140.0, 140.10, 5.0, 1000.0, cum_turn, cum_vol, cum_cb, cum_cs));
    stream.push_back(make_snap(577 * minute + 9 * sec, 577 * minute + 9 * sec + 20 * ms,
                               101.0, 101.10, 5.0, 1000.0, cum_turn + 10'000.0, cum_vol + 100.0, cum_cb, cum_cs));
    const I t_wake_expected = 577 * minute + 12 * sec + 50 * ms;
    stream.push_back(make_snap(577 * minute + 12 * sec, t_wake_expected,
                               101.15, 101.25, 5.0, 1000.0, cum_turn + 650'000.0, cum_vol + 6'400.0, cum_cb, cum_cs));

    std::vector<PanelRow> full_rows;
    PanelDiag diag_full{};
    extract_stock_panel(star_stock, 7, false, stream, full_rows, diag_full);
    require(diag_full.r_null_dropped == 1 && diag_full.stale_oop_dropped >= 1, "R=null and out-of-order dropped");
    require(diag_full.grid_rows == 16 && diag_full.wakeup_rows == 1 && diag_full.wakeup_turnover == 1, "wakeup fired once");

    // Verify wakeup at 09:37:12.050 maps strictly backward to slot 1 (09:35)
    auto it_wake = std::find_if(full_rows.begin(), full_rows.end(),
                                [](const PanelRow& r) { return r.trigger_kind != trig_grid; });
    require(it_wake != full_rows.end() && it_wake->slot_id == 1, "wakeup slot strictly backward");

    // Verify 09:35 row (slot 1)
    auto it_0935 = std::find_if(full_rows.begin(), full_rows.end(),
                                [](const PanelRow& r) { return r.trigger_kind == trig_grid && r.slot_id == 1; });
    require(it_0935 != full_rows.end(), "found 09:35 row");
    require(it_0935->max_feature_available_at_ns == 574 * minute + 57 * sec + 20 * ms,
            "09:35 strictly excluded R=09:35:00.020 and R=09:35:00.500");
    require(std::abs(it_0935->pre_bid1 - 99.95f) < 1e-4f && std::abs(it_0935->pre_ask1 - 100.05f) < 1e-4f,
            "09:35 pre quotes ignored R=null and delayed packets");
    require(std::abs(it_0935->entry_1m_vwap - 101.25f) < 1e-3f &&
            std::abs(it_0935->entry_1m_volume - 2000.0f) < 1e-2f,
            "09:35 next-1m incremental VWAP exact");

    // 4. Real L10 imbalance wakeup when L1 is flat (0.0) but L2..L10 ask liquidity collapses
    std::vector<PanelSnapshot> l10_stream;
    double lt = 100'000.0, lv = 1'000.0;
    for (I t = 570 * minute; t <= 576 * minute; t += 3 * sec) {
        lt += 1'000.0;
        lv += 10.0;
        auto s = make_snap(t, t + 10 * ms, 99.95, 100.05, 5.0, 1000.0, lt, lv, 0.0, 0.0);
        // Make L1..L10 balanced (l1_imb == 0.0, l10_imb == 0.0)
        for (int k = 0; k < 10; ++k) {
            s.levels[0][k].qty = 1000 * scale;
            s.levels[1][k].qty = 1000 * scale;
        }
        s.total_qty = {10000 * scale, 10000 * scale};
        l10_stream.push_back(s);
    }
    // At 09:36:03: keep L1 completely flat (1000 vs 1000 -> l1_imb == 0.0), drain ask L2..L10 to 50 each & boost bid L2..L10 to 5000!
    {
        I t = 576 * minute + 3 * sec;
        auto s = make_snap(t, t + 10 * ms, 99.95, 100.05, 5.0, 1000.0, lt + 1'000.0, lv + 10.0, 0.0, 0.0);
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
    extract_stock_panel(star_stock, 2, false, l10_stream, l10_rows, l10_diag);
    require(l10_diag.wakeup_l10_imb == 1 && l10_diag.wakeup_rows == 1,
            "real L10 imbalance wakeup must fire even when L1 is flat");

    // 5. R1-8: query_exec_1m lock checks (no-snapshot seal inheritance, limit-pinned reseal) & no-limit IPO sentinel
    {
        const Stock lim_stock{"600010", "XSHG.main", 1000, 110 * scale, 90 * scale, false};
        // Case A: sealed at limit-up before 09:35 (ask1 empty), zero snapshots in (09:35, 09:36]
        PanelSnapshot sealed_up = make_snap(574 * minute + 57 * sec, 574 * minute + 57 * sec + 10 * ms,
                                            110.0, 110.0, 5.0, 1000.0, 1e6, 1e4, 0, 0);
        sealed_up.levels[0] = {}; // empty ask side
        sealed_up.total_qty[0] = 0;
        std::vector<PanelSnapshot> v_sealed{sealed_up};
        std::vector<PanelRow> r_sealed;
        PanelDiag d_sealed{};
        extract_stock_panel(lim_stock, 0, false, v_sealed, r_sealed, d_sealed);
        require((r_sealed[1].state_flags & flag_entry_1m_buy_locked) != 0,
                "no-snapshot window must inherit limit-up buy_locked from p0");
        require((r_sealed[1].state_flags & flag_entry_1m_sell_locked) == 0,
                "bid1 still present at limit-up so sell_locked is false");

        // Case B: momentary ask1 flash + trades pinned at limit_up (110.0) + resealed at end of minute
        PanelSnapshot pre_up = make_snap(575 * minute, 575 * minute, 109.90, 110.0, 5.0, 1000.0, 1'000'000.0, 10'000.0, 0, 0);
        PanelSnapshot mid_flash = make_snap(575 * minute + 20 * sec, 575 * minute + 20 * sec,
                                            109.99, 110.0, 5.0, 100.0, 1'110'000.0, 11'000.0, 0, 0);
        PanelSnapshot end_seal = make_snap(575 * minute + 57 * sec, 575 * minute + 57 * sec,
                                           110.0, 110.0, 5.0, 1000.0, 1'220'000.0, 12'000.0, 0, 0);
        end_seal.levels[0] = {};
        end_seal.total_qty[0] = 0;
        std::vector<PanelSnapshot> v_reseal{pre_up, mid_flash, end_seal};
        std::vector<PanelRow> r_reseal;
        PanelDiag d_reseal{};
        extract_stock_panel(lim_stock, 0, false, v_reseal, r_reseal, d_reseal);
        require((r_reseal[1].state_flags & flag_entry_1m_buy_locked) != 0,
                "limit-up pinned VWAP with resealed window end must set buy_locked");

        // Case C: symmetric limit-down reseal sets sell_locked
        PanelSnapshot pre_dn = make_snap(575 * minute, 575 * minute, 90.0, 90.10, 5.0, 1000.0, 1'000'000.0, 10'000.0, 0, 0);
        PanelSnapshot mid_dn = make_snap(575 * minute + 20 * sec, 575 * minute + 20 * sec,
                                         90.0, 90.01, 5.0, 100.0, 1'090'000.0, 11'000.0, 0, 0);
        PanelSnapshot end_dn = make_snap(575 * minute + 57 * sec, 575 * minute + 57 * sec,
                                         90.0, 90.0, 5.0, 1000.0, 1'180'000.0, 12'000.0, 0, 0);
        end_dn.levels[1] = {};
        end_dn.total_qty[1] = 0;
        std::vector<PanelSnapshot> v_dn{pre_dn, mid_dn, end_dn};
        std::vector<PanelRow> r_dn;
        PanelDiag d_dn{};
        extract_stock_panel(lim_stock, 0, false, v_dn, r_dn, d_dn);
        require((r_dn[1].state_flags & flag_entry_1m_sell_locked) != 0,
                "limit-down pinned VWAP with resealed window end must set sell_locked");

        // Case D: IPO stock without daily limits (up==0, down==0) gets 20000.0f sentinel (never NaN/0)
        const Stock ipo_stock{"688999", "XSHG.star", 1000, 0, 0, false};
        PanelSnapshot ipo_snap = make_snap(575 * minute, 575 * minute, 99.95, 100.05, 5.0, 1000.0, 1e6, 1e4, 0, 0);
        std::vector<PanelSnapshot> v_ipo{ipo_snap};
        std::vector<PanelRow> r_ipo;
        PanelDiag d_ipo{};
        extract_stock_panel(ipo_stock, 0, false, v_ipo, r_ipo, d_ipo);
        require(r_ipo[1].dist_to_limit_up_bp == no_limit_dist_bp &&
                r_ipo[1].dist_to_limit_down_bp == no_limit_dist_bp,
                "no-limit IPO stock must emit 20000.0f dist_to_limit sentinel");
    }

    // 6. Verify book slope monotonicity: thick tight book > thin wide-gap book
    PanelSnapshot thick = make_snap(575 * minute, 575 * minute, 99.99, 100.01, 1.0, 5000.0, 1e6, 1e4, 0, 0);
    PanelSnapshot thin = make_snap(575 * minute, 575 * minute, 99.80, 100.20, 35.0, 200.0, 1e6, 1e4, 0, 0);
    std::vector<PanelRow> r_thick, r_thin;
    PanelDiag d1{}, d2{};
    std::vector<PanelSnapshot> v_thick{thick}, v_thin{thin};
    extract_stock_panel(stock, 0, false, v_thick, r_thick, d1);
    extract_stock_panel(star_stock, 1, false, v_thin, r_thin, d2);
    require(r_thick[1].snap_book_slope_buy > r_thin[1].snap_book_slope_buy * 3.0f &&
            r_thick[1].snap_book_slope_sell > r_thin[1].snap_book_slope_sell * 3.0f,
            "book slope distinguishes thick main-board vs thin STAR book");

    // 7. Future truncation bit-identity: truncate all rows with eff > 09:35:00 -> causal fields bit-identical
    std::vector<PanelSnapshot> trunc_stream;
    for (const auto& s : stream) {
        if (s.r != missing && std::max(s.e, s.r) <= 575 * minute) trunc_stream.push_back(s);
    }
    std::vector<PanelRow> trunc_rows;
    PanelDiag diag_trunc{};
    extract_stock_panel(star_stock, 7, false, trunc_stream, trunc_rows, diag_trunc);
    auto it_0935_tr = std::find_if(trunc_rows.begin(), trunc_rows.end(),
                                   [](const PanelRow& r) { return r.trigger_kind == trig_grid && r.slot_id == 1; });
    require(it_0935_tr != trunc_rows.end(), "truncated 09:35 row present");
    require(it_0935_tr->max_feature_available_at_ns == it_0935->max_feature_available_at_ns &&
            it_0935_tr->pre_bid1 == it_0935->pre_bid1 &&
            it_0935_tr->pre_ask1 == it_0935->pre_ask1 &&
            std::memcmp(&it_0935_tr->snap_l1_imb, &it_0935->snap_l1_imb, 22 * sizeof(float)) == 0,
            "future truncation bit-identity on all 22 causal features");
}
}
int main() {
    time_contract();
    book_contract();
    sse_contract();
    reader_contract();
    panel_contract();
    std::cout<<"clock, book (1000 random ladders), SSE, gateway and fullday panel contracts passed\n";
}
