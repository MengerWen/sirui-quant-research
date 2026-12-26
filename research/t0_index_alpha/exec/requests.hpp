#pragma once
#include "orders.hpp"
#include <istream>
#include <sstream>

namespace execution {
struct Inputs {
    std::map<I,std::array<I,3>> times;
    std::vector<Intent> frozen;
    std::map<I,std::array<double,3>> legacy;
};

inline bool token(const std::string& s) {
    return !s.empty() && s.size() <= 128 &&
        s.find_first_not_of("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_.-")
            == std::string::npos;
}

inline void read_requests(std::istream& in, const std::string& day, const std::string& market,
                          bool fixture, std::vector<Stock>& stocks, std::vector<Inputs>& requests) {
    validate_day(day);
    const bool sh = market == "XSHG";
    require(sh || market == "XSHE", "unknown market");
    std::set<std::tuple<std::string,I,std::string,std::string,I>> events;
    std::set<I> ids;
    std::string line;
    while (std::getline(in,line)) {
        std::istringstream stream(line);
        std::string code, date, exchange, extra;
        if (!fixture) {
            stream >> date >> exchange;
            require(date == day && exchange == market,"foreign request partition");
        }
        stream >> code;
        require(code.size() == 6 && code.find_first_not_of("0123456789") == std::string::npos,
                "bad code");
        auto board = code.substr(0,2);
        require(sh ? board == "60" || code.starts_with("688") : board == "00" || board == "30",
                "wrong exchange");
        if (stocks.empty() || stocks.back().code != code) {
            require(stocks.empty() || stocks.back().code < code,"group and sort by code");
            stocks.push_back({code,board,40000});
            requests.emplace_back();
        }
        if (fixture) {
            I d,slot,trigger,feature,l2;
            require(bool(stream >> d >> slot >> trigger >> feature >> l2), "incomplete fixture");
            check_clock(d,slot,trigger,feature,l2);
            std::array<double,3> reference{};
            require(bool(stream >> reference[0] >> reference[1] >> reference[2]),"missing comparison");
            requests.back().legacy.emplace(d,reference);
            require(requests.back().times.emplace(d,std::array<I,3>{trigger,feature,l2}).second,
                    "duplicate fixture clock");
        } else {
            Intent row{};
            auto& q = row.q;
            require(bool(stream >> q.decision >> row.event_id >> row.model_id >> q.side >> q.shares
                                >> q.id >> q.received >> q.available), "incomplete frozen request");
            require(token(row.event_id) && token(row.model_id) && q.id > 0 && ids.insert(q.id).second,
                    "invalid or repeated order id");
            require(q.decision >= 0 && q.decision < 86400*sec && q.shares > 0 &&
                    (q.side == 0 || q.side == 1), "invalid decision, quantity or side");
            require(events.emplace(code,q.decision,row.event_id,row.model_id,q.side).second,
                    "duplicate intent key");
            row.trigger = -3;
            row.exit = exit_time(q.decision);
            requests.back().frozen.push_back(std::move(row));
        }
        require(!(stream >> extra), "unexpected request field");
    }
    require(in.eof() && !stocks.empty(),"empty or broken input");
}

inline std::vector<Intent> fixture_orders(const Stock& stock, Inputs& inputs, const Tape& tape) {
    auto& times = inputs.times;
    times.try_emplace(anchor, std::array<I,3>{-1,0,0});
    for (const auto& b : tape.books)
        if (b.r > pm_wake_max_ns) times.try_emplace(b.r, std::array<I,3>{-2,0,0});

    std::vector<Intent> rows;
    for (auto [d, attrs] : times) {
        const auto [trigger, feature, l2] = attrs;
        const I r = tape.observed(d);
        const I available = d==anchor ? r : std::max({r,feature,l2});
        const bool eligible = r && (d==anchor || trigger < 0 || feature > 0);
        const I side = (d/sec + stock.code.back()-'0') % 2;
        const I n = stock.code.starts_with("688") ? 501 : 500;
        Intent row{{d,n,side,d,eligible ? r : 0,available},trigger,exit_time(d)};
        row.event_id = std::to_string(d);
        row.model_id = "fixture";
        rows.push_back(std::move(row));
    }
    return rows;
}
} // namespace execution
