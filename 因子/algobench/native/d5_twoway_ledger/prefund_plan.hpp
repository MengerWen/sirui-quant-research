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
struct LotRestoreTelemetry {
    bool r2_triggered{};
    double free_cash_yuan{}, target_yuan{};
    double ref_e2_build_reserved_yuan{}, ref_r2_build_reserved_yuan{}, actual_p2_build_reserved_yuan{};
    double ref_r2_head_cap_yuan{}, actual_p2_head_cap_yuan{};
    double ref_r2_active_reserved_yuan{}, actual_p2_active_reserved_yuan{};
    double t0_reserve_yuan{}, restore_budget_yuan{};
    double eligible_nonhead_gap_yuan{}, head_trimmed_build_excluded_yuan{};
    double restored_build_reserved_yuan{}, remaining_restore_cash_yuan{};
    double remaining_eligible_nonhead_yuan{}, rem_reason_exhausted_nonhead_yuan{}, rem_reason_sublot_price_yuan{};
    unsigned restored_lots{}, restored_slots{}, restored_from_zero_slots{}, restore_rounds{};
    bool operator==(const LotRestoreTelemetry&)const=default;
};
struct CashroomTelemetry {
    bool extra_cap_positive{}, u2_orders_changed{};
    double free_cash_yuan{}, target2_yuan{}, cap3_yuan{};
    double p2_base_cash_yuan{}, uncapped_free_after_base_yuan{}, p2_head_cap_yuan{};
    double p2_budget_yuan{}, p2_active_reserved_yuan{}, p2_round_slack_yuan{};
    double extra_budget_cap_yuan{}, u2_budget_yuan{}, u2_active_reserved_yuan{};
    double u2_added_reserved_yuan{}, u2_remaining_slack_yuan{};
    unsigned u2_added_lots{}, u2_added_slots{}, u2_new_slots_from_zero{}, u2_rounds{};
    bool operator==(const CashroomTelemetry&)const=default;
};
struct RoomtailTelemetry {
    bool tail_extra_pos{}, tail_orders_positive{};
    double free_cash_yuan{}, target2_yuan{}, cap3_yuan{};
    double p2_base_cash_yuan{}, uncapped_free_after_base_yuan{};
    double orig_head_cap_yuan{}, u2_head_reserved_yuan{}, u2_head_round_slack_unused_yuan{};
    double tail_extra_cap_yuan{}, tail_cap_yuan{};
    double tail_init_reserved_yuan{}, tail_added_reserved_yuan{}, tail_reserved_yuan{}, tail_remaining_slack_yuan{};
    unsigned tail_init_lots{}, tail_added_lots{}, tail_total_lots{}, tail_orders{}, tail_new_from_zero{}, tail_rounds{};
    bool operator==(const RoomtailTelemetry&)const=default;
};
struct HistoryLotTelemetry {
    bool ready{}, changed{};
    unsigned v2_tail_pos_orders{}, valid_ref_pos_orders{}, missing_ref_pos_orders{};
    unsigned active_cells{}, cells_with_supply{}, cells_with_h_and_supply{};
    unsigned n_excess_lots_supply{};
    double median_pre_tick_bp{};
    double v2_tail_reserved_yuan{}, w2_tail_reserved_yuan{};
    double theoretical_supply_yuan{}, active_cell_supply_yuan{};
    double h_added_reserved_yuan{}, n_restored_reserved_yuan{}, n_net_cut_reserved_yuan{};
    double unspent_cell_residual_yuan{};
    unsigned h_added_lots{}, h_added_slots{}, n_net_cut_lots{}, n_restored_lots{}, n_cut_slots{};
    unsigned h_rounds{}, n_rounds{};
    bool operator==(const HistoryLotTelemetry&)const=default;
};
struct FrozenPlan {
    std::vector<Reservation> orders;
    double base_cash{},buffer{},requested{},budget{},active_cash{};
    FlowTailTelemetry flow{};
    SpareLotTelemetry spare{};
    ReserveFirstTelemetry rf{};
    LotRestoreTelemetry lr{};
    CashroomTelemetry cr{};
    RoomtailTelemetry rt{};
    HistoryLotTelemetry hl{};
    bool operator==(const FrozenPlan&)const=default;
};
struct OpeningResources {
    double limit{},history{},depth{},old{},gap{};
    bool repair{};
    double ref_price{};
};

