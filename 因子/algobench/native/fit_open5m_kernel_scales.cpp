#include "../../../third_party/nlohmann-json/json.hpp"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <iostream>
#include <limits>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

using Json = nlohmann::json;
#ifdef FIT_WITH_PARQUET
#include "kernel_fit_parquet.hpp"
#endif
#define FIT_STRINGIFY_(value) #value
#define FIT_STRINGIFY(value) FIT_STRINGIFY_(value)

namespace {
struct Totals {
    std::array<std::int64_t,3> observations{};
    std::size_t stocks = 0;
    std::vector<double> daily;
};
struct Day {
    std::set<std::string> stocks;
    std::vector<std::vector<double>> medians;
};

double median(std::vector<double>& values) {
    const auto mid = values.begin() + values.size()/2;
    std::nth_element(values.begin(),mid,values.end());
    if (values.size()%2) return *mid;
    return (*std::max_element(values.begin(),mid) + *mid) / 2.;
}

void accumulate(std::int64_t& total, const Json& item) {
    if (!item.is_number_integer() || (item.is_number_unsigned() &&
        item.get<std::uint64_t>() > static_cast<std::uint64_t>(INT64_MAX)))
        throw std::invalid_argument("stock-day count must fit int64");
    auto value = item.get<std::int64_t>();
    if ((value > 0 && total > INT64_MAX-value) || (value < 0 && total < INT64_MIN-value))
        throw std::overflow_error("stock-day count sum exceeds int64");
    total += value;
}

template <typename Feed>
Json fit(const Json& header, Feed feed) {
    auto dates = header.at("dates").get<std::vector<std::string>>();
    const auto& contract = header.at("scale_contract");
    if (dates.empty() || !std::is_sorted(dates.begin(),dates.end()) ||
        std::adjacent_find(dates.begin(),dates.end()) != dates.end())
        throw std::invalid_argument("expected_dates must be non-empty, sorted, and unique");
    if (!contract.is_object() || contract.empty()) throw std::invalid_argument("empty scale contract");
    std::vector<std::string> names;
    for (auto it=contract.begin(); it!=contract.end(); ++it) {
        if (!it->is_array() || it->size()!=2 || !it->at(0).is_string() || !it->at(1).is_string())
            throw std::invalid_argument("invalid scale source or lane");
        names.push_back(it.key());
    }
    std::vector<Totals> totals(names.size());
    std::vector<Day> days(dates.size());
    for (auto& day : days) day.medians.resize(names.size());
    std::size_t stocks = 0;
    auto accept = [&](const Json& row) {
        if (!row.is_array() || row.size()!=2+names.size())
            throw std::invalid_argument("incomplete stock-day summary");
        const auto& date = row.at(0).get_ref<const std::string&>();
        auto found = std::lower_bound(dates.begin(),dates.end(),date);
        if (found==dates.end() || *found!=date)
            throw std::invalid_argument("stock-day summary dates do not match expected_dates");
        auto& day = days[static_cast<std::size_t>(found-dates.begin())];
        if (!day.stocks.insert(row.at(1).get<std::string>()).second)
            throw std::invalid_argument("stock-day summaries contain duplicate identities");
        ++stocks;
        for (std::size_t i=0;i<names.size();++i) {
            const auto& item=row.at(2+i);
            if (!item.is_array() || item.size()!=4) throw std::invalid_argument("invalid scale summary");
            for (std::size_t k=0;k<3;++k) accumulate(totals[i].observations[k],item.at(1+k));
            if (item[0].is_null()) continue;
            double value=item[0].get<double>();
            if (std::isfinite(value) && value>0) day.medians[i].push_back(value);
        }
    };
    feed(names, accept);
    if (!stocks) throw std::invalid_argument("stock-day summaries must not be empty");
    Json daily=Json::array(), scales=Json::object();
    for (std::size_t d=0;d<days.size();++d) {
        const auto count=days[d].stocks.size();
        if (!count) throw std::invalid_argument("stock-day summary dates do not match expected_dates");
        Json row={{"date",dates[d]},{"stock_day_count",count}};
        for (std::size_t i=0;i<names.size();++i) {
            auto& values=days[d].medians[i];
            row[names[i]+"__defined_stock_day_count"]=values.size();
            totals[i].stocks+=values.size();
            double value=values.empty()?std::numeric_limits<double>::quiet_NaN():median(values);
            // JSON null represents a missing median. Preserve the rare overflow of a
            // finite pair separately so the Python result retains its infinity.
            if (std::isinf(value)) row[names[i]+"__median"]="Infinity";
            else row[names[i]+"__median"]=std::isfinite(value)?Json(value):Json(nullptr);
            if (std::isfinite(value)) totals[i].daily.push_back(value);
        }
        daily.push_back(std::move(row));
    }
    for (std::size_t i=0;i<names.size();++i) {
        const auto& name=names[i];
        auto& t=totals[i];
        if (t.daily.empty()) throw std::invalid_argument(name+" has no positive distance in the full period");
        double m=median(t.daily);
        if (!std::isfinite(m)) throw std::invalid_argument("half-saturation median must be finite and positive");
        const double theta=m/0x1.62e42fefa39efp-1;
        scales[name]={{"theta",std::isfinite(theta)?Json(theta):Json("Infinity")},{"m",m},
            {"source_column",contract.at(name).at(0)},{"lane",contract.at(name).at(1)},
            {"finite_positive_count",t.observations[0]},{"zero_count",t.observations[1]},
            {"missing_count",t.observations[2]},{"defined_stock_day_count",t.stocks},
            {"defined_date_count",t.daily.size()}};
    }
    return {{"expected_dates",dates},{"stock_day_count",stocks},{"date_medians",daily},{"scales",scales}};
}
}
static int kernel_main(int argc,char** argv) {
    try {
        if (argc==2 && std::string(argv[1])=="--identity") {
            Json identity = {{"abi",1},{"source_sha256",FIT_STRINGIFY(FIT_SOURCE_HASH)},
                             {"json_header_sha256",FIT_STRINGIFY(FIT_HEADER_HASH)}};
#ifdef FIT_WITH_PARQUET
            identity["parquet_source_sha256"] = FIT_STRINGIFY(FIT_PARQUET_HASH);
            identity["arrow_version"] = arrow::GetBuildInfo().version_string;
#endif
            std::cout << identity.dump() << '\n';
            return 0;
        }
        std::ios::sync_with_stdio(false);
        std::cin.tie(nullptr);
        Json result;
#ifdef FIT_WITH_PARQUET
        if (argc == 3 && std::string(argv[1]) == "--parquet-manifest") {
            const auto header = kernel_parquet::manifest(argv[2]);
            result = fit(header, [&](const auto& names, const auto& accept) {
                kernel_parquet::feed(header, names, accept);
            });
        } else
#endif
        {
            if (argc!=1) throw std::invalid_argument("kernel fitter requires JSON lines on stdin");
            std::string line;
            if (!std::getline(std::cin,line)) throw std::invalid_argument("missing kernel fit header");
            auto header = Json::parse(line);
            result = fit(header, [&](const auto&, const auto& accept) {
                while (std::getline(std::cin,line)) accept(Json::parse(line));
                if (!std::cin.eof()) throw std::runtime_error("incomplete stock-day input");
            });
        }
        std::cout << result.dump() << '\n';
        return std::cout ? 0 : 1;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}

#if defined(_WIN32) && defined(FIT_WITH_PARQUET)
int wmain(int argc, wchar_t** argv) {
    std::vector<std::string> args;
    for (int i = 0; i < argc; ++i) {
        const auto utf8 = std::filesystem::path(argv[i]).u8string();
        args.emplace_back(reinterpret_cast<const char*>(utf8.data()), utf8.size());
    }
    std::vector<char*> pointers;
    for (auto& arg : args) pointers.push_back(arg.data());
    return kernel_main(argc, pointers.data());
}
#else
int main(int argc, char** argv) {
    return kernel_main(argc, argv);
}
#endif
