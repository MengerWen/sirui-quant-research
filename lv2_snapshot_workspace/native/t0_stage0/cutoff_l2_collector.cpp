#include "cutoff_l2.hpp"
#include <openssl/evp.h>
#include <atomic>
#include <filesystem>
#include <fstream>
#include <iostream>

namespace t0 {
namespace {

std::string sha256_hex(const void* data, std::size_t size) {
    unsigned char raw[32];
    unsigned length = 0;
    require(EVP_Digest(data, size, raw, &length, EVP_sha256(), nullptr) == 1 && length == sizeof(raw),
            "digest failure");
    static constexpr char hex[] = "0123456789abcdef";
    std::string result;
    result.reserve(64);
    for (auto c : raw) {
        result.push_back(hex[c >> 4]);
        result.push_back(hex[c & 15]);
    }
    return result;
}

struct L2StockInput {
    Stock stock;
    bool halted{};
};

std::vector<L2StockInput> parse_universe(const Json& payload) {
    std::vector<L2StockInput> pool;
    const auto& arr = payload.at("stocks");
    pool.reserve(arr.size());
    for (const auto& item : arr) {
        const auto code = item.at("code").get<std::string>();
        require(code.size() == 6 && code.find_first_not_of("0123456789") == std::string::npos,
                "bad L1 key");
        std::string group;
        if (code.starts_with("60")) group = "XSHG.main";
        else if (code.starts_with("688")) group = "XSHG.star";
        else if (code.starts_with("00")) group = "XSHE.main";
        else if (code.starts_with("30")) group = "XSHE.chinext";
        else throw std::runtime_error("outside dual-market stock pool");
        require(item.at("trades").is_number_unsigned() && item.at("trades") <= UINT32_MAX,
                "invalid L1 trade count");
        const U trades = item.at("trades").get<U>();
        const bool halted = item.contains("halted") ? item.at("halted").get<bool>() : (trades == 0);
        pool.push_back(L2StockInput{
            Stock{code, group, trades,
                  decimal(item.at("up").get<std::string>()),
                  decimal(item.at("down").get<std::string>()),
                  item.at("st").get<bool>()},
            halted
        });
        require(pool.size() == 1 || pool[pool.size() - 2].stock.code < code,
                "unsorted or duplicate stock");
    }
    require(!pool.empty(), "empty L1 pool");
    return pool;
}

Json telemetry_json(const Metrics& m) {
    const auto& q = m.sql;
    return {
        {"queries", q.query_count},
        {"raw_rows", q.read_rows},
        {"raw_bytes", q.bytes_read},
        {"max_rows", q.max_completed_query_rows},
        {"max_bytes", q.max_completed_query_bytes},
        {"first_byte_s", q.sql_first_byte_seconds},
        {"transfer_s", q.transfer_after_first_byte_seconds},
        {"lock_wait_s", q.sql_lock_wait_seconds},
        {"freeze_wait_s", q.trading_window_wait_seconds},
        {"dispatch_wait_s", q.dispatch_wait_seconds},
        {"drain_s", q.drain_seconds},
        {"retained", m.retained},
        {"discarded", q.read_rows - m.retained},
        {"max_stock_rows", m.max_stock_rows},
        {"splits", m.splits},
        {"parse_s", m.parse_s},
        {"reduce_s", m.reduce_s},
    };
}

void add_diag(CutoffL2Diag& dst, const CutoffL2Diag& src) {
    dst.raw_orders += src.raw_orders;
    dst.raw_trades += src.raw_trades;
    dst.raw_cancels += src.raw_cancels;
    dst.r_null_or_other_dropped += src.r_null_or_other_dropped;
    dst.r_late_dropped += src.r_late_dropped;
    dst.non_limit_orders_stripped += src.non_limit_orders_stripped;
    dst.fak_or_market_cancels_stripped += src.fak_or_market_cancels_stripped;
    dst.matched_limit_cancels += src.matched_limit_cancels;
    dst.lt1s_limit_spoof_cancels += src.lt1s_limit_spoof_cancels;
    dst.matched_gt10s_cancels += src.matched_gt10s_cancels;
    dst.prewindow_gt15s_cancels += src.prewindow_gt15s_cancels;
    dst.active_sweeps_count += src.active_sweeps_count;
    dst.valid_slot_rows += src.valid_slot_rows;
    dst.empty_slot_rows += src.empty_slot_rows;
    dst.max_l2_e_ns = std::max(dst.max_l2_e_ns, src.max_l2_e_ns);
}

Json collect_day_cutoff_l2(const doris::ResearchGateway& gateway, const std::string& day,
                           const std::vector<L2StockInput>& inputs,
                           const std::filesystem::path& out_bin_path,
                           int threads, int sql_workers) {
    const auto started = Time::now();
    std::vector<Stock> stocks;
    stocks.reserve(inputs.size());
    for (const auto& item : inputs) stocks.push_back(item.stock);
    const Pool full_pool(stocks);

    // Partition into adaptive code-range batches sized to cutoff_order budget (~300-450 stocks/batch).
    std::vector<std::pair<std::size_t, std::size_t>> batches;
    for (std::size_t offset = 0; offset < full_pool.size();) {
        const auto n = width(full_pool.subspan(offset), "cutoff_order");
        batches.emplace_back(offset, n);
        offset += n;
    }

    std::vector<std::vector<CutoffL2Row>> per_stock_rows(full_pool.size());
    std::vector<CutoffL2Diag> per_stock_diag(full_pool.size());

    std::atomic_size_t next_batch{};
    std::atomic_bool stopped{};
    const int lanes = std::max(1, std::min(sql_workers, threads));
    const int workers = std::max(1, std::min(8, threads / lanes));
    const int ord_from_s = static_cast<int>(decision_cutoffs.front() / sec) - 75;
    const int trd_from_s = static_cast<int>(decision_cutoffs.front() / sec) - 60;
    const int all_to_s = static_cast<int>(decision_cutoffs.back() / sec);

    auto run_lane = [&]() -> Json {
        Metrics m_ord{}, m_trd{}, m_can{};
        try {
            while (!stopped.load()) {
                const auto b_idx = next_batch.fetch_add(1);
                if (b_idx >= batches.size()) break;
                const auto [base_off, count] = batches[b_idx];
                const Pool sub_pool = full_pool.subspan(base_off, count);

                Buffers<CutoffL2Event> ord_bufs(count);
                Buffers<CutoffL2Event> trd_bufs(count);
                Buffers<CutoffL2Event> can_bufs(count);

                load<CutoffL2Event>(gateway, day, "cutoff_order", sub_pool,
                                    std::span(ord_bufs), m_ord, workers, ord_from_s, all_to_s);
                load<CutoffL2Event>(gateway, day, "cutoff_trade", sub_pool,
                                    std::span(trd_bufs), m_trd, workers, trd_from_s, all_to_s);
                load<CutoffL2Event>(gateway, day, "cutoff_cancel", sub_pool,
                                    std::span(can_bufs), m_can, workers, trd_from_s, all_to_s);

                const auto reduce_t0 = Time::now();
                std::atomic_size_t local_idx{};
                auto reduce_worker = [&]() {
                    for (;;) {
                        const auto i = local_idx.fetch_add(1);
                        if (i >= count) return;
                        const std::size_t g_idx = base_off + i;
                        const auto& inp = inputs[g_idx];
                        auto& out_vec = per_stock_rows[g_idx];
                        out_vec.reserve(n_decision_cutoffs);
                        extract_stock_cutoff_l2(inp.stock, static_cast<std::uint32_t>(g_idx),
                                                inp.halted, ord_bufs[i], trd_bufs[i], can_bufs[i],
                                                out_vec, per_stock_diag[g_idx]);
                        std::vector<CutoffL2Event>().swap(ord_bufs[i]);
                        std::vector<CutoffL2Event>().swap(trd_bufs[i]);
                        std::vector<CutoffL2Event>().swap(can_bufs[i]);
                    }
                };
                std::vector<std::future<void>> helpers;
                for (int w = 1; w < workers; ++w)
                    helpers.push_back(std::async(std::launch::async, reduce_worker));
                reduce_worker();
                for (auto& h : helpers) h.get();
                m_ord.reduce_s += elapsed(reduce_t0);
            }
        } catch (...) {
            stopped.store(true);
            throw;
        }
        return {
            {"order", telemetry_json(m_ord)},
            {"trade", telemetry_json(m_trd)},
            {"cancel", telemetry_json(m_can)},
        };
    };

    auto telemetry_rows = Json::array();
    std::vector<std::future<Json>> extra_lanes;
    for (int l = 1; l < lanes; ++l)
        extra_lanes.push_back(std::async(std::launch::async, run_lane));
    telemetry_rows.push_back(run_lane());
    for (auto& f : extra_lanes) telemetry_rows.push_back(f.get());

    CutoffL2Diag total_diag{};
    std::size_t total_rows = 0;
    for (std::size_t i = 0; i < full_pool.size(); ++i) {
        add_diag(total_diag, per_stock_diag[i]);
        total_rows += per_stock_rows[i].size();
    }
    require(total_rows == full_pool.size() * n_decision_cutoffs, "cutoff L2 row count mismatch");
    require(total_diag.max_l2_e_ns < pm_auction_ns, "cutoff L2 event reached 14:57:00");

    std::vector<CutoffL2Row> merged;
    merged.reserve(total_rows);
    for (std::size_t i = 0; i < full_pool.size(); ++i) {
        merged.insert(merged.end(), per_stock_rows[i].begin(), per_stock_rows[i].end());
        std::vector<CutoffL2Row>().swap(per_stock_rows[i]);
    }

    const std::size_t byte_len = merged.size() * sizeof(CutoffL2Row);
    const std::string payload_sha = sha256_hex(merged.data(), byte_len);

    {
        std::ofstream out(out_bin_path, std::ios::binary | std::ios::trunc);
        require(bool(out), "failed opening temporary cutoff_l2 binary output");
        out.write(reinterpret_cast<const char*>(merged.data()), static_cast<std::streamsize>(byte_len));
        out.flush();
        require(bool(out), "failed flushing temporary cutoff_l2 binary output");
    }

    U total_queries = 0, total_raw_rows = 0, total_raw_bytes = 0, total_splits = 0;
    for (const auto& lane : telemetry_rows) {
        for (const char* tbl : {"order", "trade", "cancel"}) {
            total_queries += lane.at(tbl).at("queries").get<U>();
            total_raw_rows += lane.at(tbl).at("raw_rows").get<U>();
            total_raw_bytes += lane.at(tbl).at("raw_bytes").get<U>();
            total_splits += lane.at(tbl).at("splits").get<U>();
        }
    }

    return {
        {"date", day},
        {"stocks", full_pool.size()},
        {"batches", batches.size()},
        {"cutoff_l2_rows", merged.size()},
        {"row_bytes", sizeof(CutoffL2Row)},
        {"binary_bytes", byte_len},
        {"binary_sha256", payload_sha},
        {"total_queries", total_queries},
        {"total_raw_rows", total_raw_rows},
        {"total_raw_bytes", total_raw_bytes},
        {"total_splits", total_splits},
        {"diagnostics", {
            {"raw_orders", total_diag.raw_orders},
            {"raw_trades", total_diag.raw_trades},
            {"raw_cancels", total_diag.raw_cancels},
            {"r_null_or_other_dropped", total_diag.r_null_or_other_dropped},
            {"r_late_dropped", total_diag.r_late_dropped},
            {"non_limit_orders_stripped", total_diag.non_limit_orders_stripped},
            {"fak_or_market_cancels_stripped", total_diag.fak_or_market_cancels_stripped},
            {"matched_limit_cancels", total_diag.matched_limit_cancels},
            {"lt1s_limit_spoof_cancels", total_diag.lt1s_limit_spoof_cancels},
            {"matched_gt10s_cancels", total_diag.matched_gt10s_cancels},
            {"prewindow_gt15s_cancels", total_diag.prewindow_gt15s_cancels},
            {"active_sweeps_count", total_diag.active_sweeps_count},
            {"valid_slot_rows", total_diag.valid_slot_rows},
            {"empty_slot_rows", total_diag.empty_slot_rows},
            {"max_l2_e_ns", total_diag.max_l2_e_ns},
        }},
        {"telemetry", telemetry_rows},
        {"wall_s", elapsed(started)},
    };
}

} // namespace
} // namespace t0

