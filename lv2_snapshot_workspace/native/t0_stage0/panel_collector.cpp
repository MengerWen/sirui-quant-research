#include "panel.hpp"
#include "reader.hpp"
#include <openssl/evp.h>
#include <atomic>
#include <cmath>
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

struct PanelStockInput {
    Stock stock;
    bool halted{};
    std::string sector_etf;
    PanelV4StockPriors priors{};
};

double parse_optional_positive_double(const Json& item, const char* key) {
    if (!item.contains(key) || item.at(key).is_null()) return 0.0;
    const auto& v = item.at(key);
    double out = 0.0;
    if (v.is_number()) {
        out = v.get<double>();
    } else if (v.is_string()) {
        const auto s = v.get<std::string>();
        if (s.empty() || s == "NULL" || s == "\\N" || s == "nan" || s == "NaN") return 0.0;
        out = std::stod(s);
    } else {
        throw std::runtime_error(std::string("invalid numeric field: ") + key);
    }
    return (std::isfinite(out) && out > 0.0) ? out : 0.0;
}

struct RefEtfInput {
    Stock stock;
    bool is_broad_main{};
    bool is_broad_chinext{};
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
        else if (code.starts_with("30")) group = "XSHE.chinext";
        else throw std::runtime_error("outside dual-market stock pool");
        require(item.at("trades").is_number_unsigned() && item.at("trades") <= UINT32_MAX,
                "invalid L1 trade count");
        const U trades = item.at("trades").get<U>();
        const bool halted = item.contains("halted") ? item.at("halted").get<bool>() : (trades == 0);
        const std::string sec_etf = item.value("sector_etf", std::string{});
        PanelV4StockPriors priors{};
        priors.prev_close_px = parse_optional_positive_double(item, "prev_close");
        priors.prior_t3m_rmb = parse_optional_positive_double(item, "prior_t3m_rmb");
        pool.push_back(PanelStockInput{
            Stock{code, group, trades,
                  decimal(item.at("up").get<std::string>()),
                  decimal(item.at("down").get<std::string>()),
                  item.at("st").get<bool>()},
            halted,
            sec_etf,
            priors
        });
        require(pool.size() == 1 || pool[pool.size() - 2].stock.code < code,
                "unsorted or duplicate stock");
    }
    require(!pool.empty(), "empty L1 pool");
    return pool;
}

