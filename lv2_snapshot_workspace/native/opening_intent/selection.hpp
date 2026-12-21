#pragma once

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>
#include <openssl/evp.h>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <iostream>
#include <map>
#include <set>

namespace opening {
using std::string;
using std::string_view;
using namespace std::chrono;
inline void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}
inline string digest(string_view bytes) {
    unsigned char hash[32];
    unsigned n = 0;
    check(EVP_Digest(bytes.data(), bytes.size(), hash, &n, EVP_sha256(), nullptr) && n == 32, "digest");
    string result;
    for (auto x : hash) {
        result += "0123456789abcdef"[x>>4];
        result += "0123456789abcdef"[x&15];
    }
    return result;
}
template<class T> T read(arrow::Result<T> value) {
    check(value.ok(), "Arrow input error");
    return std::move(value).ValueOrDie();
}

inline std::shared_ptr<arrow::Table> table(const std::vector<string>& names) {
    size_t length = 0;
    check((std::cin >> length) && std::cin.get() == '\n' && length && length <= 8*1024*1024, "input size");
    string bytes(length,'\0');
    check(bool(std::cin.read(bytes.data(),length)), "truncated input");
    auto buffer = arrow::Buffer::FromString(std::move(bytes));
    auto file = read(parquet::arrow::OpenFile(std::make_shared<arrow::io::BufferReader>(buffer),
                                              arrow::default_memory_pool()));
    std::shared_ptr<arrow::Schema> schema;
    check(file->GetSchema(&schema).ok(), "missing schema");
    std::vector<int> cols;
    for (const string& name : names) {
        auto i = schema->GetFieldIndex(name);
        check(i >= 0, "missing field");
        cols.push_back(i);
    }
    auto t = read(file->ReadTable(cols));
    return read(t->CombineChunks());
}

struct Stock {
    double low{}, high{}, history{}, score{};
    int count{};
};
struct Selection {
    std::vector<string> codes;
    string hash;
    int available{}, bands{}, history{};
};

inline int64_t midnight(string day) {
    const year_month_day d{year{std::stoi(day.substr(0,4))},month{unsigned(std::stoi(day.substr(5,2)))},
                           std::chrono::day{unsigned(std::stoi(day.substr(8)))}};
    check(d.ok(), "invalid day");
    return duration_cast<nanoseconds>(sys_days{d}.time_since_epoch()).count();
}

