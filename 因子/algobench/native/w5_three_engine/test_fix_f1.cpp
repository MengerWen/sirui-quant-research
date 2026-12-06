// Independent deterministic synthetic regressions for F1 ledger changes.
#define W5_LIBRARY
#include "sim.cpp"
#include <cassert>

using namespace w5;

Day synthetic_day(const std::string& date) {
    Day d{}; d.date=date;d.observed={0};d.rows.resize(1);d.support.resize(1);
    d.aligned.resize(1);d.lagged.resize(1);auto& s=d.rows[0];
    s[factor]=1.;s[reference]=10.;s[close_mark]=10.;s[executable]=1.;s[volume]=1.;
    s[weight_index]=1.;s[limit_down]=9.;s[limit_up]=11.;s[cap_entry]=1e7;
    for(unsigned w=0;w<3;++w){
        s[quote_start+8*w]=9.99;s[quote_start+8*w+1]=10.01;s[quote_start+8*w+2]=10.;
        d.support[0][4+3*w]=d.support[0][5+3*w]=100000.;
    }
    d.support[0][0]=1e7;d.support[0][1]=9.99;d.support[0][2]=10.01;
    d.aligned[0]={1e7,10.01,1e7,10.01};d.lagged[0].fill(1e7);
    d.settle=d.old_settle=1000.;d.multiplier=200.;d.margin_rate=.12;
    return d;
}

void capacity_tests(){
    std::vector<Day> days{synthetic_day("2024-07-01"),synthetic_day("2024-07-02")};
    std::vector<CapacityDay> history(19,CapacityDay(1));
    for(unsigned k=0;k<history.size();++k)history[k][0].fill(double(k+1)*100.);
    history[5][0].fill(missing_value());history[6][0].fill(0.); // suspension/outage
    set_lagged_capacity(days,history,10);
    assert(days[0].lagged[0][3]==1100.);
    // The first day's realized amount must not influence its own submission cap.
    days[0].support[0][0]=99999999.;
    set_lagged_capacity(days,history,10);
    assert(days[0].lagged[0][3]==1100.);
    assert(days[1].lagged[0][3]==1150.);
    set_lagged_capacity(days,history,19);
    assert(std::isnan(days[0].lagged[0][3]));
    set_lagged_capacity(days,{},10);
    assert(std::isnan(days[0].lagged[0][3])&&std::isnan(days[1].lagged[0][3]));
}

void quote_tests(){
    auto d=synthetic_day("2024-07-01");auto& s=d.rows[0];
    std::vector<Market> markets{Market::szse};Book b(1,markets);b.current_day=&d;
    auto c=clean_config();Result r{};double v=0.;b.cash=1e6;b.entry_funding=b.cash;
    s[quote_start+8+3]=1.;s[quote_start+16+3]=1.;d.support[0][7]=300.;
    assert(side_support(d,0,1,false)==QuoteStatus::partial);
    assert(side_support(d,0,1,false,true)==QuoteStatus::usable);
    assert(side_support(d,0,2,false,true)==QuoteStatus::partial);
    assert(b.price(s,0,1,false,c,nullptr)>0.);
    assert(b.price(s,0,2,false,c,nullptr)==0.);
    auto q=b.fill(s,0,1,false,1000.,0.,c,r,v);assert(q==300.);
    // The same displayed-size ceiling is shared across all sells in the window.
    assert(b.fill(s,0,1,false,1000.,0.,c,r,v)==0.);
    c.channel=1;assert(b.price(s,0,1,false,c,nullptr)==0.);c.channel=0;
    c.allow_partial_morning_sell=false;assert(b.price(s,0,1,false,c,nullptr)==0.);
    c.allow_partial_morning_sell=true;s[quote_start+8+3]=1800.;s[quote_start+8]=9.;
    assert(b.price(s,0,1,false,c,nullptr)==0.); // limit-down imputed positive price
    s[quote_start+8+3]=1.;d.support[0][7]=0.;assert(b.price(s,0,1,false,c,nullptr)==0.);
    d.support[0][7]=100.;s[quote_start+8+5]=1.;assert(b.price(s,0,1,false,c,nullptr)==0.);
}

void account_tests(){
    Panel p;p.sz=1;p.markets={Market::szse};p.days={synthetic_day("2024-07-01"),synthetic_day("2024-07-02")};
    p.extra.resize(2);
    for(auto& x:p.extra){x.liquidity={{{1e8,1.}}};x.im_reference=x.im_close=x.im_old_close=1000.;}
    ImpactMap impact{};for(auto& a:impact)for(auto& b:a)for(auto& z:b)z.depth=500000.;
    Spec a{"dual",0,0,3,true,.8,.5,1e6,1};a.d5=true;a.im=false;
    Input in;in.weight[1]={1.};in.event={0,0};Venues ranks;ranks[0]={0};
    w5::Account account(p,a,impact);
    auto r0=account.run(0,in,ranks,{},0.);assert(r0.smart_value>0.&&r0.traded_top==0);
    assert(std::abs(r0.base_fee-r0.base_buy*buy_fee)<1e-8); // no synthetic surcharge
    auto r1=account.run(1,in,ranks,{},0.);
    assert(r1.traded_top==1&&r1.matched_long>0.&&!r1.sale_audit.empty());
    const auto& sale=r1.sale_audit[0];assert(sale.smart_sold>0.&&sale.smart_sold<=sale.smart_old&&sale.sold<=sale.old);
    assert(r1.smart_value>=r0.smart_value&&r1.smart_old_sell==0.); // T0 borrowed, not sold as base
    for(const auto& e:r1.cash_audit)assert(std::abs(e.fee-e.value*(e.buy?buy_fee:sell_fee))<1e-8);
    // A one-day cash-only account targets the entire actual cash, not 20%.
    p.days[0].lagged[0].fill(missing_value());Spec h{"cash",0,0,0,true,.8,0.,1e6,1};h.im=true;
    w5::Account hedge(p,h,impact);auto r=hedge.run(0,in,ranks,{},0.);
    assert(r.base_buy==0.&&r.future_target==1e6&&r.future_contracts>1&&r.cash>=r.margin);
}

void warmup_file_tests(const std::filesystem::path& scratch){
    std::filesystem::create_directory(scratch);
    const auto path=scratch/"capacity-warmup.bin";
    auto write=[&](const std::string& last){
        std::ofstream out(path,std::ios::binary|std::ios::trunc);
        uint32_t count=2,width=1;std::array<double,4> values{1.,2.,3.,4.};
        out.write(reinterpret_cast<char*>(&count),sizeof(count));
        out.write(reinterpret_cast<char*>(&width),sizeof(width));
        for(const auto& date:{std::string("2024-06-03"),last}){
            out.write(date.data(),10);out.write(reinterpret_cast<char*>(values.data()),sizeof(values));
        }
    };
    write("2024-06-04");auto hist=read_capacity_warmup(scratch,1,"2024-07-01");
    assert(hist.size()==2&&hist[0][0][3]==4.);
    for(const auto& day:{"2024-06-03","2024-07-01"}){
        write(day);bool rejected=false;try{read_capacity_warmup(scratch,1,"2024-07-01");}
        catch(const std::runtime_error&){rejected=true;}assert(rejected);
    }
}

int main(int argc,char** argv){capacity_tests();quote_tests();account_tests();
    if(argc==2)warmup_file_tests(argv[1]);std::cout<<"F1 capacity/PIT, partial quote, shared inventory, fee and IM tests passed\n";}
