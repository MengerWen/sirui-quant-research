#pragma once

#include "n2_features.hpp"

namespace stage1c::n2 {

constexpr auto raw_factor_collection =
    "outputs/sirui/published/szse-model328-factor-bank/szse-incremental-completion-20261101/result-collection-final.json";
constexpr auto raw_factor_sha = "3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6";
constexpr auto minute_root = "outputs/sirui/imported/wenjie/rqdata-1m/";
constexpr auto buy_union = "old__f54_algo_union_strength__side_buy__den_all_orders__win_0930_0935";
constexpr auto sell_union = "old__f54_algo_union_strength__side_sell__den_all_orders__win_0930_0935";
constexpr std::array<const char*, 6> retention_columns{
    "xday_retention_buy_1129", "xday_retention_buy_close", "xday_retention_buy_next_open",
    "xday_retention_sell_1129", "xday_retention_sell_close", "xday_retention_sell_next_open"};
constexpr std::size_t retention_window = 60;
constexpr std::size_t retention_minimum = 5;
constexpr double min_signed_move = 0.0002;

using SignedRecords = std::map<std::string, std::vector<Json>>;

inline SignedRecords signed_szse_minute_objects(const Reader& source, const std::string& last) {
    const std::array datasets{
        std::pair{"rq1m-full-20261031-r01", "213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed"},
        std::pair{"rq1m-szse-signal-20261029-r01", "8db32c822a5b34dc7155fce94ed8ebda40eee6298bc83fe6b2d48debf8134d6f"}};
    SignedRecords result;
    for (const auto& [dataset, hash] : datasets) {
        const std::string base = std::string(minute_root) + dataset + '/';
        const auto declaration = source.control(base + "manifest.json", hash);
        require(declaration.at("adjust_type") == "none", "Unexpected historical adjustment of minute bars");
        for (auto part : declaration.at("files")) {
            const auto path = part.at("path").get<std::string>();
            if (!(path.starts_with("stocks/XSHE/") ||
                 (std::string_view(dataset) == datasets[1].first && path.starts_with("stocks/")))) continue;
            const auto name = fs::path(path).filename().string();
            if (name.size() != 18 || !name.ends_with(".parquet")) continue;
            const auto date = name.substr(0, 10);
            require(date <= cutoff, "Source minute index includes out-of-scope business dates");
            if (date < start || date > last) continue;
            part["path"] = base + path;
            result[date].push_back(std::move(part));
        }
    }
    return result;
}

struct OpeningMarks {
    double open = missing, endpoint = missing, morning = missing, close = missing;
    std::array<bool, 4> observed{};
};

inline std::map<int, OpeningMarks> historical_marks(const Reader& reader, const std::vector<Json>& objects,
                                                    const std::string& date) {
    require(objects.size() == 1 || objects.size() == 12, "Signed minute shard count differs on " + date);
    std::map<int, OpeningMarks> marks;
    for (const auto& part : objects) {
        auto f = reader.parquet(part);
        const auto t = project(*f, {"rq_code", "date", "timestamp", "volume", "open", "close"});
        const auto& stamp = dynamic_cast<const arrow::TimestampArray&>(column(*t, "timestamp"));
        const auto& time = dynamic_cast<const arrow::TimestampType&>(*stamp.type());
        require(time.unit() == arrow::TimeUnit::NANO && time.timezone().empty(), "Unexpected RQ minute clock");
        const auto& day = column(*t, "date");
        const auto& code = column(*t, "rq_code");
        const auto& volume = column(*t, "volume");
        const auto& open = column(*t, "open");
        const auto& close = column(*t, "close");
        constexpr std::array seconds{9*3600+31*60, 9*3600+35*60, 11*3600+29*60, 15*3600};
        for (Row row = 0; row < t->num_rows(); ++row) {
            require(!stamp.IsNull(row), "Missing signed minute clock");
            const auto nanoseconds = stamp.Value(row);
            const auto sec = (nanoseconds / 1'000'000'000) % 86'400;
            const auto endpoint = std::find(seconds.begin(), seconds.end(), sec);
            if (endpoint == seconds.end()) continue;
            require(nanoseconds % 1'000'000'000 == 0 && date_at(day, row) == date,
                    "Signed historical minute is off its agreed day or endpoint");
            const auto name = string_at(code, row);
            require(name.ends_with(".XSHE"), "Unexpected stock market in the Shenzhen minute source");
            auto& prices = marks[stock_code(name)];
            const auto pos = endpoint - seconds.begin();
            require(!prices.observed[pos], "Duplicate signed historical minute");
            prices.observed[pos] = true;
            if (!(number(volume, row) > 0)) continue;
            const auto value = number(pos == 0 ? open : close, row);
            if (!(value > 0 && std::isfinite(value))) continue;
            switch (pos) {
                case 0: prices.open = value; break;
                case 1: prices.endpoint = value; break;
                case 2: prices.morning = value; break;
                case 3: prices.close = value; break;
            }
        }
    }
    return marks;
}

struct HistoricalRetention {
    int direction{};
    std::array<double,3> values{missing, missing, missing};
};

struct ImpactDay {
    std::vector<int> pool;
    std::map<int, HistoricalRetention> estimates;
};

inline std::map<std::string,std::string> day_banks(const Reader& source, const std::string& last) {
    const auto receipt = source.control(raw_factor_collection, raw_factor_sha);
    require(receipt.at("exchange") == "XSHE" && receipt.at("dates").size() == 683 &&
            receipt.at("dates").back() == cutoff && receipt.at("columns").size() == 344,
            "Unexpected signed raw algorithm-flow source");
    std::map<std::string,std::string> result;
    for (const auto& bank : receipt.at("banks")) {
        const std::string root = bank.at("root");
        require(root.starts_with("/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/"),
                "Unapproved raw factor bank");
        for (const auto& date : bank.at("dates"))
            if (date <= last) require(result.emplace(date, root).second, "Duplicate signed factor date");
    }
    return result;
}

inline ImpactDay generate_historical_inputs(const InputData& input, const std::string& bank,
    const std::string& day, const std::string* next, const StyleBook& daily, const std::vector<Json>& minutes) {
    const auto& binding = input.feature_days.at(day);
    const auto receipt = input.source.control(bank + "/day_receipts/" + day + "/model328/receipt.json",
                                               binding.at("receipt_sha256"));
    require(receipt.at("date") == day && receipt.at("status") == "accepted" && receipt.at("source") == "model328" &&
            receipt.at("run_identity_sha256") == binding.at("production_identity"), "Raw algorithm identity differs");
    auto panels = Json::array();
    for (const auto& record : receipt.at("artifacts"))
        if (record.at("role") == "panel") panels.push_back(record);
    require(panels.size() == 1, "Expected one signed raw factor panel");
    auto f = input.source.parquet(panels.front());
    const auto t = project(*f, {"date", "code", buy_union, sell_union});
    const auto& dates = column(*t, "date");
    const auto& stocks = column(*t, "code");
    const auto& buy = column(*t, buy_union);
    const auto& sell = column(*t, sell_union);
    const auto marks = historical_marks(input.source, minutes, day);
    ImpactDay result;
    for (Row row = 0; row < t->num_rows(); ++row) {
        require(date_at(dates, row) == day, "Raw factor panel has the wrong day");
        const int code = stock_code(string_at(stocks, row));
        result.pool.push_back(code);
        const auto found = marks.find(code);
        const auto b = number(buy, row), s = number(sell, row);
        if (found == marks.end() || !std::isfinite(b) || !std::isfinite(s) || b == s) continue;
        const auto& px = found->second;
        if (!(px.open > 0 && px.endpoint > 0)) continue;
        const auto move = px.endpoint / px.open - 1.;
        const int sign = b > s ? 1 : -1;
        if (sign * move < min_signed_move) continue;
        const auto ratio = [&](double end) {
            return end > 0 ? std::clamp((end / px.open - 1.) / move, -2., 3.) : missing;
        };
        double next_open = missing;
        if (next && px.close > 0) {
            const auto* earlier = daily.bar(day, code);
            const auto* later = daily.bar(*next, code);
            if (earlier && later && earlier->price > 0 && later->open > 0 && later->reference > 0 &&
                std::abs(earlier->price / px.close - 1.) <= 0.0002)
                next_open = later->open * earlier->price / later->reference;
        }
        require(result.estimates.emplace(code, HistoricalRetention{sign,
            {ratio(px.morning), ratio(px.close), ratio(next_open)}}).second, "Duplicate history stock");
    }
    require(std::is_sorted(result.pool.begin(), result.pool.end()) &&
            std::adjacent_find(result.pool.begin(), result.pool.end()) == result.pool.end(), "Raw stock pool differs");
    return result;
}

inline std::array<double,6> strictly_prior_retention(const std::vector<ImpactDay>& data, std::size_t today, int code) {
    std::array<std::vector<double>, 6> history;
    const auto first = today > retention_window ? today-retention_window : 0;
    for (std::size_t t = first; t < today; ++t) {
        const auto it = data[t].estimates.find(code);
        if (it == data[t].estimates.end()) continue;
        const auto& row = it->second;
        const int side = row.direction > 0 ? 0 : 3;
        for (std::size_t horizon = 0; horizon < row.values.size(); ++horizon) {
            if (horizon == 2 && t + 1 >= today) continue;
            const auto value = row.values[horizon];
            if (std::isfinite(value)) history[side + horizon].push_back(value);
        }
    }
    std::array<double,6> result;
    for (std::size_t i = 0; i < result.size(); ++i)
        result[i] = history[i].size() >= retention_minimum ? median(std::move(history[i])) : missing;
    return result;
}

inline void self_test_retention() {
    std::vector<ImpactDay> examples(8);
    for (std::size_t i = 0; i < examples.size(); ++i)
        examples[i].estimates.emplace(7, HistoricalRetention{1, {double(i), double(i), double(i)}});
    const auto result = strictly_prior_retention(examples, 5, 7);
    require(result[0] == 2. && result[1] == 2. && !std::isfinite(result[2]) &&
            !std::isfinite(result[3]), "Lagged retention synthetic fixture failed");
    require(strictly_prior_retention(examples, 6, 7)[2] == 2., "Next-opening retention matured on wrong day");
    examples[5].estimates.at(7).values.fill(1e6);
    examples[6].estimates.at(7).values.fill(-1e6);
    const auto altered = strictly_prior_retention(examples, 5, 7);
    require(altered[0] == result[0] && altered[1] == result[1] && !std::isfinite(altered[2]), "Future perturbation leaked");
}

inline void produce_retention(const InputData& input, const fs::path& target, const std::string& last, int workers) {
    require(last == "2024-07-31" || last == dev_end || last == cutoff, "Unexpected retention production boundary");
    self_test_retention();
    const auto banks = day_banks(input.source, last);
    const auto minutes = signed_szse_minute_objects(input.source, last);
    std::vector<std::string> dates;
    for (const auto& date : input.calendar) if (date <= last) dates.push_back(date);
    require(banks.size() == dates.size() && minutes.size() == dates.size(), "Retention source calendars differ");
    StyleBook daily(input.source, dates, IndustryCutoff::PreviousSession);
    std::vector<ImpactDay> observations(dates.size());
    t2::parallel_work(dates.size(), workers, [&](std::size_t i) {
        const auto& date = dates[i];
        const auto* next = i + 1 < dates.size() ? &dates[i+1] : nullptr;
        observations[i] = generate_historical_inputs(input, banks.at(date), date, next, daily, minutes.at(date));
        if ((i+1) % 25 == 0 || i+1 == dates.size())
            std::osyncstream(std::cout) << Json({{"stage", "historical_retention_inputs"},
                {"slot", i + 1}, {"calendar_days", dates.size()}, {"day", date}}).dump() << '\n';
    });
    std::vector<std::vector<std::array<double,6>>> panel(dates.size());
    t2::parallel_work(dates.size(), workers, [&](std::size_t i) {
        for (const auto code : observations[i].pool) panel[i].push_back(strictly_prior_retention(observations, i, code));
    });
    std::array<std::uint64_t,6> counts{};
    fs::create_directories(target);
    Json objects = Json::array();
    for (std::size_t begin = 0; begin < dates.size();) {
        const auto year = dates[begin].substr(0, 4);
        std::size_t end = begin + 1;
        while (end < dates.size() && dates[end].starts_with(year)) ++end;
        arrow::StringBuilder days, stocks;
        std::array<arrow::DoubleBuilder,6> values;
        for (std::size_t t = begin; t < end; ++t) {
            for (std::size_t i = 0; i < panel[t].size(); ++i) {
                check(days.Append(dates[t]));
                check(stocks.Append(stock_name(observations[t].pool[i])));
                for (std::size_t col = 0; col < values.size(); ++col) {
                    const double value = panel[t][i][col];
                    if (std::isfinite(value)) { check(values[col].Append(value)); ++counts[col]; }
                    else check(values[col].AppendNull());
                }
            }
        }
        std::vector fields{arrow::field("date", arrow::utf8()), arrow::field("code", arrow::utf8())};
        std::vector arrays{finish(days), finish(stocks)};
        for (std::size_t col = 0; col < values.size(); ++col) {
            fields.push_back(arrow::field(retention_columns[col], arrow::float64()));
            arrays.push_back(finish(values[col]));
        }
        const auto path = target / ("szse-" + year + ".parquet");
        publish_table(path, *arrow::Table::Make(arrow::schema(fields), arrays));
        auto rec = t2::file_identity(path);
        auto check_file = Reader::parquet(path, rec);
        require(check_file->parquet_reader()->metadata()->num_rows() == arrays[0]->length(), "Retention readback differs");
        rec.update({{"path", path.string()}, {"min_date", dates[begin]}, {"max_date", dates[end-1]},
                    {"rows", arrays[0]->length()}});
        objects.push_back(rec);
        begin = end;
    }
    write_json(target / "retention-receipt.json", {{"schema", "xday-retention-002-v1"}, {"scope", "stock"},
        {"family", "FAM-XDAY-RETENTION-002"}, {"features", retention_columns}, {"first", dates.front()}, {"last", last},
        {"source_of_direction", "signed unstandardized f54 buy minus sell"}, {"historical_window", retention_window},
        {"min_direction_horizon_observations", retention_minimum}, {"minimum_aligned_opening_move_bp", 2},
        {"retention_ratio_clip", {-2,3}}, {"nonmissing_counts", counts}, {"time_order_synthetic_fixture", "passed"},
        {"factor_collection_sha256", raw_factor_sha}, {"direct_doris_calls", 0}, {"objects", objects}});
}

}  // namespace stage1c::n2
