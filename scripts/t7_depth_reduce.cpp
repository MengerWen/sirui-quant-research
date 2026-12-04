// T7 bounded market-depth and latency reducer. The binary input stays on the market-data host.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <numeric>
#include <stdexcept>
#include <string>
#include <tuple>
#include <vector>

namespace {
constexpr double missing = std::numeric_limits<double>::quiet_NaN();
constexpr std::array<int, 11> cutoffs{34500,34505,34515,34530,34560,39600,40500,41399,52020,52920,53819};
constexpr std::array<int,4> amounts{50000,100000,250000,500000};
constexpr std::array<int,5> latencies{0,5,15,30,60};
constexpr std::array<double,3> tops{.01,.025,.05};
constexpr std::array<const char*,4> models{"g2","raw_25ens","residual_25ens","residual_neutral_25ens"};

bool positive(double value) { return std::isfinite(value) && value > 0.; }

struct Distribution {
    std::vector<double> values;
    double total = 0;
    void add(double value) {
        if (std::isfinite(value)) {
            values.push_back(value);
            total += value;
        }
    }
    double mean() const { return values.empty() ? missing : total / values.size(); }
    double quantile(double p) const {
        if (values.empty()) return missing;
        double rank = p * (values.size()-1);
        auto lower = static_cast<std::size_t>(rank);
        return values[lower] + (rank-lower)*(values[std::min(lower+1,values.size()-1)]-values[lower]);
    }
    void output(std::ostream& out) {
        std::sort(values.begin(), values.end());
        out << ',' << values.size() << ',' << mean() << ',' << quantile(.05)
            << ',' << quantile(.5) << ',' << quantile(.95);
    }
};
void columns(std::ostream& out, const std::string& prefix) {
    for (const auto* suffix : {"n","mean","p05","p50","p95"}) out << ',' << prefix << '_' << suffix;
}

using Levels = std::array<double,20>;
struct Quote {
    double event = -1.;
    double receipt = missing;
    Levels values{};
    bool conflict = false;

