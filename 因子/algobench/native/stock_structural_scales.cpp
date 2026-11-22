#include "../../../third_party/nlohmann-json/json.hpp"
#include <algorithm>
#include <cmath>
#include <fstream>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

using Json = nlohmann::json;
#define SCALE_STRING_(x) #x
#define SCALE_STRING(x) SCALE_STRING_(x)

namespace {
const Json empty = Json::object();

const Json& lookup(const Json& object, std::string_view key) {
    auto it = object.find(key);
    return it == object.end() ? empty : *it;
}

double positive(const Json& value, const std::string& name) {
    if (!value.is_number() || !std::isfinite(value.get<double>()) || value.get<double>() <= 0)
        throw std::invalid_argument(name + " must be finite and positive");
    return value.get<double>();
}

struct SseMetadataError : std::invalid_argument { using std::invalid_argument::invalid_argument; };

Json metadata(const Json& groups, const Json& extra, const std::string& code, const Json& date) {
    const auto& depth = groups.at("f85_depth_scale").at("values");
    const auto& history = lookup(depth,"stock_metadata_history");
    Json meta = lookup(depth,"stock_metadata").value(code,Json(nullptr));
    if (!date.is_null() && (history.contains(code) || extra.contains(code))) {
        if (history.contains(code) && extra.contains(code))
            throw std::invalid_argument("incremental metadata overlaps frozen stock history");
        const auto& entries = history.contains(code) ? history.at(code) : extra.at(code);
        meta = nullptr;
        for (const auto& entry : entries) {
            if (entry.at("date").get_ref<const std::string&>() > date.get_ref<const std::string&>()) break;
            meta = {{"exchange",entry.at("exchange")},{"board",entry.at("board")},{"liquidity",entry.at("liquidity")}};
        }
    }
    if (!code.empty() && code.front() == '6') {
        if (!meta.is_object() || meta.value("exchange",std::string()) != "XSHG")
            throw SseMetadataError(code + " requires dated XSHG stock metadata");
        for (auto g=groups.begin(); g!=groups.end(); ++g) {
            const auto& exchanges = lookup(*g,"calibrated_exchanges");
            if (std::find(exchanges.begin(),exchanges.end(),"XSHG") == exchanges.end())
                throw SseMetadataError(code + " requires an XSHG-calibrated " + g.key());
        }
    }
    if (meta.is_null()) return {{"exchange","XSHE"},{"board",!code.empty() && code.front()=='3' ? "ChiNext" : "Main"},{"liquidity","global"}};
    return meta;
}

double fallback(const Json& values, const Json& quality, const Json& meta) {
    const auto exchange = meta.at("exchange").get<std::string>();
    const auto board = exchange + "|" + meta.at("board").get<std::string>();
    const auto liquidity = meta.at("liquidity").get<std::string>();
    const std::pair<std::string,std::string> keys[] = {{"exchange_board_liquidity",board+"|"+liquidity},
        {"exchange_board",board},{"exchange",exchange},{"global","global"}};
    for (const auto& [level,key] : keys) {
        if (level=="exchange_board_liquidity" && (liquidity.empty() || liquidity=="unknown" || liquidity=="global")) continue;
        const auto& support = lookup(lookup(quality,level),key);
        if (support.value("eligible_stock_days",0) >= (level=="global" ? 1 : 50))
            return positive(values.at(level).at(key),"depth fallback");
    }
    throw std::invalid_argument("no frozen depth fallback for stock");
}

Json resolve(const Json& groups, const Json& extra, const Json& request) {
    if (!request.is_array() || request.size()!=2) throw std::invalid_argument("expected [code,date]");
    const auto& code = request.at(0).get_ref<const std::string&>();
    const auto meta = metadata(groups,extra,code,request.at(1));
    const auto key = meta.at("exchange").get<std::string>() + "|" + meta.at("board").get<std::string>()
        + "|" + meta.at("liquidity").get<std::string>();
    const auto& depth = groups.at("f85_depth_scale");
    const auto& f85 = depth.at("values");
    const auto& exact = f85.at("theta_D_f85_by_exchange_board_liquidity");
    const double scale = exact.contains(key) && !exact.at(key).is_null()
        ? positive(exact.at(key).at("theta_D_f85"),"f85 depth")
        : fallback(f85.at("group_depth_scales"),depth.at("sample_quality").at("groups"),meta);
    Json result = {{"depth_scale",scale},{"bid_depth_scale",nullptr},{"ask_depth_scale",nullptr},
        {"lambda_rv",groups.at("lambda_RV").at("values").at("lambda_RV")},
        {"theta_p03",groups.at("p03_depletion_scale").at("values").at("theta_D_p03")}};
    if (groups.contains("z12_depth_scales")) {
        const auto& z12 = groups.at("z12_depth_scales"); const auto& values = z12.at("values");
        const auto& stocks = values.at("depth_scale_by_stock");
        for (std::string side : {"bid","ask"}) {
            result[side+"_depth_scale"] = stocks.contains(code) && !stocks.at(code).is_null()
                ? positive(stocks.at(code).at(side).at("depth_scale"), side+" depth")
                : fallback(values.at("group_depth_scales").at(side),z12.at("sample_quality").at(side).at("groups"),meta);
        }
    }
    return result;
}
}

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
#else
int main(int argc, char** argv) {
#endif
    try {
        if (argc==2 && std::filesystem::path(argv[1])=="--identity") {
            std::cout << Json({{"abi",1},{"source_sha256",SCALE_STRING(SCALE_SOURCE_HASH)},
                {"json_header_sha256",SCALE_STRING(SCALE_JSON_HASH)}}).dump() << '\n';
            return 0;
        }
        std::string line;
        Json doc;
        if (argc==3 && std::filesystem::path(argv[1])=="--binding") {
            std::ifstream input(std::filesystem::path(argv[2]),std::ios::binary);
            if (!input) throw std::invalid_argument("cannot open frozen binding");
            doc=Json::parse(input);
        } else if (argc==1 && std::getline(std::cin,line)) doc=Json::parse(line);
        else throw std::invalid_argument("stock_structural_scales [--binding FILE] reads [code,date] batches as JSON lines");
        const auto& bundle=doc.contains("bundle") ? doc.at("bundle") : doc.contains("structural_calibration")
            ? doc.at("structural_calibration") : doc;
        const auto& groups=bundle.at("parameter_groups");
        const auto& extra=lookup(doc,"additional_stock_metadata");
        while (std::getline(std::cin,line)) {
            auto batch=Json::parse(line);
            if (batch.is_object()) {
                const auto& codes=batch.at("codes"); const auto& date=batch.at("date");
                if (!codes.is_array() || !date.is_string()) throw std::invalid_argument("expected a dated stock list");
                for (const auto& code:codes) resolve(groups,extra,Json::array({code,date}));
                std::cout << codes.size() << '\n';
                continue;
            }
            if (!batch.is_array()) throw std::invalid_argument("stock requests must be an array");
            Json results=Json::array();
            for (const auto& item:batch) results.push_back(resolve(groups,extra,item));
            std::cout << results.dump() << '\n';
        }
        return std::cin.bad() || !std::cout ? 1 : 0;
    } catch (const SseMetadataError& ex) { std::cerr << ex.what() << '\n'; return 3; }
      catch (const std::exception& ex) { std::cerr << ex.what() << '\n'; return 2; }
}
