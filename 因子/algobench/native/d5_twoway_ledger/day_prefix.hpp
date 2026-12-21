#pragma once
namespace d5 {
void append_prefix(const Panel& full,Panel& prefix,unsigned t,std::vector<CapacityDay>& history){
    const auto& day=full.days[t];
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
    history.push_back(std::move(realized));
    if(history.size()>capacity_lookback)history.erase(history.begin());
}
}
