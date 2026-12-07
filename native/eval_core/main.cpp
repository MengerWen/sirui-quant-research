#include "eval.hpp"
#include <fstream>
#include <iostream>

int main(int argc,char** argv){
    try{
        if(argc!=3){std::cerr<<"usage: eval_core INPUT_MANIFEST.json EVIDENCE_CARD.json\n";return 2;}
        const std::filesystem::path path=argv[1];
        std::ifstream f(path);
        if(!f)throw std::runtime_error("cannot open manifest");
        eval_core::Json j;f>>j;
        auto in=eval_core::read_input(j,path.parent_path());
        auto cfg=eval_core::parse_config(j.value("config",eval_core::Json::object()));
        auto card=eval_core::evidence_card(in,cfg,j.at("metadata"));
        eval_core::write_json(argv[2],card);
        std::cout<<card.at("ci_gates").dump()<<'\n';
        return card.at("verdict").at("status")=="reject"?1:0;
    }catch(const std::exception& e){std::cerr<<"eval_core: "<<e.what()<<'\n';return 2;}
}