    void offer(double time, double received, const Levels& levels) {
        if (time < event) return;
        if (time > event) {
            *this = {time, received, levels, false};
            return;
        }
        for (std::size_t i=0; i<values.size(); ++i) {
            if (values[i]!=levels[i] && !(std::isnan(values[i]) && std::isnan(levels[i])))
                conflict = true;
        }
    }
    bool present() const { return event >= 0. && !conflict; }
};
struct Stock {
    std::array<double,9> input{};
    std::array<std::array<Quote,11>,2> quote{};
    std::array<std::uint8_t,4> selected{};
    int liquidity() const {
        if (!positive(input[2])) return 4;
        if (input[2]<=1./3) return 1;
        return input[2]<=2./3 ? 2 : 3;
    }
};

struct Side {
    std::array<double,5> price{}, shares{};
    double notional = 0, quantity = 0;
    int levels = 0;
    bool invalid = false;
    Side(const Quote& quote, int buy) {
        if (!quote.present()) return;
        int offset = buy ? 10 : 0;
        bool exhausted = false;
        for (int i=0; i<5; ++i) {
            auto p=quote.values[offset+i], q=quote.values[offset+5+i];
            if (!positive(p) || !positive(q)) {
                invalid |= positive(p) != positive(q);
                exhausted = true;
                continue;
            }
            if (exhausted || (i && (buy ? p<=price[i-1] : p>=price[i-1]))) {
                invalid = true;
                break;
            }
            price[i]=p;
            shares[i]=q;
            notional += p*q;
            quantity += q;
            ++levels;
        }
    }
    bool usable() const { return levels>0 && !invalid; }
    double sweep_notional(double yuan) const {
        if (!usable() || notional+1e-7<yuan) return missing;
        double remainder=yuan, executed_shares=0.;
        for (int i=0; i<levels && remainder>0.; ++i) {
            double used=std::min(remainder,price[i]*shares[i]);
            executed_shares += used/price[i];
            remainder -= used;
        }
        return yuan/executed_shares;
    }
    double sweep_shares(double target) const {
        if (!usable() || target<=0 || quantity+1e-8<target) return missing;
        double remainder=target, value=0.;
        for (int i=0; i<levels && remainder>0; ++i) {
            double executed=std::min(remainder,shares[i]);
            value+=executed*price[i];
            remainder-=executed;
        }
        return value/target;
    }
    double max_buy_shares(double budget) const {
        if (!usable()) return 0;
        double shares_under_budget=0;
        for (int i=0; i<levels && budget>0; ++i) {
            auto fill=std::min(budget/price[i],shares[i]);
            shares_under_budget+=fill;
            budget-=fill*price[i];
        }
        return std::floor((shares_under_budget+1e-8)/100.)*100.;
    }
};

struct Book {
    Side bid, ask;
    bool crossed;
    double mid;
    explicit Book(const Quote& quote): bid(quote,0),ask(quote,1),
        crossed(bid.usable() && ask.usable() && ask.price[0]<bid.price[0]),
        mid(bid.usable() && ask.usable() && !crossed ? (bid.price[0]+ask.price[0])/2 : missing) {}
};

struct Coverage {
    int pool=0, fresh=0, conflicts=0, two=0, both_empty=0, crossed=0;
    int ask_only=0, bid_only=0, up_locked=0, down_locked=0, both_five=0;
    void add(const Stock& stock, const Quote& quote, const Book& book) {
        ++pool;
        conflicts+=quote.conflict;
        if (!quote.present()) return;
        ++fresh;
        bool bid=book.bid.usable(), ask=book.ask.usable();
        two+=positive(book.mid);
        both_empty+=!bid && !ask;
        crossed+=book.crossed;
        both_five+=bid && ask && book.bid.levels==5 && book.ask.levels==5;
        ask_only+=ask && !bid;
        bid_only+=bid && !ask;
        down_locked+=ask && !bid && positive(stock.input[4]) && std::abs(book.ask.price[0]-stock.input[4])<0.005;
        up_locked+=bid && !ask && positive(stock.input[3]) && std::abs(book.bid.price[0]-stock.input[3])<0.005;
    }
};

struct Depth {
    int pool=0, fresh=0, usable=0, invalid=0, side_five=0, full=0, through=0;
    Distribution vs_mid, vs_best, visible;
    void add(const Quote& quote, const Book& book, bool buy, int yuan) {
        auto& side=buy ? book.ask : book.bid;
        ++pool;
        if (!quote.present()) return;
        ++fresh;
        invalid+=side.invalid || book.crossed;
        if (!side.usable() || book.crossed) return;
        ++usable;
        side_five+=side.levels==5;
        visible.add(side.notional);
        double vwap=side.sweep_notional(yuan);
        if (!positive(vwap)) {
            ++through;
            return;
        }
        ++full;
        double direction=buy ? 1 : -1;
        if (positive(book.mid)) vs_mid.add(direction*(vwap/book.mid-1)*10000);
        vs_best.add(direction*(vwap/side.price[0]-1)*10000);
    }
};

struct Cell {
    int intent=0, absolute_filled=0, paired_touch=0, observed_capacity=0, buy_through=0, sell_through=0, below_lot=0;
    Distribution net, unpaired_net, touch0, drift, mid_drift, paired_delta, strict_net, pair_cost, capacity;
    Distribution day_mean, day_difference, daily_ladder, daily_visible, daily_executed;
    double ladder=0, displayed=0, executed=0, net_total=0, delta_total=0;
    int net_count=0, observed_today=0;
    void seal_day(bool average_exits) {
        if (net_count) {
            day_mean.add(net_total/net_count);
            day_difference.add(delta_total/net_count);
        }
        if (observed_today) {
            double scale=average_exits ? 1. : 3.;
            daily_ladder.add(ladder*scale);
            daily_visible.add(displayed*scale);
            daily_executed.add(executed*scale);
        }
        ladder=displayed=executed=net_total=delta_total=0;
        net_count=observed_today=0;
    }
    void add_net(double m, double baseline, double cost, double buy_amount) {
        net.add(m);
        touch0.add(baseline);
        paired_delta.add(m-baseline);
        pair_cost.add(cost);
        net_total+=m;
        delta_total+=m-baseline;
        executed+=buy_amount;
        ++net_count;
    }
};

struct Observation { double x, log_q, y; };
struct Fit {
    std::vector<Observation> obs;
    void add(const Side& side, int yuan, double adv, bool buy) {
        double price=side.sweep_notional(yuan);
        if (!positive(price) || !positive(adv)) return;
        double x=std::log(yuan/adv);
        double walk=(buy ? 1 : -1)*(price/side.price[0]-1)*10000;
        if (walk>=-1e-8) obs.push_back({x,std::log(yuan/100000.),std::log1p(std::max(0.,walk))});
    }
    void output(std::ostream& out) const {
        // OLS response log(1+walk bp), with log(q/100k) and log(100k/ADV).
        long double n=obs.size(), a[3][4]{};
        for (const auto& v:obs) {
            std::array<double,3> x{1.,v.log_q,v.x-v.log_q};
            for (int j=0;j<3;++j) {
                for (int k=0;k<3;++k) a[j][k]+=x[j]*x[k];
                a[j][3]+=x[j]*v.y;
            }
        }
        double beta[3]{missing,missing,missing};
        bool regular=n>=5;
        for (int j=0;j<3 && regular;++j) {
            int p=j;
            for (int k=j+1;k<3;++k) if (std::abs(a[k][j])>std::abs(a[p][j])) p=k;
            if (std::abs(a[p][j])<1e-12) { regular=false; break; }
            for (int k=j;k<4;++k) std::swap(a[p][k],a[j][k]);
            auto pivot=a[j][j];
            for (int k=j;k<4;++k) a[j][k]/=pivot;
            for (int i=0;i<3;++i) if (i!=j) {
                auto multiple=a[i][j];
                for (int k=j;k<4;++k) a[i][k]-=multiple*a[j][k];
            }
        }
        Distribution residual;
        double total_y=0, sse=0, sst=0, sse_bp=0, sst_bp=0, total_bp=0;
        if (regular) {
            for (int j=0;j<3;++j) beta[j]=static_cast<double>(a[j][3]);
            for (const auto& v:obs) { total_y+=v.y; total_bp+=std::expm1(v.y); }
            double avg=total_y/static_cast<double>(n), avg_bp=total_bp/static_cast<double>(n);
            for (const auto& v:obs) {
                double prediction=beta[0]+beta[1]*v.log_q+beta[2]*(v.x-v.log_q);
                double err=std::expm1(v.y)-std::max(0.,std::expm1(prediction));
                residual.add(err);
                sse+=std::pow(v.y-prediction,2);
                sst+=std::pow(v.y-avg,2);
                sse_bp+=err*err;
                sst_bp+=std::pow(std::expm1(v.y)-avg_bp,2);
            }
        }
        out << ',' << obs.size() << ',' << beta[0] << ',' << beta[1] << ',' << beta[2] << ','
            << (sst>0 ? 1-sse/sst : missing) << ',' << (sst_bp>0 ? 1-sse_bp/sst_bp : missing);
        residual.output(out);
    }
};

template<typename T> void read_exact(std::istream& in,T& data) {
    if (!in.read(reinterpret_cast<char*>(data.data()), static_cast<std::streamsize>(sizeof(data))))
        throw std::runtime_error("partial projection");
}
std::vector<Stock> read_day(const std::filesystem::path& path) {
    std::ifstream input(path,std::ios::binary);
    std::array<std::uint64_t,2> shape;
    read_exact(input,shape);
    if (!shape[0] || shape[0]>10000 || shape[1]>4000000) throw std::runtime_error("day shape outside envelope");
    std::vector<Stock> stocks(shape[0]);
    for (auto& s:stocks) read_exact(input,s.input);
    for (std::uint64_t row=0;row<shape[1];++row) {
        std::array<double,23> raw;
        read_exact(input,raw);
        if (!(raw[0]>=0.) || raw[0]>=stocks.size() || raw[0]!=std::floor(raw[0]) || !positive(raw[1]))
            throw std::runtime_error("invalid quote key");
        auto& stock=stocks[static_cast<std::size_t>(raw[0])];
        Levels levels;
        std::copy_n(raw.begin()+3,levels.size(),levels.begin());
        for (std::size_t slot=0;slot<cutoffs.size();++slot) {
            double age=cutoffs[slot]-raw[1];
            if (age<0 || age>9) continue;
            stock.quote[0][slot].offer(raw[1],raw[2],levels);
            if (std::isfinite(raw[2]) && raw[2]>=raw[1] && raw[2]<=cutoffs[slot])
                stock.quote[1][slot].offer(raw[1],raw[2],levels);
        }
    }
    if (input.peek()!=EOF) throw std::runtime_error("unexpected extra projection bytes");
    for (int model=0;model<4;++model) {
        std::vector<Stock*> ordered;
        for (auto& s:stocks) if (std::isfinite(s.input[5+model])) ordered.push_back(&s);
        std::sort(ordered.begin(),ordered.end(),[model](auto a,auto b){
            double x=a->input[5+model], y=b->input[5+model];
            return x!=y ? x>y : a->input[0]<b->input[0];
        });
        for (std::size_t top=0;top<tops.size();++top)
            for (std::size_t i=0;i<static_cast<std::size_t>(std::ceil(ordered.size()*tops[top]));++i)
                ordered[i]->selected[model]|=static_cast<std::uint8_t>(1u<<top);
    }
    return stocks;
}

using CoverageKey = std::tuple<std::string,int,int,int>;
using DepthKey = std::tuple<std::string,int,int,int,int,int>;
using CellKey = std::tuple<std::string,int,int,int,int,int,int>;
using AlphaKey = std::tuple<std::string,int,int,int,int>;
using FitKey = std::tuple<int,int,int,int>;
struct Alpha {
    std::array<Distribution,5> absolute, excess;
    std::array<Distribution,5> market;
    int support=0, intended=0;
    void add_day(const std::array<double,5>& all, const std::array<double,5>& top, int n, int candidates) {
        intended+=candidates;
        support+=n;
        if (!n) return;
        for (std::size_t j=0;j<latencies.size();++j) {
            absolute[j].add(top[j]/n);
            market[j].add(all[j]);
            excess[j].add(top[j]/n-all[j]);
        }
    }
};

std::vector<std::string> periods(const std::string& date) {
    if (date<="2025-09-30") return {"all","normal","dev_oof"};
    if (date<="2026-06-30") return {"all","normal","seen"};
    if (date.starts_with("2026-07")) return {"all","stress","july"};
    return {"all","stress"};
}

using Gross = std::array<double,5>;
Gross alpha_for(const Stock& stock,int clock,int exit_slot) {
    Gross gross;
    gross.fill(missing);
    Book exit(stock.quote[clock][exit_slot]);
    if (!positive(exit.mid)) return gross;
    for (int j=0;j<5;++j) {
        Book entry(stock.quote[clock][j]);
        if (!positive(entry.mid)) { gross.fill(missing); return gross; }
        gross[j]=(exit.mid/entry.mid-1)*10000;
    }
    return gross;
}

void accumulate_execution(Cell& cell, const Stock& stock, int clock, int exit_slot, int lag, int yuan) {
    ++cell.intent;
    Book now(stock.quote[clock][lag]), start(stock.quote[clock][0]), end(stock.quote[clock][exit_slot]);
    if (now.crossed || start.crossed || end.crossed) return;
    if (now.ask.usable() && start.ask.usable())
        cell.drift.add((now.ask.price[0]/start.ask.price[0]-1)*10000);
    if (positive(now.mid) && positive(start.mid)) cell.mid_drift.add((now.mid/start.mid-1)*10000);
    if (!now.ask.usable() || !end.bid.usable()) return;
    ++cell.observed_capacity;
    ++cell.observed_today;
    double max_lots=std::floor(std::min(now.ask.quantity,end.bid.quantity)/100)*100;
    double maximum=now.ask.sweep_shares(max_lots)*max_lots;
    cell.capacity.add(std::isfinite(maximum) ? maximum : 0.);
    if (std::isfinite(maximum)) cell.displayed+=maximum/3;
    double shares=now.ask.max_buy_shares(yuan);
    cell.below_lot+=shares<=0 && now.ask.notional>=yuan;
    if (now.ask.notional+1e-7<yuan) { ++cell.buy_through; return; }
    if (shares<=0) return;
    auto buy=now.ask.sweep_shares(shares), sell=end.bid.sweep_shares(shares);
    if (!positive(sell)) { ++cell.sell_through; return; }
    if (!positive(buy)) throw std::logic_error("covered buy differs from sweep");
    constexpr double fees=6.8;
    const double net=(sell/buy-1)*10000-fees;
    ++cell.absolute_filled;
    cell.unpaired_net.add(net);
    cell.ladder+=yuan/3.;
    if (start.ask.usable()) {
        ++cell.paired_touch;
        double baseline=(end.bid.price[0]/start.ask.price[0]-1)*10000-fees;
        double delay_touch=(end.bid.price[0]/now.ask.price[0]-1)*10000-fees;
        cell.add_net(net,baseline,delay_touch-net,buy*shares/3.);
    }
    bool common=true;
    for (int j=0;j<5 && common;++j) {
        Book other(stock.quote[clock][j]);
        double n=other.ask.max_buy_shares(yuan);
        common=!other.crossed && other.ask.usable() && other.ask.notional+1e-7>=yuan && n>0 && n<=end.bid.quantity;
    }
    if (common) cell.strict_net.add(net);
}

std::ofstream open_output(const std::filesystem::path& root,const char* name) {
    std::ofstream out(root/name);
    if (!out) throw std::runtime_error("cannot open aggregate output");
    out<<std::setprecision(12);
    return out;
}
void reduce(const std::filesystem::path& directory,const std::vector<std::string>& dates) {
    std::map<CoverageKey,Coverage> coverage;
    std::map<DepthKey,Depth> depth;
    std::map<CellKey,Cell> cells;
    std::map<AlphaKey,Alpha> alpha;
    std::map<FitKey,Fit> fit;
    auto daily=open_output(directory,"daily_capacity.csv");
    daily<<"date,clock,model,top_bp,exit_slot,lag,amount,screen_count_paths,visible_both_paths,buy_through,sell_through,paired_filled_paths,ladder_capacity,displayed_upper_bound,paired_executed,mean_net_bp\n";
    for (const auto& date:dates) {
        auto stocks=read_day(directory/(date+".bin"));
        auto groups=periods(date);
        for (int clock=0;clock<2;++clock) {
            for (auto& s:stocks) for (int slot=0;slot<11;++slot) {
                auto& q=s.quote[clock][slot];
                Book b(q);
                coverage[{date,clock,slot,0}].add(s,q,b);
                for (const auto& group:groups) {
                    for (int liq:{0,s.liquidity()}) {
                        coverage[{group,clock,slot,liq}].add(s,q,b);
                        for (int buy=0;buy<2;++buy) for (int yuan:amounts)
                            depth[{group,clock,slot,liq,buy,yuan}].add(q,b,buy,yuan);
                    }
                }
                if (groups.back()=="dev_oof" && !b.crossed) for (int buy=0;buy<2;++buy) for (int yuan:amounts)
                    for (int liq:{0,s.liquidity()})
                        fit[{clock,slot,liq,buy}].add(buy ? b.ask : b.bid,yuan,s.input[1],buy);
            }
            for (int slot=5;slot<13;++slot) {
                const int first=slot<11 ? slot : (slot==11 ? 5 : 8);
                const int last=slot<11 ? first+1 : first+3;
                std::array<Gross,4> market{};
                std::array<int,4> marketn{};
                Gross top_return[4][3]{};
                int top_n[4][3]{}, top_intended[4][3]{};
                for (auto& s:stocks) {
                    Gross g{};
                    for (int exit=first;exit<last;++exit) {
                        Gross point=alpha_for(s,clock,exit);
                        for (int j=0;j<5;++j) g[j]+=point[j]/(last-first);
                    }
                    for (int m=0;m<4;++m) {
                        if (!std::isfinite(s.input[5+m])) continue;
                        if (std::isfinite(g[0])) {
                            ++marketn[m];
                            for (int j=0;j<5;++j) market[m][j]+=g[j];
                        }
                        for (int top=0;top<3;++top) if (s.selected[m]&(1u<<top)) {
                            ++top_intended[m][top];
                            if (std::isfinite(g[0])) {
                                ++top_n[m][top];
                                for (int j=0;j<5;++j) top_return[m][top][j]+=g[j];
                            }
                            for (int j=0;j<5;++j) for (int yuan:amounts) {
                                for (int exit=first;exit<last;++exit) {
                                    accumulate_execution(cells[{date,clock,m,top,slot,j,yuan}],s,clock,exit,j,yuan);
                                    for (const auto& group:groups)
                                        accumulate_execution(cells[{group,clock,m,top,slot,j,yuan}],s,clock,exit,j,yuan);
                                }
                            }
                        }
                    }
                }
                for (int m=0;m<4;++m) {
                    if (marketn[m]) for (auto& g:market[m]) g /= marketn[m];
                    for (int i=0;i<3;++i) for (const auto& group:groups)
                        alpha[{group,clock,m,i,slot}].add_day(market[m],top_return[m][i],top_n[m][i],top_intended[m][i]);
                }
            }
        }
        for (auto it=cells.begin();it!=cells.end();) {
            auto& [key,c]=*it;
            const auto& [group,clock,m,top,slot,j,yuan]=key;
            if (group==date) {
                daily<<date<<','<<clock<<','<<models[m]<<','<<static_cast<int>(tops[top]*10000)<<','<<slot
                     <<','<<latencies[j]<<','<<yuan<<','<<c.intent<<','<<c.observed_capacity<<','
                     <<c.buy_through<<','<<c.sell_through<<','<<c.paired_touch<<','<<c.ladder*(slot<11 ? 3 : 1)
                     <<','<<c.displayed*(slot<11 ? 3 : 1)<<','<<c.executed*(slot<11 ? 3 : 1)<<','<<c.net.mean()<<'\n';
                it=cells.erase(it);
                continue;
            }
            // End the day only for groups to which this observation belongs.
            if (std::find(groups.begin(),groups.end(),group)!=groups.end()) c.seal_day(slot>=11);
            ++it;
        }
        std::cout << date << ' ' << stocks.size() << " stocks reduced\n" << std::flush;
    }
    auto cov=open_output(directory,"coverage.csv");
    cov<<"period,clock,slot,liquidity,pool,fresh,conflicts,two_sided,both_empty_or_invalid,crossed,ask_only,bid_only,up_locked,down_locked,both_five\n";
    for (const auto& [key,c]:coverage) {
        const auto& [period,clock,slot,liq]=key;
        cov<<period<<','<<clock<<','<<slot<<','<<liq<<','<<c.pool<<','<<c.fresh<<','<<c.conflicts
           <<','<<c.two<<','<<c.both_empty<<','<<c.crossed<<','<<c.ask_only<<','<<c.bid_only
           <<','<<c.up_locked<<','<<c.down_locked<<','<<c.both_five<<'\n';
    }
    auto book=open_output(directory,"depth.csv");
    book<<"period,clock,slot,liquidity,buy,amount,pool,fresh,usable,invalid,side_five,full,through";
    for (const auto* k:{"mid_bp","best_bp","visible_yuan"}) columns(book,k);
    book<<'\n';
    for (auto& [key,b]:depth) {
        const auto& [period,clock,slot,liq,buy,yuan]=key;
        book<<period<<','<<clock<<','<<slot<<','<<liq<<','<<buy<<','<<yuan<<','<<b.pool<<','
            <<b.fresh<<','<<b.usable<<','<<b.invalid<<','<<b.side_five<<','<<b.full<<','<<b.through;
        b.vs_mid.output(book); b.vs_best.output(book); b.visible.output(book); book<<'\n';
    }
    auto execution=open_output(directory,"execution.csv");
    execution<<"period,clock,model,top_bp,exit_slot,lag,amount,intent,absolute_filled,paired_touch,capacity_observed,buy_through,sell_through,below_lot";
    for (const auto* k:{"net_bp","unpaired_net_bp","touch0_bp","ask_drift_bp","mid_drift_bp","delta_bp","common_net_bp",
                         "pair_walk_bp","capacity_yuan","daily_net_bp","daily_delta_bp","daily_ladder_yuan","daily_visible_yuan","daily_executed_yuan"})
        columns(execution,k);
    execution<<'\n';
    for (auto& [key,c]:cells) {
        const auto& [period,clock,m,top,slot,j,yuan]=key;
        execution<<period<<','<<clock<<','<<models[m]<<','<<static_cast<int>(tops[top]*10000)<<','
                 <<slot<<','<<latencies[j]<<','<<yuan<<','<<c.intent<<','<<c.absolute_filled<<','<<c.paired_touch<<','
                 <<c.observed_capacity<<','<<c.buy_through<<','<<c.sell_through<<','<<c.below_lot;
        for (auto* data:{&c.net,&c.unpaired_net,&c.touch0,&c.drift,&c.mid_drift,&c.paired_delta,&c.strict_net,
                         &c.pair_cost,&c.capacity,&c.day_mean,&c.day_difference,&c.daily_ladder,&c.daily_visible,&c.daily_executed}) data->output(execution);
        execution<<'\n';
    }
    auto regress=open_output(directory,"impact_fit.csv");
    regress<<"clock,slot,liquidity,buy,observations,intercept,log_q_over_100k,log_100k_over_ADV20,r2_log,r2_bp";
    columns(regress,"residual_bp"); regress<<'\n';
    for (const auto& [key,f]:fit) {
        const auto& [clock,slot,liq,buy]=key;
        regress<<clock<<','<<slot<<','<<liq<<','<<buy;
        f.output(regress); regress<<'\n';
    }
    auto decay=open_output(directory,"alpha.csv");
    decay<<"period,clock,model,top_bp,exit_slot,lag,common_top_paths,intended";
    for (const auto* k:{"gross_bp","market_gross_bp","alpha_bp"}) columns(decay,k);
    decay<<",observed_half_life_seconds,half_life_status\n";
    for (auto& [key,a]:alpha) {
        const auto& [period,clock,m,top,slot]=key;
        double start=a.excess[0].mean(), half=missing;
        std::string status=!std::isfinite(start) ? "missing" : start<=0 ? "nonpositive_initial_alpha" : "over_60s";
        for (std::size_t j=1;positive(start) && j<latencies.size();++j) {
            double next=a.excess[j].mean(), prev=a.excess[j-1].mean();
            if (next<=start/2 && prev>start/2) {
                half=latencies[j-1]+(prev-start/2)/(prev-next)*(latencies[j]-latencies[j-1]);
                status="interpolated";
                break;
            }
        }
        for (int j=0;j<5;++j) {
            decay<<period<<','<<clock<<','<<models[m]<<','<<static_cast<int>(tops[top]*10000)<<','
                 <<slot<<','<<latencies[j]<<','<<a.support<<','<<a.intended;
            a.absolute[j].output(decay); a.market[j].output(decay); a.excess[j].output(decay);
            decay<<','<<half<<','<<status<<'\n';
        }
    }
}
}  // namespace

