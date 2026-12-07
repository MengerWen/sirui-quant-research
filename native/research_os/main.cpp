#include "research_os.hpp"
#include <iostream>
#include <stdexcept>

using namespace research_os;
namespace {
void usage() {
    std::cout<<"research_os_cli validate CARD.json\n"
             <<"research_os_cli ingest CARD.json [--state-dir DIR]\n"
             <<"research_os_cli stats [--state-dir DIR]\n"
             <<"research_os_cli render-dashboard [--state-dir DIR] [--out FILE]\n";
}
fs::path default_dir() {
#ifdef _WIN32
    return "E:/MG/_TaskRuntime/sirui/_research_os";
#else
    if(fs::is_directory("/mnt/e/MG/_TaskRuntime/sirui")) return "/mnt/e/MG/_TaskRuntime/sirui/_research_os";
    throw std::runtime_error("--state-dir required outside Windows/WSL");
#endif
}
}
int main(int argc,char** argv) {
    try {
        if(argc==1) {usage();return 2;}
        std::string command=argv[1];
        if(command=="--help"||command=="help") {usage();return 0;}
        fs::path root,out,card;
        for(int i=2;i<argc;++i) {
            std::string arg=argv[i];
            if(arg=="--state-dir"||arg=="--out") {
                if(i+1>=argc || std::string_view(argv[i+1]).starts_with("--")) throw std::runtime_error("missing option value for "+arg);
                auto& dest=arg=="--state-dir"?root:out;
                if(!dest.empty()) throw std::runtime_error("duplicate option "+arg);
                dest=argv[++i];
            } else if(!arg.starts_with("-")&&card.empty()) card=arg;
            else throw std::runtime_error("unexpected argument: "+arg);
        }
        if(command=="validate"||command=="ingest") {
            if(card.empty()||!out.empty()||(command=="validate"&&!root.empty())) throw std::runtime_error("invalid validate/ingest arguments");
            auto c=read_json(card);validate_card(c);
            if(command=="validate") std::cout<<Json({{"valid",true},{"card_id",c.at("card_id")}}).dump()<<'\n';
            else { if(root.empty()) root=default_dir(); std::cout<<Json({{"valid",true},{"ingested",ingest(root,c)},{"card_id",c.at("card_id")}}).dump()<<'\n'; }
        } else if(command=="stats"||command=="render-dashboard") {
            if(!card.empty()||(command=="stats"&&!out.empty())) throw std::runtime_error("invalid stats/render-dashboard arguments");
            if(root.empty()) root=default_dir();
            auto state=load_state(root);
            if(command=="stats") {auto data=statistics(state.cards);data["coverage"]=coverage(state.cards);std::cout<<data.dump(2)<<'\n';}
            else {if(out.empty()) out=root/"DASHBOARD.md";write_dashboard(out,state,root);std::cout<<out.string()<<'\n';}
        } else throw std::runtime_error("unknown command: "+command);
        return 0;
    } catch(const std::exception& error) {
        std::cerr<<"research_os_cli: "<<error.what()<<'\n';return 1;
    }
}
