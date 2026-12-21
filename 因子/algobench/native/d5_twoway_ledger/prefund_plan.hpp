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
struct SpareLotTelemetry {
    double buffer_yuan{}, budget{}, head_cap_yuan{}, orig_active_reserved{}, orig_head_reserved{}, orig_tail_reserved{};
    double total_slack{}, head_cap_slack{}, head_round_slack{}, tail_cap_slack{}, tail_round_slack{};
    unsigned added_lots{}, added_slots{}, new_slots_from_zero{}, rounds{};
    double added_reserved_yuan{}, remaining_slack{}, final_active_reserved{};
    double final_head_reserved{}, final_tail_reserved{};
    unsigned head_added_lots{}, tail_added_lots{};
    double head_added_reserved_yuan{}, tail_budget_yuan{}, tail_init_reserved_yuan{}, tail_added_reserved_yuan{};
    unsigned e_vs_c_diff_slots{};
    double e_vs_c_abs_raw_diff{}, e_vs_c_abs_res_diff{};
    bool buffer_lt_head_cap{};
    bool operator==(const SpareLotTelemetry&)const=default;
};
struct ReserveFirstTelemetry {
    double free_cash_yuan{}, target_yuan{}, build_requested_yuan{}, build_cash_cap_yuan{};
    double ref_build_reserved_yuan{}, actual_build_reserved_yuan{}, build_cut_reserved_yuan{};
    double ref_head_cap_yuan{}, actual_head_cap_yuan{}, head_cap_shared_gain_yuan{};
    unsigned shared_build_head_slots{};
    double shared_build_head_raw_gain{};
    double ref_buffer_yuan{}, actual_buffer_yuan{}, need_in_target_yuan{};
    double crowded_in_target_gap_yuan{}, crowded_by_build_yuan{}, free_cash_below_need_yuan{}, beyond_target_need_yuan{};
    bool triggered{};
    bool operator==(const ReserveFirstTelemetry&)const=default;
};
struct FrozenPlan {
    std::vector<Reservation> orders;
    double base_cash{},buffer{},requested{},budget{},active_cash{};
    FlowTailTelemetry flow{};
    SpareLotTelemetry spare{};
    ReserveFirstTelemetry rf{};
    bool operator==(const FrozenPlan&)const=default;
};
struct OpeningResources {
    double limit{},history{},depth{},old{},gap{};
    bool repair{};
};

