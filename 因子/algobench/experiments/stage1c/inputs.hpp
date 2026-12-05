#pragma once

#include "io.hpp"
#include <atomic>
#include <future>
#include <syncstream>

namespace stage1c {

inline double mean(const std::vector<double>& values) {
    if (values.empty()) return missing;
    return std::accumulate(values.begin(), values.end(), 0.) / values.size();
}
inline double sample_sd(const std::vector<double>& values) {
    if (values.size() < 2) return missing;
    const auto avg = mean(values);
    double ss = 0;
    for (auto v : values) ss += (v - avg) * (v - avg);
    return std::sqrt(ss / (values.size() - 1));
}
inline double median(std::vector<double> values) {
    if (values.empty()) return missing;
    const auto mid = values.begin() + values.size() / 2;
    std::nth_element(values.begin(), mid, values.end());
    if (values.size() % 2 == 1) return *mid;
    return (*mid + *std::max_element(values.begin(), mid)) / 2;
}

// Industry fixed effects via within-industry demeaning, then QR of the
// continuous controls. The fitted projection is local to the current date.
inline std::vector<double> orthogonalize(const Day& day, const std::vector<double>& y, int controls) {
    const auto n = y.size();
    require(n == day.stocks.size(), "Residual input is not stock aligned");
    struct Moments { double count = 0; std::array<double, 5> sum{}; };
    std::map<int, Moments> stats;
    std::vector<std::size_t> valid;
    for (std::size_t i = 0; i < n; ++i) {
        const auto& style = day.stocks[i].style;
        if (style.industry < 0 || !std::isfinite(y[i]) ||
            !std::all_of(style.x.begin(), style.x.begin() + controls,
                         [](double v) { return std::isfinite(v); }))
            continue;
        valid.push_back(i);
        auto& group = stats[style.industry];
        ++group.count;
        for (int c = 0; c < controls; ++c) group.sum[c] += style.x[c];
        group.sum[4] += y[i];
    }
    std::vector<double> output(n, missing);
    if (valid.size() < 3) return output;
    std::array<std::vector<double>, 4> q;
    std::vector<double> centered;
    for (const auto i : valid) {
        const auto& style = day.stocks[i].style;
        const auto& group = stats.at(style.industry);
        for (int c = 0; c < controls; ++c)
            q[c].push_back(style.x[c] - group.sum[c] / group.count);
        centered.push_back(y[i] - group.sum[4] / group.count);
    }
    auto dot = [](const std::vector<double>& a, const std::vector<double>& b) {
        return std::inner_product(a.begin(), a.end(), b.begin(), 0.);
    };
    for (int c = 0; c < controls; ++c) {
        const double original = dot(q[c], q[c]);
        for (int prev = 0; prev < c; ++prev) {
            const auto proj = dot(q[c], q[prev]);
            for (std::size_t i = 0; i < valid.size(); ++i) q[c][i] -= proj * q[prev][i];
        }
        const auto norm = std::sqrt(dot(q[c], q[c]));
        if (norm <= 1e-10 * std::max(1., std::sqrt(original))) {
            std::fill(q[c].begin(), q[c].end(), 0.);
            continue;
        }
        for (auto& v : q[c]) v /= norm;
        const auto proj = dot(centered, q[c]);
        for (std::size_t i = 0; i < valid.size(); ++i) centered[i] -= proj * q[c][i];
    }
    for (std::size_t i = 0; i < valid.size(); ++i) output[valid[i]] = centered[i];
    return output;
}

struct DailyBar {
    double price = missing;
    double shares = missing;
    double amount = missing;
    double ret = missing;
    double open = missing;
    double reference = missing;
};

enum class IndustryCutoff { CalendarLag, PreviousSession };

class StyleBook {
public:
    StyleBook(const Reader& input, const std::vector<std::string>& requested,
              IndustryCutoff cutoff = IndustryCutoff::CalendarLag) {
        const auto l1 = input.control(std::string(l1_root) + "manifest.json",
            "ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a");
        const auto classifications = input.control(std::string(industry_root) + "manifest.json",
            "1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db");
        auto last = requested.back();
        for (const auto& day : l1.at("days")) {
            auto d = day.get<std::string>();
            if (d <= last) {
                index_.emplace(d, days_.size());
                days_.push_back(d);
            }
        }
        require(std::is_sorted(days_.begin(), days_.end()), "L1 calendar order differs");
        std::vector<double> market_sum(days_.size(), 0.);
        std::vector<int> market_size(days_.size(), 0);
        for (const auto& record : l1.at("files")) {
            if (record.at("month").get<std::string>() > last.substr(0, 7)) continue;
            auto file = input.parquet(record);
            auto table = project(*file, {"date","code","market","open","close","prev_close","volume",
                                         "total_turnover","circulation_a"});
            const auto& dates = column(*table, "date");
            const auto& codes = column(*table, "code");
            const auto& sides = column(*table, "market");
            const auto& close = column(*table, "close");
            const auto& open = column(*table, "open");
            const auto& previous = column(*table, "prev_close");
            const auto& volume = column(*table, "volume");
            const auto& amount = column(*table, "total_turnover");
            const auto& shares = column(*table, "circulation_a");
            for (Row i = 0; i < table->num_rows(); ++i) {
                if (string_at(sides, i) != "szse") continue;
                auto d = date_at(dates, i);
                if (d > last) continue;
                const auto time = index_.at(d);
                const auto code = stock_code(string_at(codes, i));
                auto& series = bars_[code];
                if (series.empty()) series.resize(days_.size());
                const double px = number(close, i), prior = number(previous, i), vol = number(volume, i);
                const double v = number(amount, i);
                const double r = px > 0 && prior > 0 && vol > 0 ? px / prior - 1 : missing;
                series[time] = {px, number(shares, i), v >= 0 ? v : missing, r,
                                vol > 0 ? number(open, i) : missing, prior};
                if (std::isfinite(r)) {
                    market_sum[time] += r;
                    ++market_size[time];
                }
            }
        }
        for (std::size_t i = 0; i < days_.size(); ++i)
            market_.push_back(market_size[i] ? market_sum[i] / market_size[i] : missing);
        std::map<std::string, Json> snapshots;
        for (auto record : classifications.at("files")) {
            if (record.at("kind") == "industry" && record.at("snapshot_date") < last) {
                auto d = record.at("snapshot_date").get<std::string>();
                record["path"] = std::string(industry_root) + record.at("path").get<std::string>();
                snapshots.emplace(d, std::move(record));
            }
        }
        for (const auto& d : requested) {
            const auto previous = index_.at(d);
            require(previous > 0, "No previous signed trading day on " + d);
            auto stamp = cutoff == IndustryCutoff::PreviousSession
                ? snapshots.upper_bound(days_[previous - 1]) : snapshots.lower_bound(calendar_previous(d));
            require(stamp != snapshots.begin(), "Missing predecision industry snapshot on " + d);
            --stamp;
            stamp_for_[d] = stamp->first;
            if (industries_.contains(stamp->first)) continue;
            auto file = input.parquet(stamp->second);
            const auto table = project(*file, {"code", "industry", "mode"});
            const auto& code = column(*table, "code");
            const auto& value = column(*table, "industry");
            const auto& type = column(*table, "mode");
            auto& mapping = industries_[stamp->first];
            for (Row i = 0; i < table->num_rows(); ++i) {
                auto text = string_at(code, i);
                auto industry = string_at(value, i);
                const bool all_digits = !text.empty() && text.size() <= 6 &&
                    std::all_of(text.begin(), text.end(), [](char c) { return c >= '0' && c <= '9'; });
                if ((!all_digits && !text.ends_with(".XSHE")) || industry.empty() ||
                    string_at(type, i) != "historical")
                    continue;
                std::uint32_t hash = 2166136261;
                for (unsigned char ch : industry) hash = (hash ^ ch) * 16777619;
                const int id = hash & 0x7fffffff;
                require(names_.try_emplace(id, industry).first->second == industry, "Industry ID collision");
                require(mapping.emplace(stock_code(text), id).second, "Duplicate industry security");
            }
            require(!mapping.empty(), "Signed snapshot has no historical stock classifications");
        }
    }

