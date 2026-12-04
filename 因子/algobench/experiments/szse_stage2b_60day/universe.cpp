#include "../stage1c/io.hpp"

#include <iomanip>
#include <sstream>

int main(int argc, char** argv) try {
    using namespace stage1c;
    require(argc == 3, "usage: stage2b_universe SELECTION OUTPUT");
    const auto selection = local_json(argv[1]);
    std::set<std::string> dates, months;
    for (const auto& row : selection.at("dates")) {
        const auto date = row.at("date").get<std::string>();
        require(date >= oof_start && date <= cutoff && dates.insert(date).second, "invalid study date");
        months.insert(date.substr(0, 7));
    }
    require(dates.size() == 60, "need all 60 selected dates");
    const Reader source;
    const auto receipt = source.control(std::string(l1_root) + "manifest.json",
        "ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a");
    std::map<std::string, std::map<std::string, long long>> previous;
    for (const auto& record : receipt.at("files")) {
        if (!months.contains(record.at("month").get<std::string>())) continue;
        auto file = source.parquet(record);
        const auto table = project(*file, {"date", "code", "market", "prev_close"});
        const auto& trading_dates = column(*table, "date");
        const auto& codes = column(*table, "code");
        const auto& markets = column(*table, "market");
        const auto& prices = column(*table, "prev_close");
        for (Row i = 0; i < table->num_rows(); ++i) {
            if (string_at(markets, i) != "szse") continue;
            const auto date = date_at(trading_dates, i);
            if (!dates.contains(date)) continue;
            std::ostringstream padded;
            padded << std::setw(6) << std::setfill('0') << stock_code(string_at(codes, i));
            const auto code = padded.str();
            if (!code.starts_with("00") && !code.starts_with("30")) continue;
            const auto price = number(prices, i);
            const auto cents = std::isfinite(price) && price > 0. ? std::llround(price * 100.) : 0;
            require(previous[date].emplace(code, cents).second, "signed reference contains duplicate stock-day");
        }
    }
    auto out = Json::object();
    for (const auto& date : dates) {
        const auto& values = previous.at(date);
        require(values.size() >= 2500, "signed Shenzhen universe does not cover the expected scope");
        std::vector<std::string> codes;
        for (const auto& [code, _] : values) codes.push_back(code);
        out[date] = {{"codes", codes}, {"previous_close_cents", values}};
    }
    write_json(argv[2], out);
    std::cout << "signed L1 universe read back for " << out.size() << " selected sessions\n";
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