FrozenPlan reserve_orders(std::vector<OpeningResources> resources,const Venues& ranks,
                          unsigned pct,bool priority,double free_cash,double target,
                          int flow_mode=0,const std::vector<unsigned char>* flow_groups=nullptr,
                          bool inactive=false,int spare_mode=0){
    using O=Reservation;
    FrozenPlan plan;
    FrozenPlan ref_e2_plan;
    bool has_ref_e2=false;
    double build_cash_cap=free_cash;
    if(spare_mode==5){
        if(flow_mode!=0||inactive||priority||pct!=2)
            throw std::runtime_error("Invalid reservefirst R2 configuration");
        ref_e2_plan=reserve_orders(resources,ranks,2,false,free_cash,target,0,nullptr,false,3);
        has_ref_e2=true;
        const double need_in_target=std::min(target,ref_e2_plan.spare.head_cap_yuan);
        const bool trig=(ref_e2_plan.buffer+tiny<need_in_target);
        plan.rf.triggered=trig;
        if(trig)build_cash_cap=std::max(0.,free_cash-need_in_target);
    }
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
    const double scale=requested>0 ? std::min(1.,build_cash_cap/requested):0.;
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
    {
        auto& rf=plan.rf;
        rf.free_cash_yuan=free_cash;
        rf.target_yuan=target;
        rf.build_requested_yuan=requested;
        rf.build_cash_cap_yuan=build_cash_cap;
        rf.actual_build_reserved_yuan=plan.base_cash;
        rf.actual_head_cap_yuan=head_cap;
        rf.actual_buffer_yuan=plan.buffer;
        if(has_ref_e2){
            rf.ref_build_reserved_yuan=ref_e2_plan.base_cash;
            rf.ref_head_cap_yuan=ref_e2_plan.spare.head_cap_yuan;
            rf.ref_buffer_yuan=ref_e2_plan.buffer;
            rf.build_cut_reserved_yuan=std::max(0.,rf.ref_build_reserved_yuan-rf.actual_build_reserved_yuan);
            rf.head_cap_shared_gain_yuan=rf.actual_head_cap_yuan-rf.ref_head_cap_yuan;
            // Measure shared (history/depth) capacity released into head slots by trimmed Build
            std::vector<double> ref_pot(head,0.);
            size_t h_idx=0;
            for(const auto& ro:ref_e2_plan.orders){
                if(ro.kind==O::Active&&ro.head&&h_idx<head){
                    const double u=ro.limit*(1.+buy_fee);
                    ref_pot[h_idx]=u>0.?std::round(ro.capacity/u):0.;
                    ++h_idx;
                }
            }
            for(size_t j=0;j<head&&j<h_idx;++j){
                const double gain=potential[j]-ref_pot[j];
                if(gain>tiny){
                    ++rf.shared_build_head_slots;
                    rf.shared_build_head_raw_gain+=gain;
                }
            }
        }else{
            rf.ref_build_reserved_yuan=plan.base_cash;
            rf.ref_head_cap_yuan=head_cap;
            rf.ref_buffer_yuan=plan.buffer;
            rf.build_cut_reserved_yuan=0.;
            rf.head_cap_shared_gain_yuan=0.;
        }
        rf.need_in_target_yuan=std::min(target,rf.ref_head_cap_yuan);
        rf.crowded_in_target_gap_yuan=std::max(0.,rf.need_in_target_yuan-rf.ref_buffer_yuan);
        rf.crowded_by_build_yuan=std::min(rf.crowded_in_target_gap_yuan,rf.ref_build_reserved_yuan);
        rf.free_cash_below_need_yuan=std::max(0.,rf.need_in_target_yuan-free_cash);
        rf.beyond_target_need_yuan=std::max(0.,rf.ref_head_cap_yuan-target);
        if(!has_ref_e2)rf.triggered=(rf.ref_buffer_yuan+tiny<rf.need_in_target_yuan);
    }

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

    if(spare_mode!=0){
        const bool valid_bc=(spare_mode==1||spare_mode==2)&&flow_mode==0&&!inactive&&priority&&pct==5;
        const bool valid_e=(spare_mode==3||spare_mode==5)&&flow_mode==0&&!inactive&&!priority&&pct==2;
        const bool valid_f=(spare_mode==4)&&flow_mode==0&&!inactive&&priority&&pct==5;
        if(!valid_bc&&!valid_e&&!valid_f)
            throw std::runtime_error("Invalid spare_mode / allocation design combination");
    }

    // Pre-order original integer-lot requests, fee-inclusive reservations, and 4-way slack breakdown.
    std::vector<double> unit(names.size(),0.),orig_raw(names.size(),0.),orig_res(names.size(),0.);
    auto& sp=plan.spare;
    sp.buffer_yuan=plan.buffer;
    sp.budget=plan.budget;
    sp.head_cap_yuan=head_cap;
    sp.buffer_lt_head_cap=(plan.buffer+tiny<head_cap);
    for(unsigned j=0;j<names.size();++j){
        const unsigned i=names[j];
        unit[j]=resources[i].limit*(1.+buy_fee);
        const double budget_lots=unit[j]>0.?lots(alloc[j]/unit[j]):0.;
        orig_raw[j]=unit[j]>0.?std::min(potential[j],budget_lots):0.;
        orig_res[j]=orig_raw[j]*unit[j];
        if(j>=head&&flow_groups!=nullptr&&!flow_groups->empty()){
            const unsigned q=(*flow_groups)[i]&0x0Fu;
            if(flow_mode==3&&plan.flow.active_day&&(q==1||q==5)){
                const double orig_raw_a=unit[j]>0.?std::min(potential[j],lots(orig_alloc[j]/unit[j])):0.;
                if(orig_raw_a>=100.&&orig_raw[j]<100.)
                    throw std::runtime_error("Arm D lost positive original coverage");
            }
            if(budget_lots>potential[j]+tiny){
                const double clip_yuan=(budget_lots-potential[j])*unit[j];
                ++plan.flow.tail_clipped_slots;
                plan.flow.tail_clipped_yuan+=clip_yuan;
                if(q==1||q==5){++plan.flow.q15_clipped_slots;plan.flow.q15_clipped_yuan+=clip_yuan;}
                else if(q==3){++plan.flow.q3_clipped_slots;plan.flow.q3_clipped_yuan+=clip_yuan;}
            }
        }
        sp.orig_active_reserved+=orig_res[j];
        if(j<head)sp.orig_head_reserved+=orig_res[j];
        else sp.orig_tail_reserved+=orig_res[j];
        const double cap_j=potential[j]*unit[j];
        const double cs=std::max(0.,alloc[j]-cap_j);
        const double rs=std::max(0.,std::min(alloc[j],cap_j)-orig_res[j]);
        if(j<head){sp.head_cap_slack+=cs;sp.head_round_slack+=rs;}
        else{sp.tail_cap_slack+=cs;sp.tail_round_slack+=rs;}
    }
    sp.total_slack=std::max(0.,plan.budget-sp.orig_active_reserved);
    const double slack_parts=sp.head_cap_slack+sp.head_round_slack+sp.tail_cap_slack+sp.tail_round_slack;
    if(!inactive&&flow_mode==0&&std::abs(slack_parts-sp.total_slack)>1e-5*std::max(1.,plan.budget))
        throw std::runtime_error("Pre-order slack decomposition conservation violated");

    std::vector<double> final_raw=orig_raw;
    std::vector<double> final_alloc=alloc;
    if((spare_mode==1||spare_mode==2)&&sp.total_slack>0.&&!names.empty()){
        double rem_slack=sp.total_slack;
        const size_t j_begin=(spare_mode==1)?head:0;
        const size_t j_end=(spare_mode==1)?names.size():head;
        std::vector<bool> touched(names.size(),false);
        while(true){
            bool progressed=false;
            for(size_t j=j_begin;j<j_end;++j){
                const double u=unit[j];
                if(u<=0.)continue;
                if(final_raw[j]+100.>potential[j]+tiny)continue;
                const double lot_cost=100.*u;
                if(lot_cost>rem_slack+tiny)continue;
                if(sp.orig_active_reserved+sp.added_reserved_yuan+lot_cost>plan.budget+tiny)continue;
                if(orig_raw[j]==0.&&final_raw[j]==0.)++sp.new_slots_from_zero;
                final_raw[j]+=100.;
                rem_slack=std::max(0.,rem_slack-lot_cost);
                sp.added_reserved_yuan+=lot_cost;
                ++sp.added_lots;
                if(j<head){++sp.head_added_lots;sp.head_added_reserved_yuan+=lot_cost;}
                else{++sp.tail_added_lots;sp.tail_added_reserved_yuan+=lot_cost;}
                if(!touched[j]){touched[j]=true;++sp.added_slots;}
                progressed=true;
            }
            if(!progressed)break;
            ++sp.rounds;
        }
        for(unsigned j=0;j<names.size();++j)final_alloc[j]=final_raw[j]*unit[j];
    }else if((spare_mode==3||spare_mode==4||spare_mode==5)&&!names.empty()){
        // Arm E (spare_mode==3, pct==2) & Arm R2 (spare_mode==5, pct==2): head-only round-robin within head_budget = min(buffer, head_cap).
        // Arm F (spare_mode==4, pct==5): exact bit-copy of Arm E head, then residual (plan.budget - E_head_reserved)
        // allocated to tail (equal-split floor/cap, then D4b round-robin +100 shares).
        const double head_budget=std::min(plan.buffer,head_cap);
        double head_rem=std::max(0.,head_budget-sp.orig_head_reserved);
        std::vector<bool> touched(names.size(),false);
        while(head_rem>0.){
            bool progressed=false;
            for(size_t j=0;j<head;++j){
                const double u=unit[j];
                if(u<=0.)continue;
                if(final_raw[j]+100.>potential[j]+tiny)continue;
                const double lot_cost=100.*u;
                if(lot_cost>head_rem+tiny)continue;
                if(sp.orig_head_reserved+sp.head_added_reserved_yuan+lot_cost>head_budget+tiny)continue;
                if(orig_raw[j]==0.&&final_raw[j]==0.)++sp.new_slots_from_zero;
                final_raw[j]+=100.;
                head_rem=std::max(0.,head_rem-lot_cost);
                sp.head_added_reserved_yuan+=lot_cost;
                ++sp.head_added_lots;
                if(!touched[j]){touched[j]=true;++sp.added_slots;}
                progressed=true;
            }
            if(!progressed)break;
            ++sp.rounds;
        }
        const double e_head_reserved=sp.orig_head_reserved+sp.head_added_reserved_yuan;
        if(spare_mode==3||spare_mode==5){
            sp.added_lots=sp.head_added_lots;
            sp.added_reserved_yuan=sp.head_added_reserved_yuan;
        }else{
            // Arm F tail residual: equal-split floor/cap, then D4b descending round-robin +100 shares.
            const size_t tail_n=names.size()>head?names.size()-head:0;
            const double tail_budget=std::max(0.,plan.budget-e_head_reserved);
            sp.tail_budget_yuan=tail_budget;
            const double tail_eq=tail_n>0?tail_budget/double(tail_n):0.;
            double tail_init_res=0.;
            for(size_t j=head;j<names.size();++j){
                const double u=unit[j];
                const double r0=u>0.?std::min(potential[j],lots(tail_eq/u)):0.;
                final_raw[j]=r0;
                tail_init_res+=r0*u;
            }
            sp.tail_init_reserved_yuan=tail_init_res;
            double tail_rem=std::max(0.,tail_budget-tail_init_res);
            while(tail_rem>0.&&tail_n>0){
                bool progressed=false;
                for(size_t j=head;j<names.size();++j){
                    const double u=unit[j];
                    if(u<=0.)continue;
                    if(final_raw[j]+100.>potential[j]+tiny)continue;
                    const double lot_cost=100.*u;
                    if(lot_cost>tail_rem+tiny)continue;
                    if(e_head_reserved+tail_init_res+sp.tail_added_reserved_yuan+lot_cost>plan.budget+tiny)continue;
                    if(final_raw[j]==0.)++sp.new_slots_from_zero;
                    final_raw[j]+=100.;
                    tail_rem=std::max(0.,tail_rem-lot_cost);
                    sp.tail_added_reserved_yuan+=lot_cost;
                    ++sp.tail_added_lots;
                    if(!touched[j]){touched[j]=true;++sp.added_slots;}
                    progressed=true;
                }
                if(!progressed)break;
                ++sp.rounds;
            }
            sp.added_lots=sp.head_added_lots+sp.tail_added_lots;
            sp.added_reserved_yuan=(e_head_reserved+tail_init_res+sp.tail_added_reserved_yuan)-sp.orig_active_reserved;
        }
        for(unsigned j=0;j<names.size();++j)final_alloc[j]=final_raw[j]*unit[j];
    }
    sp.final_head_reserved=0.;
    sp.final_tail_reserved=0.;
    for(unsigned j=0;j<names.size();++j){
        const double res_j=final_raw[j]*unit[j];
        if(j<head)sp.final_head_reserved+=res_j;
        else sp.final_tail_reserved+=res_j;
    }
    sp.final_active_reserved=sp.final_head_reserved+sp.final_tail_reserved;
    sp.remaining_slack=std::max(0.,plan.budget-sp.final_active_reserved);

    for(unsigned j=0;j<names.size();++j){
        const unsigned i=names[j];
        reserve(O::Active,i,final_raw[j],potential[j]*unit[j],final_alloc[j],j<head);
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
                             spec.flow_mode,flow_groups,spec.inactive,spec.spare_mode);
    if(spec.inactive){
        for(const auto& o:plan.orders){
            if(o.kind==Reservation::Active)throw std::runtime_error("Inactive account emitted Active order");
        }
        const auto active_ref=reserve_orders(resources,ranks,spec.pct,true,free_cash,nav*(1.-spec.stock),0,nullptr,false,0);
        std::vector<Reservation> ref_non_active;
        for(const auto& o:active_ref.orders){
            if(o.kind!=Reservation::Active)ref_non_active.push_back(o);
        }
        if(plan.orders!=ref_non_active||std::abs(plan.base_cash-active_ref.base_cash)>tiny||
           std::abs(plan.buffer-active_ref.buffer)>tiny)
            throw std::runtime_error("Inactive account altered non-Active base/repair orders on same overnight state");
    }else if(spec.spare_mode==1||spec.spare_mode==2){
        const auto baseline_a=reserve_orders(resources,ranks,spec.pct,spec.priority2,free_cash,
                                             nav*(1.-spec.stock),0,nullptr,false,0);
        if(plan.orders.size()!=baseline_a.orders.size()||
           std::abs(plan.base_cash-baseline_a.base_cash)>tiny||
           std::abs(plan.buffer-baseline_a.buffer)>tiny||
           std::abs(plan.requested-baseline_a.requested)>tiny||
           std::abs(plan.budget-baseline_a.budget)>tiny)
            throw std::runtime_error("Spare-lot arm altered base/budget/order count on same overnight state");
        for(size_t k=0;k<plan.orders.size();++k){
            const auto& o=plan.orders[k];
            const auto& a=baseline_a.orders[k];
            if(o.kind!=Reservation::Active){
                if(!(o==a))throw std::runtime_error("Spare-lot arm altered non-Active order on same overnight state");
            }else{
                if(o.id!=a.id||o.head!=a.head||o.limit!=a.limit||o.available_old!=a.available_old||
                   o.history!=a.history||o.depth!=a.depth||o.capacity!=a.capacity)
                    throw std::runtime_error("Spare-lot arm altered Active slot identity/capacity on same overnight state");
                if(o.raw<a.raw-tiny||o.reserved<a.reserved-tiny)
                    throw std::runtime_error("Spare-lot arm reduced original Active order on same overnight state");
                if(spec.spare_mode==1&&o.head&&(o.raw!=a.raw||o.reserved!=a.reserved))
                    throw std::runtime_error("Spare-lot Arm B altered head order on same overnight state");
                if(spec.spare_mode==2&&!o.head&&(o.raw!=a.raw||o.reserved!=a.reserved))
                    throw std::runtime_error("Spare-lot Arm C altered tail order on same overnight state");
            }
        }
    }else if(spec.spare_mode==3){
        // Arm E: verify non-squeeze vs equal_2_c3 AND record exact same-overnight head comparison vs v14 Arm C!
        const auto eq2_base=reserve_orders(resources,ranks,2,false,free_cash,nav*(1.-spec.stock),0,nullptr,false,0);
        if(plan.orders.size()!=eq2_base.orders.size()||
           std::abs(plan.base_cash-eq2_base.base_cash)>tiny||
           std::abs(plan.buffer-eq2_base.buffer)>tiny||
           std::abs(plan.budget-eq2_base.budget)>tiny)
            throw std::runtime_error("Headfirst Arm E altered base/budget vs equal_2 on same overnight state");
        for(size_t k=0;k<plan.orders.size();++k){
            const auto& o=plan.orders[k];
            const auto& a=eq2_base.orders[k];
            if(o.kind!=Reservation::Active){
                if(!(o==a))throw std::runtime_error("Headfirst Arm E altered non-Active order on same overnight state");
            }else{
                if(o.id!=a.id||!o.head||o.raw<a.raw-tiny||o.reserved<a.reserved-tiny)
                    throw std::runtime_error("Headfirst Arm E squeezed equal_2 head order on same overnight state");
            }
        }
        const auto c_ref=reserve_orders(resources,ranks,5,true,free_cash,nav*(1.-spec.stock),0,nullptr,false,2);
        std::vector<Reservation> e_head,c_head;
        for(const auto& o:plan.orders)if(o.kind==Reservation::Active)e_head.push_back(o);
        for(const auto& o:c_ref.orders)if(o.kind==Reservation::Active&&o.head)c_head.push_back(o);
        if(e_head.size()!=c_head.size())throw std::runtime_error("Headfirst E vs C head count mismatch");
        for(size_t k=0;k<e_head.size();++k){
            if(e_head[k].id!=c_head[k].id)throw std::runtime_error("Headfirst E vs C head id mismatch");
            const double dr=std::abs(e_head[k].raw-c_head[k].raw);
            const double dres=std::abs(e_head[k].reserved-c_head[k].reserved);
            if(dr>tiny||dres>tiny){
                ++plan.spare.e_vs_c_diff_slots;
                plan.spare.e_vs_c_abs_raw_diff+=dr;
                plan.spare.e_vs_c_abs_res_diff+=dres;
            }
        }
    }else if(spec.spare_mode==5){
        // Arm R2: verify exact same-overnight invariants vs reference E2!
        const auto e2_ref=reserve_orders(resources,ranks,2,false,free_cash,nav*(1.-spec.stock),0,nullptr,false,3);
        if(!plan.rf.triggered){
            if(plan.orders!=e2_ref.orders||
               std::abs(plan.base_cash-e2_ref.base_cash)>tiny||
               std::abs(plan.buffer-e2_ref.buffer)>tiny||
               std::abs(plan.budget-e2_ref.budget)>tiny||
               std::abs(plan.active_cash-e2_ref.active_cash)>tiny)
                throw std::runtime_error("ReserveFirst R2 altered no-gap day vs E2 on same overnight state");
        }else{
            std::vector<Reservation> rr_r2,rr_e2;
            std::vector<double> ref_build(resources.size(),0.),ref_old(resources.size(),-1.);
            for(const auto& o:e2_ref.orders){
                if(o.kind==Reservation::Repair||o.kind==Reservation::Reduce)rr_e2.push_back(o);
                else if(o.kind==Reservation::Build)ref_build[o.id]+=o.raw;
                else if(o.kind==Reservation::Active)ref_old[o.id]=o.available_old;
            }
            for(const auto& o:plan.orders){
                if(o.kind==Reservation::Repair||o.kind==Reservation::Reduce)rr_r2.push_back(o);
                else if(o.kind==Reservation::Build){
                    if(o.raw>ref_build[o.id]+tiny)
                        throw std::runtime_error("ReserveFirst R2 increased Build order on gap day");
                }else if(o.kind==Reservation::Active){
                    if(ref_old[o.id]<0.||std::abs(o.available_old-ref_old[o.id])>tiny)
                        throw std::runtime_error("ReserveFirst R2 altered Active available_old (new Build shares must not count as old)");
                }
            }
            if(rr_r2!=rr_e2)
                throw std::runtime_error("ReserveFirst R2 altered Repair/Reduce orders on same overnight state");
            if(plan.base_cash>e2_ref.base_cash+tiny||plan.buffer>nav*(1.-spec.stock)+tiny||
               plan.base_cash+plan.active_cash>free_cash+tiny)
                throw std::runtime_error("ReserveFirst R2 violated cash/target/Build-cap invariant");
        }
    }else if(spec.spare_mode==4){
        // Arm F: same-overnight head MUST be 100% bit-for-bit identical to Arm E!
        const auto e_ref=reserve_orders(resources,ranks,2,false,free_cash,nav*(1.-spec.stock),0,nullptr,false,3);
        if(plan.orders.size()<e_ref.orders.size()||
           std::abs(plan.base_cash-e_ref.base_cash)>tiny||
           std::abs(plan.buffer-e_ref.buffer)>tiny||
           !std::equal(e_ref.orders.begin(),e_ref.orders.end(),plan.orders.begin()))
            throw std::runtime_error("Headfirst Arm F head or base orders differ from Arm E on same overnight state");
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