int main(int argc, char** argv) {
    using namespace t0;
    try {
        require(argc == 3 || argc == 4,
                "usage: collect_cutoff_l2_features THREADS OUT_BIN [PREPARED_MYSQL] < request.json");
        const int threads = static_cast<int>(integer(argv[1]));
        require(threads == 1 || threads == 2 || threads == 4 || threads == 6 ||
                threads == 8 || threads == 12 || threads == 16,
                "invalid worker budget");
        const std::filesystem::path out_bin(argv[2]);
        const std::string prepared = (argc == 4) ? std::filesystem::canonical(argv[3]).string() : std::string{};
        const auto request = Json::parse(std::cin);
        const auto day = request.at("date").get<std::string>();
        validate_day(day);
        const auto inputs = parse_universe(request);

        int sql_workers = (threads == 1) ? 1 : 2;
        if (const char* env_q = std::getenv("SIRUI_STAGE0_SQL_WORKERS"); env_q && *env_q && threads > 1) {
            sql_workers = static_cast<int>(integer(env_q));
            require(sql_workers >= 1 && sql_workers <= doris::max_local_query_workers,
                    "invalid SQL worker budget");
        }
        const doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json",
                                             sql_workers, prepared);
        const auto receipt = collect_day_cutoff_l2(gateway, day, inputs, out_bin, threads, sql_workers);
        std::cout << receipt.dump() << '\n';
        require(bool(std::cout), "failed writing cutoff_l2 collector receipt");
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "collect_cutoff_l2_features: " << e.what() << '\n';
        return 1;
    }
}
