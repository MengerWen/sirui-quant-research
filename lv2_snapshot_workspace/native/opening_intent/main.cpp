#include "feed.hpp"
#include <cstdio>
#include <fcntl.h>
#include <fstream>
#include <unistd.h>

namespace opening {
constexpr double budget=100000, buy_fee=.00009, sell_fee=.00059;
constexpr int hold=900000;
using Totals=std::map<string,double>;
inline double lot(double q) { return std::floor(q/100)*100; }

Book visible(const Feed& f,int t,bool receipt) {
    for (auto i=f.books.rbegin(); i!=f.books.rend(); ++i) {
        if (i->time>t) continue;
        if (t-i->time>9000) break;
        const auto arrival=f.arrival.at(i->time);
        if (!receipt || (arrival>0 && arrival<=t*1000LL)) return *i;
    }
    return {};
}

// Gross market orders take up to five displayed levels. The total order is
// rounded to lots, not each individual price level.
Fill buy(Book b,double qty,double cash,double limit=1e9) {
    double room=0;
    for (auto x:b.asks) {
        if (x.price<=0 || x.price>limit) break;
        room+=x.shares;
    }
    double hi=lot(std::min(qty,room)),lo=0;
    while (hi>lo) {
        double test=lot((hi+lo+100)/2);
        auto fill=intent::sweep(b,test);
        if (fill.amount*(1+buy_fee)<=cash+1e-7) lo=test;
        else hi=test-100;
    }
    return intent::sweep(b,lo);
}
Fill sell(Book b,double qty) {
    b.asks=b.bids;
    double room=0;
    for (auto x:b.asks) room+=x.shares;
    return intent::sweep(b,lot(std::min(qty,room)));
}
Fill combine(Fill a,Fill b) { return {a.shares+b.shares,a.amount+b.amount}; }

struct Position {
    Fill entry,exit;
    double gross{},fees{},open_cost{},minutes{};
    double net() const {return gross-fees;}
    void add(Totals& stats,const string& name,double requested) const {
        stats[name+"_buy"]+=entry.amount;
        stats[name+"_sell"]+=exit.amount;
        stats[name+"_gross"]+=gross;
        stats[name+"_fees"]+=fees;
        stats[name+"_net"]+=net();
        stats[name+"_unfilled"]+=entry.shares==0;
        stats[name+"_partial"]+=entry.shares>0 && entry.shares<requested;
        stats[name+"_closed"]+=entry.shares>0 && exit.shares==entry.shares;
        stats[name+"_open"]+=entry.shares>exit.shares;
        stats[name+"_open_cost"]+=open_cost;
        stats[name+"_open_shares"]+=entry.shares-exit.shares;
        stats[name+"_yuan_minutes"]+=minutes;
    }
};

Position position(Fill f,Book terminal,double minutes) {
    const auto exit=sell(terminal,f.shares);
    const double vwap=f.shares ? f.amount/f.shares : 0;
    check(f.amount*(1+buy_fee)<=budget+1e-5 && exit.shares<=f.shares,"capital or inventory");
    return {f,exit,exit.amount-exit.shares*vwap,f.amount*buy_fee+exit.amount*sell_fee,
            (f.shares-exit.shares)*vwap,minutes};
}

struct Order {
    Book arrival,terminal;
    double target,bid;
};

Order active_order(const Feed& f,int t,int exit_time,int lag,bool receipt,Totals& stats) {
    check(exit_time>t,"sale must follow purchase");
    const Book decision=visible(f,t,receipt),exit_view=visible(f,exit_time,receipt);
    const int placed=t+lag;
    const Book arrival=intent::asof(f.books,placed);
    const Book terminal=exit_view.bids[0].price>0 ? intent::asof(f.books,exit_time+lag) : Book{};
    ++stats["intents"];
    stats["no_decision_snapshot"]+=decision.time==0;
    stats["no_arrival_snapshot"]+=arrival.time==0;
    stats["no_exit_snapshot"]+=exit_view.time==0;
    stats["no_exit_bid"]+=terminal.bids[0].price<=0;
    const double ask=decision.asks[0].price, bid=decision.bids[0].price;
    stats["no_offer"]+=ask<=0;
    stats["no_bid"]+=bid<=0;
    const double target=ask>0 ? lot(budget/(ask*(1+buy_fee))) : 0;
    const auto take=buy(arrival,target,budget);
    const auto active=position(take,terminal,take.amount*((exit_time-t)/60000.));
    active.add(stats,"active",target);
    return {arrival,terminal,target,bid};
}

void replay(const Feed& f,int t,int lag,bool receipt,int ack,Totals& stats) {
    const auto [arrival,terminal,target,bid]=active_order(f,t,t+hold,lag,receipt,stats);
    const int placed=t+lag,end=placed+intent::wait_ms,confirmed=end+ack,market=confirmed+lag;
    const bool sent=target>0 && bid>0;
    stats["posted"]+=sent;
    const auto immediate=sent ? buy(arrival,target,budget,bid) : Fill{};
    int cross=confirmed+1;
    if (sent && immediate.shares<target) {
        for (auto tr:f.trades) {
            if (tr.time>placed && tr.time<=confirmed && tr.price<bid-1e-8)
                cross=std::min(cross,tr.time);
        }
    }
    const bool missed=sent && immediate.shares<target && cross>end;
    const bool zero=missed && immediate.shares==0;
    const bool late=missed && cross<=confirmed;
    const double crossed=cross<=confirmed ? target-immediate.shares : 0;
    Fill resting=combine(immediate,{crossed,crossed*bid});
    const double time_value=immediate.amount*15+crossed*bid*(placed+hold-cross)/60000.;
    const auto abandon=position(resting,terminal,time_value);
    const bool needs_chase=missed && !late;
    const auto chase_view=visible(f,confirmed,receipt);
    Fill extra;
    if (needs_chase && chase_view.asks[0].price>0)
        extra=buy(intent::asof(f.books,market),target-resting.shares,budget-resting.amount*(1+buy_fee));
    const auto chase=position(combine(resting,extra),terminal,
        time_value+extra.amount*(placed+hold-market)/60000.);
    abandon.add(stats,"abandon",target);
    chase.add(stats,"chase",target);
    stats["timeout_incomplete"]+=missed;
    stats["timeout_zero"]+=zero;
    stats["cancel_window_fill"]+=late;
    stats["no_chase_offer"]+=needs_chase && !chase_view.asks[0].price;
    stats["chase_attempts"]+=needs_chase;
    stats["chase_add_filled"]+=extra.shares>0;
    stats["chase_add_none"]+=needs_chase && extra.shares==0;
    stats["chase_add_open"]+=chase.entry.shares-chase.exit.shares>abandon.entry.shares-abandon.exit.shares;
    stats["chase_add_open_cost"]+=chase.open_cost-abandon.open_cost;
    stats["chase_add_buy"]+=extra.amount;
    stats["chase_add_minutes"]+=chase.minutes-abandon.minutes;
    stats["cancel_reserve_minutes"]+=missed ? (target-immediate.shares)*bid*ack/60000. : 0;
    stats["delta_gross"]+=chase.gross-abandon.gross;
    stats["delta_fee"]+=chase.fees-abandon.fees;
    stats["delta_net"]+=chase.net()-abandon.net();
    stats["delta_zero_net"]+=zero ? chase.net()-abandon.net() : 0;
    stats["delta_if_both_flat"]+=chase.open_cost==0 && abandon.open_cost==0 ? chase.net()-abandon.net() : 0;
    check(missed || chase.net()==abandon.net(),"unmatched chase");
}

using Groups=std::map<string,Totals>;
constexpr std::pair<int,int> kClockPairs[]={
    {32,47},{32,48},{33,47},{33,48},{35,50},{35,51},{36,50},{36,51},{32,50},{33,50}
};
Totals init_active_totals() {
    Totals s;
    for (const char* k : {"intents","no_decision_snapshot","no_arrival_snapshot","no_exit_snapshot",
                          "no_exit_bid","no_offer","no_bid","active_buy","active_sell","active_gross",
                          "active_fees","active_net","active_unfilled","active_partial","active_closed",
                          "active_open","active_open_cost","active_open_shares","active_yuan_minutes"})
        s[k] = 0.0;
    return s;
}
Totals init_passive_totals() {
    Totals s = init_active_totals();
    for (const char* k : {"posted","abandon_buy","abandon_sell","abandon_gross","abandon_fees",
                          "abandon_net","abandon_unfilled","abandon_partial","abandon_closed",
                          "abandon_open","abandon_open_cost","abandon_open_shares","abandon_yuan_minutes",
                          "timeout_incomplete","timeout_zero","immediate_full","immediate_partial",
                          "crossed_fill","delta_gross","delta_fees","delta_net","delta_open_cost",
                          "delta_open_shares","delta_buy","delta_yuan_minutes",
                          "common_closed_shares","abandon_extra_closed_shares","active_extra_closed_shares",
                          "common_open_shares","abandon_extra_open_shares","active_extra_open_shares",
                          "common_closed_gross","common_closed_fees","common_closed_net",
                          "abandon_extra_closed_gross","abandon_extra_closed_fees","abandon_extra_closed_net",
                          "active_extra_closed_gross","active_extra_closed_fees","active_extra_closed_net",
                          "open_fee_diff_fees","open_fee_diff_net",
                          "both_flat_count","both_flat_delta_net","any_open_count","any_open_delta_net"})
        s[k] = 0.0;
    for (const string& b : {"both_filled","abandon_only","active_only","neither_filled"}) {
        for (const char* suf : {"_count","_delta_gross","_delta_fees","_delta_net","_delta_open_cost",
                                "_abandon_open","_active_open"})
            s[b + suf] = 0.0;
    }
    return s;
}
void split_clocks(const Feed& f,Groups& rows) {
    for (auto [start,end]:kClockPairs) for (int lag:{0,5000}) {
        auto key=std::to_string(start)+"_"+std::to_string(end)+"_"+std::to_string(lag);
        active_order(f,(540+start)*60000,(540+end)*60000,lag,true,rows[key]);
    }
}

void passive_0935(const Feed& f, int lag, Totals& stats) {
    constexpr int t = 575 * 60000;
    constexpr int exit_time = 590 * 60000;
    const Book decision = visible(f, t, true);
    const Book exit_view = visible(f, exit_time, true);
    const int placed = t + lag;
    const int end = placed + intent::wait_ms;
    const Book arrival = intent::asof(f.books, placed);
    const Book terminal = exit_view.bids[0].price > 0 ? intent::asof(f.books, exit_time + lag) : Book{};
    ++stats["intents"];
    stats["no_decision_snapshot"] += decision.time == 0;
    stats["no_arrival_snapshot"] += arrival.time == 0;
    stats["no_exit_snapshot"] += exit_view.time == 0;
    stats["no_exit_bid"] += terminal.bids[0].price <= 0;
    const double ask = decision.asks[0].price, bid = decision.bids[0].price;
    stats["no_offer"] += ask <= 0;
    stats["no_bid"] += bid <= 0;
    const double target = ask > 0 ? lot(budget / (ask * (1 + buy_fee))) : 0;

    const auto take = buy(arrival, target, budget);
    const auto active = position(take, terminal, take.amount * 15.0);
    active.add(stats, "active", target);

    const bool sent = target > 0 && bid > 0;
    stats["posted"] += sent;
    const auto immediate = sent ? buy(arrival, target, budget, bid) : Fill{};
    int cross = end + 1;
    if (sent && immediate.shares < target) {
        for (auto tr : f.trades) {
            if (tr.time > placed && tr.time <= end && tr.price < bid - 1e-8)
                cross = std::min(cross, tr.time);
        }
    }
    const bool missed = sent && immediate.shares < target && cross > end;
    const bool zero_timeout = missed && immediate.shares == 0;
    const double crossed = cross <= end ? target - immediate.shares : 0;
    const Fill resting = combine(immediate, {crossed, crossed * bid});
    const double time_value = immediate.amount * 15.0 + crossed * bid * (placed + hold - cross) / 60000.0;
    const auto abandon = position(resting, terminal, time_value);
    abandon.add(stats, "abandon", target);
    stats["timeout_incomplete"] += missed;
    stats["timeout_zero"] += zero_timeout;
    stats["immediate_full"] += sent && immediate.shares == target;
    stats["immediate_partial"] += sent && immediate.shares > 0 && immediate.shares < target;
    stats["crossed_fill"] += crossed > 0;

    const double d_gross = abandon.gross - active.gross;
    const double d_fees = abandon.fees - active.fees;
    const double d_net = abandon.net() - active.net();
    const double d_open_cost = abandon.open_cost - active.open_cost;
    const double d_open_shares = (abandon.entry.shares - abandon.exit.shares) - (active.entry.shares - active.exit.shares);
    stats["delta_gross"] += d_gross;
    stats["delta_fees"] += d_fees;
    stats["delta_net"] += d_net;
    stats["delta_open_cost"] += d_open_cost;
    stats["delta_open_shares"] += d_open_shares;
    stats["delta_buy"] += abandon.entry.amount - active.entry.amount;
    stats["delta_yuan_minutes"] += abandon.minutes - active.minutes;

    const double qa = active.entry.shares, sa = active.exit.shares, oa = qa - sa;
    const double qp = abandon.entry.shares, sp = abandon.exit.shares, op = qp - sp;
    const double pa = qa > 0 ? active.entry.amount / qa : 0.0;
    const double pp = qp > 0 ? abandon.entry.amount / qp : 0.0;
    const double sc = std::min(sp, sa);
    const double sp_ex = sp - sc;
    const double sa_ex = sa - sc;
    const double xp_ex = sp > sa ? (abandon.exit.amount - active.exit.amount) : 0.0;
    const double xa_ex = sa > sp ? (active.exit.amount - abandon.exit.amount) : 0.0;

    const double common_closed_gross = sc * (pa - pp);
    const double common_closed_fees = sc * (pp - pa) * buy_fee;
    const double common_closed_net = common_closed_gross - common_closed_fees;

    const double abandon_extra_closed_gross = xp_ex - sp_ex * pp;
    const double abandon_extra_closed_fees = sp_ex * pp * buy_fee + xp_ex * sell_fee;
    const double abandon_extra_closed_net = abandon_extra_closed_gross - abandon_extra_closed_fees;

    const double active_extra_closed_gross = -(xa_ex - sa_ex * pa);
    const double active_extra_closed_fees = -(sa_ex * pa * buy_fee + xa_ex * sell_fee);
    const double active_extra_closed_net = active_extra_closed_gross - active_extra_closed_fees;

    const double open_fee_diff_fees = (abandon.open_cost - active.open_cost) * buy_fee;
    const double open_fee_diff_net = -open_fee_diff_fees;

    check(std::abs((common_closed_gross + abandon_extra_closed_gross + active_extra_closed_gross) - d_gross) < 1e-6,
          "reconcile gross identity");
    check(std::abs((common_closed_fees + abandon_extra_closed_fees + active_extra_closed_fees + open_fee_diff_fees) - d_fees) < 1e-6,
          "reconcile fees identity");
    check(std::abs((common_closed_net + abandon_extra_closed_net + active_extra_closed_net + open_fee_diff_net) - d_net) < 1e-6,
          "reconcile net identity");

    stats["common_closed_shares"] += sc;
    stats["abandon_extra_closed_shares"] += sp_ex;
    stats["active_extra_closed_shares"] += sa_ex;
    stats["common_open_shares"] += std::min(op, oa);
    stats["abandon_extra_open_shares"] += std::max(0.0, op - oa);
    stats["active_extra_open_shares"] += std::max(0.0, oa - op);

    stats["common_closed_gross"] += common_closed_gross;
    stats["common_closed_fees"] += common_closed_fees;
    stats["common_closed_net"] += common_closed_net;
    stats["abandon_extra_closed_gross"] += abandon_extra_closed_gross;
    stats["abandon_extra_closed_fees"] += abandon_extra_closed_fees;
    stats["abandon_extra_closed_net"] += abandon_extra_closed_net;
    stats["active_extra_closed_gross"] += active_extra_closed_gross;
    stats["active_extra_closed_fees"] += active_extra_closed_fees;
    stats["active_extra_closed_net"] += active_extra_closed_net;
    stats["open_fee_diff_fees"] += open_fee_diff_fees;
    stats["open_fee_diff_net"] += open_fee_diff_net;

    const bool p_fill = qp > 0, a_fill = qa > 0;
    const string bucket = (p_fill && a_fill) ? "both_filled"
                        : (p_fill && !a_fill) ? "abandon_only"
                        : (!p_fill && a_fill) ? "active_only"
                        : "neither_filled";
    stats[bucket + "_count"] += 1.0;
    stats[bucket + "_delta_gross"] += d_gross;
    stats[bucket + "_delta_fees"] += d_fees;
    stats[bucket + "_delta_net"] += d_net;
    stats[bucket + "_delta_open_cost"] += d_open_cost;
    stats[bucket + "_abandon_open"] += op > 0;
    stats[bucket + "_active_open"] += oa > 0;

    const bool both_flat = (op == 0 && oa == 0);
    stats["both_flat_count"] += both_flat;
    stats["both_flat_delta_net"] += both_flat ? d_net : 0.0;
    stats["any_open_count"] += !both_flat;
    stats["any_open_delta_net"] += !both_flat ? d_net : 0.0;
}

Json evaluate_roster(const Selection& sel, const Tapes& tapes) {
    Groups groups;
    for (auto [start, end] : kClockPairs) for (int lag : {0, 5000}) {
        groups[std::to_string(start) + "_" + std::to_string(end) + "_" + std::to_string(lag)] = init_active_totals();
    }
    Groups passive;
    for (int lag : {0, 5000}) passive[std::to_string(lag)] = init_passive_totals();
    static const Feed kEmptyFeed{};
    for (const auto& id : sel.codes) {
        auto it = tapes.find(id);
        const Feed& f = it == tapes.end() ? kEmptyFeed : it->second;
        split_clocks(f, groups);
        for (int lag : {0, 5000}) passive_0935(f, lag, passive[std::to_string(lag)]);
    }
    for (int lag : {0, 5000}) {
        const auto& g = groups.at("35_50_" + std::to_string(lag));
        const auto& p = passive.at(std::to_string(lag));
        check(std::abs(g.at("active_net") - p.at("active_net")) < 1e-6 &&
              std::abs(g.at("active_buy") - p.at("active_buy")) < 1e-6 &&
              std::abs(g.at("active_sell") - p.at("active_sell")) < 1e-6,
              "active 09:35 consistency");
    }
    return {
        {"intents", sel.codes.size()},
        {"identity", sel.hash},
        {"universe", sel.available},
        {"bands", sel.bands},
        {"history", sel.history},
        {"groups", groups},
        {"passive_0935", passive},
    };
}

void write_atomic_json(const string& path, const Json& obj) {
    const string tmp = path + ".part";
    const string payload = obj.dump(2) + "\n";
    int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0600);
    check(fd >= 0, "open checkpoint tmp");
    size_t written = 0;
    while (written < payload.size()) {
        ssize_t n = ::write(fd, payload.data() + written, payload.size() - written);
        if (n < 0) { ::close(fd); throw std::runtime_error("write checkpoint tmp"); }
        written += size_t(n);
    }
    check(::fsync(fd) == 0, "fsync checkpoint tmp");
    check(::close(fd) == 0, "close checkpoint tmp");
    check(::rename(tmp.c_str(), path.c_str()) == 0, "rename checkpoint");
}

