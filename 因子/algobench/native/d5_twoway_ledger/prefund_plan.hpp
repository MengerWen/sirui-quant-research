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
struct FlowTailTelemetry {
    bool has_groups{};
    bool active_day{};
    unsigned tail_n{},tail_q1{},tail_q2{},tail_q3{},tail_q4{},tail_q5{},tail_unmapped{};
    unsigned unmapped_not_in_quote_pool{},unmapped_in_quote_head{},unmapped_missing_ordersize{},unmapped_other{};
    unsigned q15_orig_zero{},q15_orig_1lot{},q15_orig_ge2lot{},q15_protected_1lot{};
    unsigned tail_clipped_slots{},q15_clipped_slots{},q3_clipped_slots{};
    double tail_orig_alloc_yuan{},tail_new_alloc_yuan{},target_transfer_yuan{},cash_released_yuan{};
    double q15_orig_alloc_yuan{},q15_new_alloc_yuan{},q3_orig_alloc_yuan{},q3_new_alloc_yuan{};
    double tail_clipped_yuan{},q15_clipped_yuan{},q3_clipped_yuan{};
    bool operator==(const FlowTailTelemetry&)const=default;
};
struct FrozenPlan {
    std::vector<Reservation> orders;
    double base_cash{},buffer{},requested{},budget{},active_cash{};
    FlowTailTelemetry flow{};
    bool operator==(const FrozenPlan&)const=default;
};
struct OpeningResources {
    double limit{},history{},depth{},old{},gap{};
    bool repair{};
};

