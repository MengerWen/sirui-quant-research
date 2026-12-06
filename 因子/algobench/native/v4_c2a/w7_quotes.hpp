#pragma once
#include "n2_features.hpp"

namespace w7 {
using namespace stage1c;
using namespace stage1c::n2;
struct Quote {
    double bid = missing, ask = missing;
    bool bid_real = false, ask_real = false;
};

inline void load_real_labels(const InputData& input, MatrixDay& item) {
    auto& day = item.day;
    require(day.date >= start && day.date <= dev_end, "Window read beyond Dev");
    auto file = input.source.parquet(input.label_days.at(day.date).at("artifacts").at("windows"));
    auto table = project(*file, {"date", "code", "window", "bid_mean", "ask_mean",
        "bid_qty_mean", "ask_qty_mean", "no_bid_seconds", "no_ask_seconds", "uncovered_seconds",
        "crossed_count", "missing_quote", "start_search_complete"});
    auto col = [&](const char* name) -> const arrow::Array& {return column(*table, name);};
    std::map<int, std::map<std::string, Quote>> quotes;
    for (Row i=0; i<table->num_rows(); ++i) {
        require(date_at(col("date"),i)==day.date, "Window date differs");
        const auto code=stock_code(string_at(col("code"),i));
        const auto name=string_at(col("window"),i);
        const auto bid=number(col("bid_mean"),i), ask=number(col("ask_mean"),i);
        const bool complete=!flag(col("missing_quote"),i) && flag(col("start_search_complete"),i) &&
            number(col("uncovered_seconds"),i)==0 && number(col("crossed_count"),i)==0;
        const bool real_bid=complete && std::isfinite(bid) && bid>0 &&
            number(col("bid_qty_mean"),i)>0 && number(col("no_bid_seconds"),i)==0;
        const bool real_ask=complete && std::isfinite(ask) && ask>0 &&
            number(col("ask_qty_mean"),i)>0 && number(col("no_ask_seconds"),i)==0;
        require(quotes[code].emplace(name, Quote{bid,ask,real_bid,real_ask}).second,"Duplicate quote key");
    }
    for (auto& stock: day.stocks) {
        for (int h=0;h<2;++h) {
            auto& sell=stock.reverse_labels[h];
            const auto& buy=stock.labels[h];
            sell.eligible=buy.eligible; // Same inference population; do not use future fills to rank.
            if (!sell.eligible) continue;
            const auto it=quotes.find(stock.code);
            require(it!=quotes.end(),"Eligible stock has no window rows");
            const auto& entry=it->second.at("entry");
            const auto& exit=it->second.at(horizons[h]);
            auto& strict_buy=stock.strict_buy_labels[h];
            strict_buy.eligible=buy.eligible;
            strict_buy.no_long=!entry.ask_real;
            if(entry.ask_real&&exit.bid_real) strict_buy.raw=exit.bid/entry.ask-1.;
            sell.no_long=!entry.bid_real;
            // Training maximizes reverse return on entry-sale proceeds. No
            // vacant-side limit-price marks and no requirement for the unused side.
            if (entry.bid_real && exit.ask_real) sell.raw=1.-exit.ask/entry.bid;
        }
    }
}

}