inline Selection select(const string& target) {
    std::map<string,Stock> stocks;
    std::vector<string> days(21);
    for (auto& day : days) std::cin >> day;
    check(days.back() == target && std::is_sorted(days.begin(),days.end()), "history order");
    auto bands = table({"date","order_book_id","limit_down","limit_up"});
    int nband=0;
    for (int i=0; i<bands->num_rows(); ++i) {
        if (read(bands->column(0)->GetScalar(i))->ToString().substr(0,10) != target) continue;
        string id=read(bands->column(1)->GetScalar(i))->ToString();
        if (!id.ends_with(".XSHE")) continue;
        auto& s=stocks[id];
        auto low=read(bands->column(2)->GetScalar(i)), high=read(bands->column(3)->GetScalar(i));
        if (low->is_valid && high->is_valid) {
            s.low=std::stod(low->ToString());
            s.high=std::stod(high->ToString());
            ++nband;
        }
    }
    struct First { string id; double ratio, drop; };
    std::vector<First> items;
    std::vector<double> ratios;
    int available=0;
    for (const auto& day:days) {
        const auto base=midnight(day);
        std::set<string> seen;
        for (int bucket=0; bucket<12; ++bucket) {
            auto t=table({"rq_code","timestamp","total_turnover","open","close","volume"});
            check(t->num_rows()%240==0,"incomplete grid");
            if (!t->num_rows()) continue;
            const auto column=[&](int i, arrow::Type::type type) {
                auto a=t->column(i)->chunk(0);
                check(a->type_id()==type,"unexpected column type");
                return a;
            };
            auto codes=std::static_pointer_cast<arrow::StringArray>(column(0,arrow::Type::STRING));
            auto time=std::static_pointer_cast<arrow::TimestampArray>(column(1,arrow::Type::TIMESTAMP));
            std::array<std::shared_ptr<arrow::DoubleArray>,4> x;
            for (int k=0;k<4;++k)
                x[k]=std::static_pointer_cast<arrow::DoubleArray>(column(k+2,arrow::Type::DOUBLE));
            for (int i=0;i<t->num_rows();i+=240) {
                string id=codes->GetString(i);
                check(id.size()==11 && id.ends_with(".XSHE") && seen.insert(id).second,"minute identity");
                check(time->Value(i)==base+571LL*60000000000LL, "first minute clock");
                auto& s=stocks[id];
                double turn=x[0]->Value(i);
                if (x[0]->IsNull(i) || !std::isfinite(turn) || turn<0) continue;
                if (day!=target) {
                    s.history+=turn;
                    ++s.count;
                    continue;
                }
                ++available;
                if (s.count<10 || s.history<=0) continue;
                const double ratio=turn/(s.history/s.count);
                ratios.push_back(ratio);
                const double op=x[1]->Value(i), last=x[2]->Value(i);
                if (x[1]->IsNull(i)||x[2]->IsNull(i)||x[3]->IsNull(i)||x[3]->Value(i)<=0||
                    !(op>0 && last>s.low && s.low>0)) continue;
                items.push_back({id.substr(0,6),ratio,1-last/op});
            }
        }
    }
    check(!ratios.empty(),"no usable history");
    std::sort(ratios.begin(),ratios.end());
    const double center=(ratios[(ratios.size()-1)/2]+ratios[ratios.size()/2])/2;
    check(center>0,"zero turnover benchmark");
    std::vector<std::pair<double,string>> ranked;
    for (auto& x:items)
        if (x.ratio/center>=2 && x.drop>=.01) ranked.emplace_back(-x.ratio/center*x.drop,x.id);
    std::sort(ranked.begin(),ranked.end());
    Selection result{{},"",available,nband,int(ratios.size())};
    string packed;
    for (auto& [score,id]:ranked) {
        if (result.codes.size()==50) break;
        result.codes.push_back(id);
        packed+=id+"\n";
    }
    result.hash=digest(packed);
    return result;
}

struct FirstMinute {
    string id;
    double turn{-1}, open{-1}, close{-1}, vol{-1};
};

using DailyBands = std::map<string, std::map<string, std::pair<double, double>>>;

inline DailyBands read_daily_bands(const std::vector<string>& months, const std::set<string>& target_days) {
    DailyBands out;
    for (const auto& month : months) {
        string tag;
        check(bool(std::cin >> tag) && tag == month, "band month order");
        auto bands = table({"date", "order_book_id", "limit_down", "limit_up"});
        for (int i = 0; i < bands->num_rows(); ++i) {
            string day = read(bands->column(0)->GetScalar(i))->ToString().substr(0, 10);
            if (!target_days.count(day)) continue;
            string id = read(bands->column(1)->GetScalar(i))->ToString();
            if (id.size() != 11 || !id.ends_with(".XSHE")) continue;
            auto low = read(bands->column(2)->GetScalar(i));
            auto high = read(bands->column(3)->GetScalar(i));
            if (low->is_valid && high->is_valid) {
                out[day][id.substr(0, 6)] = {std::stod(low->ToString()), std::stod(high->ToString())};
            }
        }
    }
    return out;
}