int main(int argc,char** argv) {
    try {
        if (argc==2 && std::string(argv[1])=="--self-test") {
            Quote quote;
            Levels levels{10,9.9,9.8,9.7,9.6,1000,2000,3000,4000,5000,
                          10.1,10.2,10.3,10.4,10.5,1000,2000,3000,4000,5000};
            quote.offer(10.,10.5,levels);
            Book book(quote);
            double expected=15000./(1000.+4900./10.2);
            if (std::abs(book.ask.sweep_notional(15000)-expected)>1e-12
                || std::abs(book.ask.sweep_shares(2000)-10.15)>1e-12 || positive(book.ask.sweep_notional(500000))
                || book.ask.max_buy_shares(15000)!=1400 || !positive(book.mid))
                throw std::logic_error("multi-level buy/fill test");
            levels[0]=0.; levels[5]=0.;
            quote.offer(10.,10.5,levels);
            if (!quote.conflict || quote.present()) throw std::logic_error("duplicate-clock conflict test");
            std::cout<<"synthetic ladder and duplicate-clock tests passed\n";
            return 0;
        }
        if (argc<3 || argc>26) throw std::invalid_argument("expected work directory and at most 24 locked days");
        std::vector<std::string> dates(argv+2,argv+argc);
        if (!std::is_sorted(dates.begin(),dates.end())
            || std::adjacent_find(dates.begin(),dates.end())!=dates.end())
            throw std::invalid_argument("dates must be unique and sorted");
        for (const auto& date:dates) if (date.size()!=10 || date<"2024-07-01" || date>"2026-10-30")
            throw std::invalid_argument("date outside historical bounds");
        reduce(argv[1],dates);
        return 0;
    } catch (const std::exception& e) {
        std::cerr<<e.what()<<'\n';
        return 1;
    }
}
