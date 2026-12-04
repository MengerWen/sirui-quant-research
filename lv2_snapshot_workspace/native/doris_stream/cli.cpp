#include "internal.hpp"

#include <fstream>
#include <iostream>
#include <limits>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

namespace ds = sirui::doris_stream;
namespace fs = std::filesystem;

namespace {
template <typename T>
T integer(const ds::Json& config, const char* key, T fallback) {
    if (!config.contains(key)) return fallback;
    const auto& value = config.at(key);
    if (!value.is_number_integer() || value < 0 || value > std::numeric_limits<T>::max())
        throw std::invalid_argument(std::string("invalid integer option ") + key);
    return value.get<T>();
}

ds::Json load(const fs::path& path) {
    if (!fs::is_regular_file(path) || fs::file_size(path) > (64 << 20))
        throw std::invalid_argument("configuration must be a bounded regular JSON file");
    std::ifstream stream(path, std::ios::binary);
    return ds::Json::parse(stream);
}

ds::EnvelopeFormat parse_format(const std::string& text) {
    static const std::map<std::string, ds::EnvelopeFormat> formats{
        {"SZPAGES1", ds::EnvelopeFormat::szpages1}, {"SZPAGES2", ds::EnvelopeFormat::szpages2},
        {"SZPAGES3", ds::EnvelopeFormat::szpages3}, {"SHPAGES1", ds::EnvelopeFormat::shpages1}
    };
    const auto found = formats.find(text);
    if (found == formats.end()) throw std::invalid_argument("unsupported opening envelope");
    return found->second;
}

int run(const std::string& mode, const fs::path& path) {
    const auto config = load(path);
    const auto plan = ds::Plan::from_json(config.at("plan"));
    if (mode == "plan") {
        auto layout = ds::Json::array();
        for (const auto& codes : plan.starting_pages()) {
            auto queries = ds::Json::object();
            for (const auto& table : plan.tables) {
                if (plan.l1_trade_counts.empty()) {
                    queries[table.name] = ds::Query{plan.date, codes, table, plan.upper_bound}.sql();
                } else {
                    auto sql = ds::Json::array();
                    for (const auto& stocks : plan.table_pages(codes, table.name))
                        sql.push_back(ds::Query{plan.date, stocks, table, plan.upper_bound}.sql());
                    queries[table.name] = std::move(sql);
                }
            }
            layout.push_back({{"codes", codes}, {"sql", std::move(queries)}});
        }
        std::cout << layout.dump(2) << '\n';
        return 0;
    }
    ds::Options options;
    options.max_rows = integer(config, "max_rows", options.max_rows);
    options.max_bytes = integer(config, "max_bytes", options.max_bytes);
    options.query_workers = integer(config, "query_workers", options.query_workers);
    options.retries = integer(config, "retries", options.retries);
    options.backoff = std::chrono::milliseconds(integer(config, "backoff_ms", 50U));
    options.page_bytes = integer(config, "page_bytes", options.page_bytes);
    options.inflight_bytes = integer(config, "inflight_bytes", options.inflight_bytes);
    options.first_row_target_seconds = config.value("first_row_target_seconds", options.first_row_target_seconds);
    options.pandas_infer_string = config.value("pandas_infer_string", false);
    const auto format = parse_format(config.at("format").get<std::string>());
    const auto batch_rows = integer(config, "batch_rows", std::int64_t{65'536});
    const auto read_expected = [&](const char* name, const char* coverage_error) {
        auto expected = config.value(name, ds::Json{});
        if (expected.is_null()) return expected;
        if (!expected.is_object() || expected.size() != plan.codes.size())
            throw std::invalid_argument(coverage_error);
        for (const auto& code : plan.codes) {
            const auto digest = expected.at(code).get<std::string>();
            ds::verify_sha256(digest, digest);
        }
        return expected;
    };
    const auto expected = read_expected("expected_input_sha256", "expected input SHA coverage differs from plan");
    const auto expected_multiset = read_expected("expected_input_multiset_sha256",
        "expected input multiset SHA coverage differs from plan");
    const bool signed_input = !expected.is_null();
    const bool signed_multiset = !expected_multiset.is_null();
    const bool audit_multiset = config.value("audit_input_multiset", false) || signed_multiset;
    const auto phase = config.value("sse_phase", ds::Json{});
    const auto channel_rows = config.value("channel_rows", std::map<std::string, std::vector<ds::ChannelRow>>{});
    std::optional<ds::ResourceLedger> ledger;
    if (const auto found = config.find("resource_ledger"); found != config.end()) {
        ledger.emplace(found->at("path").get<std::string>(), integer(*found, "workers", 0U),
                       integer(*found, "memory_bytes", std::uint64_t{0}));
    }
    ds::Fetch fetch;
    if (mode == "replay") {
        std::map<std::string, fs::path> sources;
        const auto& files = config.at("replay_tables");
        for (const auto& table : plan.tables) {
            auto location = fs::path(files.at(table.name).get<std::string>());
            if (location.is_relative()) location = path.parent_path() / location;
            sources.emplace(table.name, std::move(location));
        }
        fetch = ds::replay_source(sources);
    } else if (mode == "doris") {
        fetch = ds::doris_source(config.at("trading_calendar").get<std::string>(),
            options.query_workers, config.value("prepared_mysql", std::string{}));
    } else {
        throw std::invalid_argument("unknown command " + mode);
    }
#ifdef _WIN32
    if (_setmode(_fileno(stdout), _O_BINARY) == -1) throw std::runtime_error("could not set binary stdout");
#endif
    std::uint64_t ordinal = 0;
    const auto metrics = ds::stream(plan, fetch, [&](ds::Stock stock) {
        const auto observed = phase.is_null()
            ? ds::identities_sha256(ds::input_identities(stock, options.pandas_infer_string))
            : ds::sse_input_sha256(stock, phase, options.pandas_infer_string);
        if (signed_input) {
            try { ds::verify_sha256(observed, expected.at(stock.code).get<std::string>()); }
            catch (const std::exception& error) {
                throw std::runtime_error(stock.code + " " + error.what());
            }
        }
        ds::Json multiset;
        std::string multiset_sha;
        if (audit_multiset) {
            multiset = ds::input_multiset_identities(stock);
            multiset_sha = ds::identities_sha256({{"date", stock.date}, {"code", stock.code},
                {"phase", phase}, {"frames", multiset}});
            if (signed_multiset && multiset_sha != expected_multiset.at(stock.code).get<std::string>())
                throw std::runtime_error(stock.code + " input multiset SHA-256 mismatch");
        }
        const std::vector<ds::ChannelRow> empty;
        const auto found = channel_rows.find(stock.code);
        const auto envelope = ds::opening_envelope(stock, format, found == channel_rows.end() ? empty : found->second,
            batch_rows);
        ds::detail::write_u64(std::cout, envelope.size);
        envelope.write(std::cout);
        std::cout.flush();
        if (!std::cout) throw std::runtime_error("stock envelope flush failed");
        ds::Json receipt{{"ordinal", ordinal++}, {"date", stock.date}, {"code", stock.code},
            {"bytes", envelope.size}, {"input_sha256", observed}, {"input_verified", signed_input}};
        if (audit_multiset) {
            receipt["input_multiset_sha256"] = std::move(multiset_sha);
            receipt["input_multiset_verified"] = signed_multiset;
            receipt["input_multiset_tables"] = std::move(multiset);
        }
        std::cerr << receipt.dump() << '\n';
    }, options, ledger ? &*ledger : nullptr);
    std::cerr << ds::Json{{"complete", true}, {"date", plan.date}, {"metrics", metrics.json()}}.dump() << '\n';
    return 0;
}
}

int main(int argc, char** argv) {
    try {
        if (argc != 3) throw std::invalid_argument("usage: doris-stream plan|replay|doris CONFIG.json");
        return run(argv[1], argv[2]);
    } catch (const std::exception& error) {
        std::cerr << ds::Json{{"complete", false}, {"error", error.what()}}.dump() << '\n';
        return 1;
    }
}
