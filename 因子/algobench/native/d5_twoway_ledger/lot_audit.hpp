// This probe observes original orders. Both perturbations restart with identical overnight holdings.
namespace d5 {
void lot_audit(const Panel& full,const std::vector<Spec>& specs,const std::vector<Input>& inputs,
               const w1::ImpactMap& impact,const std::vector<double>& index,const Paths& work,
               const Paths& output,std::vector<std::vector<Row>>& rows){
    if(specs.size()!=2 || full.sz!=full.markets.size() || full.days.size()!=308)
        throw std::runtime_error("Lot audit scope");
    std::ofstream log;
    log.exceptions(std::ios::badbit|std::ios::failbit);
    log.open(output.string()+".lots.csv");
    log<<std::setprecision(17)<<"date,arm,capital,id,head,allocation,reference,upper,old,history,depth,"
        "submitted,filled,paid,price_allocation,price_order,volume_allocation,volume_order\n";
    for(unsigned j=0;j<specs.size();++j){
        const auto& a=specs[j];
        if(!a.audit_slots||!a.sz_only||!a.pre_pool||!a.im||a.channel||a.reverse_pct||a.prior_normal||
           a.clear0934||a.kind||a.stock!=.98||a.capital!=100000000||a.pct!=(j?5:2)||a.priority2!=bool(j)||
           a.name!=(j?"priority2_5_am":"equal_2_am"))
            throw std::runtime_error("Lot audit design");
        Panel prefix;
        prefix.markets=full.markets;prefix.sz=full.sz;
        auto history=read_capacity_warmup(work,full.sz,full.days.front().date);
        w5::Account continuous(full,a,impact),past(prefix,a,impact);
        for(unsigned t=0;t<full.days.size();++t){
            const auto& day=full.days[t];
            const auto& x=inputs[t];
            const auto buy=ranks(full,x,t,a,true);
            auto row=continuous.run(t,x,buy,{},index[t]);
            // Build today's lagged inputs without passing later sessions to the capacity kernel.
            std::vector<Day> single{day};
            single[0].lagged.clear();
            set_lagged_capacity(single,history,10);
            if(t){prefix.days.back()=Day{};prefix.extra.back()=Extra{};}
            prefix.days.push_back(std::move(single[0]));prefix.extra.push_back(full.extra[t]);
            auto& current=prefix.days.back();
            CapacityDay realized(full.sz);
            for(auto id:day.observed){
                for(unsigned k=0;k<4;++k){
                    double l=current.lagged[id][k],r=day.lagged[id][k];
                    if(l!=r&&!(std::isnan(l)&&std::isnan(r)))throw std::runtime_error("Capacity prefix");
                    realized[id][k]=execution_capacity(day,id,k==3?0:k,k==3);
                }
            }
            auto probe=[&](bool price){
                auto clone=past;
                for(auto id:day.observed){
                    auto& s=current.rows[id];
                    if(price) s[quote_start+1]=positive(s[limit_up])?s[limit_up]:s[reference]*1.2;
                    else current.support[id][0]=0.;
                }
                const auto test=ranks(prefix,x,t,a,true);
                if(test!=buy)throw std::runtime_error("Poison rank mismatch");
                auto result=clone.run(t,x,test,{},index[t]);
                for(auto id:day.observed){
                    current.rows[id][quote_start+1]=day.rows[id][quote_start+1];
                    current.support[id][0]=day.support[id][0];
                }
                return result;
            };
            const auto price=probe(true),volume=probe(false);
            const auto cut=ranks(prefix,x,t,a,true);
            if(cut!=buy)throw std::runtime_error("Prefix rank mismatch");
            const auto check=past.run(t,x,cut,{},index[t]);
            if(row.nav!=check.nav||row.cash!=check.cash||row.slots.size()!=check.slots.size()||
               row.slots.size()!=price.slots.size()||row.slots.size()!=volume.slots.size())
                throw std::runtime_error("Prefix ledger mismatch");
            for(unsigned k=0;k<row.slots.size();++k){
                const auto& v=row.slots[k];
                const auto& u=check.slots[k];
                const auto& q=price.slots[k];
                const auto& m=volume.slots[k];
                const auto& stock=day.rows[v.id];
                if(v.id!=u.id||v.id!=q.id||v.id!=m.id||v.allocation!=u.allocation||v.spent!=u.spent||
                   v.filled_shares!=u.filled_shares||v.submitted_shares!=u.submitted_shares||
                   v.submitted!=(v.submitted_shares>0)||v.filled_shares>v.submitted_shares||
                   v.filled_shares>v.old_shares+tiny)
                    throw std::runtime_error("Lot prefix or volume mismatch");
                log<<day.date<<','<<a.name<<','<<a.capital<<','<<v.id<<','<<v.head<<','<<v.allocation
                   <<','<<stock[reference]<<','<<stock[limit_up]<<','<<v.old_shares<<','<<v.history
                   <<','<<v.depth<<','<<v.submitted_shares<<','<<v.filled_shares<<','<<v.spent
                   <<','<<q.allocation<<','<<q.submitted_shares<<','<<m.allocation<<','<<m.submitted_shares<<'\n';
            }
            rows[j].push_back(std::move(row));
            history.push_back(std::move(realized));
            if(history.size()>capacity_lookback)history.erase(history.begin());
        }
    }
    log.close();
}
}
