#include "arrow_io.hpp"
#include "cli_main.hpp"
#include "../../../third_party/nlohmann-json/json.hpp"

#include <algorithm>

namespace {
using namespace research;
using Json = nlohmann::ordered_json;

std::string text(const arrow::Scalar& value) {
    if (!value.is_valid) return "None";
    if (value.type->id() == arrow::Type::BOOL)
        return static_cast<const arrow::BooleanScalar&>(value).value ? "True" : "False";
    if (value.type->id() == arrow::Type::BINARY || value.type->id() == arrow::Type::LARGE_BINARY ||
        value.type->id() == arrow::Type::FIXED_SIZE_BINARY) {
        std::string decoded;
        const auto& bytes = static_cast<const arrow::BaseBinaryScalar&>(value);
        for (unsigned char c : bytes.view())
            if (c < 128) decoded.push_back(static_cast<char>(c));
        return decoded;
    }
    return value.ToString();
}

bool zero_price(const arrow::Scalar& value) {
    if (!value.is_valid) return false;
    if (value.type->id() == arrow::Type::BOOL)
        return !static_cast<const arrow::BooleanScalar&>(value).value;
    const auto raw = text(value);
    auto numeric = trim(raw);
    if (numeric.starts_with('+')) numeric.remove_prefix(1);
    double price = 0;
    const auto [last, error] = std::from_chars(numeric.data(), numeric.data() + numeric.size(), price);
    return error == std::errc{} && last == numeric.data() + numeric.size() && price == 0;
}

Json audit(const arrow::Table& orders, const std::string& code, const std::string& date) {
    const auto types = column(orders, "ord_type");
    const auto prices = column(orders, "price");
    const auto codes = orders.GetColumnByName("code");
    const auto dates = orders.GetColumnByName("date");
    Json counts = Json::object();
    std::int64_t zeros = 0;
    for (std::int64_t row = 0; row < orders.num_rows(); ++row) {
        if (codes && stock_code(text(*take(codes->GetScalar(row)))) != code)
            throw std::runtime_error("order security differs from --code");
        if (dates && text(*take(dates->GetScalar(row))) != date)
            throw std::runtime_error("order date differs from --date");
        const auto key = text(*take(types->GetScalar(row)));
        counts[key] = counts.value(key, std::int64_t{0}) + 1;
        if (zero_price(*take(prices->GetScalar(row)))) ++zeros;
    }
    std::vector<std::pair<std::string, std::int64_t>> ranked;
    for (const auto& [key, count] : counts.items()) ranked.emplace_back(key, count.get<std::int64_t>());
    std::stable_sort(ranked.begin(), ranked.end(), [](const auto& lhs, const auto& rhs) {
        return lhs.second > rhs.second;
    });
    counts.clear();
    for (const auto& [key, count] : ranked) counts[key] = count;
    return {{"date", date}, {"code", code}, {"n_orders", orders.num_rows()},
        {"ord_type_counts", counts}, {"price0_mean", orders.num_rows() ?
            static_cast<double>(zeros) / static_cast<double>(orders.num_rows()) : 0.0}};
}
} // namespace

int run_cli(const std::vector<std::string>& args) {
    using namespace research;
    if (args.empty() || args == std::vector<std::string>{"--help"} ||
        args == std::vector<std::string>{"audit-types", "--help"}) {
        std::cout << "clusterlob audit-types --code CODE --date YYYY-MM-DD --orders ORDER_PROJECTION.parquet\n";
        return args.empty() ? 2 : 0;
    }
    if (args.front() != "audit-types") throw std::invalid_argument("unsupported native ClusterLOB command: " + args.front());
    const Options options(args, 1, {"--code", "--date", "--orders"});
    const auto code = stock_code(options.require("--code"));
    const auto& date = options.require("--date");
    trading_day(date);
    const auto orders = read_parquet(path(options.require("--orders")), {"ord_type", "price"}, {"code", "date"});
    std::cout << audit(*orders, code, date).dump(2) << '\n';
    return std::cout ? 0 : 1;
}