void run_whole_clock(const string& spec_path, const string& out_dir) {
    check(std::getenv("SIRUI_DB_NAME") && string_view(std::getenv("SIRUI_DB_NAME")) == "l2", "database");
    std::ifstream sf(spec_path);
    check(bool(sf), "open batch spec");
    const Json spec = Json::parse(sf);
    const auto target_days = spec.at("target_days").get<std::vector<string>>();
    const auto months = spec.at("months").get<std::vector<string>>();
    const auto minute_days = spec.at("minute_days").get<std::vector<string>>();
    const auto& day_specs = spec.at("days");

    const std::set<string> target_set(target_days.begin(), target_days.end());
    auto bands = read_daily_bands(months, target_set);
    std::map<string, std::vector<FirstMinute>> cache;
    for (const auto& d : minute_days) cache[d] = read_first_minute_day(d);

    struct DayPlan {
        string day, stratum, cohort;
        Selection local, prewarm;
        bool same_roster{};
    };
    std::vector<DayPlan> plans;
    plans.reserve(target_days.size());
    for (const auto& d : target_days) {
        const auto& ds = day_specs.at(d);
        const auto local_win = ds.at("local_window").get<std::vector<string>>();
        const auto prewarm_win = ds.at("prewarm_window").get<std::vector<string>>();
        const auto& day_band = bands.at(d);
        auto loc = select_from_cache(d, local_win, cache, day_band);
        check(int(loc.codes.size()) == ds.at("local_intents").get<int>(), "local intent count mismatch");
        check(loc.hash == ds.at("local_order_sha256").get<string>(), "local order hash mismatch");
        Selection pre = (local_win == prewarm_win) ? loc : select_from_cache(d, prewarm_win, cache, day_band);
        const bool same = (loc.codes == pre.codes && loc.hash == pre.hash);
        if (local_win == prewarm_win) check(same, "full-history identity mismatch");
        plans.push_back({d, ds.at("stratum").get<string>(), ds.at("cohort").get<string>(),
                         std::move(loc), std::move(pre), same});
    }
    cache.clear();
    bands.clear();
    std::cout << Json{{"stage", "s3_loaded"}, {"months", months.size()}, {"minute_days", minute_days.size()},
                      {"target_days", plans.size()}}.dump() << std::endl;

    const doris::ResearchGateway db("lv2_snapshot_workspace/src/trading_holidays.json", 2);
    for (size_t idx = 0; idx < plans.size(); ++idx) {
        const auto& plan = plans[idx];
        const auto t_start = doris::Clock::now();
        std::vector<string> union_codes = plan.prewarm.codes;
        if (!plan.same_roster) {
            union_codes.insert(union_codes.end(), plan.local.codes.begin(), plan.local.codes.end());
            std::sort(union_codes.begin(), union_codes.end());
            union_codes.erase(std::unique(union_codes.begin(), union_codes.end()), union_codes.end());
        }
        Json out{
            {"day", plan.day},
            {"cohort", plan.cohort},
            {"stratum", plan.stratum},
            {"local_same_as_prewarm", plan.same_roster},
            {"union_codes_count", union_codes.size()},
            {"local_intents", plan.local.codes.size()},
            {"local_identity", plan.local.hash},
            {"prewarm_intents", plan.prewarm.codes.size()},
            {"prewarm_identity", plan.prewarm.hash},
        };
        if (union_codes.empty()) {
            out["status"] = "no_signal";
            out["prewarm"] = evaluate_roster(plan.prewarm, {});
            if (!plan.same_roster) out["local"] = evaluate_roster(plan.local, {});
        } else {
            Audit quotes, trades;
            auto worker = std::async(std::launch::async, [&] {
                return load_whole(db, plan.day, union_codes, true, quotes);
            });
            auto ticks = load_whole(db, plan.day, union_codes, false, trades);
            auto tapes = worker.get();
            out["snapshot"] = quotes.result();
            out["trade"] = trades.result();
            if (!quotes.eligible || quotes.official != quotes.eligible || quotes.same_day != quotes.eligible) {
                out["status"] = "invalid_clock";
            } else if (!trades.eligible) {
                out["status"] = "missing_trade";
            } else {
                for (const auto& id : union_codes) {
                    auto& f = tapes[id];
                    f.trades = std::move(ticks[id].trades);
                    intent::canonicalize(f.books);
                }
                out["prewarm"] = evaluate_roster(plan.prewarm, tapes);
                if (!plan.same_roster) out["local"] = evaluate_roster(plan.local, tapes);
                out["status"] = "matched";
            }
        }
        const double elapsed_s = std::chrono::duration<double>(doris::Clock::now() - t_start).count();
        out["day_wall_seconds"] = elapsed_s;
        write_atomic_json(out_dir + "/" + plan.day + ".json", out);
        Json line{
            {"idx", idx + 1},
            {"total", plans.size()},
            {"day", plan.day},
            {"status", out["status"]},
            {"local_intents", plan.local.codes.size()},
            {"prewarm_intents", plan.prewarm.codes.size()},
            {"elapsed_s", elapsed_s},
        };
        if (out.contains("snapshot")) {
            line["snap_q"] = out["snapshot"]["queries"];
            line["snap_rows"] = out["snapshot"]["rows"];
            line["trade_q"] = out["trade"]["queries"];
            line["trade_rows"] = out["trade"]["rows"];
        }
        std::cout << line.dump() << std::endl;
    }
}