std::vector<RefEtfInput> parse_reference_etfs(const Json& payload) {
    std::vector<RefEtfInput> etfs;
    if (!payload.contains("reference_etfs") || payload.at("reference_etfs").is_null()) return etfs;
    const auto& arr = payload.at("reference_etfs");
    require(arr.is_array(), "reference_etfs must be an array");
    etfs.reserve(arr.size());
    for (const auto& item : arr) {
        require(item.value("is_reference_etf", false), "reference ETF missing is_reference_etf=true");
        const auto code = item.at("code").get<std::string>();
        require(code.size() == 6 && code.starts_with("159") &&
                code.find_first_not_of("0123456789") == std::string::npos,
                "reference ETF must be SZSE 159xxx");
        const bool b_main = item.value("broad_main", false);
        const bool b_chi = item.value("broad_chinext", false);
        etfs.push_back(RefEtfInput{
            Stock{code, "XSHE.ref_etf", 1000, missing, missing, false},
            b_main, b_chi
        });
        require(etfs.size() == 1 || etfs[etfs.size() - 2].stock.code < code,
                "unsorted or duplicate reference_etf");
    }
    return etfs;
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
    dst.wakeup_price_pulse += src.wakeup_price_pulse;
    dst.wakeup_l10_imb += src.wakeup_l10_imb;
    dst.wakeup_off_rows += src.wakeup_off_rows;
    dst.wakeup_def_rows += src.wakeup_def_rows;
    dst.wakeup_def_only_rows += src.wakeup_def_only_rows;
    dst.wakeup_merged_off_def_rows += src.wakeup_merged_off_def_rows;
    dst.wakeup_def_near_limit += src.wakeup_def_near_limit;
    dst.wakeup_def_adverse_30s += src.wakeup_def_adverse_30s;
    dst.wakeup_def_depth_collapse += src.wakeup_def_depth_collapse;
    dst.open5m_timely_stocks += src.open5m_timely_stocks;
    dst.open5m_untimely_stocks += src.open5m_untimely_stocks;
    dst.thin_book_unlocked_buy_entries += src.thin_book_unlocked_buy_entries;
    dst.thin_book_unlocked_sell_entries += src.thin_book_unlocked_sell_entries;
    dst.thin_book_unlocked_nonzero_extra_bp += src.thin_book_unlocked_nonzero_extra_bp;
    dst.closing_auction_frames_excluded += src.closing_auction_frames_excluded;
    dst.auc_virtual_frames_used += src.auc_virtual_frames_used;
    dst.next_snap_found_count += src.next_snap_found_count;
    dst.next_snap_locf_count += src.next_snap_locf_count;
    dst.next_snap_locked_count += src.next_snap_locked_count;
    dst.next_snap_e_le_tdec_skipped += src.next_snap_e_le_tdec_skipped;
    dst.next_snap_r_le_tdec_skipped += src.next_snap_r_le_tdec_skipped;
    dst.missing_snapshot_positive_l1_stocks += src.missing_snapshot_positive_l1_stocks;
    dst.max_cont_exec_e_ns = std::max(dst.max_cont_exec_e_ns, src.max_cont_exec_e_ns);
    dst.max_next_snap_e_ns = std::max(dst.max_next_snap_e_ns, src.max_next_snap_e_ns);
    if (src.next_snap_min_e_minus_tdec_ns < dst.next_snap_min_e_minus_tdec_ns)
        dst.next_snap_min_e_minus_tdec_ns = src.next_snap_min_e_minus_tdec_ns;
    if (src.next_snap_min_r_minus_tdec_ns < dst.next_snap_min_r_minus_tdec_ns)
        dst.next_snap_min_r_minus_tdec_ns = src.next_snap_min_r_minus_tdec_ns;
}

EtfRefContext load_etf_reference_context(const doris::ResearchGateway& gateway,
                                         const std::string& day,
                                         const std::vector<RefEtfInput>& ref_etfs,
                                         int workers,
                                         Metrics& etf_metrics,
                                         U& etf_rows_loaded,
                                         int from_s = static_cast<int>(auc_seg2_end_ns / sec),
                                         int to_s = static_cast<int>(pm_auction_ns / sec)) {
    EtfRefContext ctx;
    etf_rows_loaded = 0;
    if (ref_etfs.empty()) return ctx;
    std::vector<Stock> etf_stocks;
    etf_stocks.reserve(ref_etfs.size());
    for (const auto& e : ref_etfs) etf_stocks.push_back(e.stock);
    const Pool etf_pool(etf_stocks);
    Buffers<EtfSnapshot> bufs(etf_stocks.size());
    for (std::size_t off = 0; off < etf_pool.size();) {
        const auto n = width(etf_pool.subspan(off), "etf_snapshot");
        load<EtfSnapshot>(gateway, day, "etf_snapshot", etf_pool.subspan(off, n),
                          std::span(bufs).subspan(off, n), etf_metrics, workers,
                          from_s, to_s);
        off += n;
    }
    for (std::size_t i = 0; i < ref_etfs.size(); ++i) {
        etf_rows_loaded += bufs[i].size();
        auto series = build_etf_ref_series(ref_etfs[i].stock.code, bufs[i]);
        if (ref_etfs[i].is_broad_main) ctx.broad_main.push_back(series);
        if (ref_etfs[i].is_broad_chinext) ctx.broad_chinext.push_back(series);
        ctx.by_code.emplace(ref_etfs[i].stock.code, std::move(series));
    }
    return ctx;
}