    Style at(const std::string& date, int code) const {
        Style result;
        const auto& map = industries_.at(stamp_for_.at(date));
        if (auto it = map.find(code); it != map.end()) result.industry = it->second;
        const auto series = bars_.find(code);
        if (series == bars_.end()) return result;
        const auto t = index_.at(date);
        const auto& rows = series->second;
        const auto& prev = rows[t - 1];
        if (prev.price > 0 && prev.shares > 0) result.x[0] = std::log(prev.price * prev.shares);
        std::vector<double> amounts, returns;
        for (std::size_t i = t > 20 ? t - 20 : 0; i < t; ++i) {
            if (std::isfinite(rows[i].amount)) amounts.push_back(rows[i].amount);
            if (std::isfinite(rows[i].ret)) returns.push_back(rows[i].ret);
        }
        if (amounts.size() == 20) {
            const auto mid = median(amounts);
            if (mid > 0) result.x[1] = std::log(mid);
        }
        if (returns.size() >= 15) result.x[2] = sample_sd(returns);
        std::vector<double> x, y;
        for (std::size_t i = t > 60 ? t - 60 : 0; i < t; ++i) {
            if (!std::isfinite(rows[i].ret) || !std::isfinite(market_[i])) continue;
            x.push_back(market_[i]);
            y.push_back(rows[i].ret);
        }
        if (x.size() >= 40) {
            const double mx = mean(x), my = mean(y);
            double sum = 0, var = 0;
            for (std::size_t i = 0; i < x.size(); ++i) {
                sum += (x[i] - mx) * (y[i] - my);
                var += (x[i] - mx) * (x[i] - mx);
            }
            if (var > 0) result.x[3] = sum / var;
        }
        for (const auto& [position, width] : {std::pair{0, 5U}, std::pair{1, 20U}}) {
            if (t < width) continue;
            double value = 0.;
            for (auto i = t - width; i < t; ++i) value += std::log1p(rows[i].ret);
            result.momentum[position] = value;
        }
        return result;
    }