void fixtures() {
    intent::test_execution();
    int t=intent::start;
    Feed f;
    for (int time:{t-3000,t,t+intent::wait_ms,t+intent::wait_ms+3000,t+hold}) {
        f.books.push_back(Book{time,10,{{{10,20000}}},{{{10.01,20000}}}});
        f.arrival[time]=time*1000LL+10000;
    }
    check(visible(f,t,true).time==t-3000 && visible(f,t,false).time==t,"receipt cutoff");
    f.trades.push_back({t+intent::wait_ms+10,9.99,1,true});
    Totals a,b;
    replay(f,t,0,false,0,a);
    replay(f,t,0,false,3000,b);
    check(a["timeout_zero"]==1 && a["chase_add_filled"]==1 && a["delta_net"]<0 &&
          b["cancel_window_fill"]==1 && b["delta_net"]==0,"cancel timing");
    auto x=position({500,5000},Book{t,10,{{{11,213}}}},1000);
    check(x.exit.shares==200 && x.gross==200 && x.open_cost==3000,"partial liquidation");
    Feed tape;
    for (auto [minute,px]:std::map<int,double>{{32,10},{33,11},{47,12},{48,13},{50,14}}) {
        int ms=(540+minute)*60000;
        tape.books.push_back(Book{ms-1000,px,{{{px-0.01,20000}}},{{{px,20000}}}});
        tape.arrival[ms-1000]=ms*1000LL-1;
    }
    Groups z;
    split_clocks(tape,z);
    check(z.size()==20 && z.at("32_47_0").at("active_closed")==1 &&
          z.at("32_50_0").at("active_yuan_minutes")==18*99000 &&
          z.at("32_48_0").at("active_sell")>z.at("32_47_0").at("active_sell") &&
          z.at("33_47_0").at("active_gross")<z.at("32_47_0").at("active_gross") &&
          z.at("32_47_5000").at("active_unfilled")==1 &&
          z.at("36_50_0").at("intents")==1,"crossed clocks and stale quotes");

    // Passive 09:35 reconciliation fixtures: both_filled with partial exit (open shares), active_only, abandon_only, neither
    {
        const int t35 = 575 * 60000, t50 = 590 * 60000;
        // Case 1: both_filled with partial active fill, full crossed passive fill, and partial terminal liquidation
        Feed p1;
        p1.books.push_back(Book{t35 - 1000, 10.0, {{{10.0, 20000}}}, {{{10.01, 20000}}}});
        p1.arrival[t35 - 1000] = int64_t(t35) * 1000LL - 500;
        p1.books.push_back(Book{t35, 10.0, {{{10.0, 20000}}}, {{{10.02, 5000}}}}); // active gets only 5000 shares
        p1.arrival[t35] = int64_t(t35) * 1000LL + 10000;
        p1.books.push_back(Book{t50 - 1000, 10.05, {{{10.05, 6000}, {10.04, 1000}}}, {{{10.06, 20000}}}});
        p1.arrival[t50 - 1000] = int64_t(t50) * 1000LL - 500;
        p1.trades.push_back({t35 + 5000, 9.99, 100, true}); // strict cross < 10.0 => abandon fills full 9900 at 10.0
        Totals st = init_passive_totals();
        passive_0935(p1, 0, st);
        check(st["both_filled_count"] == 1 && st["common_closed_shares"] == 5000 &&
              st["abandon_extra_closed_shares"] == 2000 && st["active_extra_closed_shares"] == 0 &&
              st["abandon_open_shares"] == 2900 && st["active_open_shares"] == 0 &&
              std::abs(st["common_closed_net"] + st["abandon_extra_closed_net"] + st["active_extra_closed_net"]
                       + st["open_fee_diff_net"] - st["delta_net"]) < 1e-6,
              "passive reconcile partial+open");
        // Case 2: active_only (no crossing trade)
        Feed p2 = p1;
        p2.trades.clear();
        passive_0935(p2, 0, st);
        check(st["active_only_count"] == 1 && st["timeout_zero"] == 1 &&
              st["both_filled_count"] + st["abandon_only_count"] + st["active_only_count"] + st["neither_filled_count"] == 2 &&
              std::abs(st["both_filled_delta_net"] + st["active_only_delta_net"] - st["delta_net"]) < 1e-6,
              "passive reconcile active_only");
        // Case 3: neither_filled (empty feed)
        Feed p3;
        passive_0935(p3, 0, st);
        check(st["neither_filled_count"] == 1 && st["intents"] == 3, "passive reconcile neither");
        // Case 4: select_from_cache with <10 history days returns 0 codes
        std::map<string, std::vector<FirstMinute>> mc{{"2024-07-01", {{"000001", 1000.0, 10.0, 9.8, 100.0}}}};
        std::map<string, std::pair<double, double>> mb{{"000001", {9.0, 11.0}}};
        auto empty_sel = select_from_cache("2024-07-01", {"2024-07-01"}, mc, mb);
        check(empty_sel.codes.empty() && empty_sel.hash == digest(""), "short history empty selection");
    }
}
} // namespace opening

