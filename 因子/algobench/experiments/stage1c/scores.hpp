#pragma once

#include "train.hpp"

namespace stage1c {

using ArmScores = std::map<std::string, Scores>;

inline std::vector<std::size_t> offsets(const std::vector<Day>& data, std::size_t begin, std::size_t end) {
    std::vector<std::size_t> result{0};
    for (auto i=begin;i<end;++i) result.push_back(result.back()+data[i].stocks.size());
    return result;
}

inline void write_scores(const fs::path& path, const std::vector<Day>& data, std::size_t begin,
                  std::size_t end, const ArmScores& predictions) {
    const auto size=offsets(data,begin,end).back();
    arrow::StringBuilder dates, codes;
    check(dates.Reserve(size));
    check(codes.Reserve(size));
    for (auto t=begin;t<end;++t)
        for (const auto& stock:data[t].stocks) {
            check(dates.Append(data[t].date));
            check(codes.Append(stock_name(stock.code)));
        }
    std::vector<std::shared_ptr<arrow::Field>> fields{arrow::field("date",arrow::utf8()),
                                                    arrow::field("code",arrow::utf8())};
    std::vector<std::shared_ptr<arrow::Array>> arrays{finish(dates),finish(codes)};
    for (const auto& [name,scores]:predictions) {
        require(scores.size()==end-begin,"Score artifact calendar differs");
        arrow::DoubleBuilder values;
        check(values.Reserve(size));
        for (auto t=begin;t<end;++t) {
            const auto& v=scores[t-begin];
            require(v.size()==data[t].stocks.size(),"Score artifact stock population differs");
            for (auto score:v)
                if (std::isfinite(score)) values.UnsafeAppend(score);
                else values.UnsafeAppendNull();
        }
        fields.push_back(arrow::field(name,arrow::float64()));
        arrays.push_back(finish(values));
    }
    publish_table(path,*arrow::Table::Make(arrow::schema(fields),arrays));
}

class ScoreLookup {
public:
    ScoreLookup(const std::vector<Day>& data, std::size_t begin, std::size_t end,
                bool allow_later=false) : sizes_(offsets(data,begin,end)), allow_later_(allow_later) {
        for (auto i=begin;i<end;++i) {
            const auto& day=data[i];
            dates_.insert(day.date);
            for (std::size_t s=0;s<day.stocks.size();++s)
                key_to_row_.emplace(stock_day_key(day.date,day.stocks[s].code),sizes_[i-begin]+s);
        }
    }

    void add(const arrow::Table& table, const std::string& name, const std::string& source) {
        auto [it,inserted]=sums_.try_emplace(name);
        auto& counts=counts_[name];
        auto& output=it->second;
        if (inserted) {
            output.resize(sizes_.back(),0.);
            counts.resize(sizes_.back(),0);
        }
        auto& d=column(table,"date");
        auto& s=column(table,"code");
        auto& v=column(table,source);
        std::vector<bool> seen(output.size());
        for (Row row=0;row<table.num_rows();++row) {
            auto day=date_at(d,row);
            if (!dates_.contains(day)) {
                require(allow_later_,"Score loaded for unexpected date "+day);
                continue;
            }
            auto index=key_to_row_.at(stock_day_key(day,stock_code(string_at(s,row))));
            require(!seen[index],"Duplicate scoring key");
            seen[index]=true;
            auto value=number(v,row);
            if (!std::isfinite(value)) continue;
            output[index]+=value;
            ++counts[index];
        }
    }

    Scores scores(const std::string& name, int expected=1) const {
        const auto& values=sums_.at(name);
        const auto& count=counts_.at(name);
        Scores result;
        for (std::size_t t=1;t<sizes_.size();++t) {
            std::vector<double> day;
            for (auto i=sizes_[t-1];i<sizes_[t];++i) {
                require(count[i]==0 || count[i]==expected,"Incomplete equal-weight ensemble on a key");
                day.push_back(count[i] ? values[i]/count[i] : missing);
            }
            result.push_back(std::move(day));
        }
        return result;
    }

private:
    const std::vector<std::size_t> sizes_;
    const bool allow_later_;
    std::unordered_map<std::uint64_t,std::size_t> key_to_row_;
    std::unordered_set<std::string> dates_;
    std::map<std::string,std::vector<double>> sums_;
    std::map<std::string,std::vector<int>> counts_;
};

inline ArmScores checkpoint(const fs::path& file, const Json& receipt, const std::vector<Day>& data,
                     std::size_t begin,std::size_t end) {
    auto pq=Reader::parquet(file,receipt);
    ScoreLookup reader(data,begin,end);
    std::vector<std::string> keys{"date","code"};
    for (const auto& name:receipt.at("arms")) keys.push_back(name.get<std::string>());
    auto table=project(*pq,keys);
    ArmScores result;
    for (const auto& name:receipt.at("arms")) {
        const auto arm=name.get<std::string>();
        reader.add(*table,arm,arm);
        result.emplace(arm,reader.scores(arm));
    }
    return result;
}

inline void seal_checkpoint(const fs::path& file, const fs::path& receipt_path,
                     const std::vector<Day>& data, std::size_t begin,std::size_t end,
                     const ArmScores& scores,const std::string& identity) {
    write_scores(file,data,begin,end,scores);
    const auto digest=pub::hash_file(file);
    auto names=Json::array();
    for (const auto& [name,_]:scores) names.push_back(name);
    write_json(receipt_path,{{"identity",identity},{"sha256",digest.sha256},{"bytes",digest.bytes},
                            {"first",data[begin].date},{"last",data[end-1].date},{"arms",names}});
}

inline Scores historical_b0(const Reader& reader,const std::vector<Day>& all,int h) {
    constexpr auto d19="outputs/sirui/szse344-selection-test-20261107/";
    const auto oof=reader.control(std::string(d19)+"oof.json",
        "cb990fcb9639f2ace67ec247dcb0f2e37c175a76412aba23762b7400970c97d1");
    const auto test=reader.control(std::string(d19)+"test.json",
        "defb6023df83044c9773158f66413ce335fd597b4f90bea0118bf5ca4853debb");
    require(oof.at("status")=="complete" && test.at("status")=="complete","Historical baseline incomplete");
    ScoreLookup development(all,0,308);
    int runs=0;
    for (const auto& record:oof.at("receipts")) {
        if (record.at("horizon")!=horizons[h]) continue;
        auto file=reader.parquet(record.at("prediction"));
        development.add(*project(*file,{"date","code","score"}),"b0","score");
        ++runs;
    }
    require(runs==25,"Expected 25 frozen base members per horizon");
    auto baseline=development.scores("b0",25);
    for (const auto& [partition,begin,end]:{std::tuple{"seen",308U,484U},std::tuple{"unseen",484U,566U}}) {
        for (const auto& record:test.at("rows")) {
            if (record.at("horizon")!=horizons[h] || record.at("segment")!=partition) continue;
            ScoreLookup heldout(all,begin,end);
            auto file=reader.parquet(record.at("prediction"));
            heldout.add(*project(*file,{"date","code","ensemble"}),"b0","ensemble");
            auto rows=heldout.scores("b0");
            baseline.insert(baseline.end(),rows.begin(),rows.end());
        }
    }
    require(baseline.size()==566,"Historical B0 has a calendar hole");
    return baseline;
}

}  // namespace stage1c