inline std::vector<FirstMinute> read_first_minute_day(const string& day) {
    string tag;
    check(bool(std::cin >> tag) && tag == day, "minute day order");
    const auto base = midnight(day);
    std::set<string> seen;
    std::vector<FirstMinute> rows;
    rows.reserve(3000);
    for (int bucket = 0; bucket < 12; ++bucket) {
        auto t = table({"rq_code", "timestamp", "total_turnover", "open", "close", "volume"});
        check(t->num_rows() % 240 == 0, "incomplete grid");
        if (!t->num_rows()) continue;
        const auto column = [&](int i, arrow::Type::type type) {
            auto a = t->column(i)->chunk(0);
            check(a->type_id() == type, "unexpected column type");
            return a;
        };
        auto codes = std::static_pointer_cast<arrow::StringArray>(column(0, arrow::Type::STRING));
        auto time = std::static_pointer_cast<arrow::TimestampArray>(column(1, arrow::Type::TIMESTAMP));
        std::array<std::shared_ptr<arrow::DoubleArray>, 4> x;
        for (int k = 0; k < 4; ++k)
            x[k] = std::static_pointer_cast<arrow::DoubleArray>(column(k + 2, arrow::Type::DOUBLE));
        for (int i = 0; i < t->num_rows(); i += 240) {
            string id = codes->GetString(i);
            check(id.size() == 11 && id.ends_with(".XSHE") && seen.insert(id).second, "minute identity");
            check(time->Value(i) == base + 571LL * 60000000000LL, "first minute clock");
            FirstMinute m;
            m.id = id.substr(0, 6);
            auto valid_num = [&](int k) -> double {
                if (x[k]->IsNull(i)) return -1.0;
                double v = x[k]->Value(i);
                return std::isfinite(v) ? v : -1.0;
            };
            double turn = valid_num(0);
            m.turn = turn >= 0 ? turn : -1.0;
            m.open = valid_num(1);
            m.close = valid_num(2);
            m.vol = valid_num(3);
            rows.push_back(std::move(m));
        }
    }
    return rows;
}

inline Selection select_from_cache(
    const string& target,
    const std::vector<string>& window,
    const std::map<string, std::vector<FirstMinute>>& cache,
    const std::map<string, std::pair<double, double>>& day_bands) {
    check(!window.empty() && window.back() == target && std::is_sorted(window.begin(), window.end()),
          "cached history order");
    struct Accum {
        double history{};
        int count{};
    };
    std::map<string, Accum> hist;
    for (size_t k = 0; k + 1 < window.size(); ++k) {
        const auto& rows = cache.at(window[k]);
        for (const auto& r : rows) {
            if (r.turn >= 0) {
                auto& a = hist[r.id];
                a.history += r.turn;
                ++a.count;
            }
        }
    }
    const auto& today = cache.at(target);
    struct First { string id; double ratio, drop; };
    std::vector<First> items;
    std::vector<double> ratios;
    int available = 0;
    for (const auto& r : today) {
        if (r.turn < 0) continue;
        ++available;
        auto it = hist.find(r.id);
        if (it == hist.end() || it->second.count < 10 || it->second.history <= 0) continue;
        const double ratio = r.turn / (it->second.history / it->second.count);
        ratios.push_back(ratio);
        auto bit = day_bands.find(r.id);
        if (bit == day_bands.end()) continue;
        const double low = bit->second.first;
        if (r.open <= 0 || r.close <= 0 || r.vol <= 0 || !(r.close > low && low > 0)) continue;
        items.push_back({r.id, ratio, 1.0 - r.close / r.open});
    }
    if (ratios.empty()) {
        check(window.size() - 1 < 10, "no usable history with >=10 prior days");
        return {{}, digest(""), available, int(day_bands.size()), 0};
    }
    std::sort(ratios.begin(), ratios.end());
    const double center = (ratios[(ratios.size() - 1) / 2] + ratios[ratios.size() / 2]) / 2.0;
    check(center > 0, "zero turnover benchmark");
    std::vector<std::pair<double, string>> ranked;
    for (const auto& x : items) {
        if (x.ratio / center >= 2.0 && x.drop >= 0.01)
            ranked.emplace_back(-x.ratio / center * x.drop, x.id);
    }
    std::sort(ranked.begin(), ranked.end());
    Selection result{{}, "", available, int(day_bands.size()), int(ratios.size())};
    string packed;
    for (const auto& [score, id] : ranked) {
        if (result.codes.size() == 50) break;
        result.codes.push_back(id);
        packed += id + "\n";
    }
    result.hash = digest(packed);
    return result;
}
}  // namespace opening