    const std::map<int, std::string>& names() const { return names_; }
    const std::map<std::string, std::string>& industry_snapshot_dates() const { return stamp_for_; }
    const DailyBar* bar(const std::string& date, int code) const {
        const auto series = bars_.find(code);
        return series == bars_.end() ? nullptr : &series->second.at(index_.at(date));
    }

private:
    static std::string calendar_previous(const std::string& day) {
        using namespace std::chrono;
        const year_month_day d{year{std::stoi(day.substr(0, 4))},
                               month{static_cast<unsigned>(std::stoi(day.substr(5, 2)))},
                               std::chrono::day{static_cast<unsigned>(std::stoi(day.substr(8, 2)))}};
        const year_month_day p{sys_days{d} - std::chrono::days{1}};
        auto two = [](unsigned i) { return std::to_string(100 + i).substr(1); };
        return std::to_string(int(p.year())) + "-" + two(unsigned(p.month())) + "-" + two(unsigned(p.day()));
    }
    std::vector<std::string> days_;
    std::map<std::string, std::size_t> index_;
    std::unordered_map<int, std::vector<DailyBar>> bars_;
    std::vector<double> market_;
    std::map<std::string, std::string> stamp_for_;
    std::map<std::string, std::unordered_map<int, int>> industries_;
    std::map<int, std::string> names_;
};

inline std::uint64_t stock_day_key(const std::string& day, int stock) {
    const auto time = std::stoul(day.substr(0,4)) * 10'000 + std::stoul(day.substr(5,2)) * 100
                    + std::stoul(day.substr(8,2));
    return time * 1'000'000ULL + stock;
}

struct ExtraColumn {
    std::string name;
    std::string group;
    std::unordered_map<std::uint64_t, float> values;
};
inline std::vector<ExtraColumn> read_extras(const Reader& input, const fs::path& work, const Json& cfg,
                                           const std::string& first, const std::string& last,
                                           const std::set<std::string>& groups) {
    std::vector<ExtraColumn> extras;
    struct Shard {
        Json record;
        bool relay;
        std::vector<std::pair<std::size_t, std::string>> columns;
    };
    std::map<std::string, Shard> shards;
    for (const auto& candidate : cfg.at("candidate_stock_continuous_representatives")) {
        const auto& group = candidate.at("group").get_ref<const std::string&>();
        if (!groups.contains(group)) continue;
        const auto ix = extras.size();
        extras.push_back({candidate.at("variant_id"), group, {}});
        const auto& binding = candidate.at("source");
        auto objects = binding.at("objects");
        if (objects.empty()) {
            const auto& record = binding.at("manifest");
            const auto manifest = input.control(record.at("path"), record.at("sha256"));
            for (const auto& part : manifest.at("files"))
                if (fs::path(part.at("path").get<std::string>()).filename().string().starts_with("szse-"))
                    objects.push_back(part);
        }
        require(!objects.empty(), "No accepted data shards for " + extras.back().name);
        for (const auto& object : objects) {
            const auto path = signed_path(object);
            const auto file = fs::path(path).filename().string();
            // The source catalog includes separate annual shards.
            require(file.starts_with("szse-202") && file.ends_with(".parquet") && file.size() == 17,
                    "Unexpected candidate file name " + file);
            const auto yr = file.substr(5, 4);
            if (yr < first.substr(0, 4) || yr > last.substr(0, 4)) continue;
            auto& shard = shards.try_emplace(path, Shard{object, binding.at("owner") == "wenjie", {}}).first->second;
            shard.columns.emplace_back(ix, candidate.at("column").get<std::string>());
        }
    }
    for (const auto& [path, shard] : shards) {
        auto file = shard.relay
            ? Reader::parquet(work / "in" / (shard.record.at("sha256").get<std::string>() + ".parquet"), shard.record)
            : input.parquet(shard.record);
        std::vector<std::string> columns{"date", "code"};
        for (const auto& [i, name] : shard.columns) columns.push_back(name);
        auto table = project(*file, columns);
        const auto& dates = column(*table, "date");
        const auto& codes = column(*table, "code");
        std::vector<std::uint64_t> keys(table->num_rows());
        for (Row row = 0; row < table->num_rows(); ++row) {
            auto day = date_at(dates, row);
            if (day >= first && day <= last)
                keys[row] = stock_day_key(day, stock_code(string_at(codes, row)));
        }
        for (const auto& [i, name] : shard.columns) {
            const auto& values = column(*table, name);
            for (Row row = 0; row < table->num_rows(); ++row) {
                if (!keys[row]) continue;
                double v = number(values, row);
                require(!std::isinf(v), "Infinite candidate value " + name);
                if (std::isfinite(v))
                    require(extras[i].values.emplace(keys[row], v).second, "Repeated candidate stock-day");
            }
        }
        std::cout << Json({{"stage","candidate_shard"},{"key",path},{"columns",shard.columns.size()}}).dump() << std::endl;
    }
    if (groups.contains("day_style")) {
        extras.push_back({"prior_momentum_5", "day_style", {}});
        extras.push_back({"prior_momentum_20", "day_style", {}});
    }
    return extras;
}

using Membership = std::map<std::string, std::map<std::string, std::unordered_set<int>>>;
inline Membership index_membership(const Json& data) {
    Membership result;
    for (const auto* pool : {"csi1000", "csi2000"}) {
        for (const auto& [date, codes] : data.at("effective_sets").at(pool).items()) {
            require(date >= oof_start && date <= cutoff, "Index membership date outside evaluation");
            for (const auto& value : codes) {
                const auto text = value.get<std::string>();
                if (text.ends_with(".XSHE"))
                    require(result[pool][date].emplace(stock_code(text)).second, "Duplicate index roster code");
            }
        }
    }
    return result;
}
inline const std::unordered_set<int>& members(const Membership& roster, const std::string& pool,
                                               const std::string& day) {
    static const std::unordered_set<int> empty;
    if (roster.empty()) return empty;
    const auto& map = roster.at(pool);
    auto it = map.upper_bound(day);
    return it == map.begin() ? empty : std::prev(it)->second;
}

class InputData {
public:
    bool read_halted = false;
    explicit InputData(const fs::path& work, bool index_pools = true,
                       const fs::path& input_contract = "in/input-contract.json")
        : work_(work), spec(local_json(work / input_contract)),
          membership(index_pools ? index_membership(local_json(work / "in/membership.json")) : Membership{}),
          initial(source.control(std::string(model_root) + "inputs.json",
              "58d62d684e50c19cef59b1a6bb043905b081196842b56f075fefdcc1ca0a0b2c")),
          labels(source.control(std::string(label_root) + "collection.json",
              "75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5")),
          features(source.control(labels.at("feature_source").at("path"),
                                  labels.at("feature_source").at("sha256"))),
          calendar(labels.at("dates").get<std::vector<std::string>>()),
          base_cols(features.at("columns").get<std::vector<std::string>>()),
          label_days(daily_records(labels.at("days"))),
          feature_days(daily_records(features.at("days"))) {
        require(initial.at("columns") == features.at("columns") && base_cols.size() == 344 &&
            labels.at("complete")==true && labels.at("dates")==features.at("dates") &&
            calendar.size()==683 && calendar.front()==start && calendar.back()==cutoff &&
            std::is_sorted(calendar.begin(), calendar.end()), "Signed 344 or label calendar differs");
    }

