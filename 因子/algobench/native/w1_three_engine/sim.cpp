#include "panel.hpp"

namespace w1 {
struct Arm {
    std::string name; char family{}; double initial{}; unsigned pct{},window{};
    int basket{},seconds{}; double delay{},availability{};
};
struct Impact { double a,b,d,error,depth,small,large; };
using ImpactMap=std::array<std::array<std::array<Impact,2>,3>,3>;
std::vector<Arm> read_arms(const Paths& p) {
    std::ifstream in(p);std::vector<Arm> a;std::set<std::string> names;
    Arm x;
    while(in>>x.name>>x.family>>x.initial>>x.pct>>x.window>>x.basket>>x.seconds>>x.delay>>x.availability) {
        if(!names.insert(x.name).second||!positive(x.initial)||x.pct<1||x.pct>5||
            (x.window!=1&&x.window!=2)||x.delay<0||
            (x.family!='A'&&x.family!='B'&&x.family!='C')||
            (x.family=='B'&&(x.basket<0||x.basket>3))||
            (x.family=='C'&&x.availability!=.1&&x.availability!=.3))
            throw std::runtime_error("Invalid frozen arm");
        a.push_back(x);
    }
    if(!in.eof()||a.empty()||a.size()>12)throw std::runtime_error("Trial count or parse");
    return a;
}
struct Trade {double q{},value{},flow{};};
struct Daily {
    double nav{},cash{},stock_value{},opening_cash{},base_pnl{},base_buy{},base_sell{},base_fee{};
    double direct{},carry{},matched_long{},matched_reverse{},entry_sell{},entry_buy{},exit_sell{},exit_buy{};
    double carry_abs{},carry_open_abs{},future_pnl{},future_basis{},future_beta{},margin{},future_actual{};
    double future_fee{},future_roll{},impact{},delay{},identity{},funding_error{},availability_ceiling{};
    unsigned future_contracts{},selected_top{},selected_bottom{},traded_top{},traded_bottom{},remaining_names{};
    double index2000{},index1000{},index_cover{},old_cap{},cycle_budget{},c_notional{},c_net{},c_paired{};
};
struct PriceMap {
    const ImpactMap& impact;
    static unsigned group(double x){return x<=1./3?0:x<=2./3?1:2;}
    const Impact& params(const Extra& x,unsigned i,unsigned w,bool buy)const {
        return impact[w][group(x.liquidity[i][1])][buy];
    }
    double bp(const Extra& x,unsigned i,unsigned w,bool buy,double q) const {
        const auto& p=params(x,i,w,buy);
        return std::max(0.,std::expm1(p.a+p.b*std::log(std::clamp(q,50000.,500000.)/100000.)+
                p.d*std::log(100000./x.liquidity[i][0]))+p.error);
    }
    bool usable(const Extra& x,unsigned i)const {
        return positive(x.liquidity[i][0])&&positive(x.liquidity[i][1]);
    }
    double ceiling(const Extra& x,unsigned i,unsigned w,bool buy)const {
        return std::min(500000.,params(x,i,w,buy).depth);
    }
};
class Account {
    Book book;
    Config cfg=clean_config();
    const Arm& arm;
    PriceMap prices;
    const Panel& panel;
    std::vector<double> delta,mark_prev;
    double nav,previous_base{},previous_carry{},futures_settle{},margin{};
    int contracts{};
    const Day* day{}; const Extra* ext{};
    Result r;
    Daily* d{};
    double stock_fraction()const{return arm.family=='B'?.8:1.;}
    Trade trade(unsigned id,unsigned w,bool buy,double want,double budget,bool base=false,double delayed=0.) {
        const auto& s=day->rows[id];
        if(!positive(want)||!positive(s[factor])||!positive(s[reference])||!prices.usable(*ext,id))return {};
        if(!buy)want=std::min(want,book.avail[id]);
        const auto ref=s[reference]*s[factor];
        const double planned=std::min({want*ref,
            std::max(0.,prices.ceiling(*ext,id,w,buy)-book.used[w][id]),
            buy?budget:std::numeric_limits<double>::infinity()});
        if(!positive(planned))return {};
        want=std::min(want,planned/ref);
        const double extra=prices.bp(*ext,id,w,buy,planned);
        const auto k=quote_start+8*w+unsigned(buy);
        auto adj=s;
        adj[k]*=1.+(buy?1.:-1.)*(extra+delayed)/10000.;
        // Visible depth is a fill ceiling as well as a planned-notional cap.
        if(positive(adj[k]))want=std::min(want,std::max(0.,prices.ceiling(*ext,id,w,buy)-
            book.used[w][id])/(adj[k]*s[factor]));
        // Only a complete holding liquidation can use an odd-lot sell.
        if(!buy&&(!base||want+tiny<book.base[id]))
            want=book.round_order(want*s[factor],id,cfg)/s[factor];
        double value=0.;
        auto q=book.fill(adj,id,w,buy,want,budget,cfg,r,value,base);
        if(q<=tiny)return {};
        book.base[id]+=(buy?q:-q);
        if(!buy)book.avail[id]-=q;
        if(book.avail[id]<-tiny||book.base[id]<-tiny||book.avail[id]>book.base[id]+tiny)
            throw std::runtime_error("T+1 inventory violation "+day->date);
        const double fee=value*(buy?buy_fee:sell_fee);
        d->impact+=q*s[factor]*std::abs(s[k])*extra/10000.;
        d->delay+=q*s[factor]*std::abs(s[k])*delayed/10000.;
        return {q,value,(buy?-value:value)-fee};
    }
    double value(const std::vector<double>& q) const {
        double val=0.;
        for(unsigned i=0;i<q.size();++i)if(std::abs(q[i])>tiny) {
            if(!positive(mark_prev[i]))throw std::runtime_error("Unmarked held inventory "+day->date);
            val+=q[i]*mark_prev[i];
        }
        return val;
    }
    double absvalue(const std::vector<double>& q) const {
        double val=0.;
        for(unsigned i=0;i<q.size();++i)if(std::abs(q[i])>tiny) {
            if(!positive(mark_prev[i]))throw std::runtime_error("Unmarked residual "+day->date);
            val+=std::abs(q[i])*mark_prev[i];
        }
        return val;
    }
    double restore(unsigned w) {
        double flow=0.;
        for(auto i:day->observed) if(delta[i]>tiny) {
            auto a=trade(i,w,false,delta[i],0.);
            delta[i]-=a.q;flow+=a.flow;
        }
        // Repair from actually available cash, not expected closing proceeds.
        if(w==0)book.entry_funding=book.cash;
        for(auto i:day->observed) if(delta[i]<-tiny) {
            auto a=trade(i,w,true,-delta[i],book.cash);
            delta[i]+=a.q;flow+=a.flow;
        }
        return flow;
    }
    double rebalance(const std::vector<unsigned>& basket) {
        const auto n=book.base.size();
        std::vector<double> weight(n),gap(n);
        if(arm.family=='A'){
            for(auto i:day->observed)if(positive(day->rows[i][weight_index]))weight[i]=1./day->index_members;
        }else if(!basket.empty())for(auto i:basket)weight[i]=1./basket.size();
        // Do not treat prior failed overlay inventory as desired beta inventory.
        double opening_buy_cash=book.cash,flow=0.,request=0.;
        for(auto i:day->observed){
            if(std::abs(delta[i])>tiny)continue;
            const auto& s=day->rows[i];
            if(!positive(s[reference])||!positive(s[factor]))continue;
            const double target=book.round_order(nav*stock_fraction()*weight[i]/s[reference],i,cfg)/s[factor];
            gap[i]=target-book.base[i];
            if(gap[i]<-tiny){
                const auto a=trade(i,0,false,-gap[i],0.,true);
                flow+=a.flow; d->base_sell+=a.value;d->base_fee+=a.value*sell_fee;
            } else request+=gap[i]*s[reference]*s[factor]*(1.+buy_fee);
        }
        // Base orders cannot consume as-yet unconfirmed sale proceeds.
        book.entry_funding=opening_buy_cash;
        const double scale=request>0?std::min(1.,opening_buy_cash/request):0.;
        for(auto i:day->observed)if(gap[i]>tiny){
            const auto& s=day->rows[i];
            const auto a=trade(i,0,true,gap[i],gap[i]*s[reference]*s[factor]*(1.+buy_fee)*scale,true);
            flow+=a.flow;d->base_buy+=a.value;d->base_fee+=a.value*buy_fee;
        }
        return flow;
    }
    double settle_futures() {
        const auto& s=*day;const auto& x=*ext;
        const int old=contracts; const double oldmark=s.roll?s.old_settle:s.settle;
        const double held=old*s.multiplier*(oldmark-futures_settle);
        const double target=(1.-stock_fraction())*nav;
        const int desired=static_cast<int>(std::floor(target/(x.im_reference*s.multiplier)));
        const auto exec=[&](int next){
            const double adj=s.roll ?
                (old*(x.im_old_close-oldmark)+next*(s.settle-x.im_close))*s.multiplier :
                (next-old)*(s.settle-x.im_close)*s.multiplier;
            const double notional=(s.roll ? old*x.im_old_close+next*x.im_close :
                        std::abs(next-old)*x.im_close)*s.multiplier;
            const double roll=s.roll?std::min(old*oldmark,next*s.settle)*s.multiplier*s.roll_bp/10000.:0.;
            return std::array{adj,notional*im_side_fee,roll};
        };
        contracts=desired;auto e=exec(contracts);
        while(contracts>0&&book.cash+held+e[0]-e[1]-e[2]<contracts*s.settle*s.multiplier*s.margin_rate){
            --contracts;e=exec(contracts);
        }
        const double pnl=held+e[0]-e[1]-e[2];
        d->future_beta=old*futures_settle*s.multiplier*x.csi1000_ret;
        d->future_basis=pnl-d->future_beta;
        d->future_fee=e[1];d->future_roll=e[2];
        d->future_contracts=contracts;d->future_actual=contracts*s.settle*s.multiplier;
        futures_settle=s.settle;margin=d->future_actual*s.margin_rate;book.cash+=pnl;
        if(book.cash+tiny<margin)throw std::runtime_error("IM margin "+s.date);
        return pnl;
    }
public:
    Account(const Panel& p,const Arm& a,const ImpactMap& im):
        book(p.markets.size(),p.markets),arm(a),prices{im},panel(p),
        delta(p.markets.size()),mark_prev(p.markets.size()),nav(a.initial) {book.cash=nav;cfg.channel=a.window==2;}
    Daily run(unsigned t,const Venues& ranks,const std::vector<unsigned>& basket) {
        Daily out;d=&out;day=&panel.days[t];ext=&panel.extra[t];r={};
        out.index2000=day->benchmark_return[0];out.index1000=ext->csi1000_ret;out.index_cover=day->benchmark_coverage[0];
        out.opening_cash=book.cash;
        out.carry_open_abs=absvalue(delta);
        const double opening_cash=book.cash,old_margin=margin,opening_nav=nav;
        book.cash-=old_margin; // margin is not spending money
        if(book.cash< -tiny)throw std::runtime_error("Opening cash < margin");
        book.current_day=day;book.accounting_day=t;book.entry_funding=book.cash;
        for(auto& u:book.used)std::fill(u.begin(),u.end(),0.);
        for(auto& o:book.ordered)std::fill(o.begin(),o.end(),0.);
        for(auto i:day->observed) if(positive(day->rows[i][retired])){
            book.base[i]=0.;delta[i]=0.;
        }
        book.avail=book.base;
        double carry_flow=restore(0);
        double base_flow=rebalance(basket);

        // At this point actual shares vs beta book differ only by prior carry.
        // New round-trip legs are isolated by name to keep attribution exact.
        const auto high=tails(ranks,arm.pct,false);
        const auto low=arm.family=='A'?tails(ranks,arm.pct,true):std::vector<unsigned>{};
        const unsigned n=book.base.size();
        std::vector<Trade> entry(n);
        std::vector<double> remain(n),newdelta(n);
        const auto potential=[&](unsigned i) {
            const auto& s=day->rows[i];
            if(std::abs(delta[i])>tiny||!positive(book.avail[i])||!positive(s[reference])||!positive(s[factor]))return 0.;
            return book.avail[i]*s[reference]*s[factor];
        };
        double top_cap=0.,bottom_cap=0.;
        for(auto i:high)top_cap+=potential(i);
        for(auto i:low)bottom_cap+=potential(i);
        out.selected_top=high.size();out.selected_bottom=low.size();
        out.old_cap=top_cap;
        // The maximum planned round-trip funding is fixed using old shares and
        // reference prices; individual fills are subject to the future observed
        // window's real side and capacity only inside T5::fill.
        out.cycle_budget=arm.family=='A'?std::min(top_cap,bottom_cap):
            std::min({top_cap,nav*(1.-stock_fraction()),book.cash});
        double fresh_flow=0.,released=0.;
        if(arm.family=='A'&&bottom_cap>tiny) {
            for(auto i:low) {
                const double cap=potential(i); if(cap<=tiny)continue;
                auto a=trade(i,0,false,book.avail[i]*out.cycle_budget/bottom_cap,0.);
                if(a.q<=tiny)continue;
                entry[i]=a;remain[i]=a.q;newdelta[i]-=a.q;
                released+=a.flow;fresh_flow+=a.flow;out.entry_sell+=a.value;++out.traded_bottom;
            }
        }else if(arm.family=='B')released=out.cycle_budget;
        const double initial_released=released;
        // Only actual released net cash is available for the buy leg of A.
        const double buy_budget=std::min({released,out.cycle_budget,book.cash});
        book.entry_funding=buy_budget;
        double spent=0.;
        if(top_cap>tiny&&buy_budget>tiny)for(auto i:high){
            const double cap=potential(i);if(cap<=tiny)continue;
            const auto a=trade(i,0,true,book.avail[i],
                std::max(0.,std::min(buy_budget-spent,buy_budget*cap/top_cap)),false,arm.delay);
            if(a.q<=tiny)continue;
            entry[i]=a;remain[i]=a.q;newdelta[i]+=a.q;
            spent-=a.flow;fresh_flow+=a.flow;out.entry_buy+=a.value;++out.traded_top;
        }
        out.funding_error=std::max(0.,spent-initial_released);
        if(out.funding_error>.01)throw std::runtime_error("Unreleased buy funding "+day->date);
        // A's leftover cash, plus later actual sale proceeds, funds only its
        // own Bottom repurchases. B holds the unused sleeve cash.
        double cycle_cash=arm.family=='A'?released-spent:0.;
        for(unsigned w=1;w<=2;++w) {
            carry_flow+=restore(w); // prior residuals have priority in each window
            if(w<arm.window)continue;
            for(auto i:high)if(remain[i]>tiny) {
                const auto a=trade(i,w,false,remain[i],0.);
                if(a.q<=tiny)continue;
                remain[i]-=a.q;newdelta[i]-=a.q;fresh_flow+=a.flow;
                if(arm.family=='A')cycle_cash+=a.flow;
                const double apportioned=entry[i].q>0?entry[i].flow*a.q/entry[i].q:0.;
                out.direct+=apportioned+a.flow;
                out.matched_long+=entry[i].value*a.q/entry[i].q;
                out.exit_sell+=a.value;
            }
            if(arm.family=='A')for(auto i:low)if(remain[i]>tiny){
                const auto a=trade(i,w,true,remain[i],std::max(0.,std::min(cycle_cash,book.cash)),false,arm.delay);
                if(a.q<=tiny)continue;
                remain[i]-=a.q;newdelta[i]+=a.q;fresh_flow+=a.flow;cycle_cash+=a.flow;
                out.direct+=entry[i].flow*a.q/entry[i].q+a.flow;
                out.matched_reverse+=entry[i].value*a.q/entry[i].q;
                out.exit_buy+=a.value;
                if(cycle_cash<-.01)throw std::runtime_error("Unfunded reverse buyback "+day->date);
            }
        }
        // Close valuation uses raw signed economic close marks, not artificial mid.
        for(auto i:day->observed)if(positive(day->rows[i][close_mark]))mark_prev[i]=day->rows[i][close_mark];
        const double old_end=value(delta),fresh_end=value(newdelta);
        out.carry=carry_flow+old_end-previous_carry+fresh_flow+fresh_end-out.direct;
        for(unsigned i=0;i<n;++i){delta[i]+=newdelta[i];out.remaining_names+=std::abs(delta[i])>tiny;}
        out.carry_abs=absvalue(delta);
        out.stock_value=value(book.base);
        previous_carry=value(delta);
        const double base_end=out.stock_value-previous_carry;
        out.base_pnl=base_end-previous_base+base_flow;previous_base=base_end;
        book.cash+=old_margin;
        if(arm.family=='B')out.future_pnl=settle_futures();
        out.margin=margin;out.cash=book.cash;
        out.nav=out.stock_value+book.cash;
        const double fee_flow=base_flow+carry_flow+fresh_flow+out.future_pnl;
        out.identity=std::max(std::abs(out.cash-opening_cash-fee_flow),
            std::abs(out.nav-opening_nav-out.base_pnl-out.direct-out.carry-out.future_pnl));
        if(out.identity>.01||out.cash<-.01||!positive(out.nav))
            throw std::runtime_error("NAV identity "+day->date+" "+std::to_string(out.identity));
        nav=out.nav;
        return out;
    }
};

Daily borrow_relaxed(const Panel& p,unsigned t,const Venues& full,const Arm& arm,const ImpactMap& map){
    // Conditional capacity only, NOT a security eligibility assertion.
    Daily o;const auto& d=p.days[t];const auto& x=p.extra[t];Book b(p.markets.size(),p.markets);
    b.current_day=&d;const auto c=clean_config();PriceMap pm{map};
    auto low=tails(full,arm.pct,true);o.selected_bottom=low.size();
    o.index2000=d.benchmark_return[0];o.index1000=x.csi1000_ret;o.index_cover=d.benchmark_coverage[0];
    double margin=0.,gain=0.;
    for(auto i:low){
        const auto& s=d.rows[i];
        if(!pm.usable(x,i)||!positive(d.lagged[i][3])||!positive(d.lagged[i][arm.window]))continue;
        auto bid=b.price(s,i,0,false,c,nullptr),ask=b.price(s,i,arm.window,true,c,nullptr);
        if(!positive(bid)||!positive(ask))continue;
        const auto planned=std::min({pm.ceiling(x,i,0,false),pm.ceiling(x,i,arm.window,true),
            .1*d.lagged[i][3],.1*d.lagged[i][arm.window],.1*execution_capacity(d,i,0,true),
            .1*execution_capacity(d,i,arm.window,true),500000.});
        if(!positive(planned))continue;
        bid*=1.-pm.bp(x,i,0,false,planned)/10000.;
        ask*=1.+pm.bp(x,i,arm.window,true,planned)/10000.;
        if(!positive(bid)||!positive(ask)||(positive(s[limit_down])&&bid<s[limit_down])||
            (positive(s[limit_up])&&ask>s[limit_up]))continue;
        double qty=b.round_order(planned/std::max({s[reference],bid,ask}),i,c);
        if(qty<=0)continue;
        // Availability is a fractional expectation, not a fractional executable order.
        const double notional=qty*bid*arm.availability;
        const double cap=std::min(notional,std::max(0.,arm.initial-margin));
        if(cap<=0)continue;
        margin+=cap;gain+=cap*((bid*(1.-sell_fee)-ask*(1.+buy_fee))/bid);
        ++o.c_paired;
    }
    o.c_notional=margin;o.c_net=gain;o.availability_ceiling=arm.availability;
    return o;
}
void write(const Paths& dest,const std::vector<Day>& days,const std::vector<Arm>& arms,
           const std::vector<std::vector<Daily>>& result) {
    std::ofstream f(dest);f<<std::setprecision(17);
    f<<"date,arm,family,nav,cash,stock_value,opening_cash,base_pnl,base_buy,base_sell,base_fee,"
     "direct,carry,matched_long,matched_reverse,entry_sell,entry_buy,exit_sell,exit_buy,carry_abs,carry_open_abs,"
     "future_pnl,future_basis,future_beta,margin,future_actual,future_fee,future_roll,impact,delay,identity,funding_error,"
     "future_contracts,selected_top,selected_bottom,traded_top,traded_bottom,remaining_names,"
     "index2000,index1000,index_cover,old_cap,cycle_budget,c_notional,c_net,c_paired\n";
    for(unsigned j=0;j<arms.size();++j)for(unsigned t=0;t<days.size();++t){
        const auto& d=result[j][t];f<<days[t].date<<','<<arms[j].name<<','<<arms[j].family<<','
        <<d.nav<<','<<d.cash<<','<<d.stock_value<<','<<d.opening_cash<<','<<d.base_pnl<<','<<d.base_buy<<','<<d.base_sell<<','<<d.base_fee<<','
        <<d.direct<<','<<d.carry<<','<<d.matched_long<<','<<d.matched_reverse<<','<<d.entry_sell<<','<<d.entry_buy<<','<<d.exit_sell<<','<<d.exit_buy<<','
        <<d.carry_abs<<','<<d.carry_open_abs<<','<<d.future_pnl<<','<<d.future_basis<<','<<d.future_beta<<','<<d.margin<<','<<d.future_actual<<','
        <<d.future_fee<<','<<d.future_roll<<','<<d.impact<<','<<d.delay<<','<<d.identity<<','<<d.funding_error<<','
        <<d.future_contracts<<','<<d.selected_top<<','<<d.selected_bottom<<','<<d.traded_top<<','<<d.traded_bottom<<','<<d.remaining_names<<','
        <<d.index2000<<','<<d.index1000<<','<<d.index_cover<<','<<d.old_cap<<','<<d.cycle_budget<<','<<d.c_notional<<','<<d.c_net<<','<<d.c_paired<<'\n';
    }
    if(!f)throw std::runtime_error("W1 daily output");
}
}
int main(int argc,char** argv){
    try{
        if(argc!=6)throw std::runtime_error("sim projections T5-work frozen-cfg output workers");
        const unsigned threads=std::stoi(argv[5]);if(!threads||threads>8)throw std::runtime_error("W1 lease cores");
        const auto arms=w1::read_arms(argv[3]);
        const auto p=w1::load(argv[1],argv[2]);const auto n=p.days.size();
        std::vector<w1::Venues> full,member;
        for(unsigned t=0;t<n;++t){full.push_back(w1::rank(p,t,false));member.push_back(w1::rank(p,t,true));}
        const auto baskets=w1::baskets(p,full);
        w1::ImpactMap map{};std::ifstream f(std::filesystem::path(argv[2])/"impact.bin",std::ios::binary);
        read_exact(f,map);if(f.peek()!=std::char_traits<char>::eof())throw std::runtime_error("Impact shape");
        std::vector<std::vector<w1::Daily>> result(arms.size());
        std::vector<std::string> errors(arms.size());std::atomic<unsigned> next=0;
        auto run=[&](){
            for(unsigned j;(j=next.fetch_add(1))<arms.size();)try{
                auto& out=result[j];const auto& a=arms[j];out.reserve(n);
                w1::Account acct(p,a,map);
                for(unsigned t=0;t<n;++t) {
                    if(a.family=='C')out.push_back(w1::borrow_relaxed(p,t,full[t],a,map));
                    else out.push_back(acct.run(t,a.family=='A'?member[t]:full[t],
                        a.family=='B'?baskets[t].monthly[a.basket]:std::vector<unsigned>{}));
                }
            }catch(const std::exception& e){errors[j]=e.what();}
        };
        std::vector<std::thread> workers;for(unsigned i=1;i<threads;++i)workers.emplace_back(run);run();
        for(auto& th:workers)th.join();
        for(unsigned j=0;j<arms.size();++j)if(!errors[j].empty())throw std::runtime_error(arms[j].name+": "+errors[j]);
        w1::write(argv[4],p.days,arms,result);
        std::cout<<arms.size()<<" immutable arms x "<<n<<" sessions\n";
    }catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
}
