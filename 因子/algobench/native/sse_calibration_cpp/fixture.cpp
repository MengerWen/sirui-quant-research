#include "calibration.hpp"
#include "receipt_store.hpp"

// Keep the two calibration days on the same adversarial event fixtures as the
// separately signed single-stock factor contract.
#define main sse340_fixture_cli
#include "../../experiments/sse340_cpp/contract_fixture.cpp"
#undef main

#include <iomanip>

namespace {
using sse_calibration::Json;
namespace fs = std::filesystem;
namespace objects = sirui::publication;

std::string exchange_time(const std::string& date, Integer nanos) {
    const auto seconds = nanos / second;
    std::ostringstream out;
    out << date << ' ' << std::setfill('0') << std::setw(2) << seconds / 3600 << ':'
        << std::setw(2) << seconds / 60 % 60 << ':' << std::setw(2) << seconds % 60 << '.'
        << std::setw(9) << nanos % second;
    return out.str();
}

Json make_day(const fs::path& root, const std::string& date, int day_index) {
    constexpr std::array codes{"600706", "600703", "688004"};
    constexpr std::array variants{6, 8, 9};
    const std::array names{"order", "trade", "cancel"};
    Json paths = Json::object(), channels = Json::object();
    std::array<std::ostringstream, 3> tables;
    for (std::size_t i = 0; i < codes.size(); ++i) {
        const Integer channel = i + 1;
        auto events = fixture(variants[i]);
        // Repeated executions on one resting order give independent episode
        // wall and event support, and varying volume gives non-tied F40 costs.
        constexpr Integer start = open + 270 * second;
        const auto seq = Integer{50'000};
        const auto quantity = Integer{100 + 25 * day_index};
        events.push_back({seq, start, 1'500, 100'600, 21'001, 0, 0, Kind::order, Side::buy});
        events.push_back({seq + 3, start + 100 * ms, quantity, 100'600,
            0, 21'001, 21'002, Kind::trade, Side::sell});
        events.push_back({seq + 6, start + (160 + 10 * day_index) * ms, quantity, 100'600,
            0, 21'001, 21'003, Kind::trade, Side::sell});
        events.push_back({seq + 9, start + 250 * ms, 2 * quantity, 100'700, 21'004, 0, 0,
            Kind::order, Side::buy});
        events.push_back({seq + 12, start + 280 * ms, quantity, 100'500, 21'005, 0, 0,
            Kind::order, Side::buy});
        std::sort(events.begin(), events.end(), [](const auto& a, const auto& b) {
            return std::tie(a.ts, a.seq) < std::tie(b.ts, b.seq);
        });
        for (std::size_t j = 0; j < events.size(); ++j) events[j].seq = 10 + 3 * j;
        auto pre_cutoff = events;
        const Window window(midnight);
        std::erase_if(pre_cutoff, [&](const auto& event) { return event.ts >= window.end; });
        const auto positions = single_stock_clock(pre_cutoff, window);
        std::vector<Integer> observed, births, residuals;
        for (const auto& point : positions) {
            observed.push_back(point.native);
            if (point.birth) births.push_back(point.native);
            if (point.residual) residuals.push_back(point.native);
        }
        channels[std::to_string(channel)] = {{"observed", observed}, {"births", births}, {"residuals", residuals}};
        for (const auto& event : events) {
            auto& out = tables[static_cast<std::size_t>(event.kind)];
            out << event.seq << '\t' << channel << '\t' << codes[i] << '\t' << event.qty << '\t'
                << exchange_time(date, event.ts - midnight) << '\t'
                << (event.side == Side::buy ? 'B' : event.side == Side::sell ? 'S' : 'N');
            if (event.kind != Kind::cancel)
                out << '\t' << std::fixed << std::setprecision(4) << static_cast<double>(event.price) / 10'000.0;
            if (event.kind == Kind::trade) out << '\t' << event.bid << '\t' << event.ask;
            else out << '\t' << event.order;
            if (event.kind == Kind::order) out << "\tL";
            out << '\n';
        }
    }
    for (std::size_t i = 0; i < names.size(); ++i) {
        const auto name = date + '-' + names[i] + ".tsv";
        objects::durable_bytes(root / name, tables[i].str());
        paths[names[i]] = name;
    }
    const auto clock = date + "-clock.json";
    const auto clock_bytes = objects::canonical_json({{"schema_version", equity_clock}, {"date", date},
        {"cutoff", "09:35:00"}, {"channels", channels}});
    objects::durable_bytes(root / clock, clock_bytes);
    Json columns;
    for (const std::string name : names) {
        columns[name] = {"seq", "channel_no", "code", "qty", "data_time", "side"};
        if (name != "cancel") columns[name].push_back("price");
        if (name == "trade") {
            columns[name].push_back("bid_id");
            columns[name].push_back("ask_id");
        } else columns[name].push_back("order_id");
        if (name == "order") columns[name].push_back("ord_type");
    }
    return {{"plan", {{"date", date}, {"codes", codes}, {"tables", names}, {"columns_by_table", columns},
            {"code_range_page_size", 2}, {"adaptive_page_size", false}}},
        {"phase", {{"phase", "window"}, {"open", "09:30:00"}, {"window_seconds", 300}}},
        {"clock", {{"path", clock}, {"sha256", objects::hash_bytes(clock_bytes).sha256}}}, {"replay_tables", paths}};
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 2) throw std::invalid_argument("fixture requires an output directory");
        const auto root = fs::absolute(fs::u8path(argv[1]));
        fs::create_directories(root);
        Json days = Json::array();
        days.push_back(make_day(root, "2024-07-22", 0));
        days.push_back(make_day(root, "2024-07-23", 1));
        const Json job{{"schema_version", "sse-open5m-calibration-job-v1"},
            {"revision", "3d0d9f0d1dc44ad4c3702288ca548d36a76a06ab"}, {"timing_only", true},
            {"audit_selected", true}, {"output_root", "output"}, {"days", days}, {"workers", 4}, {"query_workers", 2}};
        objects::durable_bytes(root / "job.json", objects::canonical_json(job) + '\n');
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