FrozenPlan reserve_orders(std::vector<OpeningResources> resources,const Venues& ranks,
                          unsigned pct,bool priority,double free_cash,double target,
                          int flow_mode=0,const std::vector<unsigned char>* flow_groups=nullptr,
                          bool inactive=false,int spare_mode=0,double active_cap_yuan=-1.,
                          const std::vector<unsigned char>* history_h=nullptr){
    using O=Reservation;
    if(spare_mode==9){
        // Isolated research arm W2: pre-generate full V2 reference on same overnight state;
        // keep Repair/Reduce/Build/margin and all top-2% head orders bit-identical to V2;
        // first 20 days (history_h==nullptr) strictly identical to V2;
        // thereafter ONLY within V2 positive tail requests, partition into 6 cells
        // (rank_band in {2-3%, 3-4%, 4-5%} x pre_tick_bp <=/> daily positive-tail median).
        // Zero-request & missing-ref tail slots untouched. Within each cell:
        //   - N excess above 1 lot (fee-incl limit) forms cell pool;
        //   - D4b round-robin +100 shares to original positive H in same cell with spare capacity;
        //   - If H adds 0 lots -> cell stays bit-identical to V2;
        //   - Else return remaining pool in D4b round-robin +100 shares to N up to original V2 qty (floor >= 100);
        //   - Never cross cells or spend V2 tail slack; per-cell & total reserved <= original V2!
        if(flow_mode!=0||inactive||!priority||pct!=5||active_cap_yuan<target-tiny)
            throw std::runtime_error("Invalid historylot W2 configuration");
        auto ref_v2=reserve_orders(resources,ranks,5,true,free_cash,target,0,nullptr,false,8,active_cap_yuan);
        if(!ranks[1].empty())throw std::runtime_error("Historylot W2 requires SZ-only ranks");

        const size_t n_pool=ranks[0].size();
        const size_t k2=(n_pool*2+99)/100;
        const size_t k3=(n_pool*3+99)/100;
        const size_t k4=(n_pool*4+99)/100;
        const size_t k5=(n_pool*5+99)/100;
        const size_t tail_n=k5>k2?k5-k2:0;
        if(ref_v2.orders.size()<tail_n)throw std::runtime_error("Historylot W2 V2 order count < tail_n");
        const size_t tail_off=ref_v2.orders.size()-tail_n;

        std::vector<unsigned> tail_ids(tail_n,0);
        std::vector<double> q_v2(tail_n,0.),unit(tail_n,0.),pot(tail_n,0.),ref_px(tail_n,0.);
        std::vector<unsigned> band_of(tail_n,0);

        HistoryLotTelemetry hl{};
        hl.ready=(history_h!=nullptr);
        hl.v2_tail_reserved_yuan=ref_v2.rt.tail_reserved_yuan;
        hl.w2_tail_reserved_yuan=ref_v2.rt.tail_reserved_yuan;

        std::vector<double> valid_costs;
        valid_costs.reserve(tail_n);
        for(size_t k=0;k<tail_n;++k){
            const auto& o=ref_v2.orders[tail_off+k];
            if(o.kind!=O::Active||o.head)throw std::runtime_error("Historylot W2 non-tail order in V2 tail suffix");
            tail_ids[k]=o.id;
            q_v2[k]=o.raw;
            unit[k]=o.limit*(1.+buy_fee);
            pot[k]=unit[k]>0.?std::round(o.capacity/unit[k]):0.;
            if(std::fmod(pot[k],100.)!=0.||std::abs(pot[k]*unit[k]-o.capacity)>1e-5)
                throw std::runtime_error("Historylot W2 tail potential recovery mismatch");
            const size_t j=k2+k;
            band_of[k]=(j<k3)?0u:((j<k4)?1u:2u);
            const double rp=resources[o.id].ref_price;
            ref_px[k]=rp;
            if(q_v2[k]>tiny){
                ++hl.v2_tail_pos_orders;
                if(std::isfinite(rp)&&rp>0.){
                    ++hl.valid_ref_pos_orders;
                    valid_costs.push_back(100./rp);
                }else{
                    ++hl.missing_ref_pos_orders;
                }
            }
        }

        if(!hl.ready||valid_costs.empty()){
            ref_v2.hl=hl;
            return ref_v2;
        }
        if(history_h->size()!=resources.size())
            throw std::runtime_error("Historylot W2 history_h size mismatch");

        std::sort(valid_costs.begin(),valid_costs.end());
        const size_t m=valid_costs.size();
        const double med_cost=(m%2==1)?valid_costs[m/2]:0.5*(valid_costs[m/2-1]+valid_costs[m/2]);
        hl.median_pre_tick_bp=med_cost;

        std::array<std::vector<size_t>,6> cell_h,cell_n;
        for(size_t k=0;k<tail_n;++k){
            if(q_v2[k]<=tiny)continue;
            const double rp=ref_px[k];
            if(!std::isfinite(rp)||rp<=0.)continue;
            const unsigned layer=((100./rp)<=med_cost)?0u:1u;
            const unsigned c=band_of[k]*2u+layer;
            if((*history_h)[tail_ids[k]])cell_h[c].push_back(k);
            else cell_n[c].push_back(k);
        }

        std::vector<double> q_w2=q_v2;
        constexpr double cell_eps=1.e-11;
        for(unsigned c=0;c<6;++c){
            const auto& hs=cell_h[c];
            const auto& ns=cell_n[c];
            double pool_supply=0.,orig_cell_res=0.,floor_res=0.;
            unsigned n_exc_lots=0;
            for(size_t k:hs){
                const double r=q_v2[k]*unit[k];
                orig_cell_res+=r;
                floor_res+=r;
            }
            for(size_t k:ns){
                const double r=q_v2[k]*unit[k];
                orig_cell_res+=r;
                floor_res+=100.*unit[k];
                if(q_v2[k]>100.+tiny){
                    const double exc=q_v2[k]-100.;
                    pool_supply+=exc*unit[k];
                    n_exc_lots+=static_cast<unsigned>(std::llround(exc/100.));
                }
            }
            hl.theoretical_supply_yuan+=pool_supply;
            hl.n_excess_lots_supply+=n_exc_lots;
            if(pool_supply>tiny){
                ++hl.cells_with_supply;
                if(!hs.empty())++hl.cells_with_h_and_supply;
            }
            if(pool_supply<=tiny||hs.empty())continue;

            // Step A: D4b descending round-robin +100 shares to eligible original positive H in same cell
            std::vector<double> h_cur(hs.size(),0.);
            std::vector<bool> h_touched(hs.size(),false);
            for(size_t idx=0;idx<hs.size();++idx)h_cur[idx]=q_v2[hs[idx]];
            double rem_pool=pool_supply,h_added_res=0.;
            unsigned h_added_lots=0,h_rounds_c=0;
            while(rem_pool>cell_eps){
                bool prog=false;
                for(size_t idx=0;idx<hs.size();++idx){
                    const size_t k=hs[idx];
                    const double u=unit[k];
                    if(u<=0.||h_cur[idx]+100.>pot[k]+tiny)continue;
                    const double lc=100.*u;
                    if(lc>rem_pool+cell_eps)continue;
                    if(h_added_res+lc>pool_supply+cell_eps)continue;
                    h_cur[idx]+=100.;
                    rem_pool=std::max(0.,rem_pool-lc);
                    h_added_res+=lc;
                    ++h_added_lots;
                    h_touched[idx]=true;
                    prog=true;
                }
                if(!prog)break;
                ++h_rounds_c;
            }
            // No-op rule: if H adds 0 lots in this cell, cell stays bit-identical to V2!
            if(h_added_lots==0)continue;

            // Step B: N keeps >= 1 lot floor; return remaining cell pool in D4b round-robin +100 to N up to original V2 qty
            std::vector<double> n_cur(ns.size(),100.);
            double n_restored_res=0.;
            unsigned n_restored_lots=0,n_rounds_c=0;
            while(rem_pool>cell_eps){
                bool prog=false;
                for(size_t idx=0;idx<ns.size();++idx){
                    const size_t k=ns[idx];
                    const double u=unit[k];
                    if(u<=0.||n_cur[idx]+100.>q_v2[k]+tiny)continue;
                    const double lc=100.*u;
                    if(lc>rem_pool+cell_eps)continue;
                    if(h_added_res+n_restored_res+lc>pool_supply+cell_eps)continue;
                    n_cur[idx]+=100.;
                    rem_pool=std::max(0.,rem_pool-lc);
                    n_restored_res+=lc;
                    ++n_restored_lots;
                    prog=true;
                }
                if(!prog)break;
                ++n_rounds_c;
            }

            double new_cell_res=0.;
            for(size_t idx=0;idx<hs.size();++idx){
                q_w2[hs[idx]]=h_cur[idx];
                new_cell_res+=h_cur[idx]*unit[hs[idx]];
                if(h_touched[idx])++hl.h_added_slots;
            }
            unsigned n_cut_slots_c=0,n_net_cut_lots_c=0;
            double n_net_cut_res_c=0.;
            for(size_t idx=0;idx<ns.size();++idx){
                const size_t k=ns[idx];
                q_w2[k]=n_cur[idx];
                new_cell_res+=n_cur[idx]*unit[k];
                if(n_cur[idx]<q_v2[k]-tiny){
                    ++n_cut_slots_c;
                    const double cut=q_v2[k]-n_cur[idx];
                    n_net_cut_lots_c+=static_cast<unsigned>(std::llround(cut/100.));
                    n_net_cut_res_c+=cut*unit[k];
                }
            }
            if(new_cell_res>orig_cell_res+tiny)
                throw std::runtime_error("Historylot W2 cell fee-inclusive reservation exceeded original V2 cell");

            ++hl.active_cells;
            hl.active_cell_supply_yuan+=pool_supply;
            hl.h_added_lots+=h_added_lots;
            hl.h_added_reserved_yuan+=h_added_res;
            hl.n_restored_lots+=n_restored_lots;
            hl.n_restored_reserved_yuan+=n_restored_res;
            hl.n_net_cut_lots+=n_net_cut_lots_c;
            hl.n_net_cut_reserved_yuan+=n_net_cut_res_c;
            hl.n_cut_slots+=n_cut_slots_c;
            hl.unspent_cell_residual_yuan+=std::max(0.,orig_cell_res-new_cell_res);
            hl.h_rounds+=h_rounds_c;
            hl.n_rounds+=n_rounds_c;
        }

        if(hl.h_added_lots==0){
            hl.changed=false;
            ref_v2.hl=hl;
            return ref_v2;
        }

        // Re-emit W2 cleanly with full resource & conservation verification
        FrozenPlan w2;
        auto res_work=resources;
        auto emit_w2=[&](O::Kind kind,unsigned i,double raw,double capacity,double alloc,bool h=false){
            auto& b=res_work[i];
            const bool buy=kind>=O::Build;
            const double gross=raw*b.limit;
            const double cash=buy?gross*(1.+buy_fee):0.;
            if(raw<0||std::fmod(raw,100.)!=0.||gross>b.history+tiny||gross>b.depth+tiny||
               (kind!=O::Build&&raw>b.old+tiny)||cash>alloc+tiny)
                throw std::runtime_error("Historylot W2 unfunded or unpaired order");
            w2.orders.push_back({kind,i,raw,b.limit,cash,b.old,b.history,b.depth,capacity,alloc,h});
            b.history=std::max(0.,b.history-gross);
            b.depth=std::max(0.,b.depth-gross);
            if(kind!=O::Build)b.old=std::max(0.,b.old-raw);
            if(kind==O::Build)w2.base_cash+=cash;
            if(kind==O::Active)w2.active_cash+=cash;
        };

        // 1. Emit Repair/Reduce/Build + all V2/U2 head Active orders 100% bit-for-bit identically!
        for(size_t k=0;k<tail_off;++k){
            const auto& o=ref_v2.orders[k];
            emit_w2(o.kind,o.id,o.raw,o.capacity,o.allocation,o.head);
        }
        // 2. Emit W2 tail Active orders with reallocated integer lots
        double w2_tail_res=0.;
        unsigned w2_tail_total_lots=0,w2_tail_pos_orders=0;
        for(size_t k=0;k<tail_n;++k){
            const double rj=q_w2[k]*unit[k];
            w2_tail_res+=rj;
            if(q_w2[k]>tiny){
                ++w2_tail_pos_orders;
                w2_tail_total_lots+=static_cast<unsigned>(std::llround(q_w2[k]/100.));
            }
            emit_w2(O::Active,tail_ids[k],q_w2[k],pot[k]*unit[k],rj,false);
        }

        hl.changed=true;
        hl.w2_tail_reserved_yuan=w2_tail_res;

        w2.buffer=ref_v2.buffer;
        w2.requested=ref_v2.requested;
        w2.budget=ref_v2.budget;
        w2.spare=ref_v2.spare;
        w2.spare.final_tail_reserved=w2_tail_res;
        w2.spare.final_active_reserved=w2.active_cash;
        w2.spare.remaining_slack=std::max(0.,w2.budget-w2.active_cash);
        w2.rf=ref_v2.rf;
        w2.lr=ref_v2.lr;
        w2.cr=ref_v2.cr;
        w2.rt=ref_v2.rt;
        w2.rt.tail_reserved_yuan=w2_tail_res;
        w2.rt.tail_total_lots=w2_tail_total_lots;
        w2.rt.tail_orders=w2_tail_pos_orders;
        w2.rt.tail_remaining_slack_yuan=std::max(0.,w2.rt.tail_extra_cap_yuan-w2_tail_res);
        w2.rt.tail_orders_positive=(w2_tail_total_lots>0);
        w2.hl=hl;

        if(w2_tail_res>ref_v2.rt.tail_reserved_yuan+tiny||
           w2_tail_res>ref_v2.rt.tail_extra_cap_yuan+tiny||
           w2.active_cash>ref_v2.active_cash+tiny||
           w2.active_cash>w2.budget+tiny||
           w2.budget>active_cap_yuan+tiny||
           w2.base_cash+w2.active_cash>free_cash+tiny)
            throw std::runtime_error("Historylot W2 exceeded V2 tail reservation, tail_extra_cap, 3% cap, or free_cash");
        return w2;
    }
    if(spare_mode==8){
        // Isolated research arm V2: generate full U2 reference on the exact same overnight state;
        // keep Repair/Reduce/Build/margin and all top-2% head orders bit-identical to U2;
        // allocate ONLY tail_extra_cap = max(0, min(3% NAV, free_cash - P2_base) - max(2% NAV, orig_head_cap))
        // to D4b 2%-5% using exact Arm F tail rule (equal-split floor/cap + D4b round-robin +100 shares).
        // Head integer-lot rounding slack is strictly NOT passed to tail!
        if(flow_mode!=0||inactive||!priority||pct!=5||active_cap_yuan<target-tiny)
            throw std::runtime_error("Invalid roomtail V2 configuration");
        const auto ref_u2=reserve_orders(resources,ranks,2,false,free_cash,target,0,nullptr,false,7,active_cap_yuan);
        const double p2_base=ref_u2.base_cash;
        const double orig_hcap=ref_u2.cr.p2_head_cap_yuan;
        const double uncapped_free=std::max(0.,free_cash-p2_base);
        const double tail_extra_cap=std::max(0.,std::min(active_cap_yuan,uncapped_free)-std::max(target,orig_hcap));

        RoomtailTelemetry rt{};
        rt.free_cash_yuan=free_cash;
        rt.target2_yuan=target;
        rt.cap3_yuan=active_cap_yuan;
        rt.p2_base_cash_yuan=p2_base;
        rt.uncapped_free_after_base_yuan=uncapped_free;
        rt.orig_head_cap_yuan=orig_hcap;
        rt.u2_head_reserved_yuan=ref_u2.active_cash;
        rt.u2_head_round_slack_unused_yuan=std::max(0.,ref_u2.budget-ref_u2.active_cash);
        rt.tail_extra_cap_yuan=tail_extra_cap;
        rt.tail_extra_pos=(tail_extra_cap>tiny);

        FrozenPlan v2;
        auto res_work=resources;
        auto room_v2=[](const OpeningResources& b){
            return b.limit>0 ? lots(std::min(b.history,b.depth)/b.limit) : 0.;
        };
        auto emit_v2=[&](O::Kind kind,unsigned i,double raw,double capacity,double alloc,bool h=false){
            auto& b=res_work[i];
            const bool buy=kind>=O::Build;
            const double gross=raw*b.limit;
            const double cash=buy?gross*(1.+buy_fee):0.;
            if(raw<0||std::fmod(raw,100.)!=0.||gross>b.history+tiny||gross>b.depth+tiny||
               (kind!=O::Build&&raw>b.old+tiny)||cash>alloc+tiny)
                throw std::runtime_error("Roomtail V2 unfunded or unpaired order");
            v2.orders.push_back({kind,i,raw,b.limit,cash,b.old,b.history,b.depth,capacity,alloc,h});
            b.history=std::max(0.,b.history-gross);
            b.depth=std::max(0.,b.depth-gross);
            if(kind!=O::Build)b.old=std::max(0.,b.old-raw);
            if(kind==O::Build)v2.base_cash+=cash;
            if(kind==O::Active)v2.active_cash+=cash;
        };

        // 1. Emit Repair/Reduce/Build + all U2 head Active orders 100% bit-for-bit identically!
        for(const auto& o:ref_u2.orders){
            emit_v2(o.kind,o.id,o.raw,o.capacity,o.allocation,o.head);
        }
        if(std::abs(v2.base_cash-p2_base)>tiny||std::abs(v2.active_cash-ref_u2.active_cash)>tiny)
            throw std::runtime_error("Roomtail V2 base/head drift vs U2");

        // 2. Compute feasible tail capacities on post-Build/post-U2-head resources
        const auto names=tails(ranks,5,false);
        const size_t head_n=tails(ranks,2,false).size();
        const size_t tail_n=names.size()>head_n?names.size()-head_n:0;
        std::vector<double> tail_pot(tail_n,0.),tail_unit(tail_n,0.),tail_raw(tail_n,0.);
        double tail_cap=0.;
        for(size_t k=0;k<tail_n;++k){
            const unsigned i=names[head_n+k];
            const auto& b=res_work[i];
            tail_pot[k]=b.repair?0.:std::min(room_v2(b),lots(b.old));
            tail_unit[k]=b.limit*(1.+buy_fee);
            tail_cap+=tail_pot[k]*tail_unit[k];
        }
        rt.tail_cap_yuan=tail_cap;

        // 3. Allocate ONLY tail_extra_cap via exact Arm F tail rule (equal-split floor/cap -> D4b round-robin)
        double tail_init_res=0.,tail_added_res=0.;
        if(rt.tail_extra_pos&&tail_n>0){
            const double tail_eq=tail_extra_cap/double(tail_n);
            for(size_t k=0;k<tail_n;++k){
                const double u=tail_unit[k];
                const double r0=u>0.?std::min(tail_pot[k],lots(tail_eq/u)):0.;
                tail_raw[k]=r0;
                if(r0>tiny){
                    tail_init_res+=r0*u;
                    rt.tail_init_lots+=static_cast<unsigned>(std::llround(r0/100.));
                }
            }
            double tail_rem=std::max(0.,tail_extra_cap-tail_init_res);
            while(tail_rem>0.){
                bool prog=false;
                for(size_t k=0;k<tail_n;++k){
                    const double u=tail_unit[k];
                    if(u<=0.||tail_raw[k]+100.>tail_pot[k]+tiny)continue;
                    const double lc=100.*u;
                    if(lc>tail_rem+tiny)continue;
                    if(tail_init_res+tail_added_res+lc>tail_extra_cap+tiny)continue;
                    if(v2.base_cash+ref_u2.active_cash+tail_init_res+tail_added_res+lc>free_cash+tiny)continue;
                    if(tail_raw[k]<=tiny)++rt.tail_new_from_zero;
                    tail_raw[k]+=100.;
                    tail_rem=std::max(0.,tail_rem-lc);
                    tail_added_res+=lc;
                    ++rt.tail_added_lots;
                    prog=true;
                }
                if(!prog)break;
                ++rt.tail_rounds;
            }
        }

        // 4. Emit tail Active orders (head=false)
        double tail_res=0.;
        for(size_t k=0;k<tail_n;++k){
            const double rj=tail_raw[k]*tail_unit[k];
            tail_res+=rj;
            if(tail_raw[k]>tiny)++rt.tail_orders;
            emit_v2(O::Active,names[head_n+k],tail_raw[k],tail_pot[k]*tail_unit[k],rj,false);
        }

        rt.tail_init_reserved_yuan=tail_init_res;
        rt.tail_added_reserved_yuan=tail_added_res;
        rt.tail_reserved_yuan=tail_res;
        rt.tail_total_lots=rt.tail_init_lots+rt.tail_added_lots;
        rt.tail_remaining_slack_yuan=std::max(0.,tail_extra_cap-tail_res);
        rt.tail_orders_positive=(rt.tail_total_lots>0);

        v2.buffer=rt.tail_extra_pos?std::min(active_cap_yuan,uncapped_free):ref_u2.buffer;
        v2.requested=orig_hcap+tail_cap;
        v2.budget=rt.tail_extra_pos?std::min(v2.buffer,v2.requested):ref_u2.budget;

        v2.spare=ref_u2.spare;
        v2.spare.buffer_yuan=v2.buffer;
        v2.spare.budget=v2.budget;
        v2.spare.head_cap_yuan=orig_hcap;
        v2.spare.buffer_lt_head_cap=(v2.buffer+tiny<orig_hcap);
        v2.spare.tail_budget_yuan=tail_extra_cap;
        v2.spare.tail_init_reserved_yuan=tail_init_res;
        v2.spare.tail_added_lots=rt.tail_added_lots;
        v2.spare.tail_added_reserved_yuan=tail_added_res;
        v2.spare.final_head_reserved=ref_u2.active_cash;
        v2.spare.final_tail_reserved=tail_res;
        v2.spare.final_active_reserved=v2.active_cash;
        v2.spare.remaining_slack=std::max(0.,v2.budget-v2.active_cash);
        v2.rf=ref_u2.rf;
        v2.lr=ref_u2.lr;
        v2.cr=ref_u2.cr;
        v2.rt=rt;

        if(tail_res>tail_extra_cap+tiny||v2.active_cash>v2.budget+tiny||
           v2.budget>active_cap_yuan+tiny||v2.base_cash+v2.budget>free_cash+tiny||
           v2.base_cash+v2.active_cash>free_cash+tiny)
            throw std::runtime_error("Roomtail V2 budget, tail_extra_cap, or free_cash constraint violated");
        return v2;
    }
    if(spare_mode==7){
        // Isolated research arm U2: keep base stock 98%, Repair/Reduce/Build, margin, and P2 identical;
        // allow residual opening free cash above 2% (capped at 3% opening NAV and head feasible capacity)
        // to merge with P2 head integer-lot rounding slack ONLY when extra_budget_cap > 0.
        if(flow_mode!=0||inactive||priority||pct!=2||active_cap_yuan<target-tiny)
            throw std::runtime_error("Invalid cashroom U2 configuration");
        const auto ref_p2=reserve_orders(resources,ranks,2,false,free_cash,target,0,nullptr,false,6);
        const double p2_base=ref_p2.base_cash;
        const double p2_hcap=ref_p2.lr.actual_p2_head_cap_yuan;
        const double uncapped_free=std::max(0.,free_cash-p2_base);
        const double extra_cap=std::max(0.,std::min({p2_hcap,uncapped_free,active_cap_yuan})-target);
        const double p2_round_slack=std::max(0.,ref_p2.budget-ref_p2.active_cash);

        CashroomTelemetry cr{};
        cr.free_cash_yuan=free_cash;
        cr.target2_yuan=target;
        cr.cap3_yuan=active_cap_yuan;
        cr.p2_base_cash_yuan=p2_base;
        cr.uncapped_free_after_base_yuan=uncapped_free;
        cr.p2_head_cap_yuan=p2_hcap;
        cr.p2_budget_yuan=ref_p2.budget;
        cr.p2_active_reserved_yuan=ref_p2.active_cash;
        cr.p2_round_slack_yuan=p2_round_slack;
        cr.extra_budget_cap_yuan=extra_cap;
        cr.extra_cap_positive=(extra_cap>tiny);

        if(!cr.extra_cap_positive){
            FrozenPlan u2=ref_p2;
            cr.u2_budget_yuan=ref_p2.budget;
            cr.u2_active_reserved_yuan=ref_p2.active_cash;
            cr.u2_remaining_slack_yuan=p2_round_slack;
            cr.u2_orders_changed=false;
            u2.cr=cr;
            return u2;
        }

        const double u2_buffer=std::min(active_cap_yuan,uncapped_free);
        const double u2_budget=std::min(u2_buffer,p2_hcap);
        FrozenPlan u2;
        auto res_work=resources;
        auto room_u2=[](const OpeningResources& b){
            return b.limit>0 ? lots(std::min(b.history,b.depth)/b.limit) : 0.;
        };
        auto emit_u2=[&](O::Kind kind,unsigned i,double raw,double capacity,double alloc,bool h=false){
            auto& b=res_work[i];
            const bool buy=kind>=O::Build;
            const double gross=raw*b.limit;
            const double cash=buy?gross*(1.+buy_fee):0.;
            if(raw<0||std::fmod(raw,100.)!=0.||gross>b.history+tiny||gross>b.depth+tiny||
               (kind!=O::Build&&raw>b.old+tiny)||cash>alloc+tiny)
                throw std::runtime_error("Cashroom U2 unfunded or unpaired order");
            u2.orders.push_back({kind,i,raw,b.limit,cash,b.old,b.history,b.depth,capacity,alloc,h});
            b.history=std::max(0.,b.history-gross);
            b.depth=std::max(0.,b.depth-gross);
            if(kind!=O::Build)b.old=std::max(0.,b.old-raw);
            if(kind==O::Build)u2.base_cash+=cash;
            if(kind==O::Active)u2.active_cash+=cash;
        };

        std::vector<Reservation> p2_act;
        for(const auto& o:ref_p2.orders){
            if(o.kind!=O::Active){
                emit_u2(o.kind,o.id,o.raw,o.capacity,o.allocation,o.head);
            }else{
                p2_act.push_back(o);
            }
        }
        if(std::abs(u2.base_cash-p2_base)>tiny)
            throw std::runtime_error("Cashroom U2 base_cash drift vs P2");

        const auto head_names=tails(ranks,2,false);
        if(p2_act.size()!=head_names.size())
            throw std::runtime_error("Cashroom U2 head slot count mismatch vs P2");
        std::vector<double> pot_u2(head_names.size(),0.),unit_u2(head_names.size(),0.),final_raw(head_names.size(),0.);
        double hcap_chk=0.;
        for(size_t j=0;j<head_names.size();++j){
            const unsigned i=head_names[j];
            if(p2_act[j].id!=i)throw std::runtime_error("Cashroom U2 head order id mismatch vs P2");
            const auto& b=res_work[i];
            pot_u2[j]=b.repair?0.:std::min(room_u2(b),lots(b.old));
            unit_u2[j]=b.limit*(1.+buy_fee);
            const double cap_j=pot_u2[j]*unit_u2[j];
            if(std::abs(cap_j-p2_act[j].capacity)>tiny)
                throw std::runtime_error("Cashroom U2 head slot capacity mismatch vs P2");
            hcap_chk+=cap_j;
            final_raw[j]=p2_act[j].raw;
        }
        if(std::abs(hcap_chk-p2_hcap)>tiny)
            throw std::runtime_error("Cashroom U2 head_cap sum mismatch vs P2");

        double rem=std::max(0.,u2_budget-ref_p2.active_cash);
        double added_res=0.;
        std::vector<bool> touched(head_names.size(),false);
        while(rem>0.){
            bool prog=false;
            for(size_t j=0;j<head_names.size();++j){
                const double u=unit_u2[j];
                if(u<=0.||final_raw[j]+100.>pot_u2[j]+tiny)continue;
                const double lc=100.*u;
                if(lc>rem+tiny)continue;
                if(ref_p2.active_cash+added_res+lc>u2_budget+tiny)continue;
                if(u2.base_cash+ref_p2.active_cash+added_res+lc>free_cash+tiny)continue;
                if(p2_act[j].raw<=tiny&&final_raw[j]<=tiny)++cr.u2_new_slots_from_zero;
                final_raw[j]+=100.;
                rem=std::max(0.,rem-lc);
                added_res+=lc;
                ++cr.u2_added_lots;
                if(!touched[j]){touched[j]=true;++cr.u2_added_slots;}
                prog=true;
            }
            if(!prog)break;
            ++cr.u2_rounds;
        }

        u2.buffer=u2_buffer;
        u2.requested=p2_hcap;
        u2.budget=u2_budget;
        for(size_t j=0;j<head_names.size();++j){
            const double rj=final_raw[j]*unit_u2[j];
            emit_u2(O::Active,head_names[j],final_raw[j],pot_u2[j]*unit_u2[j],rj,true);
        }

        cr.u2_budget_yuan=u2_budget;
        cr.u2_active_reserved_yuan=u2.active_cash;
        cr.u2_added_reserved_yuan=added_res;
        cr.u2_remaining_slack_yuan=std::max(0.,u2_budget-u2.active_cash);
        cr.u2_orders_changed=(cr.u2_added_lots>0);

        u2.spare=ref_p2.spare;
        u2.spare.buffer_yuan=u2_buffer;
        u2.spare.budget=u2_budget;
        u2.spare.head_cap_yuan=p2_hcap;
        u2.spare.buffer_lt_head_cap=(u2_buffer+tiny<p2_hcap);
        u2.spare.head_added_lots=ref_p2.spare.head_added_lots+cr.u2_added_lots;
        u2.spare.head_added_reserved_yuan=ref_p2.spare.head_added_reserved_yuan+added_res;
        u2.spare.added_lots=u2.spare.head_added_lots;
        u2.spare.added_reserved_yuan=u2.spare.head_added_reserved_yuan;
        u2.spare.final_head_reserved=u2.active_cash;
        u2.spare.final_tail_reserved=0.;
        u2.spare.final_active_reserved=u2.active_cash;
        u2.spare.remaining_slack=cr.u2_remaining_slack_yuan;
        u2.rf=ref_p2.rf;
        u2.lr=ref_p2.lr;
        u2.cr=cr;

        if(u2.active_cash>u2.budget+tiny||u2.budget>active_cap_yuan+tiny||
           u2.base_cash+u2.budget>free_cash+tiny||u2.base_cash+u2.active_cash>free_cash+tiny)
            throw std::runtime_error("Cashroom U2 budget or free_cash constraint violated");
        return u2;
    }
    if(spare_mode==6){
        if(flow_mode!=0||inactive||priority||pct!=2)
            throw std::runtime_error("Invalid lotrestore P2 configuration");
        const auto ref_e2=reserve_orders(resources,ranks,2,false,free_cash,target,0,nullptr,false,3);
        const auto ref_r2=reserve_orders(resources,ranks,2,false,free_cash,target,0,nullptr,false,5);
        FrozenPlan p2;
        auto& lr=p2.lr;
        lr.r2_triggered=ref_r2.rf.triggered;
        lr.free_cash_yuan=free_cash;
        lr.target_yuan=target;
        lr.ref_e2_build_reserved_yuan=ref_e2.base_cash;
        lr.ref_r2_build_reserved_yuan=ref_r2.base_cash;
        lr.ref_r2_head_cap_yuan=ref_r2.rf.actual_head_cap_yuan;
        lr.ref_r2_active_reserved_yuan=ref_r2.active_cash;
        lr.t0_reserve_yuan=std::max(std::min(target,ref_r2.rf.actual_head_cap_yuan),ref_r2.active_cash);
        lr.restore_budget_yuan=lr.r2_triggered?std::max(0.,free_cash-ref_r2.base_cash-lr.t0_reserve_yuan):0.;

        const auto head_names=tails(ranks,2,false);
        std::vector<bool> is_head(resources.size(),false);
        for(unsigned idx:head_names)if(idx<is_head.size())is_head[idx]=true;

        std::vector<double> e2_braw(resources.size(),0.),r2_braw(resources.size(),0.);
        for(const auto& o:ref_e2.orders)if(o.kind==O::Build)e2_braw[o.id]+=o.raw;
        for(const auto& o:ref_r2.orders)if(o.kind==O::Build)r2_braw[o.id]+=o.raw;

        std::vector<double> p2_braw=r2_braw;
        for(unsigned i=0;i<resources.size();++i){
            const double diff=std::max(0.,e2_braw[i]-r2_braw[i]);
            if(diff<=tiny)continue;
            const double u=resources[i].limit*(1.+buy_fee);
            if(is_head[i])lr.head_trimmed_build_excluded_yuan+=diff*u;
            else lr.eligible_nonhead_gap_yuan+=diff*u;
        }

        if(lr.r2_triggered&&lr.restore_budget_yuan>0.){
            double rem=lr.restore_budget_yuan;
            double restored_cash=0.;
            std::vector<bool> touched(resources.size(),false);
            while(rem>0.){
                bool progressed=false;
                for(unsigned i=0;i<resources.size();++i){
                    if(is_head[i])continue;
                    if(p2_braw[i]+100.>e2_braw[i]+tiny)continue;
                    const double u=resources[i].limit*(1.+buy_fee);
                    if(u<=0.)continue;
                    const double lot_cost=100.*u;
                    if(lot_cost>rem+tiny)continue;
                    if(ref_r2.base_cash+restored_cash+lot_cost>free_cash-lr.t0_reserve_yuan+tiny)continue;
                    if(r2_braw[i]<=tiny&&p2_braw[i]<=tiny)++lr.restored_from_zero_slots;
                    p2_braw[i]+=100.;
                    rem=std::max(0.,rem-lot_cost);
                    restored_cash+=lot_cost;
                    ++lr.restored_lots;
                    if(!touched[i]){touched[i]=true;++lr.restored_slots;}
                    progressed=true;
                }
                if(!progressed)break;
                ++lr.restore_rounds;
            }
            lr.restored_build_reserved_yuan=restored_cash;
        }

        // Rebuild full FrozenPlan in exact Repair -> Reduce -> Build -> Active order on fresh resources!
        auto res_work=resources;
        auto room_p2=[](const OpeningResources& b){
            return b.limit>0 ? lots(std::min(b.history,b.depth)/b.limit) : 0.;
        };
        auto emit_p2=[&](O::Kind kind,unsigned i,double raw,double capacity,double alloc,bool h=false){
            auto& b=res_work[i];
            const bool buy=kind>=O::Build;
            const double gross=raw*b.limit;
            const double cash=buy?gross*(1.+buy_fee):0.;
            if(raw<0||std::fmod(raw,100.)!=0.||gross>b.history+tiny||gross>b.depth+tiny||
               (kind!=O::Build&&raw>b.old+tiny)||cash>alloc+tiny)
                throw std::runtime_error("Lotrestore P2 unfunded or unpaired order");
            p2.orders.push_back({kind,i,raw,b.limit,cash,b.old,b.history,b.depth,capacity,alloc,h});
            b.history=std::max(0.,b.history-gross);
            b.depth=std::max(0.,b.depth-gross);
            if(kind!=O::Build)b.old=std::max(0.,b.old-raw);
            if(kind==O::Build)p2.base_cash+=cash;
            if(kind==O::Active)p2.active_cash+=cash;
        };
        for(auto kind:{O::Repair,O::Reduce}){
            for(unsigned i=0;i<res_work.size();++i){
                auto& b=res_work[i];
                if(b.repair!=(kind==O::Repair))continue;
                if(b.gap<0){
                    const double raw=std::min(room_p2(b),lots(std::min(-b.gap,b.old)));
                    if(raw>0)emit_p2(kind,i,raw,0.,0.);
                }
            }
        }
        for(unsigned i=0;i<res_work.size();++i){
            if(p2_braw[i]>0.){
                emit_p2(O::Build,i,p2_braw[i],0.,p2_braw[i]*res_work[i].limit*(1.+buy_fee));
            }
        }
        p2.buffer=std::max(0.,std::min(target,free_cash-p2.base_cash));
        std::vector<double> pot_p2;
        pot_p2.reserve(head_names.size());
        double hcap_p2=0.;
        for(unsigned i:head_names){
            const auto& b=res_work[i];
            const double raw=b.repair?0.:std::min(room_p2(b),lots(b.old));
            pot_p2.push_back(raw);
            p2.requested+=raw*b.limit*(1.+buy_fee);
        }
        hcap_p2=p2.requested;
        p2.budget=std::min(p2.buffer,p2.requested);

        // Run exact E2 Active head allocation (guaranteed identical to ref_r2!)
        auto& sp=p2.spare;
        sp.buffer_yuan=p2.buffer;
        sp.budget=p2.budget;
        sp.head_cap_yuan=hcap_p2;
        sp.buffer_lt_head_cap=(p2.buffer+tiny<hcap_p2);
        std::vector<double> unit_p2(head_names.size(),0.),orig_raw_p2(head_names.size(),0.),final_raw_p2(head_names.size(),0.);
        for(unsigned j=0;j<head_names.size();++j){
            const unsigned i=head_names[j];
            const double a0=slot_budget(p2.budget,hcap_p2,head_names.size(),head_names.size(),j,false);
            unit_p2[j]=res_work[i].limit*(1.+buy_fee);
            const double bl=unit_p2[j]>0.?lots(a0/unit_p2[j]):0.;
            orig_raw_p2[j]=unit_p2[j]>0.?std::min(pot_p2[j],bl):0.;
            final_raw_p2[j]=orig_raw_p2[j];
            const double orj=orig_raw_p2[j]*unit_p2[j];
            sp.orig_active_reserved+=orj;
            sp.orig_head_reserved+=orj;
            const double cap_j=pot_p2[j]*unit_p2[j];
            sp.head_cap_slack+=std::max(0.,a0-cap_j);
            sp.head_round_slack+=std::max(0.,std::min(a0,cap_j)-orj);
        }
        sp.total_slack=std::max(0.,p2.budget-sp.orig_active_reserved);
        const double hbud=std::min(p2.buffer,hcap_p2);
        double hrem=std::max(0.,hbud-sp.orig_head_reserved);
        std::vector<bool> htouch(head_names.size(),false);
        while(hrem>0.){
            bool prog=false;
            for(size_t j=0;j<head_names.size();++j){
                const double u=unit_p2[j];
                if(u<=0.||final_raw_p2[j]+100.>pot_p2[j]+tiny)continue;
                const double lc=100.*u;
                if(lc>hrem+tiny||sp.orig_head_reserved+sp.head_added_reserved_yuan+lc>hbud+tiny)continue;
                if(orig_raw_p2[j]==0.&&final_raw_p2[j]==0.)++sp.new_slots_from_zero;
                final_raw_p2[j]+=100.;
                hrem=std::max(0.,hrem-lc);
                sp.head_added_reserved_yuan+=lc;
                ++sp.head_added_lots;
                if(!htouch[j]){htouch[j]=true;++sp.added_slots;}
                prog=true;
            }
            if(!prog)break;
            ++sp.rounds;
        }
        sp.added_lots=sp.head_added_lots;
        sp.added_reserved_yuan=sp.head_added_reserved_yuan;
        for(unsigned j=0;j<head_names.size();++j){
            const double rj=final_raw_p2[j]*unit_p2[j];
            sp.final_head_reserved+=rj;
            emit_p2(O::Active,head_names[j],final_raw_p2[j],pot_p2[j]*unit_p2[j],rj,true);
        }
        sp.final_active_reserved=sp.final_head_reserved;
        sp.remaining_slack=std::max(0.,p2.budget-sp.final_active_reserved);

        p2.rf=ref_r2.rf;
        p2.rf.actual_build_reserved_yuan=p2.base_cash;
        p2.rf.build_cut_reserved_yuan=std::max(0.,ref_e2.base_cash-p2.base_cash);
        p2.rf.actual_head_cap_yuan=hcap_p2;
        p2.rf.actual_buffer_yuan=p2.buffer;

        lr.actual_p2_build_reserved_yuan=p2.base_cash;
        lr.actual_p2_head_cap_yuan=hcap_p2;
        lr.actual_p2_active_reserved_yuan=p2.active_cash;
        lr.remaining_restore_cash_yuan=std::max(0.,lr.restore_budget_yuan-lr.restored_build_reserved_yuan);
        double rem_elig=0.;
        for(unsigned i=0;i<resources.size();++i){
            if(is_head[i])continue;
            const double d=std::max(0.,e2_braw[i]-p2_braw[i]);
            if(d>tiny)rem_elig+=d*resources[i].limit*(1.+buy_fee);
        }
        lr.remaining_eligible_nonhead_yuan=rem_elig;
        if(rem_elig<=tiny){
            lr.rem_reason_exhausted_nonhead_yuan=lr.remaining_restore_cash_yuan;
            lr.rem_reason_sublot_price_yuan=0.;
        }else{
            lr.rem_reason_exhausted_nonhead_yuan=0.;
            lr.rem_reason_sublot_price_yuan=lr.remaining_restore_cash_yuan;
        }
        if(p2.active_cash>p2.budget+tiny||p2.base_cash+p2.budget>free_cash+tiny||
           (lr.restored_lots>0&&p2.base_cash+lr.t0_reserve_yuan>free_cash+tiny))
            throw std::runtime_error("Lotrestore P2 cash or reserve constraint violated");
        return p2;
    }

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
                          const std::vector<unsigned char>* flow_groups=nullptr,
                          const std::vector<unsigned char>* history_h=nullptr){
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
        resources[i]={limit,history,depth,owned,carry?-delta[i]*row[factor]:desired-owned,carry,row[reference]};
    }
    auto plan=reserve_orders(resources,ranks,spec.pct,spec.priority2,free_cash,nav*(1.-spec.stock),
                             spec.flow_mode,flow_groups,spec.inactive,spec.spare_mode,
                             (spec.spare_mode==7||spec.spare_mode==8||spec.spare_mode==9)?nav*0.03:-1.,
                             history_h);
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
    }else if(spec.spare_mode==9){
        // Isolated arm W2: hard same-overnight invariants vs reference V2 (without weakening V2/U2/P2!).
        if(std::abs(spec.stock-0.98)>1e-12||!spec.priority2||spec.pct!=5)
            throw std::runtime_error("Historylot W2 requires frozen 98% base / 2% cash / pct=5 priority2");
        const auto v2_ref=reserve_orders(resources,ranks,5,true,free_cash,nav*(1.-spec.stock),0,nullptr,false,8,nav*0.03);
        if(plan.orders.size()!=v2_ref.orders.size()||
           std::abs(plan.base_cash-v2_ref.base_cash)>tiny)
            throw std::runtime_error("Historylot W2 altered order count or base_cash vs V2");
        if((!plan.hl.ready||!plan.hl.changed)&&
           (plan.orders!=v2_ref.orders||std::abs(plan.active_cash-v2_ref.active_cash)>tiny))
            throw std::runtime_error("Historylot W2 altered warmup or no-op day vs V2");
        const size_t n_pool=ranks[0].size();
        const size_t k2=(n_pool*2+99)/100,k3=(n_pool*3+99)/100,k4=(n_pool*4+99)/100,k5=(n_pool*5+99)/100;
        const size_t tail_n=k5>k2?k5-k2:0;
        const size_t tail_off=v2_ref.orders.size()-tail_n;
        for(size_t k=0;k<tail_off;++k){
            if(!(plan.orders[k]==v2_ref.orders[k]))
                throw std::runtime_error("Historylot W2 altered non-Active or top-2% head order vs V2");
        }
        std::array<double,6> c_orig{},c_new{};
        for(size_t k=0;k<tail_n;++k){
            const auto& w=plan.orders[tail_off+k];
            const auto& v=v2_ref.orders[tail_off+k];
            if(w.kind!=Reservation::Active||w.head||w.id!=v.id||w.limit!=v.limit||
               w.available_old!=v.available_old||w.history!=v.history||w.depth!=v.depth||w.capacity!=v.capacity)
                throw std::runtime_error("Historylot W2 altered tail slot identity or shared capacity vs V2");
            const double rp=resources[w.id].ref_price;
            const bool valid_rp=std::isfinite(rp)&&rp>0.;
            if(v.raw<=tiny||!valid_rp){
                if(!(w==v))throw std::runtime_error("Historylot W2 altered zero-request or missing-ref tail slot");
            }else if(plan.hl.ready&&history_h!=nullptr){
                if(w.raw<100.-tiny)throw std::runtime_error("Historylot W2 violated 1-lot floor on positive tail request");
                const bool is_h=(*history_h)[w.id]!=0;
                if(is_h&&w.raw<v.raw-tiny)throw std::runtime_error("Historylot W2 reduced H tail order");
                if(!is_h&&w.raw>v.raw+tiny)throw std::runtime_error("Historylot W2 increased N tail order");
                const size_t j=k2+k;
                const unsigned band=(j<k3)?0u:((j<k4)?1u:2u);
                const unsigned layer=((100./rp)<=plan.hl.median_pre_tick_bp)?0u:1u;
                c_orig[band*2u+layer]+=v.reserved;
                c_new[band*2u+layer]+=w.reserved;
            }
        }
        for(unsigned c=0;c<6;++c){
            if(c_new[c]>c_orig[c]+tiny)
                throw std::runtime_error("Historylot W2 cell reservation exceeded V2 cell reservation");
        }
        if(plan.active_cash>v2_ref.active_cash+tiny||
           plan.rt.tail_reserved_yuan>v2_ref.rt.tail_reserved_yuan+tiny||
           plan.active_cash>nav*0.03+tiny||
           plan.base_cash+plan.active_cash>free_cash+tiny)
            throw std::runtime_error("Historylot W2 violated V2 active cap, 3% cap, or free_cash");
    }else if(spec.spare_mode==8){
        // Isolated arm V2: hard same-overnight invariants vs reference U2 (without weakening U2/P2!).
        if(std::abs(spec.stock-0.98)>1e-12||!spec.priority2||spec.pct!=5)
            throw std::runtime_error("Roomtail V2 requires frozen 98% base / 2% cash / pct=5 priority2");
        const auto u2_ref=reserve_orders(resources,ranks,2,false,free_cash,nav*(1.-spec.stock),0,nullptr,false,7,nav*0.03);
        if(plan.orders.size()<u2_ref.orders.size()||
           std::abs(plan.base_cash-u2_ref.base_cash)>tiny||
           !std::equal(u2_ref.orders.begin(),u2_ref.orders.end(),plan.orders.begin()))
            throw std::runtime_error("Roomtail V2 altered Repair/Reduce/Build or top-2% head orders vs U2");
        double tail_res_chk=0.;
        for(size_t k=u2_ref.orders.size();k<plan.orders.size();++k){
            const auto& o=plan.orders[k];
            if(o.kind!=Reservation::Active||o.head)
                throw std::runtime_error("Roomtail V2 emitted non-tail order after U2 prefix");
            tail_res_chk+=o.reserved;
        }
        if(tail_res_chk>plan.rt.tail_extra_cap_yuan+tiny||
           (!plan.rt.tail_extra_pos&&tail_res_chk>tiny)||
           plan.active_cash>nav*0.03+tiny||
           plan.base_cash+plan.active_cash>free_cash+tiny)
            throw std::runtime_error("Roomtail V2 violated tail_extra_cap (no head rounding leak), 3% cap, or free_cash");
    }else if(spec.spare_mode==7){
        // Isolated arm U2: hard same-overnight invariants vs reference P2 (without weakening P2!).
        if(std::abs(spec.stock-0.98)>1e-12)
            throw std::runtime_error("Cashroom U2 requires frozen 98% base stock / 2% cash target");
        const auto p2_ref=reserve_orders(resources,ranks,2,false,free_cash,nav*(1.-spec.stock),0,nullptr,false,6);
        if(p2_ref.buffer>nav*(1.-spec.stock)+tiny||p2_ref.base_cash+p2_ref.active_cash>free_cash+tiny)
            throw std::runtime_error("Cashroom U2 detected P2 reference invariant violation");
        std::vector<Reservation> non_act_u2,non_act_p2,act_u2,act_p2;
        for(const auto& o:p2_ref.orders){
            if(o.kind==Reservation::Active)act_p2.push_back(o);
            else non_act_p2.push_back(o);
        }
        for(const auto& o:plan.orders){
            if(o.kind==Reservation::Active)act_u2.push_back(o);
            else non_act_u2.push_back(o);
        }
        if(non_act_u2!=non_act_p2||std::abs(plan.base_cash-p2_ref.base_cash)>tiny)
            throw std::runtime_error("Cashroom U2 altered Repair/Reduce/Build orders vs P2");
        if((!plan.cr.extra_cap_positive||plan.cr.u2_added_lots==0)&&
           (plan.orders!=p2_ref.orders||std::abs(plan.active_cash-p2_ref.active_cash)>tiny))
            throw std::runtime_error("Cashroom U2 altered zero-extra or zero-add day vs P2");
        if(act_u2.size()!=act_p2.size())
            throw std::runtime_error("Cashroom U2 Active head slot count mismatch vs P2");
        for(size_t k=0;k<act_u2.size();++k){
            const auto& u=act_u2[k];
            const auto& p=act_p2[k];
            if(u.id!=p.id||!u.head||u.limit!=p.limit||u.available_old!=p.available_old||
               u.history!=p.history||u.depth!=p.depth||u.capacity!=p.capacity||u.raw<p.raw-tiny)
                throw std::runtime_error("Cashroom U2 reduced order or altered slot capacity vs P2");
        }
        const double max_allowed=std::min({p2_ref.lr.actual_p2_head_cap_yuan,std::max(0.,free_cash-plan.base_cash),nav*0.03});
        if(plan.active_cash>max_allowed+tiny||plan.base_cash+plan.active_cash>free_cash+tiny)
            throw std::runtime_error("Cashroom U2 exceeded 3%/head_cap/free_cash upper bound");
    }else if(spec.spare_mode==6){
        // Arm P2: hard same-overnight invariants vs ref_e2 and ref_r2!
        const auto e2_ref=reserve_orders(resources,ranks,2,false,free_cash,nav*(1.-spec.stock),0,nullptr,false,3);
        const auto r2_ref=reserve_orders(resources,ranks,2,false,free_cash,nav*(1.-spec.stock),0,nullptr,false,5);
        if(!r2_ref.rf.triggered||plan.lr.restored_lots==0){
            if(plan.orders!=r2_ref.orders||
               std::abs(plan.base_cash-r2_ref.base_cash)>tiny||
               std::abs(plan.budget-r2_ref.budget)>tiny||
               std::abs(plan.active_cash-r2_ref.active_cash)>tiny)
                throw std::runtime_error("Lotrestore P2 altered non-triggered or zero-restore day vs R2");
        }
        std::vector<Reservation> rr_p2,rr_r2,act_p2,act_r2;
        const auto hnames=tails(ranks,2,false);
        std::vector<bool> is_head(resources.size(),false);
        for(unsigned idx:hnames)if(idx<is_head.size())is_head[idx]=true;
        std::vector<double> e2_b(resources.size(),0.),r2_b(resources.size(),0.),p2_b(resources.size(),0.);
        for(const auto& o:e2_ref.orders)if(o.kind==Reservation::Build)e2_b[o.id]+=o.raw;
        for(const auto& o:r2_ref.orders){
            if(o.kind==Reservation::Repair||o.kind==Reservation::Reduce)rr_r2.push_back(o);
            else if(o.kind==Reservation::Build)r2_b[o.id]+=o.raw;
            else if(o.kind==Reservation::Active)act_r2.push_back(o);
        }
        for(const auto& o:plan.orders){
            if(o.kind==Reservation::Repair||o.kind==Reservation::Reduce)rr_p2.push_back(o);
            else if(o.kind==Reservation::Build)p2_b[o.id]+=o.raw;
            else if(o.kind==Reservation::Active)act_p2.push_back(o);
        }
        if(rr_p2!=rr_r2)throw std::runtime_error("Lotrestore P2 altered Repair/Reduce vs R2");
        if(act_p2!=act_r2)throw std::runtime_error("Lotrestore P2 altered Active head orders vs R2");
        for(unsigned i=0;i<resources.size();++i){
            if(is_head[i]&&std::abs(p2_b[i]-r2_b[i])>tiny)
                throw std::runtime_error("Lotrestore P2 altered head-stock Build vs R2");
            if(p2_b[i]<r2_b[i]-tiny||p2_b[i]>e2_b[i]+tiny)
                throw std::runtime_error("Lotrestore P2 Build outside [R2, E2] bounds or added new name");
        }
        if(std::abs(plan.lr.actual_p2_head_cap_yuan-plan.lr.ref_r2_head_cap_yuan)>tiny||
           plan.buffer>nav*(1.-spec.stock)+tiny||
           plan.base_cash+plan.active_cash>free_cash+tiny||
           (plan.lr.restored_lots>0&&plan.base_cash+plan.lr.t0_reserve_yuan>free_cash+tiny))
            throw std::runtime_error("Lotrestore P2 head_cap/buffer/t0_reserve invariant violated");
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
