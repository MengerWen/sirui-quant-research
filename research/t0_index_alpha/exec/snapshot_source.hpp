#pragma once
#include "prior.hpp"
#include "t0_stage0/reader.hpp"
#include <iostream>

namespace assumed {
struct Source : Digest {
    const doris::ResearchGateway& gateway;
    explicit Source(const doris::ResearchGateway& g): gateway(g) {}
    auto read(const Json& spec,doris::QueryMetrics& metrics) const {
        require(spec.at("table")=="snapshot","snapshot only");
        auto page=gateway.read(spec,metrics);
        if (!page.exceeded) {
            update(spec.dump());
            update(page.view());
        }
        return page;
    }
};

struct Output : Digest {
    void send(const std::string& bytes) {
        update(bytes);
        std::cout << bytes;
    }
};

struct ClockStats {
    I stocks{},empty{},rows{},missing_r{},zero_r{},outside{},nonpositive{},causal{},
      bundled{},conflicts{},books{},two_sided{},no_depth{};
    void observe(const std::vector<Snapshot>& frames) {
        ++stocks;
        empty+=frames.empty();
        for (const auto& b:frames) {
            ++rows;
            if (b.r==missing) ++missing_r;
            else if (b.r==0) ++zero_r;
            else if (!end_of_session(b.e) || end_of_session(b.e)!=end_of_session(b.r)) ++outside;
            else if (b.r<=b.e) ++nonpositive;
            else ++causal;
        }
    }
    void accepted(const Tape& tape) {
        bundled+=tape.bundled_receipts;
        conflicts+=tape.ambiguous;
        books+=tape.books.size();
        for (const auto& b:tape.books) {
            const auto& ask=b.levels[0][0];
            const auto& bid=b.levels[1][0];
            two_sided+=valid(ask) && valid(bid);
            no_depth+=ask.qty<=0 || bid.qty<=0;
        }
    }
    Json json() const {
        return {{"stocks",stocks},{"empty",empty},{"rows",rows},{"missing_r",missing_r},
                {"zero_r",zero_r},{"outside",outside},{"nonpositive",nonpositive},
                {"causal",causal},{"bundled",bundled},{"conflicts",conflicts},{"books",books},
                {"two_sided",two_sided},{"no_depth",no_depth}};
    }
};

inline std::vector<Stock> read_roster(const std::string& day,bool prior,I& received,I& available) {
    validate_day(day);
    I n=0;
    if (prior) {
        std::string previous;
        const std::map<std::string,std::string> dates{
            {"2024-09-25","2024-09-24"},{"2024-09-26","2024-09-25"},
            {"2024-09-27","2024-09-26"},{"2024-09-30","2024-09-27"}};
        require(bool(std::cin>>previous>>n) && dates.contains(day) && dates.at(day)==previous &&
                n>=4 && n<=8192,"prior session");
    } else require(bool(std::cin>>received>>available>>n) && received>0 && received<=available &&
            available<am_open_ns && n>=4 && n<=8192,"pre-open universe");
    std::vector<Stock> stocks;
    std::set<std::string> boards;
    for (I j=0;j<n;++j) {
        std::string code;
        require(bool(std::cin>>code) && code.size()==6 &&
                code.find_first_not_of("0123456789")==std::string::npos &&
                (stocks.empty() || stocks.back().code<code),"ordered universe");
        auto board=code.substr(0,2);
        require(board=="00" || board=="30" || board=="60" || code.starts_with("688"),"board");
        boards.insert(board);
        stocks.push_back({code,board,0});
    }
    require(boards.size()==4,"incomplete universe");
    return stocks;
}
} // namespace assumed