FrozenPlan reserve_orders(std::vector<OpeningResources> resources,const Venues& ranks,
                          unsigned pct,bool priority,double free_cash,double target,
                          int flow_mode=0,const std::vector<unsigned char>* flow_groups=nullptr,
                          bool inactive=false){
    using O=Reservation;
    FrozenPlan plan;
    auto& orders=plan.orders;
    const auto names=inactive?std::vector<unsigned>{}:tails(ranks,pct,false);
    const auto head=inactive?size_t{0}:tails(ranks,2,false).size();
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
    potential.reserve(names.size());
    double head_cap=0.;
    for(unsigned i:names){
        const auto& b=resources[i];
        const double raw=b.repair?0.:std::min(room(b),lots(b.old));
        potential.push_back(raw);
        plan.requested+=raw*b.limit*(1.+buy_fee);
        if(potential.size()==head)head_cap=plan.requested;
    }
    plan.budget=std::min(plan.buffer,plan.requested);

    // Pre-compute baseline slot allocations for every slot (head + tail).
    std::vector<double> orig_alloc(names.size(),0.);
    for(unsigned j=0;j<names.size();++j){
        orig_alloc[j]=slot_budget(plan.budget,head_cap,names.size(),head,j,priority);
    }
    std::vector<double> alloc=orig_alloc;

    // Optional tail-only flowaccount reallocation (A=0 baseline, B=1 full transfer, C=2 cash drop, D=3 coverage protect).
    // Strictly pre-matching single-pass allocation; head (j < head) is NEVER touched!
    if(flow_groups!=nullptr&&!flow_groups->empty()){
        if(flow_groups->size()<resources.size())
            throw std::runtime_error("Flow groups size mismatch");
        auto& ft=plan.flow;
        ft.has_groups=true;
        ft.tail_n=names.size()>head?unsigned(names.size()-head):0u;
        unsigned n_q15=0,n_q3=0;
        for(unsigned j=head;j<names.size();++j){
            const unsigned i=names[j];
            const unsigned char packed=(*flow_groups)[i];
            const unsigned q=packed&0x0Fu;
            const unsigned reason=(packed>>4)&0x0Fu;
            ft.tail_orig_alloc_yuan+=orig_alloc[j];
            if(q==1){++ft.tail_q1;++n_q15;ft.q15_orig_alloc_yuan+=orig_alloc[j];}
            else if(q==2){++ft.tail_q2;}
            else if(q==3){++ft.tail_q3;++n_q3;ft.q3_orig_alloc_yuan+=orig_alloc[j];}
            else if(q==4){++ft.tail_q4;}
            else if(q==5){++ft.tail_q5;++n_q15;ft.q15_orig_alloc_yuan+=orig_alloc[j];}
            else if(q==0){
                ++ft.tail_unmapped;
                if(reason==1)++ft.unmapped_not_in_quote_pool;
                else if(reason==2)++ft.unmapped_in_quote_head;
                else if(reason==3)++ft.unmapped_missing_ordersize;
                else ++ft.unmapped_other;
            }else throw std::runtime_error("Invalid flow quintile code");
            if(q==1||q==5){
                const double unit=resources[i].limit*(1.+buy_fee);
                const double orig_raw=unit>0.?std::min(potential[j],lots(orig_alloc[j]/unit)):0.;
                if(orig_raw==0.)++ft.q15_orig_zero;
                else if(orig_raw==100.)++ft.q15_orig_1lot;
                else ++ft.q15_orig_ge2lot;
            }
        }
        ft.active_day=(n_q15>0&&n_q3>0);
        if(flow_mode!=0&&ft.active_day){
            if(flow_mode==1){
                // Arm B: transfer full original Q1/Q5 tail allocation equally to tail Q3.
                double transfer=0.;
                for(unsigned j=head;j<names.size();++j){
                    const unsigned q=(*flow_groups)[names[j]]&0x0Fu;
                    if(q==1||q==5){
                        transfer+=orig_alloc[j];
                        alloc[j]=0.;
                    }
                }
                const double add=transfer/double(n_q3);
                for(unsigned j=head;j<names.size();++j){
                    const unsigned q=(*flow_groups)[names[j]]&0x0Fu;
                    if(q==3)alloc[j]=orig_alloc[j]+add;
                }
                ft.target_transfer_yuan=transfer;
            }else if(flow_mode==2){
                // Arm C: zero out Q1/Q5 tail allocation and keep freed allocation in cash.
                double released=0.;
                for(unsigned j=head;j<names.size();++j){
                    const unsigned q=(*flow_groups)[names[j]]&0x0Fu;
                    if(q==1||q==5){
                        released+=orig_alloc[j];
                        alloc[j]=0.;
                    }
                }
                ft.target_transfer_yuan=released;
                ft.cash_released_yuan=released;
            }else if(flow_mode==3){
                // Arm D: coverage protection — Q1/Q5 with orig_raw>=200 keep safely 100 shares worth of
                // fee-inclusive limit allocation (rounding-guarded so 1 lot is never swallowed) and transfer
                // remaining orig_alloc equally to Q3; orig_raw==100 or orig_raw==0 untouched!
                double transfer=0.;
                for(unsigned j=head;j<names.size();++j){
                    const unsigned i=names[j];
                    const unsigned q=(*flow_groups)[i]&0x0Fu;
                    if(q!=1&&q!=5)continue;
                    const double unit=resources[i].limit*(1.+buy_fee);
                    const double orig_raw=unit>0.?std::min(potential[j],lots(orig_alloc[j]/unit)):0.;
                    if(orig_raw==0.){
                        alloc[j]=orig_alloc[j];
                    }else if(orig_raw==100.){
                        alloc[j]=orig_alloc[j];
                        ++ft.q15_protected_1lot;
                    }else{
                        double keep=100.*unit;
                        const double one_lot_cash=(100.*resources[i].limit)*(1.+buy_fee);
                        if(keep<one_lot_cash)keep=one_lot_cash;
                        while(lots(keep/unit)<100.&&keep<orig_alloc[j]){
                            keep=std::nextafter(keep,std::numeric_limits<double>::infinity());
                        }
                        if(keep>orig_alloc[j])keep=orig_alloc[j];
                        const double new_raw_chk=std::min(potential[j],lots(keep/unit));
                        if(new_raw_chk<100.)
                            throw std::runtime_error("Arm D rounding swallowed protected 1 lot");
                        if(new_raw_chk!=100.)
                            throw std::runtime_error("Arm D kept more than 1 lot");
                        const double tr_j=std::max(0.,orig_alloc[j]-keep);
                        alloc[j]=keep;
                        transfer+=tr_j;
                        ++ft.q15_protected_1lot;
                    }
                }
                const double add=transfer/double(n_q3);
                for(unsigned j=head;j<names.size();++j){
                    const unsigned q=(*flow_groups)[names[j]]&0x0Fu;
                    if(q==3)alloc[j]=orig_alloc[j]+add;
                }
                ft.target_transfer_yuan=transfer;
            }else{
                throw std::runtime_error("Invalid flow_mode");
            }
        }
        for(unsigned j=head;j<names.size();++j){
            const unsigned q=(*flow_groups)[names[j]]&0x0Fu;
            ft.tail_new_alloc_yuan+=alloc[j];
            if(q==1||q==5)ft.q15_new_alloc_yuan+=alloc[j];
            else if(q==3)ft.q3_new_alloc_yuan+=alloc[j];
        }
        const double expected_new=ft.tail_orig_alloc_yuan-ft.cash_released_yuan;
        if(std::abs(ft.tail_new_alloc_yuan-expected_new)>1e-6*std::max(1.,ft.tail_orig_alloc_yuan))
            throw std::runtime_error("Flow tail allocation conservation violated");
    }

    for(unsigned j=0;j<names.size();++j){
        const unsigned i=names[j];
        const double unit=resources[i].limit*(1.+buy_fee);
        const double budget_lots=unit>0.?lots(alloc[j]/unit):0.;
        const double raw=unit>0.?std::min(potential[j],budget_lots):0.;
        if(j>=head&&flow_groups!=nullptr&&!flow_groups->empty()){
            const unsigned q=(*flow_groups)[i]&0x0Fu;
            if(flow_mode==3&&plan.flow.active_day&&(q==1||q==5)){
                const double orig_raw=unit>0.?std::min(potential[j],lots(orig_alloc[j]/unit)):0.;
                if(orig_raw>=100.&&raw<100.)
                    throw std::runtime_error("Arm D lost positive original coverage");
            }
            if(budget_lots>potential[j]+tiny){
                const double clip_yuan=(budget_lots-potential[j])*unit;
                ++plan.flow.tail_clipped_slots;
                plan.flow.tail_clipped_yuan+=clip_yuan;
                if(q==1||q==5){++plan.flow.q15_clipped_slots;plan.flow.q15_clipped_yuan+=clip_yuan;}
                else if(q==3){++plan.flow.q3_clipped_slots;plan.flow.q3_clipped_yuan+=clip_yuan;}
            }
        }
        reserve(O::Active,i,raw,potential[j]*unit,alloc[j],j<head);
    }
    if(plan.active_cash>plan.budget+tiny||plan.base_cash+plan.budget>free_cash+tiny)
        throw std::runtime_error("Opening cash over-reserved");
    return plan;
}

