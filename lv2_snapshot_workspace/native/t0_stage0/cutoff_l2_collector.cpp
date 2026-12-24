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

struct DecisionBinRec {
    std::uint32_t code_idx{};
    std::uint8_t slot_id{};
    std::uint8_t trigger_kind{};
    std::uint16_t pad{};
    std::int64_t decision_at_ns{};
};
static_assert(sizeof(DecisionBinRec) == 16, "DecisionBinRec binary ABI must be 16 bytes");

std::vector<std::vector<L2DecisionTarget>> load_decisions_bin(const std::filesystem::path& path,
                                                              std::size_t n_stocks,
                                                              std::size_t& total_decisions) {
    std::ifstream in(path, std::ios::binary | std::ios::ate);
    require(bool(in), "failed opening decisions binary file");
    const auto sz = in.tellg();
    require(sz >= 0 && static_cast<std::size_t>(sz) % sizeof(DecisionBinRec) == 0,
            "decisions binary size not a multiple of 16 bytes");
    const std::size_t count = static_cast<std::size_t>(sz) / sizeof(DecisionBinRec);
    std::vector<DecisionBinRec> recs(count);
    in.seekg(0, std::ios::beg);
    if (count > 0) {
        in.read(reinterpret_cast<char*>(recs.data()), static_cast<std::streamsize>(sz));
        require(bool(in), "failed reading decisions binary payload");
    }
    std::vector<std::vector<L2DecisionTarget>> by_stock(n_stocks);
    for (const auto& r : recs) {
        require(r.code_idx < n_stocks, "decision record code_idx out of bounds");
        require(r.slot_id < n_decision_cutoffs, "decision record slot_id out of bounds");
        require(r.decision_at_ns >= am_open_ns && r.decision_at_ns <= pm_wake_max_ns,
                "decision record decision_at_ns out of continuous bounds");
        by_stock[r.code_idx].push_back(L2DecisionTarget{r.decision_at_ns, r.slot_id, r.trigger_kind});
    }
    total_decisions = 0;
    for (auto& vec : by_stock) {
        std::sort(vec.begin(), vec.end(), [](const L2DecisionTarget& a, const L2DecisionTarget& b) {
            return a.decision_at_ns < b.decision_at_ns;
        });
        for (std::size_t i = 1; i < vec.size(); ++i) {
            require(vec[i].decision_at_ns > vec[i - 1].decision_at_ns,
                    "duplicate decision_at_ns in decisions binary");
        }
        total_decisions += vec.size();
    }
    return by_stock;
}

void merge_metrics(Metrics& tot, const Metrics& sub) {
    tot.sql.query_count += sub.sql.query_count;
    tot.sql.read_rows += sub.sql.read_rows;
    tot.sql.bytes_read += sub.sql.bytes_read;
    tot.sql.max_completed_query_rows = std::max(tot.sql.max_completed_query_rows, sub.sql.max_completed_query_rows);
    tot.sql.max_completed_query_bytes = std::max(tot.sql.max_completed_query_bytes, sub.sql.max_completed_query_bytes);
    tot.sql.sql_first_byte_seconds += sub.sql.sql_first_byte_seconds;
    tot.sql.transfer_after_first_byte_seconds += sub.sql.transfer_after_first_byte_seconds;
    tot.sql.sql_lock_wait_seconds += sub.sql.sql_lock_wait_seconds;
    tot.sql.trading_window_wait_seconds += sub.sql.trading_window_wait_seconds;
    tot.sql.dispatch_wait_seconds += sub.sql.dispatch_wait_seconds;
    tot.sql.drain_seconds += sub.sql.drain_seconds;
    tot.parse_s += sub.parse_s;
    tot.reduce_s += sub.reduce_s;
    tot.splits += sub.splits;
    tot.retained += sub.retained;
    tot.max_stock_rows = std::max(tot.max_stock_rows, sub.max_stock_rows);
}