template <typename RowT, int SchemaVer>
Json collect_day_panel(const doris::ResearchGateway& gateway, const std::string& day,
                       const std::vector<PanelStockInput>& inputs,
                       const std::vector<RefEtfInput>& ref_etfs,
                       const std::filesystem::path& out_bin_path,
                       int threads, int sql_workers,
                       bool open093505_only = false) {
    const auto started = Time::now();

    Metrics etf_metrics{};
    U etf_rows_loaded = 0;
    const EtfRefContext etf_ctx = open093505_only
        ? load_etf_reference_context(
              gateway, day, ref_etfs, std::max(1, std::min(4, threads)), etf_metrics, etf_rows_loaded,
              9 * 3600 + 33 * 60, 9 * 3600 + 35 * 60 + 10)
        : load_etf_reference_context(
              gateway, day, ref_etfs, std::max(1, std::min(4, threads)), etf_metrics, etf_rows_loaded);
    const EtfRefContext* etf_ptr = !ref_etfs.empty() ? &etf_ctx : nullptr;

    std::vector<Stock> stocks;
    stocks.reserve(inputs.size());
    for (const auto& item : inputs) stocks.push_back(item.stock);
    const Pool full_pool(stocks);

    std::vector<std::pair<std::size_t, std::size_t>> batches;
    for (std::size_t offset = 0; offset < full_pool.size();) {
        const auto n = open093505_only
            ? std::min<std::size_t>(256, full_pool.size() - offset)
            : width(full_pool.subspan(offset), "snapshot_panel");
        batches.emplace_back(offset, n);
        offset += n;
    }

    std::vector<std::vector<RowT>> per_stock_rows(full_pool.size());
    std::vector<PanelDiag> per_stock_diag(full_pool.size());

    std::atomic_size_t next_batch{};
    std::atomic_bool stopped{};
    const int lanes = std::max(1, std::min(sql_workers, threads));
    const int workers = std::max(1, std::min(8, threads / lanes));
    constexpr std::size_t reserve_extra = (SchemaVer >= 4) ? 96 : ((SchemaVer == 3) ? 22 : 12);
    const int win_from_s = static_cast<int>(panel_fetch_start / sec);
    const int win_to_s = static_cast<int>(pm_auction_ns / sec);
    const std::vector<TimeIntervalSec> open093505_intervals{
        {555 * 60, 576 * 60 + 6},       // [09:15:00, 09:36:06) auction + full 5m open + 120s LOCF + 60s next_snap
        {578 * 60 + 5, 581 * 60 + 6},   // [09:38:05, 09:41:06) +5m horizon exit (09:40:05)
        {588 * 60 + 5, 591 * 60 + 6},   // [09:48:05, 09:51:06) +15m horizon exit (09:50:05)
        {633 * 60 + 5, 636 * 60 + 6},   // [10:33:05, 10:36:06) +60m horizon exit (10:35:05)
        {894 * 60, 897 * 60},           // [14:54:00, 14:57:00) 14:56:00 close exit
    };

    auto run_reduce_batch = [&](std::size_t base_off, std::size_t count,
                                Buffers<PanelSnapshot> snap_bufs, int red_workers) -> double {
        const auto reduce_t0 = Time::now();
        std::atomic_size_t local_idx{};
        auto reduce_worker = [&]() {
            for (;;) {
                const auto i = local_idx.fetch_add(1);
                if (i >= count) return;
                const std::size_t g_idx = base_off + i;
                const auto& inp = inputs[g_idx];
                bool effective_halted = inp.halted;
                if (snap_bufs[i].empty() && inp.stock.trades > 0) {
                    ++per_stock_diag[g_idx].missing_snapshot_positive_l1_stocks;
                    effective_halted = true;
                }
                auto& out_vec = per_stock_rows[g_idx];
                out_vec.reserve((SchemaVer >= 5 ? n_decision_cutoffs_v5 : n_decision_cutoffs) + reserve_extra);
                if constexpr (SchemaVer == 5) {
                    extract_stock_panel_v5(inp.stock, static_cast<std::uint32_t>(g_idx),
                                           effective_halted, snap_bufs[i],
                                           out_vec, per_stock_diag[g_idx],
                                           etf_ptr, inp.sector_etf, &inp.priors);
                    if (open093505_only) {
                        std::vector<RowT> kept;
                        kept.reserve(1);
                        for (const auto& r : out_vec) {
                            if (r.decision_at_ns == open5m_timely_cutoff_ns && r.trigger_kind == trig_grid) {
                                kept.push_back(r);
                                break;
                            }
                        }
                        out_vec.swap(kept);
                    }
                } else if constexpr (SchemaVer == 4) {
                    extract_stock_panel_v4(inp.stock, static_cast<std::uint32_t>(g_idx),
                                           effective_halted, snap_bufs[i],
                                           out_vec, per_stock_diag[g_idx],
                                           etf_ptr, inp.sector_etf, &inp.priors);
                } else if constexpr (SchemaVer == 3) {
                    extract_stock_panel_v3(inp.stock, static_cast<std::uint32_t>(g_idx),
                                           effective_halted, snap_bufs[i],
                                           out_vec, per_stock_diag[g_idx],
                                           etf_ptr, inp.sector_etf);
                } else {
                    extract_stock_panel(inp.stock, static_cast<std::uint32_t>(g_idx),
                                        effective_halted, snap_bufs[i],
                                        out_vec, per_stock_diag[g_idx],
                                        etf_ptr, inp.sector_etf);
                }
                std::vector<PanelSnapshot>().swap(snap_bufs[i]);
            }
        };
        std::vector<std::future<void>> helpers;
        for (int w = 1; w < red_workers; ++w)
            helpers.push_back(std::async(std::launch::async, reduce_worker));
        reduce_worker();
        for (auto& h : helpers) h.get();
        return elapsed(reduce_t0);
    };

    auto run_lane = [&]() -> Json {
        Metrics m;
        const bool overlap_reduce = (lanes == 1 && workers >= 2);
        const int load_workers = overlap_reduce ? std::max(1, workers - 2) : workers;
        const int red_workers = overlap_reduce ? std::max(1, std::min(2, workers - load_workers)) : workers;
        std::future<double> pending_reduce;
        try {
            while (!stopped.load()) {
                const auto b_idx = next_batch.fetch_add(1);
                if (b_idx >= batches.size()) break;
                const auto [base_off, count] = batches[b_idx];
                const Pool sub_pool = full_pool.subspan(base_off, count);

                Buffers<PanelSnapshot> snap_bufs(count);
                // Strictly [09:15:00, 14:57:00) open upper bound: captures virtual opening call auction
                // and excludes 14:57-15:00 closing call auction frames completely.
                if (open093505_only) {
                    load_with_intervals<PanelSnapshot>(
                        gateway, day, "snapshot_panel", base_off, sub_pool,
                        std::span(snap_bufs), m, load_workers, win_from_s, win_to_s,
                        [&](std::size_t, std::size_t) { return open093505_intervals; });
                } else {
                    load<PanelSnapshot>(gateway, day, "snapshot_panel", sub_pool,
                                        std::span(snap_bufs), m, load_workers,
                                        win_from_s, win_to_s);
                }

                if (overlap_reduce) {
                    if (pending_reduce.valid()) m.reduce_s += pending_reduce.get();
                    pending_reduce = std::async(std::launch::async, run_reduce_batch,
                                                base_off, count, std::move(snap_bufs), red_workers);
                } else {
                    m.reduce_s += run_reduce_batch(base_off, count, std::move(snap_bufs), red_workers);
                }
            }
            if (pending_reduce.valid()) m.reduce_s += pending_reduce.get();
        } catch (...) {
            stopped.store(true);
            if (pending_reduce.valid()) {
                try { (void)pending_reduce.get(); } catch (...) {}
            }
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
    if (open093505_only) {
        require(total_rows == full_pool.size(), "open093505_only must emit exactly one row per stock");
    } else {
        const std::size_t min_grid = (SchemaVer >= 5) ? n_decision_cutoffs_v5 : n_decision_cutoffs;
        require(total_rows >= full_pool.size() * min_grid, "missing fixed grid rows");
    }
    require(total_diag.missing_snapshot_positive_l1_stocks <= 10,
            "too many stocks with positive L1 trades missing snapshot stream");
    require(total_diag.max_cont_exec_e_ns < pm_auction_ns, "continuous exec frame reached 14:57:00");
    require(total_diag.max_next_snap_e_ns < pm_auction_ns, "next_snap frame reached 14:57:00");

    std::vector<RowT> merged;
    merged.reserve(total_rows);
    for (std::size_t i = 0; i < full_pool.size(); ++i) {
        merged.insert(merged.end(), per_stock_rows[i].begin(), per_stock_rows[i].end());
        std::vector<RowT>().swap(per_stock_rows[i]);
    }

    const std::size_t byte_len = merged.size() * sizeof(RowT);
    const std::string payload_sha = sha256_hex(merged.data(), byte_len);

    {
        std::ofstream out(out_bin_path, std::ios::binary | std::ios::trunc);
        require(bool(out), "failed opening temporary binary output");
        out.write(reinterpret_cast<const char*>(merged.data()), static_cast<std::streamsize>(byte_len));
        out.flush();
        require(bool(out), "failed flushing temporary binary output");
    }

    const I min_e_diff = (total_diag.next_snap_found_count > 0) ? total_diag.next_snap_min_e_minus_tdec_ns : 0;
    const I min_r_diff = (total_diag.next_snap_found_count > 0) ? total_diag.next_snap_min_r_minus_tdec_ns : 0;

    return {
        {"date", day},
        {"stocks", full_pool.size()},
        {"reference_etf_count", ref_etfs.size()},
        {"etf_ref_rows_loaded", etf_rows_loaded},
        {"schema_version", SchemaVer},
        {"panel_rows", merged.size()},
        {"row_bytes", sizeof(RowT)},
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
            {"wakeup_price_pulse", total_diag.wakeup_price_pulse},
            {"wakeup_l10_imb", total_diag.wakeup_l10_imb},
            {"wakeup_off_rows", total_diag.wakeup_off_rows},
            {"wakeup_def_rows", total_diag.wakeup_def_rows},
            {"wakeup_def_only_rows", total_diag.wakeup_def_only_rows},
            {"wakeup_merged_off_def_rows", total_diag.wakeup_merged_off_def_rows},
            {"wakeup_def_near_limit", total_diag.wakeup_def_near_limit},
            {"wakeup_def_adverse_30s", total_diag.wakeup_def_adverse_30s},
            {"wakeup_def_depth_collapse", total_diag.wakeup_def_depth_collapse},
            {"open5m_timely_stocks", total_diag.open5m_timely_stocks},
            {"open5m_untimely_stocks", total_diag.open5m_untimely_stocks},
            {"thin_book_unlocked_buy_entries", total_diag.thin_book_unlocked_buy_entries},
            {"thin_book_unlocked_sell_entries", total_diag.thin_book_unlocked_sell_entries},
            {"thin_book_unlocked_nonzero_extra_bp", total_diag.thin_book_unlocked_nonzero_extra_bp},
            {"closing_auction_frames_excluded", total_diag.closing_auction_frames_excluded},
            {"auc_virtual_frames_used", total_diag.auc_virtual_frames_used},
            {"next_snap_found_count", total_diag.next_snap_found_count},
            {"next_snap_locf_count", total_diag.next_snap_locf_count},
            {"next_snap_locked_count", total_diag.next_snap_locked_count},
            {"next_snap_e_le_tdec_skipped", total_diag.next_snap_e_le_tdec_skipped},
            {"next_snap_r_le_tdec_skipped", total_diag.next_snap_r_le_tdec_skipped},
            {"missing_snapshot_positive_l1_stocks", total_diag.missing_snapshot_positive_l1_stocks},
            {"max_cont_exec_e_ns", total_diag.max_cont_exec_e_ns},
            {"max_next_snap_e_ns", total_diag.max_next_snap_e_ns},
            {"next_snap_min_e_minus_tdec_ns", min_e_diff},
            {"next_snap_min_r_minus_tdec_ns", min_r_diff},
        }},
        {"etf_telemetry", telemetry_json(etf_metrics)},
        {"telemetry", telemetry_rows},
        {"wall_s", elapsed(started)},
    };
}

} // namespace
} // namespace t0

