#include "panel.hpp"
int main(int argc,char** argv) {
    try {
        if(argc!=4)throw std::runtime_error("audit projections T5-work output");
        const auto p=w1::load(argv[1],argv[2]);
        std::vector<w1::Venues> full,member;
        for(unsigned t=0;t<p.days.size();++t){full.push_back(w1::rank(p,t,false));member.push_back(w1::rank(p,t,true));}
        const auto b=w1::baskets(p,full);
        w1::physical(p,full,member,b,argv[3]);
        std::cout<<p.days.size()<<" bounded days; physical audit complete\n";
    }catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
}