    std::vector<Day> load(const std::string& first, const std::string& last,
                          const std::set<std::string>& groups, bool make_residuals, int workers,
                          bool read_base = true, IndustryCutoff industry_cutoff = IndustryCutoff::CalendarLag) {
        require(first >= start && last <= dev_end && first <= last, "W7 requested calendar outside Development");
        require(!make_residuals || last <= dev_end, "Attempted to use evaluation returns to make training labels");
        std::vector<std::string> dates;
        std::copy_if(calendar.begin(), calendar.end(), std::back_inserter(dates),
                     [&](const auto& day) { return day >= first && day <= last; });
        return load_selected(dates, groups, make_residuals, workers, read_base, industry_cutoff);
    }

    std::vector<Day> load_selected(const std::vector<std::string>& dates,
                          const std::set<std::string>& groups, bool make_residuals, int workers,
                          bool read_base = true, IndustryCutoff industry_cutoff = IndustryCutoff::CalendarLag) {
        require(!dates.empty() && std::ranges::is_sorted(dates) &&
            std::adjacent_find(dates.begin(), dates.end()) == dates.end() &&
            std::includes(calendar.begin(), calendar.end(), dates.begin(), dates.end()),
            "Requested dates must be unique and part of the signed calendar");
        const auto& first = dates.front();
        const auto& last = dates.back();
        require(last <= dev_end, "W7 selected dates outside Development");
        require(!make_residuals || last <= dev_end, "Attempted to use evaluation returns to make training labels");
        StyleBook controls(source, dates, industry_cutoff);
        industry_names = controls.names();
        industry_dates = controls.industry_snapshot_dates();
        auto extras = read_extras(source, work_, spec, first, last, groups);
        extra_names.clear();
        extra_groups.clear();
        for (const auto& extra : extras) {
            extra_names.push_back(extra.name);
            extra_groups.push_back(extra.group);
        }
        std::vector<Day> data(dates.size());
        std::atomic_size_t next{};
        std::vector<std::future<void>> pool;
        for (int i = 0; i < workers; ++i)
            pool.emplace_back(std::async(std::launch::async, [&] {
                while (true) {
                    auto j = next.fetch_add(1);
                    if (j >= dates.size()) return;
                    data[j] = load_day(dates[j], controls, extras, make_residuals, read_base);
                    if ((j + 1) % 50 == 0 || j+1 == dates.size())
                        std::osyncstream(std::cout) << Json({{"stage","day_loaded"},{"slot",j+1},
                            {"total",dates.size()},{"date",dates[j]}}).dump() << std::endl;
                }
            }));
        for (auto& f : pool) f.get();
        return data;
    }

