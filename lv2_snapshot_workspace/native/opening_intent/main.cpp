#include "feed.hpp"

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
void split_clocks(const Feed& f,Groups& rows) {
    constexpr std::pair<int,int> pairs[]={
        {32,47},{32,48},{33,47},{33,48},{35,50},{35,51},{36,50},{36,51},{32,50},{33,50}
    };
    for (auto [start,end]:pairs) for (int lag:{0,5000}) {
        auto key=std::to_string(start)+"_"+std::to_string(end)+"_"+std::to_string(lag);
        active_order(f,(540+start)*60000,(540+end)*60000,lag,true,rows[key]);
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
}
} // namespace opening

int main(int argc,char** argv) try {
    using namespace opening;
    fixtures();
    if (argc==2 && string_view(argv[1])=="--test") {
        std::cout<<"fixtures passed\n";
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