std::vector<TimeIntervalSec> build_union_intervals(
    const std::vector<std::vector<L2DecisionTarget>>& decisions,
    std::size_t base_off, std::size_t cnt, int lookback_s,
    int floor_s, int ceil_s, std::size_t max_intervals = 48) {
    std::vector<TimeIntervalSec> raw;
    std::size_t est = 0;
    for (std::size_t i = 0; i < cnt; ++i) est += decisions[base_off + i].size();
    raw.reserve(est);
    for (std::size_t i = 0; i < cnt; ++i) {
        for (const auto& tgt : decisions[base_off + i]) {
            const int s = std::max(floor_s, static_cast<int>((tgt.decision_at_ns - static_cast<I>(lookback_s) * sec) / sec));
            const int e = std::min(ceil_s, static_cast<int>((tgt.decision_at_ns + sec - 1) / sec));
            if (s < e) raw.push_back(TimeIntervalSec{s, e});
        }
    }
    return merge_time_intervals_sec(std::move(raw), max_intervals);
}

double total_interval_seconds(const std::vector<TimeIntervalSec>& ivs) {
    long long s = 0;
    for (const auto& iv : ivs) s += (iv.end_s - iv.start_s);
    return static_cast<double>(s);
}

void add_diag(CutoffL2Diag& dst, const CutoffL2Diag& src) {
    dst.raw_orders += src.raw_orders;
    dst.raw_trades += src.raw_trades;
    dst.raw_cancels += src.raw_cancels;
    dst.r_null_or_other_dropped += src.r_null_or_other_dropped;
    dst.r_late_dropped += src.r_late_dropped;
    dst.xshg_cushion_dropped += src.xshg_cushion_dropped;
    dst.xshg_active_parents_reconstructed += src.xshg_active_parents_reconstructed;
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

Json collect_day_l2_v3(const doris::ResearchGateway& gateway, const std::string& day,
                       const std::vector<L2StockInput>& inputs,
                       const std::vector<std::vector<L2DecisionTarget>>& decisions,
                       std::size_t expected_total_rows,
                       const std::filesystem::path& out_bin_path,
                       int threads, int sql_workers) {
    const auto started = Time::now();
    std::vector<Stock> stocks;
    stocks.reserve(inputs.size());
    for (const auto& item : inputs) stocks.push_back(item.stock);
    const Pool full_pool(stocks);

    const int ord_from_s = static_cast<int>(am_open_ns / sec) - 75;
    const int trd_from_s = static_cast<int>(am_open_ns / sec) - 60;
    const int all_to_s = static_cast<int>(pm_wake_max_ns / sec); // 14:55:00 = 53700

    // Code-prefix-isolated adaptive chunks sized for the heaviest table (cutoff_order)
    // using each chunk's merged union-interval coverage against a calibrated 64 MiB safe budget.
    constexpr double cont_day_s = 13800.0;
    constexpr double order_full_day_trade_budget = 380'000.0;
    constexpr std::size_t max_chunk_stocks_selective = 16;
    constexpr std::size_t max_chunk_stocks_dense = 96;

    std::vector<std::pair<std::size_t, std::size_t>> chunks;
    double sum_cov_ord_s = 0.0;
    for (std::size_t off = 0; off < full_pool.size();) {
        const std::string pfx = full_pool[off].code.substr(0, 2);
        std::size_t cnt = 1;
        double sum_trd = static_cast<double>(std::max<U>(full_pool[off].trades, 2000));
        double cur_cov_s = total_interval_seconds(
            build_union_intervals(decisions, off, 1, 75, ord_from_s, all_to_s));
        while (off + cnt < full_pool.size()) {
            const auto& nxt = full_pool[off + cnt];
            if (nxt.code.substr(0, 2) != pfx) break;
            const auto cand_iv = build_union_intervals(decisions, off, cnt + 1, 75, ord_from_s, all_to_s);
            const double cand_cov_s = total_interval_seconds(cand_iv);
            const double cand_ratio = std::max(0.10, cand_cov_s / cont_day_s);
            const std::size_t cap = (cand_ratio >= 0.70) ? max_chunk_stocks_dense : max_chunk_stocks_selective;
            const double cand_trd = sum_trd + static_cast<double>(std::max<U>(nxt.trades, 2000));
            if (cnt >= cap || cand_trd * cand_ratio > order_full_day_trade_budget) break;
            sum_trd = cand_trd;
            cur_cov_s = cand_cov_s;
            ++cnt;
        }
        sum_cov_ord_s += cur_cov_s;
        chunks.emplace_back(off, cnt);
        off += cnt;
    }

    std::vector<std::vector<CutoffL2Row>> per_stock_rows(full_pool.size());
    std::vector<CutoffL2Diag> per_stock_diag(full_pool.size());

    const int lanes = std::max(1, std::min(sql_workers, threads));
    const int workers = std::max(1, std::min(8, threads / lanes));
    const bool overlap_reduce = (lanes == 1 && workers >= 2);
    const int load_workers = overlap_reduce ? std::max(1, workers - 2) : workers;
    const int red_workers = overlap_reduce ? std::max(1, std::min(2, workers - load_workers)) : workers;

    Metrics m_ord{}, m_trd{}, m_can{};
    std::atomic_size_t next_chunk{};
    std::atomic_bool stopped{};

    auto ord_iv_fn = [&](std::size_t b_off, std::size_t b_cnt) {
        return build_union_intervals(decisions, b_off, b_cnt, 75, ord_from_s, all_to_s);
    };
    auto tc_iv_fn = [&](std::size_t b_off, std::size_t b_cnt) {
        return build_union_intervals(decisions, b_off, b_cnt, 60, trd_from_s, all_to_s);
    };

    auto run_reduce_chunk = [&](std::size_t off, std::size_t cnt,
                                Buffers<CutoffL2Event> ord_bufs,
                                Buffers<CutoffL2Event> trd_bufs,
                                Buffers<CutoffL2Event> can_bufs) -> double {
        const auto rt0 = Time::now();
        std::atomic_size_t local_i{};
        auto worker_fn = [&]() {
            for (;;) {
                const auto li = local_i.fetch_add(1);
                if (li >= cnt) return;
                const std::size_t g_idx = off + li;
                const auto& inp = inputs[g_idx];
                auto& out_vec = per_stock_rows[g_idx];
                out_vec.reserve(decisions[g_idx].size());
                extract_stock_l2_windows(inp.stock, static_cast<std::uint32_t>(g_idx),
                                         inp.halted, decisions[g_idx],
                                         ord_bufs[li], trd_bufs[li], can_bufs[li],
                                         out_vec, per_stock_diag[g_idx]);
                std::vector<CutoffL2Event>().swap(ord_bufs[li]);
                std::vector<CutoffL2Event>().swap(trd_bufs[li]);
                std::vector<CutoffL2Event>().swap(can_bufs[li]);
            }
        };
        std::vector<std::future<void>> helpers;
        for (int w = 1; w < red_workers; ++w)
            helpers.push_back(std::async(std::launch::async, worker_fn));
        worker_fn();
        for (auto& h : helpers) h.get();
        return elapsed(rt0);
    };

    struct LaneMetrics { Metrics ord, trd, can; };
    auto run_lane = [&]() -> LaneMetrics {
        LaneMetrics lm{};
        std::future<double> pending_reduce;
        try {
            while (!stopped.load()) {
                const auto ci = next_chunk.fetch_add(1);
                if (ci >= chunks.size()) break;
                const auto [off, cnt] = chunks[ci];
                const Pool sub_pool = full_pool.subspan(off, cnt);

                Buffers<CutoffL2Event> ord_bufs(cnt);
                Buffers<CutoffL2Event> trd_bufs(cnt);
                Buffers<CutoffL2Event> can_bufs(cnt);

                load_with_intervals<CutoffL2Event>(
                    gateway, day, "cutoff_order", off, sub_pool,
                    std::span(ord_bufs), lm.ord, load_workers, ord_from_s, all_to_s, ord_iv_fn);
                load_with_intervals<CutoffL2Event>(
                    gateway, day, "cutoff_trade", off, sub_pool,
                    std::span(trd_bufs), lm.trd, load_workers, trd_from_s, all_to_s, tc_iv_fn);
                load_with_intervals<CutoffL2Event>(
                    gateway, day, "cutoff_cancel", off, sub_pool,
                    std::span(can_bufs), lm.can, load_workers, trd_from_s, all_to_s, tc_iv_fn);

                if (overlap_reduce) {
                    if (pending_reduce.valid()) lm.ord.reduce_s += pending_reduce.get();
                    pending_reduce = std::async(std::launch::async, run_reduce_chunk, off, cnt,
                                                std::move(ord_bufs), std::move(trd_bufs), std::move(can_bufs));
                } else {
                    lm.ord.reduce_s += run_reduce_chunk(off, cnt,
                                                        std::move(ord_bufs), std::move(trd_bufs), std::move(can_bufs));
                }
            }
            if (pending_reduce.valid()) lm.ord.reduce_s += pending_reduce.get();
        } catch (...) {
            stopped.store(true);
            if (pending_reduce.valid()) {
                try { (void)pending_reduce.get(); } catch (...) {}
            }
            throw;
        }
        return lm;
    };

    std::vector<std::future<LaneMetrics>> futs;
    for (int l = 1; l < lanes; ++l) futs.push_back(std::async(std::launch::async, run_lane));
    auto main_lm = run_lane();
    merge_metrics(m_ord, main_lm.ord);
    merge_metrics(m_trd, main_lm.trd);
    merge_metrics(m_can, main_lm.can);
    for (auto& f : futs) {
        const auto sub_lm = f.get();
        merge_metrics(m_ord, sub_lm.ord);
        merge_metrics(m_trd, sub_lm.trd);
        merge_metrics(m_can, sub_lm.can);
    }

    auto telemetry_rows = Json::array();
    telemetry_rows.push_back({
        {"order", telemetry_json(m_ord)},
        {"trade", telemetry_json(m_trd)},
        {"cancel", telemetry_json(m_can)},
    });

    CutoffL2Diag total_diag{};
    std::size_t total_rows = 0;
    for (std::size_t i = 0; i < full_pool.size(); ++i) {
        add_diag(total_diag, per_stock_diag[i]);
        total_rows += per_stock_rows[i].size();
    }
    require(total_rows == expected_total_rows, "L2 v3 row count mismatch against input decisions");
    require(total_diag.max_l2_e_ns < pm_auction_ns, "L2 v3 event reached 14:57:00");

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
        require(bool(out), "failed opening temporary l2_v3 binary output");
        out.write(reinterpret_cast<const char*>(merged.data()), static_cast<std::streamsize>(byte_len));
        out.flush();
        require(bool(out), "failed flushing temporary l2_v3 binary output");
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
    const double mean_cov_pct =
        chunks.empty() ? 0.0 : (100.0 * (sum_cov_ord_s / static_cast<double>(chunks.size())) / cont_day_s);

    return {
        {"date", day},
        {"schema_version", 3},
        {"stocks", full_pool.size()},
        {"batches", chunks.size() * 3},
        {"cutoff_l2_rows", merged.size()},
        {"row_bytes", sizeof(CutoffL2Row)},
        {"binary_bytes", byte_len},
        {"binary_sha256", payload_sha},
        {"total_queries", total_queries},
        {"total_raw_rows", total_raw_rows},
        {"total_raw_bytes", total_raw_bytes},
        {"total_splits", total_splits},
        {"mean_batch_union_coverage_pct", mean_cov_pct},
        {"diagnostics", {
            {"raw_orders", total_diag.raw_orders},
            {"raw_trades", total_diag.raw_trades},
            {"raw_cancels", total_diag.raw_cancels},
            {"r_null_or_other_dropped", total_diag.r_null_or_other_dropped},
            {"r_late_dropped", total_diag.r_late_dropped},
            {"xshg_cushion_dropped", total_diag.xshg_cushion_dropped},
            {"xshg_active_parents_reconstructed", total_diag.xshg_active_parents_reconstructed},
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

Json collect_day_cutoff_l2(const doris::ResearchGateway& gateway, const std::string& day,
                           const std::vector<L2StockInput>& inputs,
                           const std::filesystem::path& out_bin_path,
                           int threads, int sql_workers) {
    const auto started = Time::now();
    std::vector<Stock> stocks;
    stocks.reserve(inputs.size());
    for (const auto& item : inputs) stocks.push_back(item.stock);
    const Pool full_pool(stocks);

    // Partition each table independently to its own 64 MiB adaptive code-range page budget
    // so trade (~2x wider) and cancel (~5x wider) avoid unnecessary query round-trips.
    auto make_batches = [&](View tbl) {
        std::vector<std::pair<std::size_t, std::size_t>> b;
        for (std::size_t offset = 0; offset < full_pool.size();) {
            const auto n = width(full_pool.subspan(offset), tbl);
            b.emplace_back(offset, n);
            offset += n;
        }
        return b;
    };
    const auto ord_batches = make_batches("cutoff_order");
    const auto trd_batches = make_batches("cutoff_trade");
    const auto can_batches = make_batches("cutoff_cancel");

    Buffers<CutoffL2Event> ord_bufs(full_pool.size());
    Buffers<CutoffL2Event> trd_bufs(full_pool.size());
    Buffers<CutoffL2Event> can_bufs(full_pool.size());
    std::vector<std::vector<CutoffL2Row>> per_stock_rows(full_pool.size());
    std::vector<CutoffL2Diag> per_stock_diag(full_pool.size());

    const int lanes = std::max(1, std::min(sql_workers, threads));
    const int workers = std::max(1, std::min(8, threads / lanes));
    const int ord_from_s = static_cast<int>(decision_cutoffs.front() / sec) - 75;
    const int trd_from_s = static_cast<int>(decision_cutoffs.front() / sec) - 60;
    const int all_to_s = static_cast<int>(decision_cutoffs.back() / sec);

    auto load_table = [&](View tbl, const std::vector<std::pair<std::size_t, std::size_t>>& batches,
                          Buffers<CutoffL2Event>& dst_bufs, int from_s) -> Metrics {
        std::atomic_size_t next_b{};
        std::atomic_bool stopped{};
        auto lane_fn = [&]() -> Metrics {
            Metrics m{};
            try {
                while (!stopped.load()) {
                    const auto bi = next_b.fetch_add(1);
                    if (bi >= batches.size()) break;
                    const auto [off, cnt] = batches[bi];
                    load<CutoffL2Event>(gateway, day, tbl, full_pool.subspan(off, cnt),
                                        std::span(dst_bufs).subspan(off, cnt), m, workers, from_s, all_to_s);
                }
            } catch (...) {
                stopped.store(true);
                throw;
            }
            return m;
        };
        std::vector<std::future<Metrics>> futs;
        for (int l = 1; l < lanes; ++l) futs.push_back(std::async(std::launch::async, lane_fn));
        Metrics tot = lane_fn();
        for (auto& f : futs) {
            const auto sub = f.get();
            tot.sql.query_count += sub.sql.query_count;
            tot.sql.read_rows += sub.sql.read_rows;
            tot.sql.bytes_read += sub.sql.bytes_read;
            tot.sql.max_completed_query_rows = std::max(tot.sql.max_completed_query_rows, sub.sql.max_completed_query_rows);
            tot.sql.max_completed_query_bytes = std::max(tot.sql.max_completed_query_bytes, sub.sql.max_completed_query_bytes);
            tot.sql.sql_first_byte_seconds += sub.sql.sql_first_byte_seconds;
            tot.sql.transfer_after_first_byte_seconds += sub.sql.transfer_after_first_byte_seconds;
            tot.sql.sql_lock_wait_seconds += sub.sql.sql_lock_wait_seconds;
            tot.sql.trading_window_wait_seconds += sub.sql.trading_window_wait_seconds;
            tot.sql.dispatch_wait_seconds += sub.sql.dispatch_wait_seconds;
            tot.sql.drain_seconds += sub.sql.drain_seconds;
            tot.parse_s += sub.parse_s;
            tot.splits += sub.splits;
            tot.retained += sub.retained;
            tot.max_stock_rows = std::max(tot.max_stock_rows, sub.max_stock_rows);
        }
        return tot;
    };

    Metrics m_ord = load_table("cutoff_order", ord_batches, ord_bufs, ord_from_s);
    Metrics m_trd = load_table("cutoff_trade", trd_batches, trd_bufs, trd_from_s);
    Metrics m_can = load_table("cutoff_cancel", can_batches, can_bufs, trd_from_s);

    const auto reduce_t0 = Time::now();
    std::atomic_size_t next_stock{};
    auto reduce_worker = [&]() {
        for (;;) {
            const auto g_idx = next_stock.fetch_add(1);
            if (g_idx >= full_pool.size()) return;
            const auto& inp = inputs[g_idx];
            auto& out_vec = per_stock_rows[g_idx];
            out_vec.reserve(n_decision_cutoffs);
            extract_stock_cutoff_l2(inp.stock, static_cast<std::uint32_t>(g_idx),
                                    inp.halted, ord_bufs[g_idx], trd_bufs[g_idx], can_bufs[g_idx],
                                    out_vec, per_stock_diag[g_idx]);
            std::vector<CutoffL2Event>().swap(ord_bufs[g_idx]);
            std::vector<CutoffL2Event>().swap(trd_bufs[g_idx]);
            std::vector<CutoffL2Event>().swap(can_bufs[g_idx]);
        }
    };
    const int red_threads = std::max(1, std::min(8, threads));
    std::vector<std::future<void>> helpers;
    for (int w = 1; w < red_threads; ++w)
        helpers.push_back(std::async(std::launch::async, reduce_worker));
    reduce_worker();
    for (auto& h : helpers) h.get();
    m_ord.reduce_s = elapsed(reduce_t0);

    auto telemetry_rows = Json::array();
    telemetry_rows.push_back({
        {"order", telemetry_json(m_ord)},
        {"trade", telemetry_json(m_trd)},
        {"cancel", telemetry_json(m_can)},
    });
    const std::size_t batches_total = ord_batches.size() + trd_batches.size() + can_batches.size();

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
        {"batches", batches_total},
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
        std::filesystem::path decisions_bin;
        int argi = 1;
        if (argc > 2 && std::string(argv[1]) == "--decisions-bin") {
            decisions_bin = argv[2];
            argi = 3;
        }
        require(argc - argi == 2 || argc - argi == 3,
                "usage: collect_cutoff_l2_features [--decisions-bin PATH] THREADS OUT_BIN [PREPARED_MYSQL] < request.json");
        const int threads = static_cast<int>(integer(argv[argi]));
        require(threads == 1 || threads == 2 || threads == 4 || threads == 6 ||
                threads == 8 || threads == 12 || threads == 16,
                "invalid worker budget");
        const std::filesystem::path out_bin(argv[argi + 1]);
        const std::string prepared = (argc - argi == 3) ? std::filesystem::canonical(argv[argi + 2]).string() : std::string{};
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
        Json receipt;
        if (!decisions_bin.empty()) {
            std::size_t expected_rows = 0;
            const auto decisions = load_decisions_bin(decisions_bin, inputs.size(), expected_rows);
            receipt = collect_day_l2_v3(gateway, day, inputs, decisions, expected_rows, out_bin, threads, sql_workers);
        } else {
            receipt = collect_day_cutoff_l2(gateway, day, inputs, out_bin, threads, sql_workers);
        }
        std::cout << receipt.dump() << '\n';
        require(bool(std::cout), "failed writing cutoff_l2 collector receipt");
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "collect_cutoff_l2_features: " << e.what() << '\n';
        return 1;
    }
}
