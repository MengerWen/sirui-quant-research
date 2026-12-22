#include "panel.hpp"
#include "reader.hpp"
#include <openssl/evp.h>
#include <atomic>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <mutex>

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

struct PanelStockInput {
    Stock stock;
    bool halted{};
};

std::vector<PanelStockInput> parse_panel_universe(const Json& payload) {
    std::vector<PanelStockInput> pool;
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
        else if (code.starts_with("300")) group = "XSHE.chinext";
        else throw std::runtime_error("outside dual-market stock pool");
        require(item.at("trades").is_number_unsigned() && item.at("trades") <= UINT32_MAX,
                "invalid L1 trade count");
        const U trades = item.at("trades").get<U>();
        const bool halted = item.contains("halted") ? item.at("halted").get<bool>() : (trades == 0);
        pool.push_back(PanelStockInput{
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

void add_diag(PanelDiag& dst, const PanelDiag& src) {
    dst.raw_rows += src.raw_rows;
    dst.r_null_dropped += src.r_null_dropped;
    dst.r_other_day_dropped += src.r_other_day_dropped;
    dst.stale_oop_dropped += src.stale_oop_dropped;
    dst.r_frontier_rows += src.r_frontier_rows;
    dst.e_clean_rows += src.e_clean_rows;
    dst.e_conflicts += src.e_conflicts;
    dst.r_conflicts += src.r_conflicts;
    dst.volume_resets += src.volume_resets;
    dst.grid_rows += src.grid_rows;
    dst.wakeup_rows += src.wakeup_rows;
    dst.wakeup_turnover += src.wakeup_turnover;
    dst.wakeup_cancel += src.wakeup_cancel;
    dst.wakeup_l10_imb += src.wakeup_l10_imb;
}

Json collect_day_panel(const doris::ResearchGateway& gateway, const std::string& day,
                       const std::vector<PanelStockInput>& inputs,
                       const std::filesystem::path& out_bin_path,
                       int threads, int sql_workers) {
    const auto started = Time::now();
    std::vector<Stock> stocks;
    stocks.reserve(inputs.size());
    for (const auto& item : inputs) stocks.push_back(item.stock);
    const Pool full_pool(stocks);

    std::vector<std::pair<std::size_t, std::size_t>> batches;
    for (std::size_t offset = 0; offset < full_pool.size();) {
        const auto n = width(full_pool.subspan(offset), "snapshot_panel_flow");
        batches.emplace_back(offset, n);
        offset += n;
    }

    std::vector<std::vector<PanelRow>> per_stock_rows(full_pool.size());
    std::vector<PanelDiag> per_stock_diag(full_pool.size());

    std::atomic_size_t next_batch{};
    std::atomic_bool stopped{};
    const int lanes = std::max(1, std::min(sql_workers, threads));
    const int workers = std::max(1, std::min(4, threads / lanes));

    auto run_lane = [&]() -> Json {
        Metrics m;
        try {
            while (!stopped.load()) {
                const auto b_idx = next_batch.fetch_add(1);
                if (b_idx >= batches.size()) break;
                const auto [base_off, count] = batches[b_idx];
                const Pool sub_pool = full_pool.subspan(base_off, count);

                Buffers<PanelFlowRow> flow_bufs(count);
                load<PanelFlowRow>(gateway, day, "snapshot_panel_flow", sub_pool,
                                   std::span(flow_bufs), m, workers,
                                   static_cast<int>(panel_fetch_start / sec),
                                   static_cast<int>(close / sec + 1));

                const auto grid_windows = fixed_grid_book_windows();
                Buffers<PanelBookRow> book_bufs(count);
                load_intervals<PanelBookRow>(gateway, day, "snapshot_panel_book", sub_pool,
                                             std::span(book_bufs), m, workers,
                                             std::span<const std::pair<int, int>>(grid_windows));

                // Collect only uncovered extra 1s timestamps (wakeups & stale illiquid quotes), zero gap merging.
                const auto prep_t0 = Time::now();
                std::vector<std::vector<int>> per_stock_extra(count);
                std::atomic_size_t sec_idx{};
                auto sec_worker = [&]() {
                    for (;;) {
                        const auto i = sec_idx.fetch_add(1);
                        if (i >= count) return;
                        const std::size_t g_idx = base_off + i;
                        const auto& inp = inputs[g_idx];
                        require(!flow_bufs[i].empty() || !inp.stock.trades,
                                "missing snapshot stream for stock with positive L1 trades");
                        collect_needed_book_seconds(inp.stock, inp.halted, flow_bufs[i],
                                                    std::span<const std::pair<int, int>>(grid_windows),
                                                    per_stock_extra[i]);
                    }
                };
                {
                    std::vector<std::future<void>> helpers;
                    for (int w = 1; w < workers; ++w)
                        helpers.push_back(std::async(std::launch::async, sec_worker));
                    sec_worker();
                    for (auto& h : helpers) h.get();
                }
                m.reduce_s += elapsed(prep_t0);

                // Query exact 1-second intervals in bounded sub-slices (<= 40 intervals per SQL, zero gap expansion).
                constexpr std::size_t max_sql_intervals = 40;
                for (std::size_t s_begin = 0; s_begin < count;) {
                    while (s_begin < count && per_stock_extra[s_begin].empty()) ++s_begin;
                    if (s_begin >= count) break;
                    std::vector<int> union_secs;
                    std::size_t s_end = s_begin;
                    while (s_end < count) {
                        std::vector<int> trial = union_secs;
                        trial.insert(trial.end(), per_stock_extra[s_end].begin(), per_stock_extra[s_end].end());
                        const auto trial_iv = exact_second_intervals(trial);
                        if (s_end > s_begin && trial_iv.size() > max_sql_intervals) break;
                        union_secs = std::move(trial);
                        ++s_end;
                    }
                    const auto exact_ivs = exact_second_intervals(std::move(union_secs));
                    for (std::size_t iv_off = 0; iv_off < exact_ivs.size(); iv_off += max_sql_intervals) {
                        const std::size_t iv_cnt = std::min(max_sql_intervals, exact_ivs.size() - iv_off);
                        load_intervals<PanelBookRow>(
                            gateway, day, "snapshot_panel_book",
                            sub_pool.subspan(s_begin, s_end - s_begin),
                            std::span(book_bufs).subspan(s_begin, s_end - s_begin),
                            m, workers,
                            std::span<const std::pair<int, int>>(exact_ivs).subspan(iv_off, iv_cnt));
                    }
                    s_begin = s_end;
                }

                const auto reduce_t0 = Time::now();
                std::atomic_size_t local_idx{};
                auto reduce_worker = [&]() {
                    for (;;) {
                        const auto i = local_idx.fetch_add(1);
                        if (i >= count) return;
                        const std::size_t g_idx = base_off + i;
                        const auto& inp = inputs[g_idx];
                        auto& out_vec = per_stock_rows[g_idx];
                        out_vec.reserve(n_decision_cutoffs + 2);
                        extract_stock_panel_split(inp.stock, static_cast<std::uint32_t>(g_idx),
                                                  inp.halted, flow_bufs[i], book_bufs[i],
                                                  out_vec, per_stock_diag[g_idx]);
                        std::vector<PanelFlowRow>().swap(flow_bufs[i]);
                        std::vector<PanelBookRow>().swap(book_bufs[i]);
                    }
                };
                std::vector<std::future<void>> helpers;
                for (int w = 1; w < workers; ++w)
                    helpers.push_back(std::async(std::launch::async, reduce_worker));
                reduce_worker();
                for (auto& h : helpers) h.get();
                m.reduce_s += elapsed(reduce_t0);
            }
        } catch (...) {
            stopped.store(true);
            throw;
        }
        return telemetry_json(m);
    };

    auto telemetry_rows = Json::array();
    std::vector<std::future<Json>> extra_lanes;
    for (int l = 1; l < lanes; ++l)
        extra_lanes.push_back(std::async(std::launch::async, run_lane));
    telemetry_rows.push_back(run_lane());
    for (auto& f : extra_lanes) telemetry_rows.push_back(f.get());

    PanelDiag total_diag{};
    std::size_t total_rows = 0;
    for (std::size_t i = 0; i < full_pool.size(); ++i) {
        add_diag(total_diag, per_stock_diag[i]);
        total_rows += per_stock_rows[i].size();
    }
    require(total_rows >= full_pool.size() * n_decision_cutoffs, "missing fixed grid rows");

    std::vector<PanelRow> merged;
    merged.reserve(total_rows);
    for (std::size_t i = 0; i < full_pool.size(); ++i) {
        merged.insert(merged.end(), per_stock_rows[i].begin(), per_stock_rows[i].end());
        std::vector<PanelRow>().swap(per_stock_rows[i]);
    }

    const std::size_t byte_len = merged.size() * sizeof(PanelRow);
    const std::string payload_sha = sha256_hex(merged.data(), byte_len);

    {
        std::ofstream out(out_bin_path, std::ios::binary | std::ios::trunc);
        require(bool(out), "failed opening temporary binary output");
        out.write(reinterpret_cast<const char*>(merged.data()), static_cast<std::streamsize>(byte_len));
        out.flush();
        require(bool(out), "failed flushing temporary binary output");
    }

    return {
        {"date", day},
        {"stocks", full_pool.size()},
        {"panel_rows", merged.size()},
        {"row_bytes", sizeof(PanelRow)},
        {"binary_bytes", byte_len},
        {"binary_sha256", payload_sha},
        {"diagnostics", {
            {"raw_rows", total_diag.raw_rows},
            {"r_null_dropped", total_diag.r_null_dropped},
            {"r_other_day_dropped", total_diag.r_other_day_dropped},
            {"stale_oop_dropped", total_diag.stale_oop_dropped},
            {"r_frontier_rows", total_diag.r_frontier_rows},
            {"e_clean_rows", total_diag.e_clean_rows},
            {"e_conflicts", total_diag.e_conflicts},
            {"r_conflicts", total_diag.r_conflicts},
            {"volume_resets", total_diag.volume_resets},
            {"grid_rows", total_diag.grid_rows},
            {"wakeup_rows", total_diag.wakeup_rows},
            {"wakeup_turnover", total_diag.wakeup_turnover},
            {"wakeup_cancel", total_diag.wakeup_cancel},
            {"wakeup_l10_imb", total_diag.wakeup_l10_imb},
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
                "usage: collect_fullday_snapshot_panel THREADS OUT_BIN [PREPARED_MYSQL] < request.json");
        const int threads = static_cast<int>(integer(argv[1]));
        require(threads == 1 || threads == 2 || threads == 4 || threads == 6 ||
                threads == 8 || threads == 12 || threads == 16,
                "invalid worker budget");
        const std::filesystem::path out_bin(argv[2]);
        const std::string prepared = (argc == 4) ? std::filesystem::canonical(argv[3]).string() : std::string{};
        const auto request = Json::parse(std::cin);
        const auto day = request.at("date").get<std::string>();
        validate_day(day);
        const auto inputs = parse_panel_universe(request);

        int sql_workers = (threads == 1) ? 1 : 2;
        if (const char* env_q = std::getenv("SIRUI_STAGE0_SQL_WORKERS"); env_q && *env_q && threads > 1) {
            sql_workers = static_cast<int>(integer(env_q));
            require(sql_workers >= 1 && sql_workers <= 6, "invalid SQL worker budget");
        }
        const doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json",
                                             sql_workers, prepared);
        const auto receipt = collect_day_panel(gateway, day, inputs, out_bin, threads, sql_workers);
        std::cout << receipt.dump() << '\n';
        require(bool(std::cout), "failed writing panel collector receipt");
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "collect_fullday_snapshot_panel: " << e.what() << '\n';
        return 1;
    }
}
