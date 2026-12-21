#include "../w1_three_engine/panel.hpp"
#define main w5_unused_w1_sim_main
#include "../w1_three_engine/sim.cpp"
#undef main
// W5 extends the W1 signed native panel, PriceMap and T5 Book, retaining the
// shared physical per-stock/per-window capacity, T+1 and integer IM contracts.
namespace w5 {
using namespace w1;
struct Spec {
    std::string name;
    int channel{}, signal{}, kind{}; // channel 0 AM/1 PM; score index; kind 0 equal,1 K300,2 K500,3 dual
    bool sz_only{};
    double stock{},smart{},capital{};
    unsigned pct{};
    // D5 extension: the original W5 structures retain their exact path.
    bool d5{},pre_pool{},consensus{},im{true};
    unsigned reverse_pct{},reverse_scope{}; // 0: none, 1: SZ, 2: joint
    double liquidity_floor{},down_margin{},up_margin{};
    bool audit_slots{},priority2{},prior_normal{},clear0934{},inactive{};
    int flow_mode{}; // 0: baseline/A, 1: B full transfer, 2: C cash release, 3: D coverage-protected transfer
    int spare_mode{}; // 0: baseline/A, 1: B tail pre-order slack round-robin, 2: C head pre-order slack round-robin
};
struct Input {
    std::array<std::vector<double>,4> score;
    std::array<std::vector<double>,2> weight;
    std::array<unsigned char,2> event;
    std::array<std::vector<double>,2> buy_scores,sell_scores;
    std::vector<double> pre_bid,pre_ask;
    std::vector<unsigned char> risk;
    std::vector<unsigned char> flow_groups;
    bool history_ready{};
    std::vector<unsigned char> history_h;
};
std::vector<Input> read_input(const Panel& p,const Paths& w) {
    std::ifstream f(w/"w5-extra.bin",std::ios::binary);
    uint32_t nd,sz;read_exact(f,nd);read_exact(f,sz);
    if(nd!=p.days.size()||sz!=p.sz)throw std::runtime_error("W5 input shape");
    std::vector<Input> rows(nd);
    for(unsigned t=0;t<nd;++t) {
        char date[10];read_exact(f,date);
        if(std::string_view(date,10)!=p.days[t].date)throw std::runtime_error("W5 date mismatch");
        auto& x=rows[t];
        for(auto& v:x.score){v.resize(sz);for(auto& q:v)read_exact(f,q);}
        for(auto& v:x.weight){v.resize(sz);for(auto& q:v)read_exact(f,q);}
        read_exact(f,x.event);
        for(auto& v:x.weight) {
            double sum=0.;for(auto q:v){if(!std::isfinite(q)||q<0)throw std::runtime_error("W3 weight");sum+=q;}
            if(std::abs(sum-1.)>1e-10)throw std::runtime_error("W3 SZ mapping");
        }
    }
    if(f.peek()!=std::char_traits<char>::eof())throw std::runtime_error("W5 trailing input");
    return rows;
}
std::vector<Spec> read_specs(const Paths& path) {
    std::ifstream f(path);std::vector<Spec> v;
    std::string name;int scope,channel,signal,kind;double stock,smart;unsigned pct;
    std::set<std::string> names;
    while(f>>name>>scope>>channel>>signal>>kind>>stock>>smart>>pct){
        if(!names.insert(name).second||scope<0||scope>1||channel<0||channel>1||signal<0||signal>3||
           kind<0||kind>3||stock<=0||stock>=1||smart<0||smart>1||pct<1||pct>2||
           (kind>0&&scope!=1))throw std::runtime_error("W5 invalid frozen structure");
        for(double c:{20e6,30e6,50e6,100e6})v.push_back({name,channel,signal,kind,bool(scope),stock,smart,c,pct});
    }
    if(!f.eof()||names.size()!=10||v.size()!=40)throw std::runtime_error("W5 trial count");
    return v;
}
Venues rank(const Panel& p,const Input& x,unsigned t,const Spec& a,bool members) {
    Venues v;const auto& d=p.days[t];const auto score=[&](unsigned i){
        return i<p.sz?x.score[a.signal][i]:d.rows[i][sig_morning+a.channel];};
    for(unsigned i:d.observed) {
        const auto& s=d.rows[i];
        if((a.sz_only&&i>=p.sz)|| (members&&!positive(s[weight_index]))||
           !positive(s[reference])||!positive(s[factor])||!positive(s[executable])||
           positive(s[retired])||!std::isfinite(score(i)))continue;
        v[i>=p.sz].push_back(i);
    }
    for(auto& v0:v)std::sort(v0.begin(),v0.end(),[&](unsigned i,unsigned j){
        return score(i)!=score(j)?score(i)>score(j):i<j;});
    return v;
}
std::vector<std::vector<unsigned>> hit300(const Panel& p,const std::vector<Input>& x) {
    // Freeze monthly on past 20 complete eligible days in SZSE, same formula
    // as W1. No current-day score or turnover enters choice.
    Spec a{"hit",0,0,0,true,.8,0.,100e6,1};
    const unsigned n=p.sz,T=p.days.size();
    std::vector<std::vector<unsigned char>> hits(T,std::vector<unsigned char>(n)),elig=hits;
    std::vector<std::vector<unsigned>> out(T);
    for(unsigned t=0;t<T;++t) {
        auto v=rank(p,x[t],t,a,false)[0];
        for(auto i:v)elig[t][i]=1;
        for(auto i:tail(v,2,false))hits[t][i]=1;
        if(t<20)continue;
        if(t>20&&p.days[t].date.substr(0,7)==p.days[t-1].date.substr(0,7)){out[t]=out[t-1];continue;}
        std::vector<unsigned> ids,counts(n);
        const auto& liq=p.extra[t].liquidity;
        for(unsigned i=0;i<n;++i) {
            if(!positive(liq[i][0])||!positive(liq[i][1]))continue;
            unsigned count=0;
            for(unsigned j=t-20;j<t;++j){count+=elig[j][i];counts[i]+=hits[j][i];}
            if(count==20)ids.push_back(i);
        }
        if(ids.size()<300)throw std::runtime_error("W5 SZ hit history");
        std::sort(ids.begin(),ids.end(),[&](unsigned i,unsigned j){
            if(counts[i]!=counts[j])return counts[i]>counts[j];
            return liq[i][1]!=liq[j][1]?liq[i][1]>liq[j][1]:i<j;});
        out[t].assign(ids.begin(),ids.begin()+300);
    }
    return out;
}
struct SalesAudit {unsigned id;double old,buys,sold,smart_old,smart_sold;};
struct CashAudit {unsigned id,window;bool buy; double qty,value,fee,cash_after;};
bool pre_risk_keep(const Spec& a,const Stock& s,const Extra& x,const Input& in,unsigned i,bool buy){
    if(a.liquidity_floor>0. && (!positive(x.liquidity[i][1])||x.liquidity[i][1]<=a.liquidity_floor))return false;
    if(buy&&a.down_margin>0. && (!positive(in.pre_bid[i])||!positive(s[limit_down])||in.pre_bid[i]/s[limit_down]-1.<a.down_margin))return false;
    if(!buy&&a.up_margin>0. && (!positive(in.pre_ask[i])||!positive(s[limit_up])||1.-in.pre_ask[i]/s[limit_up]<a.up_margin))return false;
    return true;
}
struct BuySlot {
    unsigned id;
    bool head,blocked,submitted;
    double capacity,allocation,spent;
#ifdef D5_LOT_AUDIT
    double old_shares{},history{},depth{},submitted_shares{},filled_shares{};
#endif
};

// 头部只预留同一账户状态下前 2% 独立入选的额度。
// 同窗未成交的剩余额度不能再分配。
double slot_budget(double budget,double head_capacity,size_t count,size_t head,size_t rank,bool priority){
    if(!count||head>count||rank>=count)throw std::runtime_error("Invalid allocation rank");
    if(!priority)return budget/count;
    const double reserve=std::min(budget,head_capacity);
    return rank<head ? reserve/head : (budget-reserve)/(count-head);
}
#ifdef D5_PREFUND
#include "../d5_twoway_ledger/prefund_plan.hpp"
#endif
struct Row : Daily {
#ifdef D5_PREFUND
    FrozenPlan plan;
    std::vector<Trade> fills;
#endif
#ifdef D5_HOLDINGS_AUDIT
    std::vector<double> opening_old_snapshot;
    std::vector<double> opening_delta_snapshot;
#endif
    std::vector<BuySlot> slots;
    std::vector<SalesAudit> sale_audit;
    double index_sz{},eta_target{},eta_old{},smart_value{},trade_value{},base_flow{},carry_flow{},fresh_flow{},
           smart_new_buy{},smart_old_sell{},old_inventory_error{},base_funding_error{},future_target{},sell_old_value{};
    double trade_sz_direct{},trade_sh_direct{},trade_sz_matched{},trade_sh_matched{};
    double smart_base_flow{},smart_base_pnl{},trading_base_pnl{};
    std::vector<CashAudit> cash_audit;
    double positive_direct{},negative_direct{},buy_carry{},sell_carry{},
           reverse_released{},buffer_available{},buy_budget{},buy_spent{},buy_requested{},
           min_cash{},opening_margin{},pre_filter_top{},pre_filter_bottom{};
};
class Account {
    Book book;
    Config cfg=clean_config();
    const Spec& a;
    PriceMap prices;
    const Panel& panel;
    std::vector<double> delta,mark,smart_qty,smart_avail,smart_target;
    std::vector<double> opening_old,opening_smart,bought_today,sold_today,smart_sold_today;
    double nav,previous_base{},previous_carry{},previous_smart{},futures_settle{},margin{};
    double previous_buy_carry{},previous_sell_carry{},buy_restore{},sell_restore{};
    int contracts{};
    const Day* day{};const Extra* ext{};Row* d{};Result r{};
    bool dual()const{return a.kind==3;}
    // Physical old shares belong to one securities account. Base rebalances
    // keep sleeve ownership; active T0/repair may borrow the other sleeve.
    double old_trade(unsigned i,bool base=false)const{
        return std::max(0.,book.avail[i]-(dual()&&base?smart_avail[i]:0.));
    }
    Trade trade(unsigned id,unsigned w,bool buy,double want,double budget,bool base=false,bool smart=false) {
        const auto& s=day->rows[id];
        if(!positive(want)||!positive(s[factor])||!positive(s[reference])||!prices.usable(*ext,id))return {};
        const double old=buy?0.:(dual()?(smart?smart_avail[id]:old_trade(id,base)):book.avail[id]);
        if(!buy)want=std::min(want,old);
        const double fee=buy?buy_fee:sell_fee;
        const double ref=s[reference]*s[factor];
        const double planned=std::min({want*ref,std::max(0.,prices.ceiling(*ext,id,w,buy)-book.used[w][id]),
           buy?budget:std::numeric_limits<double>::infinity()});
        if(!positive(planned))return {};
        want=std::min(want,planned/ref);
        const double extra=prices.bp(*ext,id,w,buy,planned);
        const auto k=quote_start+8*w+unsigned(buy);
        auto adj=s;
        adj[k]*=1.+(buy?1.:-1.)*extra/10000.;
#ifdef D5_PREFUND
        // Opening requests already reserve shared depth at the upper price.
        if(w!=0)
#endif
        if(positive(adj[k]))want=std::min(want,std::max(0.,prices.ceiling(*ext,id,w,buy)-book.used[w][id])/(adj[k]*s[factor]));
        if(!buy&&(!base||want+tiny<book.base[id]))
            want=book.round_order(want*s[factor],id,cfg)/s[factor];
        double value=0.;const auto q=book.fill(adj,id,w,buy,want,std::max(0.,budget),cfg,r,value,base);
        if(q<=tiny)return {};
        // A trading sale consumes trading old shares first, then the smart
        // old shares. It changes sellable physical inventory, not base
        // sleeve ownership: delta accounts for unmatched replacement shares.
        const double smart_sold=(!buy&&dual()) ? (smart?q:
            std::max(0.,q-std::max(0.,book.avail[id]-smart_avail[id]))) : 0.;
        book.base[id]+=(buy?q:-q);
        if(buy)bought_today[id]+=q;else {sold_today[id]+=q;smart_sold_today[id]+=smart_sold;}
        if(!buy){
            book.avail[id]-=q;
            smart_avail[id]-=smart_sold;
            d->old_inventory_error=std::max(d->old_inventory_error,q-old);
            d->sell_old_value+=value;
        }
        if(dual()&&smart){
            smart_qty[id]+=(buy?q:-q);
        }
        if(base&&smart) {
            if(buy)d->smart_new_buy+=value;else d->smart_old_sell+=value;
        }
        const double trade_fee=value*fee;
        if(a.d5){
            d->cash_audit.push_back({id,w,buy,q,value,trade_fee,book.cash});
            d->min_cash=std::min(d->min_cash,book.cash);
            if(book.cash<0.)throw std::runtime_error("D5 negative intraday cash "+day->date);
        }
        if(base)d->base_fee+=trade_fee;
        d->impact+=q*s[factor]*std::abs(s[k])*extra/10000.;
        if(book.avail[id]<-tiny||book.base[id]<-tiny||book.avail[id]>book.base[id]+tiny||
           smart_avail[id]<-tiny||smart_avail[id]>book.avail[id]+tiny||
           smart_qty[id]<-tiny||book.cash<-.01||d->old_inventory_error>tiny)
            throw std::runtime_error("W5 T+1/sleeve inventory or cash "+day->date);
        return {q,value,(buy?-value:value)-trade_fee};
    }
    double value(const std::vector<double>& q,bool absolute=false)const{
        double v=0.;
        for(unsigned i=0;i<q.size();++i)if(std::abs(q[i])>tiny){
            if(!positive(mark[i]))throw std::runtime_error("W5 unmarked "+day->date);
            v+=(absolute?std::abs(q[i]):q[i])*mark[i];}
        return v;
    }
    double restore(unsigned w) {
        double flow=0.;
        for(auto i:day->observed)if(delta[i]>tiny){
            auto x=trade(i,w,false,delta[i],0.);
            delta[i]-=x.q;flow+=x.flow;buy_restore+=x.flow;
        }
        // Entry sale proceeds are not treated as already settled funding.
        for(auto i:day->observed)if(delta[i]<-tiny){
            auto x=trade(i,w,true,-delta[i],book.cash);
            delta[i]+=x.q;flow+=x.flow;sell_restore+=x.flow;
        }
        return flow;
    }
    double target_qty(unsigned i,double weight)const{
        const auto& s=day->rows[i];
        if(!positive(s[reference])||!positive(s[factor]))return 0.;
        return book.round_order(nav*a.stock*weight/s[reference],i,cfg)/s[factor];
    }
    double rebalance(const Input& in,const std::vector<unsigned>& basket,unsigned t) {
        const unsigned n=book.base.size();
        std::vector<double> tw(n),g1(n),g2(n);
        double flow=0.,request=0.;
        if(a.kind==0) {
            unsigned count=0;
            for(auto i:day->observed)if((!a.sz_only||i<panel.sz)&&positive(day->rows[i][weight_index]))++count;
            if(!count)throw std::runtime_error("W5 zero base universe");
            for(auto i:day->observed)if((!a.sz_only||i<panel.sz)&&positive(day->rows[i][weight_index]))tw[i]=1./count;
        } else {
            const auto k=a.kind==1?0:1;
            // Target quantities are frozen on W3 scheduled rebalance/forced
            // event; rejected/unfilled shares retry until the next decision.
            if(t==0||in.event[k]) {
                std::fill(smart_target.begin(),smart_target.end(),0.);
                for(auto i:day->observed)if(i<panel.sz)smart_target[i]=target_qty(i,in.weight[k][i]*(dual()?a.smart:1.));
            }
            if(dual()&&!basket.empty())for(unsigned i:basket)tw[i]=(1.-a.smart)/basket.size();
        }
        const double cash_before=std::min(book.cash,book.entry_funding); // no base sales fund same-window base buys
        const auto planned=[&](unsigned i,double gap){
            if(gap<=tiny)return 0.;
            return gap*day->rows[i][reference]*day->rows[i][factor]*(1.+buy_fee);};
        for(auto i:day->observed){
            if(std::abs(delta[i])>tiny)continue;
            const auto& st=day->rows[i];
            if(!positive(st[reference])||!positive(st[factor]))continue;
            if(a.kind==0)g2[i]=target_qty(i,tw[i])-book.base[i];
            else if(dual()){
                g1[i]=smart_target[i]-smart_qty[i];
                g2[i]=target_qty(i,tw[i])-(book.base[i]-smart_qty[i]);
            } else g1[i]=smart_target[i]-book.base[i];
            for(int sleeve=0;sleeve<2;++sleeve) {
                const bool smart=sleeve==0;const double gap=smart?g1[i]:g2[i];
                if(gap< -tiny){
                    const auto x=trade(i,0,false,-gap,0.,true,smart);
                    flow+=x.flow;d->base_sell+=x.value;if(smart)d->smart_base_flow+=x.flow;
                }else request+=planned(i,gap);
            }
        }
        book.entry_funding=cash_before;
        const double scale=request>0?std::min(1.,cash_before/request):0.;
        double spent=0.;
        for(auto i:day->observed)for(int sleeve=0;sleeve<2;++sleeve){
            bool smart=sleeve==0;const double gap=smart?g1[i]:g2[i];
            if(gap<=tiny)continue;
            auto x=trade(i,0,true,gap,planned(i,gap)*scale,true,smart);
            flow+=x.flow;spent-=x.flow;d->base_buy+=x.value;if(smart)d->smart_base_flow+=x.flow;
        }
        d->base_funding_error=std::max(0.,spent-cash_before);
        if(d->base_funding_error>.01)throw std::runtime_error("W5 unreleased base funding");
        return flow;
    }
    double settle_futures(){
        const auto& s=*day;const auto& x=*ext;
        const int old=contracts;const double oldmark=s.roll?s.old_settle:s.settle;
        const double held=old*s.multiplier*(oldmark-futures_settle);
        // Hedge actual residual cash (including the just-settled holding
        // P&L), not a theoretical allocation. Preserve a working T0 cash
        // buffer net of the margin needed for the actual cash hedge.
        const double wanted=std::max(0.,book.cash+held);
        const double nominal_buffer=nav*(1.-a.stock)*(dual()?1.-a.smart:1.);
        const double buffer=std::min(nominal_buffer,wanted*(1.-s.margin_rate));
        d->future_target=wanted;
        const int desired=static_cast<int>(std::floor(wanted/(x.im_reference*s.multiplier)));
        const auto exec=[&](int next){
            const double adj=s.roll?(old*(x.im_old_close-oldmark)+next*(s.settle-x.im_close))*s.multiplier:
                (next-old)*(s.settle-x.im_close)*s.multiplier;
            const double notional=(s.roll?old*x.im_old_close+next*x.im_close:std::abs(next-old)*x.im_close)*s.multiplier;
            const double roll=s.roll?std::min(old*oldmark,next*s.settle)*s.multiplier*s.roll_bp/10000.:0.;
            return std::array{adj,notional*im_side_fee,roll};
        };
        contracts=desired;auto e=exec(contracts);
        while(contracts>0&&book.cash+held+e[0]-e[1]-e[2]<contracts*s.settle*s.multiplier*s.margin_rate+buffer){--contracts;e=exec(contracts);}
        const double pnl=held+e[0]-e[1]-e[2];
        d->future_beta=old*futures_settle*s.multiplier*x.csi1000_ret;
        d->future_basis=pnl-d->future_beta;d->future_fee=e[1];d->future_roll=e[2];
        d->future_contracts=contracts;d->future_actual=contracts*s.settle*s.multiplier;
        futures_settle=s.settle;margin=d->future_actual*s.margin_rate;book.cash+=pnl;
        if(book.cash+tiny<margin)throw std::runtime_error("W5 IM margin "+s.date);
        return pnl;
    }
public:
    Account(const Panel& p,const Spec& spec,const ImpactMap& im):book(p.markets.size(),p.markets),
      a(spec),prices{im},panel(p),delta(p.markets.size()),mark(p.markets.size()),
      smart_qty(p.markets.size()),smart_avail(p.markets.size()),smart_target(p.markets.size()),
      opening_old(p.markets.size()),opening_smart(p.markets.size()),bought_today(p.markets.size()),sold_today(p.markets.size()),smart_sold_today(p.markets.size()),
      nav(spec.capital){book.cash=nav;cfg.channel=a.channel;}
    Row run(unsigned t,const Input& in,const Venues& ranks,const std::vector<unsigned>& basket,double sz_index,
            const Venues& sell_ranks={}
#ifdef D5_FLOWACCOUNT
            ,int exit_channel_override=-1
#endif
    ) {
        Row out;d=&out;day=&panel.days[t];ext=&panel.extra[t];r={};
        out.index2000=day->benchmark_return[0];out.index1000=ext->csi1000_ret;out.index_sz=sz_index;
        out.index_cover=day->benchmark_coverage[0];out.opening_cash=book.cash;
        out.carry_open_abs=value(delta,true);
        const double opening_cash=book.cash,old_margin=margin,opening_nav=nav;
        buy_restore=sell_restore=0.;out.opening_margin=old_margin;
        book.cash-=old_margin;
        out.min_cash=book.cash;
        if(book.cash< -tiny)throw std::runtime_error("W5 opening cash < margin");
        book.current_day=day;book.accounting_day=t;book.entry_funding=book.cash;
        for(auto& z:book.used)std::fill(z.begin(),z.end(),0.);
        for(auto& z:book.ordered)std::fill(z.begin(),z.end(),0.);
        for(auto i:day->observed)if(positive(day->rows[i][retired])){
            book.base[i]=0.;delta[i]=0.;smart_qty[i]=0.;smart_target[i]=0.;
        }
        book.avail=book.base;
        for(unsigned i=0;i<book.base.size();++i)smart_avail[i]=std::min(smart_qty[i],book.avail[i]);
        opening_old=book.avail;opening_smart=smart_avail;
#ifdef D5_HOLDINGS_AUDIT
        out.opening_old_snapshot=opening_old;
        out.opening_delta_snapshot=delta;
#endif
        std::fill(bought_today.begin(),bought_today.end(),0.);std::fill(sold_today.begin(),sold_today.end(),0.);std::fill(smart_sold_today.begin(),smart_sold_today.end(),0.);
#ifdef D5_PREFUND
        out.plan=freeze_opening(*day,*ext,prices,cfg,a,opening_old,delta,ranks,nav,book.cash,
                                in.flow_groups.empty()?nullptr:&in.flow_groups,
                                in.history_ready?&in.history_h:nullptr);
        const auto high=a.inactive?std::vector<unsigned>{}:tails(ranks,a.pct,false);
        const std::vector<unsigned> low;
        const unsigned n=book.base.size();
        std::vector<Trade> entry(n);std::vector<double> remain(n),fresh(n);
        double carry_flow=0.,base_flow=0.,fresh_flow=0.,reverse_flow=0.,reverse_direct=0.;
        out.selected_top=out.pre_filter_top=high.size();
        out.old_cap=out.buy_requested=out.plan.requested;
        out.cycle_budget=out.buy_budget=out.plan.budget;
        out.buffer_available=out.plan.buffer;
        for(const auto& order:out.plan.orders){
            const unsigned i=order.id;
            const auto& s=day->rows[i];
            const bool base=order.kind==Reservation::Build||order.kind==Reservation::Reduce;
            Trade x{};
            if(order.raw>0.){
                const double before=book.ordered[0][i];
                x=trade(i,0,order.buy(),order.raw/s[factor],order.reserved,base);
                const double submitted=(book.ordered[0][i]-before)/s[reference];
                if(std::abs(submitted-order.raw)>tiny)
                    throw std::runtime_error("Opening order resized");
                if(-x.flow>order.reserved+tiny||x.q*s[factor]>order.raw+tiny)
                    throw std::runtime_error("Opening fill beyond reservation");
            }
            out.fills.push_back(x);
            if(base){
                base_flow+=x.flow;
                if(order.buy())out.base_buy+=x.value;else out.base_sell+=x.value;
            }else if(order.kind==Reservation::Repair){
                delta[i]-=x.q;carry_flow+=x.flow;buy_restore+=x.flow;
            }else{
                out.slots.push_back({i,order.head,false,order.raw>0,order.capacity,order.allocation,-x.flow});
                if(x.q<=tiny)continue;
                entry[i]=x;remain[i]=x.q;fresh[i]+=x.q;fresh_flow+=x.flow;
                out.buy_spent-=x.flow;out.entry_buy+=x.value;++out.traded_top;
            }
        }
        if(out.buy_spent>out.plan.active_cash+tiny)throw std::runtime_error("Opening cash error");
#else
        double carry_flow=restore(0),base_flow=rebalance(in,basket,t);
        auto high=tails(ranks,a.pct,false);
        auto low=a.reverse_pct?tails(sell_ranks,a.reverse_pct,false):std::vector<unsigned>{};
        if(a.inactive)high.clear();
        out.pre_filter_top=high.size();out.pre_filter_bottom=low.size();
        if(a.d5){
            const auto keep=[&](unsigned i,bool buy){return pre_risk_keep(a,day->rows[i],*ext,in,i,buy);};
            std::erase_if(high,[&](unsigned i){return !keep(i,true);});
            std::erase_if(low,[&](unsigned i){return !keep(i,false);});
            // Sell takes priority; do not consume the same old shares for a second leg.
            const std::set<unsigned> reverse(low.begin(),low.end());
            std::erase_if(high,[&](unsigned i){return reverse.contains(i);});
        }
        out.selected_top=high.size();
        out.selected_bottom=low.size();
        const unsigned n=book.base.size();
        std::vector<Trade> entry(n);std::vector<double> remain(n),fresh(n);
        const auto potential=[&](unsigned i){
            const auto& s=day->rows[i];
            if(std::abs(delta[i])>tiny||!positive(old_trade(i))||!positive(s[reference])||!positive(s[factor]))return 0.;
            return old_trade(i)*s[reference]*s[factor];};
        double top_cap=0.,all_old=0.,bottom_cap=0.;
        for(auto i:day->observed)all_old+=potential(i);
        for(auto i:high)top_cap+=potential(i);
        for(auto i:low)bottom_cap+=potential(i);
        const double p=double(high.size())/std::max<size_t>(1,ranks[0].size()+ranks[1].size());
        if(p>0&&all_old>0)out.eta_old=top_cap/all_old/p;
        if(p>0&&a.kind>0){
            const auto& w=in.weight[a.kind==1?0:1];
            double overlap=0.;
            for(auto i:high)if(i<panel.sz)overlap+=w[i];
            out.eta_target=overlap/p;
        }
        out.old_cap=top_cap;
        const double sleeve_cash=nav*(1.-a.stock)*(dual()?1.-a.smart:1.);
        out.cycle_budget=std::min({top_cap,sleeve_cash,book.cash});
        // Never free same-window sale proceeds from base rebalance. At
        // most the remaining confirmed cash after base buys can be used.
        const double confirmed_buffer=std::max(0.,std::min({sleeve_cash,book.entry_funding,book.cash}));
        double fresh_flow=0.,spent=0.,reverse_flow=0.,reverse_direct=0.;
        out.buffer_available=confirmed_buffer;out.buy_requested=top_cap;
        if(a.reverse_pct&&bottom_cap>tiny){
            for(auto i:low){
                if(potential(i)<=tiny)continue;
                auto x=trade(i,0,false,old_trade(i),0.);
                if(x.q<=tiny)continue;
                entry[i]=x;remain[i]=x.q;fresh[i]-=x.q;
                reverse_flow+=x.flow;out.reverse_released+=x.flow;out.entry_sell+=x.value;++out.traded_bottom;
            }
        }
        if(a.reverse_pct)out.cycle_budget=std::min({top_cap,confirmed_buffer+out.reverse_released,book.cash});
        book.entry_funding=a.reverse_pct?std::max(0.,out.cycle_budget):std::max(0.,std::min(out.cycle_budget,book.entry_funding));
        const double budget=book.entry_funding;
        out.buy_budget=budget;
        const auto head=a.audit_slots ? tails(ranks,2,false).size() : 0;
        double head_cap=0.;
        if(a.audit_slots){
            if(head>high.size())throw std::runtime_error("Invalid head coverage");
            for(size_t j=0;j<head;++j)head_cap+=potential(high[j]);
        }
        if(a.audit_slots||(top_cap>tiny&&budget>tiny))for(size_t j=0;j<high.size();++j){
            const auto i=high[j];
            const double cap=potential(i);
            const double alloc=a.kind==0?slot_budget(budget,head_cap,high.size(),head,j,a.priority2):budget*cap/top_cap;
            // 剔除在排名和定额之后执行，拒绝的资金留在现金中。
            const bool blocked=a.clear0934&&!(in.risk.at(i)&2);
            if(a.audit_slots)out.slots.push_back({i,j<head,blocked,false,cap,alloc,0.});
#ifdef D5_LOT_AUDIT
            if(!a.audit_slots)throw std::runtime_error("Lot audit requires fixed slots");
            auto& observation=out.slots.back();
            const auto& stock=day->rows[i];
            observation.old_shares=opening_old[i]*stock[factor];
            observation.history=cfg.participation*nz(day->lagged[i][3]);
            observation.depth=prices.usable(*ext,i)?prices.ceiling(*ext,i,0,true):0.;
            const auto ordered_before=book.ordered[0][i];
#endif
            if(blocked||cap<=tiny||alloc<=0.||budget<=tiny)continue;
            const auto before=r.submitted_buy;
            auto x=trade(i,0,true,old_trade(i),std::max(0.,std::min(budget-spent,alloc)));
            if(a.audit_slots){
                out.slots.back().submitted=r.submitted_buy>before;
                out.slots.back().spent=-x.flow;
#ifdef D5_LOT_AUDIT
                observation.submitted_shares=std::round((book.ordered[0][i]-ordered_before)/stock[reference]);
                observation.filled_shares=std::round(x.q*stock[factor]);
#endif
                if(-x.flow>alloc+1e-7)throw std::runtime_error("Slot budget exceeded");
            }
            if(x.q<=tiny)continue;
            entry[i]=x;remain[i]=x.q;fresh[i]+=x.q;spent-=x.flow;fresh_flow+=x.flow;
            out.entry_buy+=x.value;++out.traded_top;
        }
        out.funding_error=std::max(0.,spent-budget);
        out.buy_spent=spent;
        if(out.funding_error>.01)throw std::runtime_error("W5 unfunded active purchase");
#endif
#ifdef D5_FLOWACCOUNT
        const int saved_cfg_channel=cfg.channel;
        const int active_exit_ch=exit_channel_override>=0?exit_channel_override:a.channel;
        cfg.channel=active_exit_ch;
#else
        const int active_exit_ch=a.channel;
#endif
        for(unsigned w=1;w<=2;++w){
            carry_flow+=restore(w);
            if(w<unsigned(active_exit_ch+1))continue;
            for(auto i:high)if(remain[i]>tiny){
                auto x=trade(i,w,false,remain[i],0.);
                if(x.q<=tiny)continue;
                remain[i]-=x.q;fresh[i]-=x.q;fresh_flow+=x.flow;
                const double direct=entry[i].flow*x.q/entry[i].q+x.flow;
                const double matched=entry[i].value*x.q/entry[i].q;
                out.direct+=direct;out.matched_long+=matched;out.exit_sell+=x.value;
                if(i<panel.sz){out.trade_sz_direct+=direct;out.trade_sz_matched+=matched;}
                else {out.trade_sh_direct+=direct;out.trade_sh_matched+=matched;}
            }
            for(auto i:low)if(remain[i]>tiny){
                auto x=trade(i,w,true,remain[i],book.cash);
                if(x.q<=tiny)continue;
                remain[i]-=x.q;fresh[i]+=x.q;reverse_flow+=x.flow;
                reverse_direct+=entry[i].flow*x.q/entry[i].q+x.flow;
                out.matched_reverse+=entry[i].value*x.q/entry[i].q;out.exit_buy+=x.value;
            }
        }
#ifdef D5_FLOWACCOUNT
        cfg.channel=saved_cfg_channel;
#endif
        for(auto i:day->observed)if(positive(day->rows[i][close_mark]))mark[i]=day->rows[i][close_mark];
        const double old_end=value(delta),fresh_end=value(fresh);
        out.positive_direct=out.direct;out.negative_direct=reverse_direct;
        if(a.d5){
            // Split residuals by economic direction, including losses from
            // overnight repair, not just the unpaired entry-day mark.
            double old_buy=0.,old_sell=0.,new_buy=0.,new_sell=0.;
            for(unsigned i=0;i<n;++i){
                if(delta[i]>tiny)old_buy+=delta[i]*mark[i];else if(delta[i]<-tiny)old_sell+=delta[i]*mark[i];
                if(fresh[i]>tiny)new_buy+=fresh[i]*mark[i];else if(fresh[i]<-tiny)new_sell+=fresh[i]*mark[i];
            }
            out.buy_carry=buy_restore+old_buy-previous_buy_carry+fresh_flow+new_buy-out.positive_direct;
            out.sell_carry=sell_restore+old_sell-previous_sell_carry+reverse_flow+new_sell-reverse_direct;
            previous_buy_carry=old_buy+new_buy;previous_sell_carry=old_sell+new_sell;
        }
        fresh_flow+=reverse_flow;out.direct+=reverse_direct;
        out.carry=carry_flow+old_end-previous_carry+fresh_flow+fresh_end-out.direct;
        for(unsigned i=0;i<n;++i){
            delta[i]+=fresh[i];out.remaining_names+=std::abs(delta[i])>tiny;
            if(dual() && smart_qty[i]>book.base[i]-delta[i]+tiny)
                throw std::runtime_error("W5 economic sleeve ownership exceeds base "+day->date);
        }
        out.carry_abs=value(delta,true);out.stock_value=value(book.base);previous_carry=value(delta);
        const double base_end=out.stock_value-previous_carry;
        out.base_pnl=base_end-previous_base+base_flow;previous_base=base_end;
        out.smart_value=dual()?value(smart_qty):(a.kind>0?base_end:0.);
        out.trade_value=dual()?base_end-out.smart_value:(a.kind==0?base_end:0.);
        out.smart_base_pnl=out.smart_value-previous_smart+out.smart_base_flow;previous_smart=out.smart_value;
        out.trading_base_pnl=out.base_pnl-out.smart_base_pnl;
        book.cash+=old_margin;
        out.future_pnl=a.im?settle_futures():0.;out.margin=margin;out.cash=book.cash;
        out.nav=out.stock_value+book.cash;out.base_flow=base_flow;out.carry_flow=carry_flow;out.fresh_flow=fresh_flow;
        out.identity=std::max(std::abs(out.cash-opening_cash-base_flow-carry_flow-fresh_flow-out.future_pnl),
          std::abs(out.nav-opening_nav-out.base_pnl-out.direct-out.carry-out.future_pnl));
        if(out.identity>.01||out.cash<-.01||!positive(out.nav))throw std::runtime_error("W5 NAV "+day->date);
        for(unsigned i=0;i<n;++i)if(sold_today[i]>tiny){
            const double er=std::max({0.,sold_today[i]-opening_old[i],smart_sold_today[i]-opening_smart[i],sold_today[i]-smart_sold_today[i]-(opening_old[i]-opening_smart[i])});
            if(er>tiny)throw std::runtime_error("W5 independent opening inventory tally");
            out.sale_audit.push_back({i,opening_old[i],bought_today[i],sold_today[i],opening_smart[i],smart_sold_today[i]});
        }
        nav=out.nav;return out;
    }
};
void write(const Paths& dest,const Panel& p,const std::vector<Spec>& specs,const std::vector<std::vector<Row>>& rows){
    std::ofstream f(dest);f<<std::setprecision(17);
    f<<"date,arm,capital,nav,cash,stock_value,opening_cash,base_pnl,base_buy,base_sell,base_fee,direct,carry,matched_long,entry_buy,exit_sell,carry_abs,carry_open_abs,future_pnl,future_basis,future_beta,margin,future_actual,future_fee,future_roll,impact,identity,funding_error,future_contracts,selected_top,traded_top,remaining_names,index2000,index1000,index_cover,index_sz,old_cap,cycle_budget,eta_target,eta_old,smart_value,trade_value,base_flow,carry_flow,fresh_flow,smart_new_buy,smart_old_sell,old_inventory_error,base_funding_error,future_target,sell_old_value,trade_sz_direct,trade_sh_direct,trade_sz_matched,trade_sh_matched,smart_base_flow,smart_base_pnl,trading_base_pnl\n";
    for(unsigned j=0;j<specs.size();++j)for(unsigned t=0;t<rows[j].size();++t) {
        const auto& d=rows[j][t];f<<p.days[t].date<<','<<specs[j].name<<','<<specs[j].capital<<','
          <<d.nav<<','<<d.cash<<','<<d.stock_value<<','<<d.opening_cash<<','<<d.base_pnl<<','<<d.base_buy<<','<<d.base_sell<<','<<d.base_fee<<','
          <<d.direct<<','<<d.carry<<','<<d.matched_long<<','<<d.entry_buy<<','<<d.exit_sell<<','<<d.carry_abs<<','<<d.carry_open_abs<<','
          <<d.future_pnl<<','<<d.future_basis<<','<<d.future_beta<<','<<d.margin<<','<<d.future_actual<<','<<d.future_fee<<','<<d.future_roll<<','
          <<d.impact<<','<<d.identity<<','<<d.funding_error<<','<<d.future_contracts<<','<<d.selected_top<<','<<d.traded_top<<','<<d.remaining_names<<','
          <<d.index2000<<','<<d.index1000<<','<<d.index_cover<<','<<d.index_sz<<','<<d.old_cap<<','<<d.cycle_budget<<','<<d.eta_target<<','<<d.eta_old<<','
          <<d.smart_value<<','<<d.trade_value<<','<<d.base_flow<<','<<d.carry_flow<<','<<d.fresh_flow<<','<<d.smart_new_buy<<','<<d.smart_old_sell<<','
          <<d.old_inventory_error<<','<<d.base_funding_error<<','<<d.future_target<<','<<d.sell_old_value<<','<<d.trade_sz_direct<<','<<d.trade_sh_direct<<','<<d.trade_sz_matched<<','<<d.trade_sh_matched<<','<<d.smart_base_flow<<','<<d.smart_base_pnl<<','<<d.trading_base_pnl<<'\n';
    }
    if(!f)throw std::runtime_error("W5 output");
    std::ofstream audit(dest.string()+".sales.csv");audit<<std::setprecision(17);
    audit<<"date,arm,capital,panel_id,old,bought,sold,smart_old,smart_sold\n";
    for(unsigned j=0;j<specs.size();++j)for(unsigned t=0;t<rows[j].size();++t)for(const auto& a:rows[j][t].sale_audit)
        audit<<p.days[t].date<<','<<specs[j].name<<','<<specs[j].capital<<','<<a.id<<','<<a.old<<','<<a.buys<<','<<a.sold<<','<<a.smart_old<<','<<a.smart_sold<<'\n';
    if(!audit)throw std::runtime_error("W5 audit output");
}
}
#ifndef W5_LIBRARY
int main(int argc,char** argv){
    try{
        if(argc!=6&&argc!=7)throw std::runtime_error("sim projection work cfg csv workers [smoke]");
        const unsigned workers=std::stoi(argv[5]);if(workers<1||workers>8)throw std::runtime_error("W5 lease");
        const auto specs=w5::read_specs(argv[3]);
        const auto p=w1::load(argv[1],argv[2]);
        const auto in=w5::read_input(p,argv[2]);const auto baskets=w5::hit300(p,in);
        const unsigned days=argc==7&&std::string_view(argv[6])=="smoke"?30:p.days.size();
        w1::ImpactMap impact{};std::ifstream f(std::filesystem::path(argv[2])/"impact.bin",std::ios::binary);
        read_exact(f,impact);if(f.peek()!=std::char_traits<char>::eof())throw std::runtime_error("W5 impact");
        std::vector<double> sz_index;std::vector<double> prev(p.sz);
        for(const auto& d:p.days){
            double ret=0.;unsigned count=0;
            for(auto i:d.observed)if(i<p.sz){
                const auto& s=d.rows[i];const double prior=positive(s[reference])&&positive(s[factor])?s[reference]*s[factor]:prev[i];
                if(positive(s[weight_index])){++count;if(positive(prior)&&positive(s[close_mark]))ret+=s[close_mark]/prior-1.;}
                if(positive(s[close_mark]))prev[i]=s[close_mark];
            }
            if(!count)throw std::runtime_error("W5 SZ index");
            sz_index.push_back(ret/count);
        }
        std::vector<std::vector<w5::Row>> out(specs.size());
        std::vector<std::string> err(specs.size());std::atomic<unsigned> next=0;
        auto run=[&](){
            for(unsigned j;(j=next.fetch_add(1))<specs.size();)try{
                const auto& a=specs[j];w5::Account acct(p,a,impact);
                for(unsigned t=0;t<days;++t){
                    auto ranks=w5::rank(p,in[t],t,a,a.kind==0);
                    out[j].push_back(acct.run(t,in[t],ranks,baskets[t],sz_index[t]));
                }
            }catch(const std::exception& e){err[j]=e.what();}
        };
        std::vector<std::thread> ts;for(unsigned i=1;i<workers;++i)ts.emplace_back(run);run();for(auto& t:ts)t.join();
        for(unsigned j=0;j<err.size();++j)if(!err[j].empty())throw std::runtime_error(specs[j].name+" "+std::to_string(specs[j].capital)+": "+err[j]);
        w5::write(argv[4],p,specs,out);std::cout<<specs.size()<<" accounts x "<<days<<" sessions\n";
    }catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
}
#endif
