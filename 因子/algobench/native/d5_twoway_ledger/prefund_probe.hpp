#pragma once
#include "day_prefix.hpp"

namespace d5 {
void apply_membership(Panel& p){
    std::vector<bool> prior(p.sz);
    for(auto& day:p.days){
        std::vector<bool> current(p.sz);
        for(unsigned i:day.observed){
            auto& s=day.rows[i];
            current[i]=positive(s[weight_index]);
            s[weight_index]=prior[i]&&positive(s[executable])&&!positive(s[retired])&&
                            positive(s[reference])&&positive(s[factor]) ? 1. : 0.;
        }
        prior.swap(current);
    }
}

void prefund_test(){
    Venues v;v[0].resize(100);
    for(unsigned i=0;i<100;++i)v[0][i]=i;
    std::vector<OpeningResources> b(100,{10.,1.e5,1.e5,1000.,0.,false});
    b[0].gap=-100.; b[1].repair=true;b[1].gap=-1000.;b[2].gap=100.;
    const auto a=reserve_orders(b,v,2,false,20000.,18000.);
    const auto c=reserve_orders(b,v,5,true,20000.,18000.);
    if(!std::equal(a.orders.begin(),a.orders.end(),c.orders.begin())||
       c.orders[0].kind!=Reservation::Repair||c.orders[1].kind!=Reservation::Reduce||
       c.orders[2].kind!=Reservation::Build||c.orders[3].raw!=400||c.orders[4].raw!=0||
       c.base_cash+c.active_cash>20000.)
        throw std::runtime_error("Prefund priority self-test");
    const auto empty=reserve_orders(b,v,5,true,0.,18000.);
    if(empty.active_cash!=0||empty.base_cash!=0)throw std::runtime_error("Unconfirmed proceeds");
}

void prefund_run(Panel& full,const std::vector<Spec>& specs,const std::vector<Input>& inputs,
                 const w1::ImpactMap& impact,const std::vector<double>& index,const Paths& work,
                 const Paths& output,std::vector<std::vector<Row>>& rows,unsigned count){
    if((count!=24&&count!=308)||full.sz!=full.markets.size()||specs.size()!=6||full.days.size()!=308)
        throw std::runtime_error("Prefund scope");
    apply_membership(full);
    std::ofstream log;
    log.exceptions(std::ios::badbit|std::ios::failbit);
    log.open(output.string()+".orders.csv");
    log<<std::setprecision(17)<<"date,arm,capital,kind,id,head,raw,limit,reserved,old,history,depth,allocation,filled,flow\n";
    for(unsigned j=0;j<specs.size();++j){
        const auto& a=specs[j];
        const auto expected=std::string(j%3==0?"equal_2_c":j%3==1?"equal_5_c":"priority2_5_c")+(j<3?"2":"3");
        if(a.name!=expected||a.channel||!a.d5||!a.sz_only||!a.pre_pool||!a.im||!a.audit_slots||
           a.capital!=1e8||a.stock!=(j<3?.98:.97)||a.priority2!=(j%3==2)||a.pct!=(j%3==0?2:5)||
           a.kind||a.reverse_pct||a.prior_normal||a.clear0934)
            throw std::runtime_error("Frozen prefund accounts");
        Panel prefix;
        prefix.markets=full.markets;prefix.sz=full.sz;
        auto history=read_capacity_warmup(work,full.sz,full.days.front().date);
        w5::Account continuous(full,a,impact),past(prefix,a,impact);
        for(unsigned t=0;t<count;++t){
            const auto& day=full.days[t];
            const auto& x=inputs[t];
            const auto buy=t?ranks(full,x,t,a,true):Venues{};
            auto row=continuous.run(t,x,buy,{},index[t]);
            append_prefix(full,prefix,t,history);
            auto& current=prefix.days.back();
            auto compare=[&](const Row& trial){
                if(trial.plan!=row.plan)throw std::runtime_error("Submission or priority depends on execution");
            };
            for(bool price:{true,false}){
                auto clone=past;
                for(unsigned i:day.observed){
                    auto& s=current.rows[i];
                    if(price){
                        s[quote_start]=s[limit_down];
                        s[quote_start+1]=s[limit_up];
                    }else current.support[i][0]=0.;
                }
                const auto test=t?ranks(prefix,x,t,a,true):Venues{};
                if(test!=buy)throw std::runtime_error("Ranks changed");
                const auto poisoned=clone.run(t,x,test,{},index[t]);
                compare(poisoned);
                if(!price && (poisoned.buy_spent||poisoned.base_buy||poisoned.base_sell))
                    throw std::runtime_error("Zero capacity filled");
                for(unsigned i:day.observed){
                    current.rows[i][quote_start]=day.rows[i][quote_start];
                    current.rows[i][quote_start+1]=day.rows[i][quote_start+1];
                    current.support[i][0]=day.support[i][0];
                }
            }
            const auto check=past.run(t,x,buy,{},index[t]);
            compare(check);
            if(check.nav!=row.nav||check.cash!=row.cash||check.fills.size()!=row.fills.size())
                throw std::runtime_error("Prefix cash or NAV");
            for(unsigned k=0;k<row.plan.orders.size();++k){
                const auto& o=row.plan.orders[k];
                const auto& f=row.fills.at(k);
                const auto& verify=check.fills.at(k);
                if(f.q!=verify.q||f.flow!=verify.flow)throw std::runtime_error("Prefix execution");
                log<<day.date<<','<<a.name<<','<<a.capital<<','<<o.kind<<','<<o.id<<','<<o.head<<','
                   <<o.raw<<','<<o.limit<<','<<o.reserved<<','<<o.available_old<<','<<o.history<<','
                   <<o.depth<<','<<o.allocation<<','<<(f.q>0?f.q*day.rows[o.id][factor]:0.)<<','<<f.flow<<'\n';
            }
            row.plan=FrozenPlan{};row.fills.clear();
            rows[j].push_back(std::move(row));
        }
    }
    log.close();
    std::cout<<"Verified opening plans, ranks, price/volume probes, prefix and head reservation: "
             <<count<<" sessions x 6 accounts\n";
}
}
