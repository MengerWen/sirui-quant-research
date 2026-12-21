// Included inside w5. No realized prices, fills or cash flows enter the request allocator.
struct Reservation {
    enum Kind {Repair,Reduce,Build,Active};
    Kind kind{};
    unsigned id{};
    double raw{},limit{},reserved{},available_old{},history{},depth{},capacity{},allocation{};
    bool head{};
    bool operator==(const Reservation&)const=default;
    bool buy()const{return kind==Build||kind==Active;}
};
struct FrozenPlan {
    std::vector<Reservation> orders;
    double base_cash{},buffer{},requested{},budget{},active_cash{};
    bool operator==(const FrozenPlan&)const=default;
};
struct OpeningResources {
    double limit{},history{},depth{},old{},gap{};
    bool repair{};
};

FrozenPlan reserve_orders(std::vector<OpeningResources> resources,const Venues& ranks,
                          unsigned pct,bool priority,double free_cash,double target){
    using O=Reservation;
    FrozenPlan plan;
    auto& orders=plan.orders;
    const auto names=tails(ranks,pct,false);
    const auto head=tails(ranks,2,false).size();
    auto room=[](const OpeningResources& b){
        return b.limit>0 ? lots(std::min(b.history,b.depth)/b.limit) : 0.;
    };
    auto reserve=[&](O::Kind kind,unsigned i,double raw,double capacity,double alloc,bool h=false){
        auto& b=resources[i];
        const bool buy=kind>=O::Build;
        const double gross=raw*b.limit;
        const double cash=buy?gross*(1.+buy_fee):0.;
        if(raw<0||std::fmod(raw,100.)!=0.||gross>b.history+tiny||gross>b.depth+tiny||
           (kind!=O::Build&&raw>b.old+tiny)||cash>alloc+tiny)
            throw std::runtime_error("Unfunded or unpaired order");
        orders.push_back({kind,i,raw,b.limit,cash,b.old,b.history,b.depth,capacity,alloc,h});
        b.history=std::max(0.,b.history-gross);
        b.depth=std::max(0.,b.depth-gross);
        if(kind!=O::Build)b.old=std::max(0.,b.old-raw);
        if(kind==O::Build)plan.base_cash+=cash;
        if(kind==O::Active)plan.active_cash+=cash;
    };
    double requested=0.;
    for(auto kind:{O::Repair,O::Reduce}){
        for(unsigned i=0;i<resources.size();++i){
            auto& b=resources[i];
            if(b.repair!=(kind==O::Repair))continue;
            if(b.gap<0){
                const double raw=std::min(room(b),lots(std::min(-b.gap,b.old)));
                if(raw>0)reserve(kind,i,raw,0.,0.);
            }else if(!b.repair){
                requested+=std::min(room(b),lots(b.gap))*b.limit*(1.+buy_fee);
            }
        }
    }
    const double scale=requested>0 ? std::min(1.,free_cash/requested):0.;
    for(unsigned i=0;i<resources.size();++i){
        const auto& b=resources[i];
        if(b.repair||b.gap<=0)continue;
        const double raw=lots(std::min(room(b),lots(b.gap))*scale);
        if(raw>0)reserve(O::Build,i,raw,0.,raw*b.limit*(1.+buy_fee));
    }
    plan.buffer=std::max(0.,std::min(target,free_cash-plan.base_cash));
    std::vector<double> potential;
    double head_cap=0.;
    for(unsigned i:names){
        const auto& b=resources[i];
        const double raw=b.repair?0.:std::min(room(b),lots(b.old));
        potential.push_back(raw);
        plan.requested+=raw*b.limit*(1.+buy_fee);
        if(potential.size()==head)head_cap=plan.requested;
    }
    plan.budget=std::min(plan.buffer,plan.requested);
    for(unsigned j=0;j<names.size();++j){
        const unsigned i=names[j];
        const double unit=resources[i].limit*(1.+buy_fee);
        const double alloc=slot_budget(plan.budget,head_cap,names.size(),head,j,priority);
        const double raw=unit>0?std::min(potential[j],lots(alloc/unit)):0.;
        reserve(O::Active,i,raw,potential[j]*unit,alloc,j<head);
    }
    if(plan.active_cash>plan.budget+tiny||plan.base_cash+plan.budget>free_cash+tiny)
        throw std::runtime_error("Opening cash over-reserved");
    return plan;
}

FrozenPlan freeze_opening(const Day& day,const Extra& extra,const PriceMap& prices,const Config& cfg,
                          const Spec& spec,const std::vector<double>& old,const std::vector<double>& delta,
                          const Venues& ranks,double nav,double free_cash){
    std::vector<OpeningResources> resources(old.size());
    unsigned members=0;
    for(unsigned i:day.observed)members+=positive(day.rows[i][weight_index]);
    for(unsigned i:day.observed){
        const auto& row=day.rows[i];
        if(delta[i]<-tiny)throw std::runtime_error("Reverse leg outside opening design");
        if(!positive(row[reference])||!positive(row[factor])||!positive(row[executable])||
           !positive(row[limit_up])||!prices.usable(extra,i))continue;
        const double limit=std::max(row[limit_up],row[reference])+tiny;
        const double history=std::max(0.,nz(day.lagged[i][3])*cfg.participation);
        const double depth=std::min(prices.ceiling(extra,i,0,false),prices.ceiling(extra,i,0,true));
        if(!positive(depth)||!std::isfinite(limit))continue;
        const double owned=old[i]*row[factor];
        const double desired=positive(row[weight_index])?lots(nav*spec.stock/members/row[reference]):0.;
        const bool carry=delta[i]>tiny;
        resources[i]={limit,history,depth,owned,carry?-delta[i]*row[factor]:desired-owned,carry};
    }
    auto plan=reserve_orders(resources,ranks,spec.pct,spec.priority2,free_cash,nav*(1.-spec.stock));
    if(spec.priority2){
        const auto separate=reserve_orders(resources,ranks,2,false,free_cash,nav*(1.-spec.stock));
        if(plan.orders.size()<separate.orders.size()||
           !std::equal(separate.orders.begin(),separate.orders.end(),plan.orders.begin()))
            throw std::runtime_error("Same overnight head order changed");
    }
    return plan;
}