int main(int argc,char** argv) try {
    using namespace opening;
    fixtures();
    if (argc==2 && string_view(argv[1])=="--test") {
        std::cout<<"fixtures passed\n";
        return 0;
    }
    if (argc==4 && string_view(argv[1])=="--whole-clock") {
        run_whole_clock(argv[2], argv[3]);
        return 0;
    }
    const bool split=argc==4 && string_view(argv[3])=="--clock-split";
    check(argc==3 || split,"day and expected group hash required");
    string day=argv[1];
    const std::vector<string> days={
        "2024-10-29","2025-02-19","2025-04-17","2025-09-23",
        "2024-10-08","2024-11-27","2025-01-17","2025-03-10",
        "2025-04-30","2025-06-20","2025-08-11","2025-09-30",
    };
    auto end=split ? days.end() : days.begin()+4;
    check(std::find(days.begin(),end,day)!=end,"day excluded");
    check(std::getenv("SIRUI_DB_NAME") && string_view(std::getenv("SIRUI_DB_NAME"))=="l2","database");
    auto selected=opening::select(day);
    Json out{{"day",day},{"universe",selected.available},{"bands",selected.bands},{"history",selected.history},
             {"intents",selected.codes.size()},{"identity",selected.hash}};
    if (selected.codes.size()!=50 || selected.hash!=argv[2]) {
        out["status"]="unmatched";
        std::cout<<out.dump()<<'\n';
        return 0;
    }
    const doris::ResearchGateway db("lv2_snapshot_workspace/src/trading_holidays.json",2);
    Audit quotes,trades;
    if (split) {
        auto tapes=load(db,day,selected.codes,true,quotes,true);
        out["snapshot"]=quotes.result();
        if (!quotes.eligible || quotes.official!=quotes.eligible || quotes.same_day!=quotes.eligible) {
            out["status"]="invalid_clock";
        } else {
            Groups groups;
            for (const auto& id:selected.codes) {
                auto& f=tapes[id];
                intent::canonicalize(f.books);
                split_clocks(f,groups);
            }
            out["groups"]=groups;
            out["status"]="matched";
        }
        std::cout<<out.dump()<<'\n';
        return 0;
    }
    auto worker=std::async(std::launch::async,[&]{return load(db,day,selected.codes,true,quotes);});
    auto ticks=load(db,day,selected.codes,false,trades);
    auto tapes=worker.get();
    check(quotes.eligible && trades.eligible,"missing feed");
    out["snapshot"]=quotes.result();
    out["trade"]=trades.result();
    std::map<string,Totals> groups;
    for (const auto& id:selected.codes) {
        auto& f=tapes[id];
        f.trades=std::move(ticks[id].trades);
        intent::canonicalize(f.books);
        for (int minute:{572,573,575,576}) for (int lag:{0,5000}) for (bool receipt:{false,true})
            for (int ack:{0,3000}) {
                auto key=std::to_string(minute)+"_"+std::to_string(lag)+(receipt?"_R_":"_E_")+std::to_string(ack);
                replay(f,minute*60000,lag,receipt,ack,groups[key]);
            }
    }
    out["status"]="matched";
    out["groups"]=groups;
    std::cout<<out.dump()<<'\n';
    return 0;
} catch(const std::exception& e) {
    std::cerr<<"opening error: "<<e.what()<<"\n";
    return 1;
}