int main(int argc, char** argv) {
    using namespace t0;
    try {
        int schema_ver = 2;
        bool open093505_only = false;
        int argi = 1;
        if (argc > 1 && std::string(argv[1]) == "--v5-open093505") {
            schema_ver = 5;
            open093505_only = true;
            ++argi;
        } else if (argc > 1 && std::string(argv[1]) == "--v5") {
            schema_ver = 5;
            ++argi;
        } else if (argc > 1 && std::string(argv[1]) == "--v4") {
            schema_ver = 4;
            ++argi;
        } else if (argc > 1 && std::string(argv[1]) == "--v3") {
            schema_ver = 3;
            ++argi;
        }
        require(argc - argi == 2 || argc - argi == 3,
                "usage: collect_fullday_snapshot_panel [--v3|--v4|--v5|--v5-open093505] THREADS OUT_BIN [PREPARED_MYSQL] < request.json");
        const int threads = static_cast<int>(integer(argv[argi]));
        require(threads == 1 || threads == 2 || threads == 4 || threads == 6 ||
                threads == 8 || threads == 12 || threads == 16,
                "invalid worker budget");
        const std::filesystem::path out_bin(argv[argi + 1]);
        const std::string prepared =
            (argc - argi == 3) ? std::filesystem::canonical(argv[argi + 2]).string() : std::string{};
        const auto request = Json::parse(std::cin);
        const auto day = request.at("date").get<std::string>();
        validate_day(day);
        const auto inputs = parse_panel_universe(request);
        const auto ref_etfs = parse_reference_etfs(request);

        int sql_workers = (threads == 1) ? 1 : 2;
        if (const char* env_q = std::getenv("SIRUI_STAGE0_SQL_WORKERS"); env_q && *env_q && threads > 1) {
            sql_workers = static_cast<int>(integer(env_q));
            require(sql_workers >= 1 && sql_workers <= doris::max_local_query_workers,
                    "invalid SQL worker budget");
        }
        const doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json",
                                             sql_workers, prepared);
        const auto receipt =
            (schema_ver == 5)
                ? collect_day_panel<PanelRowV4, 5>(gateway, day, inputs, ref_etfs, out_bin, threads, sql_workers, open093505_only)
                : ((schema_ver == 4)
                       ? collect_day_panel<PanelRowV4, 4>(gateway, day, inputs, ref_etfs, out_bin, threads, sql_workers)
                       : ((schema_ver == 3)
                              ? collect_day_panel<PanelRowV3, 3>(gateway, day, inputs, ref_etfs, out_bin, threads, sql_workers)
                              : collect_day_panel<PanelRow, 2>(gateway, day, inputs, ref_etfs, out_bin, threads, sql_workers)));
        std::cout << receipt.dump() << '\n';
        require(bool(std::cout), "failed writing panel collector receipt");
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "collect_fullday_snapshot_panel: " << e.what() << '\n';
        return 1;
    }
}