    const fs::path work_;
    const Json spec;
    const Membership membership;
    const Reader source;
    const Json initial, labels, features;
    const std::vector<std::string> calendar, base_cols;
    const std::map<std::string, Json> label_days, feature_days;
    std::map<int, std::string> industry_names;
    std::map<std::string, std::string> industry_dates;
    std::vector<std::string> extra_names, extra_groups;

private:
    Day load_day(const std::string& date, const StyleBook& controls,
                 const std::vector<ExtraColumn>& extras, bool make_residuals, bool read_base) const {
        Day day{date, {}, {}, {}};
        auto file = source.parquet(read_base ? feature_days.at(date).at("artifacts").at("features")
                                             : label_days.at(date).at("artifacts").at("morning"));
        auto projected = read_base ? base_cols : std::vector<std::string>{};
        projected.push_back("date");
        projected.push_back("code");
        auto feature = project(*file, projected);
        auto count = feature->num_rows();
        const auto& key = column(*feature, "code");
        const auto& dates = column(*feature, "date");
        std::unordered_map<int, Row> rows;
        const auto& c1000 = members(membership, "csi1000", date);
        const auto& c2000 = members(membership, "csi2000", date);
        for (Row row = 0; row < count; ++row) {
            const auto code = stock_code(string_at(key, row));
            require(date_at(dates, row) == date && rows.emplace(code, row).second, "Feature stock-date mismatch");
            day.stocks.push_back({code, controls.at(date, code), {},
                                  1 | (2 * c1000.contains(code)) | (4 * c2000.contains(code))});
        }
        for (int h = 0; h < 2; ++h) {
            auto in = source.parquet(label_days.at(date).at("artifacts").at(horizons[h]));
            std::vector<std::string> fields{"date","code","raw_return","mid_return","label_valid",
                                      "selection_eligible","no_long","entry_ask","exit_bid"};
            if (read_halted) fields.push_back("halted");
            auto label = project(*in, fields);
            require(label->num_rows() == count, "Feature and label row counts differ");
            const auto& codes = column(*label, "code");
            const auto& a = column(*label, "raw_return");
            const auto& mid = column(*label, "mid_return");
            const auto& ldate = column(*label, "date");
            const auto& eligible = column(*label, "selection_eligible");
            const auto& valid = column(*label, "label_valid");
            const auto& blocked = column(*label, "no_long");
            const auto& buy = column(*label, "entry_ask");
            const auto& sell = column(*label, "exit_bid");
            std::set<int> seen;
            for (Row row = 0; row < count; ++row) {
                const auto code = stock_code(string_at(codes, row));
                require(seen.insert(code).second && date_at(ldate, row) == date, "Label stock-date mismatch");
                auto& target = day.stocks.at(rows.at(code)).labels[h];
                if (read_halted) {
                    auto& stock = day.stocks.at(rows.at(code));
                    const auto& halted_column=column(*label,"halted");
                    const bool known=!halted_column.IsNull(row);
                    const bool halted=known && flag(halted_column,row);
                    require(h==0 || (stock.halted==halted&&stock.halt_known==known),"Halted differs across horizons");
                    stock.halted = halted;
                    stock.halt_known = known;
                }
                auto raw = number(a, row);
                require(flag(valid,row) == std::isfinite(raw), "Inconsistent signed label validity");
                if (std::isfinite(raw))
                    require(std::abs(number(sell,row) / number(buy,row) - 1 - raw) < 2e-7,
                            "Signed opposite quote disagrees with label");
                target = {raw, number(mid,row), flag(eligible,row), flag(blocked,row)};
            }
        }
        std::vector<double> active_amounts;
        for (const auto& stock : day.stocks)
            if ((stock.labels[0].eligible || stock.labels[1].eligible) && std::isfinite(stock.style.x[1]))
                active_amounts.push_back(stock.style.x[1]);
        require(!active_amounts.empty(), "No valid trailing liquidity on " + date);
        const auto rank = active_amounts.size() - (active_amounts.size() + 2) / 3;
        std::nth_element(active_amounts.begin(), active_amounts.begin() + rank, active_amounts.end());
        const auto min_amount = active_amounts[rank];
        for (auto& stock : day.stocks) {
            stock.style.high = stock.style.x[1] >= min_amount;
            if (stock.style.high) stock.pools |= 8;
        }
        if (!read_base) return day;

        const auto width = base_cols.size() + extras.size();
        day.x.resize(count * width);
        for (std::size_t c = 0; c < base_cols.size(); ++c) {
            const auto& values = column(*feature, base_cols[c]);
            for (Row i = 0; i < count; ++i) {
                auto v = number(values, i);
                require(!std::isinf(v), "Base matrix has an infinite factor value");
                day.x[i*width+c] = static_cast<float>(v);
            }
        }
        for (std::size_t c = 0; c < extras.size(); ++c) {
            const auto& extra = extras[c];
            std::vector<double> values(count, missing);
            for (Row i = 0; i < count; ++i) {
                const auto& stock = day.stocks[i];
                if (extra.group == "day_style") {
                    values[i] = stock.style.momentum[extra.name == "prior_momentum_5" ? 0 : 1];
                } else if (auto it = extra.values.find(stock_day_key(date, stock.code)); it != extra.values.end()) {
                    values[i] = it->second;
                }
            }
            auto residual = orthogonalize(day, values, 4);
            std::vector<double> finite;
            for (auto v : residual) if (std::isfinite(v)) finite.push_back(v);
            const auto med = median(finite);
            for (auto& v : finite) v = std::abs(v - med);
            const auto scale = median(finite) * 1.4826;
            for (Row i = 0; i < count; ++i)
                day.x[i*width+base_cols.size()+c] = scale > 0
                    ? static_cast<float>(std::clamp((residual[i]-med) / scale, -6., 6.))
                    : std::isfinite(residual[i]) ? 0.F : static_cast<float>(missing);
        }
        if (make_residuals) {
            for (int h = 0; h < 2; ++h) {
                std::vector<double> raw;
                for (const auto& stock : day.stocks) {
                    const auto& l = stock.labels[h];
                    raw.push_back(l.eligible && !l.no_long ? l.raw * 10'000. : missing);
                }
                day.residual[h] = orthogonalize(day, raw, 4);
            }
        }
        return day;
    }
};

}  // namespace stage1c
