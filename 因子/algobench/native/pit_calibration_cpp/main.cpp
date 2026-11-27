#include "wire.hpp"

#include <iostream>
#include <stdexcept>

namespace {
namespace pit = sirui::pit;
using pit::Json;

void output(const Json& document) {
    std::cout << document.dump() << '\n';
    if (!std::cout) throw std::runtime_error("cannot write output");
}

Json input() {
    std::string row;
    if (!std::getline(std::cin, row)) throw std::invalid_argument("missing JSON input");
    return Json::parse(row);
}

void reduce() {
    const auto header = input();
    const auto options = header.value("window", Json::object());
    std::vector<pit::Day> calendar;
    if (!header.at("calendar").is_array()) throw std::invalid_argument("expected calendar array");
    for (const auto& day : header.at("calendar")) calendar.push_back(pit::parse_day(day.get<std::string_view>()));
    const auto stride = options.value("checkpoint_every", 32);
    if (stride <= 0) throw std::invalid_argument("checkpoint stride must be positive");
    pit::Reducer reducer(pit::read_series(header.at("series")), std::move(calendar),
        {options.value("half_life", 0), options.value("exact", false), static_cast<std::size_t>(stride)});
    std::string line;
    while (std::getline(std::cin, line)) {
        const auto row = Json::parse(line);
        if (!row.is_object() || row.size() != 1) throw std::invalid_argument("expected one journal operation");
        if (row.contains("summary")) {
            reducer.offer(pit::read_day(row.at("summary")));
        } else if (row.contains("checkpoint") && row.at("checkpoint") == true) {
            output({{"checkpoint", Json::parse(reducer.checkpoint())}});
        } else if (row.contains("restore")) {
            reducer.restore(row.at("restore").dump());
        } else {
            reducer.advance(pit::parse_timestamp(row.at("decision_at").get<std::string_view>()));
            output(pit::write_result(reducer.result()));
        }
    }
    if (!std::cin.eof()) throw std::runtime_error("cannot read journal");
}

void summarize() {
    const auto request = input();
    std::string trailing;
    if (std::getline(std::cin, trailing) || !std::cin.eof()) throw std::invalid_argument("expected a single JSON line");
    const auto summary = pit::summarize(pit::read_series(request.at("series")),
        pit::read_identity(request.at("identity")), pit::read_stocks(request.at("stocks")));
    output(pit::write_day(summary));
}

void list_catalogue() {
    Json result = Json::object();
    for (const auto market : {pit::Market::sse, pit::Market::szse}) {
        auto& rows = result[market == pit::Market::sse ? "SSE" : "SZSE"];
        for (const auto& metric : pit::catalogue(market)) {
            constexpr std::array labels{"kernel_median", "exact_quantile", "log_quantile"};
            constexpr std::array transforms{"identity", "divide_by_ln2", "ceil_nanoseconds", "ceil_integer"};
            rows.push_back({{"name", metric.name}, {"estimator", labels.at(static_cast<std::size_t>(metric.estimator))},
                {"probability", metric.probability}, {"transform", transforms.at(static_cast<std::size_t>(metric.transform))}});
        }
    }
    output(result);
}
}  // namespace

int main(int argc, char* argv[]) {
    try {
        std::ios::sync_with_stdio(false);
        std::cin.tie(nullptr);
        if (argc == 2 && std::string_view(argv[1]) == "summarize") summarize();
        else if (argc == 2 && std::string_view(argv[1]) == "reduce") reduce();
        else if (argc == 2 && std::string_view(argv[1]) == "catalogue") list_catalogue();
        else if (argc == 3 && std::string_view(argv[1]) == "phase1-evidence") output(pit::phase1_evidence(argv[2]));
        else if (argc == 4 && std::string_view(argv[1]) == "kernel-bootstrap") {
            output(pit::kernel_bootstrap_evidence(argv[2], argv[3]));
        } else {
            throw std::invalid_argument("usage: pit-calibration summarize|reduce|catalogue|phase1-evidence DIR|kernel-bootstrap DIR DAILY_FILE");
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "pit-calibration: " << error.what() << '\n';
        return 1;
    }
}