FrozenPlan freeze_opening(const Day& day,const Extra& extra,const PriceMap& prices,const Config& cfg,
                          const Spec& spec,const std::vector<double>& old,const std::vector<double>& delta,
                          const Venues& ranks,double nav,double free_cash,
                          const std::vector<unsigned char>* flow_groups=nullptr){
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
    auto plan=reserve_orders(resources,ranks,spec.pct,spec.priority2,free_cash,nav*(1.-spec.stock),
                             spec.flow_mode,flow_groups,spec.inactive);
    if(spec.inactive){
        for(const auto& o:plan.orders){
            if(o.kind==Reservation::Active)throw std::runtime_error("Inactive account emitted Active order");
        }
        const auto active_ref=reserve_orders(resources,ranks,spec.pct,true,free_cash,nav*(1.-spec.stock),0,nullptr,false);
        std::vector<Reservation> ref_non_active;
        for(const auto& o:active_ref.orders){
            if(o.kind!=Reservation::Active)ref_non_active.push_back(o);
        }
        if(plan.orders!=ref_non_active||std::abs(plan.base_cash-active_ref.base_cash)>tiny||
           std::abs(plan.buffer-active_ref.buffer)>tiny)
            throw std::runtime_error("Inactive account altered non-Active base/repair orders on same overnight state");
    }else if(spec.priority2){
        const auto separate=reserve_orders(resources,ranks,2,false,free_cash,nav*(1.-spec.stock));
        if(plan.orders.size()<separate.orders.size()||
           !std::equal(separate.orders.begin(),separate.orders.end(),plan.orders.begin()))
            throw std::runtime_error("Same overnight head order changed");
        if(spec.flow_mode!=0&&flow_groups!=nullptr&&!flow_groups->empty()){
            const auto baseline_a=reserve_orders(resources,ranks,spec.pct,spec.priority2,free_cash,
                                                 nav*(1.-spec.stock),0,flow_groups);
            if(plan.orders.size()!=baseline_a.orders.size())
                throw std::runtime_error("Flow arm order count differs from Arm A on same overnight state");
            for(size_t k=0;k<plan.orders.size();++k){
                if(plan.orders[k].kind!=Reservation::Active||plan.orders[k].head){
                    if(!(plan.orders[k]==baseline_a.orders[k]))
                        throw std::runtime_error("Flow arm altered non-tail order on same overnight state");
                }
            }
        }
    }
    return plan;
}
