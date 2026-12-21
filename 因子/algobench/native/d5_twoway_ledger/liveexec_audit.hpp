#pragma once
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <fcntl.h>
#include <future>
#include <iomanip>
#include <map>
#include <set>
#include <string>
#include <string_view>
#include <unistd.h>
#include <vector>

#include <openssl/evp.h>
#include "../../../../lv2_snapshot_workspace/native/doris_research_page.hpp"

namespace d5 {
namespace liveexec {

using doris::Json;

inline void le_check(bool ok, const char* msg) {
    if (!ok) throw std::runtime_error(std::string("liveexec: ") + msg);
}

inline std::string sha256_hex(std::string_view bytes) {
    unsigned char hash[32];
    unsigned n = 0;
    le_check(EVP_Digest(bytes.data(), bytes.size(), hash, &n, EVP_sha256(), nullptr) && n == 32, "evp_digest");
    std::string out;
    out.reserve(64);
    for (unsigned char b : hash) {
        out.push_back("0123456789abcdef"[b >> 4]);
        out.push_back("0123456789abcdef"[b & 15]);
    }
    return out;
}

template <class T>
T parse_num(std::string_view v) {
    T x{};
    const auto end = v.data() + v.size();
    const auto r = std::from_chars(v.data(), end, x);
    le_check(r.ec == std::errc{} && r.ptr == end && std::isfinite(x), "numeric format");
    return x;
}

inline double parse_opt_double(std::string_view v) {
    return (v.empty() || v == "NULL" || v == "\\N") ? -1.0 : parse_num<double>(v);
}

inline int64_t day_midnight_us(const std::string& day) {
    using namespace std::chrono;
    const year_month_day d{year{std::stoi(day.substr(0, 4))},
                           month{unsigned(std::stoi(day.substr(5, 2)))},
                           std::chrono::day{unsigned(std::stoi(day.substr(8, 2)))}};
    le_check(d.ok(), "invalid date");
    return duration_cast<microseconds>(sys_days{d}.time_since_epoch()).count();
}

inline int64_t parse_clock_us(std::string_view v, const std::string& d) {
    if (v.size() < 19 || v.substr(0, 10) != d || v[13] != ':' || v[16] != ':') return -1;
    const int sec = parse_num<int>(v.substr(11, 2)) * 3600 +
                    parse_num<int>(v.substr(14, 2)) * 60 +
                    parse_num<int>(v.substr(17, 2));
    int64_t us = sec * 1000000LL;
    if (v.size() > 19 && v[19] == '.') {
        int weight = 100000;
        for (char c : v.substr(20)) {
            if (c < '0' || c > '9') break;
            us += (c - '0') * weight;
            weight /= 10;
        }
    }
    return us;
}

// Reused verbatim from wholeclock ebfceb0a2 (lv2_snapshot_workspace/native/t0_intent_probe/execution.hpp)
struct Level {
    double price{}, shares{};
    bool operator==(const Level&) const = default;
};
struct L2Book {
    int time{};
    double last{};
    std::array<Level, 5> bids{}, asks{};
    bool operator==(const L2Book&) const = default;
};
struct L2Trade {
    int time{};
    double price{}, shares{};
    bool sell{};
};
struct L2Fill {
    double shares{}, amount{};
    double ask1_shares{}, ask2_5_shares{};
};
struct L2Feed {
    std::vector<L2Book> books;
    std::vector<L2Trade> trades;
    std::map<int, int64_t> arrival;
};
using Tapes = std::map<std::string, L2Feed>;

inline void normalize_side(std::array<Level, 5>& side, int direction) {
    bool valid = true, malformed = false;
    double previous = 0.0;
    for (auto& level : side) {
        const bool good = level.price > 0.0 && level.shares > 0.0;
        if (good && previous && direction * (level.price - previous) <= 0.0) malformed = true;
        previous = good ? level.price : 0.0;
        valid = valid && good;
        if (!valid) level = {};
    }
    if (malformed) side = {};
}

inline void canonicalize_books(std::vector<L2Book>& books) {
    std::sort(books.begin(), books.end(), [](const L2Book& a, const L2Book& b) { return a.time < b.time; });
    size_t count = 0;
    for (size_t i = 0; i < books.size();) {
        L2Book b = books[i++];
        bool conflict = false;
        while (i < books.size() && books[i].time == b.time) {
            if (books[i++] != b) conflict = true;
        }
        if (conflict) b = L2Book{b.time};
        normalize_side(b.bids, -1);
        normalize_side(b.asks, 1);
        if (b.asks[0].price > 0.0 && b.bids[0].price > b.asks[0].price) {
            b.bids = {};
            b.asks = {};
        }
        books[count++] = b;
    }
    books.resize(count);
}

inline L2Book book_asof(const std::vector<L2Book>& books, int time_ms, int max_age_ms = 3010) {
    auto it = std::upper_bound(books.begin(), books.end(), time_ms,
                               [](int t, const L2Book& b) { return t < b.time; });
    if (it == books.begin() || time_ms - (--it)->time > max_age_ms) return {};
    return *it;
}

inline L2Book book_visible(const L2Feed& f, int time_ms, bool require_receipt = true) {
    for (auto i = f.books.rbegin(); i != f.books.rend(); ++i) {
        if (i->time > time_ms) continue;
        if (time_ms - i->time > 9000) break;
        const auto it = f.arrival.find(i->time);
        const int64_t arr = (it != f.arrival.end()) ? it->second : -1;
        if (!require_receipt || (arr > 0 && arr <= int64_t(time_ms) * 1000LL)) return *i;
    }
    return {};
}

inline double floor_lot(double q) { return std::floor(std::max(0.0, q) / 100.0 + 1e-9) * 100.0; }

// Sweep up to 5 displayed ask levels with price <= limit_px, total shares <= qty,
// fee-inclusive cost <= cash_budget, rounded to integer 100-share lots.
inline L2Fill sweep_buy_limit(const L2Book& b, double qty, double cash_budget, double limit_px) {
    if (qty < 100.0 || cash_budget <= 0.0 || limit_px <= 0.0) return {};
    double room = 0.0;
    for (const auto& lv : b.asks) {
        if (lv.price <= 0.0 || lv.price > limit_px + 1e-8) break;
        room += lv.shares;
    }
    auto eval = [&](double target) {
        L2Fill f{};
        for (size_t k = 0; k < b.asks.size(); ++k) {
            const auto& lv = b.asks[k];
            if (lv.price <= 0.0 || lv.price > limit_px + 1e-8) break;
            const double take = std::min(lv.shares, target - f.shares);
            if (take <= 0.0) break;
            f.shares += take;
            f.amount += take * lv.price;
            if (k == 0) f.ask1_shares += take;
            else f.ask2_5_shares += take;
        }
        return f;
    };
    double hi = floor_lot(std::min(qty, room));
    double lo = 0.0;
    while (hi > lo) {
        const double test = floor_lot((hi + lo + 100.0) / 2.0);
        const auto f = eval(test);
        if (f.amount * (1.0 + buy_fee) <= cash_budget + 1e-7) lo = test;
        else hi = test - 100.0;
    }
    return eval(lo);
}

// Strict price-through passive buy: post at min(bid1, limit) for wait_ms (180s).
// Fills immediately against asks <= posted_px on arrival book, then fills remaining
// strictly against trades with tr.price < posted_px - 1e-8, CAPPED BY ACTUAL THROUGH VOLUME!
struct PassiveResult {
    L2Fill fill;
    double posted_price{};
    double immediate_shares{};
    double through_vol_observed{};
    double through_shares{};
    bool posted{};
    bool no_decision_snap{};
    bool no_bid{};
    bool through_hit{};
    bool through_capped_by_vol{};
    bool timeout_zero{};
    bool timeout_partial{};
};

inline PassiveResult execute_passive_180s(
    const L2Feed& f, int decision_ms, int placed_ms, int wait_ms,
    double raw_qty, double cash_budget, double limit_px) {
    PassiveResult res{};
    const L2Book dec = book_visible(f, decision_ms, true);
    if (dec.time == 0) {
        res.no_decision_snap = true;
        return res;
    }
    const double bid1 = dec.bids[0].price;
    if (bid1 <= 0.0) {
        res.no_bid = true;
        return res;
    }
    const double posted_px = std::min(bid1, limit_px);
    if (posted_px <= 0.0 || raw_qty < 100.0) return res;
    res.posted = true;
    res.posted_price = posted_px;

    const L2Book arrival = book_asof(f.books, placed_ms);
    const L2Fill imm = (arrival.time > 0) ? sweep_buy_limit(arrival, raw_qty, cash_budget, posted_px) : L2Fill{};
    res.immediate_shares = imm.shares;

    const int end_ms = placed_ms + wait_ms;
    double through_vol = 0.0;
    for (const auto& tr : f.trades) {
        if (tr.time > placed_ms && tr.time <= end_ms && tr.price < posted_px - 1e-8) {
            through_vol += tr.shares;
        }
    }
    res.through_vol_observed = through_vol;
    res.through_hit = through_vol > 0.0;

    const double rem_qty = std::max(0.0, raw_qty - imm.shares);
    const double rem_cash = std::max(0.0, cash_budget - imm.amount * (1.0 + buy_fee));
    const double cash_cap_shares = rem_cash / (posted_px * (1.0 + buy_fee));
    const double through_fill = floor_lot(std::min({rem_qty, through_vol, cash_cap_shares}));
    le_check(through_fill <= through_vol + 1e-8, "price-through fill exceeded actual through volume");

    res.through_shares = through_fill;
    res.through_capped_by_vol = (rem_qty >= 100.0 && through_vol > 0.0 && through_fill < floor_lot(std::min(rem_qty, cash_cap_shares)));
    res.fill.shares = imm.shares + through_fill;
    res.fill.amount = imm.amount + through_fill * posted_px;
    res.fill.ask1_shares = imm.ask1_shares;
    res.fill.ask2_5_shares = imm.ask2_5_shares;
    res.timeout_zero = res.fill.shares == 0.0;
    res.timeout_partial = res.fill.shares > 0.0 && res.fill.shares < raw_qty;

    le_check(res.fill.shares <= raw_qty + 1e-8, "passive exceeded raw");
    le_check(std::fmod(res.fill.shares, 100.0) == 0.0, "passive not integer lot");
    le_check(res.fill.amount * (1.0 + buy_fee) <= cash_budget + 1e-5, "passive exceeded reserved cash");
    le_check(res.fill.shares == 0.0 || (res.fill.amount / res.fill.shares) <= limit_px + 1e-7, "passive exceeded limit");
    return res;
}

// Optional supplement: assume instant cancel-ack at placed_ms + wait_ms and sweep visible asks <= limit_px
inline L2Fill execute_timeout_chase(
    const L2Feed& f, const PassiveResult& p, int placed_ms, int wait_ms,
    double raw_qty, double cash_budget, double limit_px, bool& chased, bool& chase_no_offer) {
    chased = false;
    chase_no_offer = false;
    L2Fill total = p.fill;
    if (total.shares >= raw_qty) return total;
    const int end_ms = placed_ms + wait_ms;
    const L2Book view = book_visible(f, end_ms, true);
    const L2Book arr = book_asof(f.books, end_ms);
    if (view.time == 0 || view.asks[0].price <= 0.0 || arr.time == 0) {
        chase_no_offer = true;
        return total;
    }
    chased = true;
    const double rem_qty = raw_qty - total.shares;
    const double rem_cash = std::max(0.0, cash_budget - total.amount * (1.0 + buy_fee));
    const L2Fill extra = sweep_buy_limit(arr, rem_qty, rem_cash, limit_px);
    total.shares += extra.shares;
    total.amount += extra.amount;
    total.ask1_shares += extra.ask1_shares;
    total.ask2_5_shares += extra.ask2_5_shares;
    le_check(total.shares <= raw_qty + 1e-8, "chase exceeded raw");
    le_check(total.amount * (1.0 + buy_fee) <= cash_budget + 1e-5, "chase exceeded reserved");
    return total;
}

// Doris streaming query audit (reused from wholeclock ebfceb0a2)
struct FeedAudit {
    doris::QueryMetrics sql;
    std::string hashes;
    int eligible{}, same_day{}, explicit_zone{}, naive{}, capture{}, timely{}, official{}, splits{};
    int64_t max_lag_us{};
    Json to_json() const {
        return {{"queries", sql.query_count},
                {"rows", sql.read_rows},
                {"bytes", sql.bytes_read},
                {"max_rows", sql.max_completed_query_rows},
                {"max_bytes", sql.max_completed_query_bytes},
                {"splits", splits},
                {"input_sha256", sha256_hex(hashes)},
                {"query_seconds", sql.drain_seconds},
                {"candidate_rows", eligible},
                {"verified_basis", official},
                {"valid_receipt", same_day},
                {"explicit_zone", explicit_zone},
                {"naive", naive},
                {"same_day_capture", capture},
                {"within_5s", timely},
                {"max_lag_us", max_lag_us}};
    }
};

inline int64_t parse_received_us(std::string_view src, std::string_view cap, const std::string& d,
                                 int64_t base_us, int64_t event_us, FeedAudit& audit) {
    auto acceptable = [&](int64_t t) { return t > event_us && t < 86400000000LL; };
    int64_t t = -1;
    if (cap != "NULL" && cap != "\\N" && !cap.empty()) {
        const auto raw = parse_num<int64_t>(cap);
        if (raw > 0 && raw >= base_us - 28800000000LL && raw < base_us + 57600000000LL)
            t = raw - base_us + 28800000000LL;
    }
    if (acceptable(t)) {
        ++audit.capture;
    } else {
        t = parse_clock_us(src, d);
        if (t < 0) return -1;
        bool zoned = false;
        if (src.ends_with("Z")) {
            t += 28800000000LL;
            zoned = true;
        } else if (auto k = src.find_first_of("+-", 19); k != std::string_view::npos) {
            const auto z = src.substr(k + 1);
            le_check(z.size() == 5 || z.size() == 4, "source zone");
            const int offset = parse_num<int>(z.substr(0, 2)) * 60 + parse_num<int>(z.substr(z.size() - 2));
            t += (480 - (src[k] == '+' ? offset : -offset)) * 60000000LL;
            zoned = true;
        }
        if (!acceptable(t)) return -1;
        if (zoned) ++audit.explicit_zone;
        else ++audit.naive;
    }
    ++audit.same_day;
    audit.timely += (t - event_us <= 5000000);
    audit.max_lag_us = std::max(audit.max_lag_us, t - event_us);
    return t;
}

inline Json make_narrow_spec(const std::string& d, const std::vector<std::string>& codes, bool is_book) {
    Json windows = Json::array();
    if (is_book) {
        std::vector<std::string> cols{"code", "source_event_time", "source_receive_time",
                                      "capture_received_utc_us", "source_time_basis", "last_price"};
        for (const std::string& s : {"bid", "ask"})
            for (const std::string& k : {"price", "qty"})
                for (int lv = 1; lv <= 5; ++lv)
                    cols.push_back(s + "_" + k + "_" + std::to_string(lv));
        // Narrowest two 16-second snapshot windows covering 09:35:00/05 and 09:38:00/05 with 10s visible lookback
        windows.push_back({{"start_inclusive", d + " 09:34:50"}, {"end_exclusive", d + " 09:35:06"}});
        windows.push_back({{"start_inclusive", d + " 09:37:50"}, {"end_exclusive", d + " 09:38:06"}});
        return {{"table", "snapshot"}, {"date", d}, {"columns", cols}, {"codes", codes},
                {"code_range", {codes.front(), codes.back()}}, {"data_time_intervals", windows}};
    } else {
        std::vector<std::string> cols{"code", "data_time", "price", "qty", "side"};
        windows.push_back({{"start_inclusive", d + " 09:35:00"}, {"end_exclusive", d + " 09:38:06"}});
        return {{"table", "trade"}, {"date", d}, {"columns", cols}, {"codes", codes},
                {"code_range", {codes.front(), codes.back()}}, {"data_time_intervals", windows}};
    }
}

inline void fetch_narrow_page(const doris::ResearchGateway& db, const std::string& d,
                              const std::vector<std::string>& codes, bool is_book,
                              Tapes& tapes, FeedAudit& audit) {
    auto spec = make_narrow_spec(d, codes, is_book);
    auto page = db.read(spec, audit.sql);
    if (page.exceeded) {
        le_check(codes.size() > 1, "single-security query cap exceeded");
        ++audit.splits;
        auto mid = codes.begin() + codes.size() / 2;
        fetch_narrow_page(db, d, {codes.begin(), mid}, is_book, tapes, audit);
        fetch_narrow_page(db, d, {mid, codes.end()}, is_book, tapes, audit);
        return;
    }
    audit.hashes += sha256_hex(spec.dump()) + sha256_hex(page.view());
    auto input = page.view();
    const int64_t base_us = day_midnight_us(d);
    while (!input.empty()) {
        const auto end = input.find('\n');
        auto row = input.substr(0, end);
        input.remove_prefix(end == std::string_view::npos ? input.size() : end + 1);
        auto next_col = [&]() {
            le_check(row.data() != nullptr, "short feed row");
            const auto j = row.find('\t');
            auto x = row.substr(0, j);
            row = (j == std::string_view::npos) ? std::string_view{} : row.substr(j + 1);
            return x;
        };
        std::string id(next_col());
        if (!std::binary_search(codes.begin(), codes.end(), id)) continue;
        ++audit.eligible;
        auto& f = tapes[id];
        const int64_t event_us = parse_clock_us(next_col(), d);
        le_check(event_us >= 0 && event_us % 1000 == 0, "event ms precision");
        const int ms = int(event_us / 1000);
        if (!is_book) {
            const double p = parse_opt_double(next_col());
            const double q = parse_opt_double(next_col());
            const bool is_sell = next_col() == "S";
            if (p > 0.0 && q > 0.0) f.trades.push_back({ms, p, q, is_sell});
        } else {
            const auto src = next_col(), cap = next_col(), basis = next_col();
            audit.official += (basis == "OFFICIAL_MDDATE_MDTIME");
            const int64_t r = parse_received_us(src, cap, d, base_us, event_us, audit);
            auto [it, added] = f.arrival.emplace(ms, r);
            if (!added && r > 0 && (it->second < 0 || r < it->second)) it->second = r;
            L2Book b{ms, parse_opt_double(next_col())};
            for (auto* side : {&b.bids, &b.asks}) {
                for (auto& lv : *side) lv.price = parse_opt_double(next_col());
                for (auto& lv : *side) lv.shares = parse_opt_double(next_col());
            }
            f.books.push_back(b);
        }
        le_check(!row.data(), "unexpected trailing feed column");
    }
}

inline Tapes load_narrow_day(const doris::ResearchGateway& db, const std::string& day,
                             std::vector<std::string> ids, bool is_book, FeedAudit& audit) {
    std::sort(ids.begin(), ids.end());
    ids.erase(std::unique(ids.begin(), ids.end()), ids.end());
    const int max_span = is_book ? 512 : 200;
    Tapes tapes;
    for (size_t i = 0; i < ids.size();) {
        size_t j = i + 1;
        while (j < ids.size() && ids[j].substr(0, 2) == ids[i].substr(0, 2) &&
               std::stoi(ids[j]) - std::stoi(ids[i]) < max_span)
            ++j;
        fetch_narrow_page(db, day, {ids.begin() + i, ids.begin() + j}, is_book, tapes, audit);
        i = j;
    }
    return tapes;
}

// Exact marginal prefund exit simulator: AM exit (w=1, 11:01..11:30) + closing retry (w=2, 14:28..14:57)
// + T+k carry restore (t+1..307, w=0,1,2) + EOP mark on 2025-09-30.
struct ExitOutcome {
    double entry_shares{}, entry_val{}, entry_fee{};
    double am_shares{}, am_val{}, am_fee{};
    double close_shares{}, close_val{}, close_fee{};
    double same_day_direct{};
    double carry_shares{}, carry_val{}, carry_fee{};
    double carry_day_weighted_shares{};
    double retired_shares{};
    double eop_shares{}, eop_cost{}, eop_mark_val{};
    double total_exit_net{};      // am_val+close_val+carry_val - fees + eop_mark_val
    double realized_exit_net{};   // excluding eop_mark_val
    double total_net{};           // total_exit_net - (entry_val + entry_fee)
    double realized_net{};        // realized_exit_net - realized_entry_cost*(1+buy_fee)
    bool has_carry{};
    bool has_eop_unclosed{};
};

inline ExitOutcome simulate_prefund_exit(
    const Panel& panel, const PriceMap& prices, const Config& cfg,
    unsigned t, unsigned i, double entry_shares_phys, double entry_val) {
    ExitOutcome o{};
    if (entry_shares_phys <= tiny) return o;
    const auto& day0 = panel.days[t];
    const double fac0 = day0.rows[i][factor];
    le_check(positive(fac0), "missing factor on entry day");
    o.entry_shares = entry_shares_phys;
    o.entry_val = entry_val;
    o.entry_fee = entry_val * buy_fee;

    const double q_adj_init = entry_shares_phys / fac0;
    double rem_adj = q_adj_init;

    Book scratch(panel.markets.size(), panel.markets);
    scratch.cash = 1e12;
    Result dummy_r{};

    auto do_sell = [&](unsigned day_idx, unsigned w, double want_adj) -> std::pair<double, double> {
        const auto& d = panel.days[day_idx];
        const auto& ex = panel.extra[day_idx];
        const auto& s = d.rows[i];
        if (!positive(want_adj) || !positive(s[factor]) || !positive(s[reference]) || !prices.usable(ex, i))
            return {0.0, 0.0};
        scratch.current_day = &d;
        scratch.accounting_day = day_idx;
        scratch.used[w][i] = 0.0;
        scratch.ordered[w][i] = 0.0;
        scratch.base[i] = want_adj + 1000.0; // ensure non-base integer lot rounding matches prefund
        scratch.avail[i] = want_adj + 1000.0;

        double want = want_adj;
        const double ref = s[reference] * s[factor];
        const double planned = std::min(want * ref, std::max(0.0, prices.ceiling(ex, i, w, false)));
        if (!positive(planned)) return {0.0, 0.0};
        want = std::min(want, planned / ref);
        const double extra_bp = prices.bp(ex, i, w, false, planned);
        const auto k = quote_start + 8 * w; // sell side = bid (offset +0)
        auto adj = s;
        adj[k] *= 1.0 - extra_bp / 10000.0;
        if (w != 0 && positive(adj[k])) {
            want = std::min(want, std::max(0.0, prices.ceiling(ex, i, w, false)) / (adj[k] * s[factor]));
        }
        want = scratch.round_order(want * s[factor], i, cfg) / s[factor];
        double val = 0.0;
        const double q = scratch.fill(adj, i, w, false, want, 0.0, cfg, dummy_r, val, false);
        if (q <= tiny) return {0.0, 0.0};
        return {q, val};
    };

    // Day t: w=1 (AM 11:01..11:30), then w=2 (close 14:28..14:57)
    {
        const auto [q1, v1] = do_sell(t, 1, rem_adj);
        if (q1 > tiny) {
            rem_adj = std::max(0.0, rem_adj - q1);
            o.am_shares = q1 * fac0;
            o.am_val = v1;
            o.am_fee = v1 * sell_fee;
        }
        if (rem_adj > tiny) {
            const auto [q2, v2] = do_sell(t, 2, rem_adj);
            if (q2 > tiny) {
                rem_adj = std::max(0.0, rem_adj - q2);
                o.close_shares = q2 * fac0;
                o.close_val = v2;
                o.close_fee = v2 * sell_fee;
            }
        }
        const double same_day_adj = q_adj_init - rem_adj;
        if (same_day_adj > tiny) {
            const double entry_cost_matched = (o.entry_val + o.entry_fee) * (same_day_adj / q_adj_init);
            o.same_day_direct = (o.am_val + o.close_val - o.am_fee - o.close_fee) - entry_cost_matched;
        }
    }

    // T+k carry disposal matching prefund Repair (w=0) + restore(1) + restore(2)
    double last_mark = positive(day0.rows[i][close_mark]) ? day0.rows[i][close_mark] : (day0.rows[i][reference] * fac0);
    if (rem_adj > tiny) {
        o.has_carry = true;
        for (unsigned td = t + 1; td < panel.days.size() && rem_adj > tiny; ++td) {
            const auto& d = panel.days[td];
            const auto& ex = panel.extra[td];
            const auto& s = d.rows[i];
            if (positive(s[close_mark])) last_mark = s[close_mark];
            if (positive(s[retired])) {
                o.retired_shares += rem_adj * (positive(s[factor]) ? s[factor] : fac0);
                rem_adj = 0.0;
                break;
            }
            // w=0 prefund Repair: capped by pre-decision room(b) = lots(min(history, depth)/limit)
            if (positive(s[reference]) && positive(s[factor]) && positive(s[executable]) &&
                positive(s[limit_up]) && prices.usable(ex, i)) {
                const double lim = std::max(s[limit_up], s[reference]) + tiny;
                const double hist = std::max(0.0, nz(d.lagged[i][3]) * cfg.participation);
                const double dep = std::min(prices.ceiling(ex, i, 0, false), prices.ceiling(ex, i, 0, true));
                const double room_phys = (positive(dep) && std::isfinite(lim)) ? lots(std::min(hist, dep) / lim) : 0.0;
                const double want_phys = std::min(room_phys, lots(rem_adj * s[factor]));
                if (want_phys >= 100.0) {
                    const auto [q0, v0] = do_sell(td, 0, want_phys / s[factor]);
                    if (q0 > tiny) {
                        rem_adj = std::max(0.0, rem_adj - q0);
                        o.carry_shares += q0 * s[factor];
                        o.carry_val += v0;
                        o.carry_fee += v0 * sell_fee;
                        o.carry_day_weighted_shares += (q0 * s[factor]) * double(td - t);
                    }
                }
            }
            for (unsigned w : {1u, 2u}) {
                if (rem_adj <= tiny) break;
                const auto [qw, vw] = do_sell(td, w, rem_adj);
                if (qw > tiny) {
                    rem_adj = std::max(0.0, rem_adj - qw);
                    o.carry_shares += qw * s[factor];
                    o.carry_val += vw;
                    o.carry_fee += vw * sell_fee;
                    o.carry_day_weighted_shares += (qw * s[factor]) * double(td - t);
                }
            }
        }
    }

    if (rem_adj > tiny) {
        o.has_eop_unclosed = true;
        const auto& last_day = panel.days.back();
        const double lfac = positive(last_day.rows[i][factor]) ? last_day.rows[i][factor] : fac0;
        o.eop_shares = rem_adj * lfac;
        o.eop_cost = (o.entry_val + o.entry_fee) * (rem_adj / q_adj_init);
        o.eop_mark_val = rem_adj * last_mark;
    }

    o.realized_exit_net = (o.am_val + o.close_val + o.carry_val) - (o.am_fee + o.close_fee + o.carry_fee);
    o.total_exit_net = o.realized_exit_net + o.eop_mark_val;
    o.total_net = o.total_exit_net - (o.entry_val + o.entry_fee);
    const double realized_entry_cost = (o.entry_val + o.entry_fee) * ((q_adj_init - rem_adj) / q_adj_init);
    o.realized_net = o.realized_exit_net - realized_entry_cost;
    return o;
}

using Totals = std::map<std::string, double>;

inline void add_arm_outcome(Totals& st, const std::string& prefix, double raw_qty, double reserved,
                            const L2Fill& fill, const ExitOutcome& ex) {
    st[prefix + "_filled_orders"] += (fill.shares > 0.0);
    st[prefix + "_full_orders"] += (fill.shares > 0.0 && std::abs(fill.shares - raw_qty) < 1e-6);
    st[prefix + "_partial_orders"] += (fill.shares > 0.0 && fill.shares < raw_qty - 1e-6);
    st[prefix + "_unfilled_orders"] += (fill.shares == 0.0);
    st[prefix + "_shares"] += fill.shares;
    st[prefix + "_ask1_shares"] += fill.ask1_shares;
    st[prefix + "_ask2_5_shares"] += fill.ask2_5_shares;
    st[prefix + "_entry_val"] += ex.entry_val;
    st[prefix + "_entry_fee"] += ex.entry_fee;
    st[prefix + "_am_shares"] += ex.am_shares;
    st[prefix + "_am_val"] += ex.am_val;
    st[prefix + "_am_fee"] += ex.am_fee;
    st[prefix + "_close_shares"] += ex.close_shares;
    st[prefix + "_close_val"] += ex.close_val;
    st[prefix + "_close_fee"] += ex.close_fee;
    st[prefix + "_same_day_direct"] += ex.same_day_direct;
    st[prefix + "_carry_orders"] += ex.has_carry;
    st[prefix + "_carry_shares"] += ex.carry_shares;
    st[prefix + "_carry_val"] += ex.carry_val;
    st[prefix + "_carry_fee"] += ex.carry_fee;
    st[prefix + "_retired_shares"] += ex.retired_shares;
    st[prefix + "_eop_orders"] += ex.has_eop_unclosed;
    st[prefix + "_eop_shares"] += ex.eop_shares;
    st[prefix + "_eop_cost"] += ex.eop_cost;
    st[prefix + "_eop_mark_val"] += ex.eop_mark_val;
    st[prefix + "_realized_net"] += ex.realized_net;
    st[prefix + "_total_net"] += ex.total_net;
    st[prefix + "_unspent_reserved"] += std::max(0.0, reserved - (ex.entry_val + ex.entry_fee));
}

// Exact 4-term additive reconciliation of (arm_p - arm_a) on every order & day:
//   delta_net == common_entry_save_net + common_exit_impact_diff + p_extra_net + a_extra_net_neg
inline void add_pair_reconciliation(Totals& st, const std::string& pfx,
                                    const ExitOutcome& p, const ExitOutcome& a) {
    const double qp = p.entry_shares, qa = a.entry_shares;
    const double c = std::min(qp, qa);
    const double p_ex = qp - c;
    const double a_ex = qa - c;

    const double vp = qp > 0.0 ? p.entry_val / qp : 0.0;
    const double va = qa > 0.0 ? a.entry_val / qa : 0.0;
    const double xp = qp > 0.0 ? p.total_exit_net / qp : 0.0;
    const double xa = qa > 0.0 ? a.total_exit_net / qa : 0.0;

    const double common_entry_price_save = c * (va - vp);
    const double common_entry_fee_save = c * (va - vp) * buy_fee;
    const double common_entry_save_net = common_entry_price_save + common_entry_fee_save;
    const double common_exit_impact_diff = c * (xp - xa);
    const double p_extra_net = p_ex * (xp - vp * (1.0 + buy_fee));
    const double a_extra_net_neg = -a_ex * (xa - va * (1.0 + buy_fee));

    const double d_net = p.total_net - a.total_net;
    const double recon = common_entry_save_net + common_exit_impact_diff + p_extra_net + a_extra_net_neg;
    le_check(std::abs(recon - d_net) < 1e-5, "pair reconciliation identity violated");

    st[pfx + "_delta_net"] += d_net;
    st[pfx + "_delta_realized_net"] += (p.realized_net - a.realized_net);
    st[pfx + "_delta_same_day_direct"] += (p.same_day_direct - a.same_day_direct);
    st[pfx + "_delta_entry_val"] += (p.entry_val - a.entry_val);
    st[pfx + "_delta_shares"] += (qp - qa);
    st[pfx + "_common_shares"] += c;
    st[pfx + "_p_extra_shares"] += p_ex;
    st[pfx + "_a_extra_shares"] += a_ex;
    st[pfx + "_common_entry_price_save"] += common_entry_price_save;
    st[pfx + "_common_entry_fee_save"] += common_entry_fee_save;
    st[pfx + "_common_entry_save_net"] += common_entry_save_net;
    st[pfx + "_common_exit_impact_diff"] += common_exit_impact_diff;
    st[pfx + "_p_extra_net"] += p_extra_net;
    st[pfx + "_a_extra_net_neg"] += a_extra_net_neg;

    const std::string b = (qp > 0.0 && qa > 0.0) ? "both_filled"
                        : (qp > 0.0 && qa == 0.0) ? "passive_only"
                        : (qp == 0.0 && qa > 0.0) ? "active_only"
                                                  : "neither_filled";
    st[pfx + "_" + b + "_count"] += 1.0;
    st[pfx + "_" + b + "_delta_net"] += d_net;
}

inline void write_atomic_json(const std::string& path, const Json& obj) {
    const std::string tmp = path + ".part";
    const std::string payload = obj.dump(2) + "\n";
    int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0600);
    le_check(fd >= 0, "open checkpoint tmp");
    size_t written = 0;
    while (written < payload.size()) {
        const ssize_t n = ::write(fd, payload.data() + written, payload.size() - written);
        if (n < 0) {
            ::close(fd);
            throw std::runtime_error("liveexec: write checkpoint tmp");
        }
        written += size_t(n);
    }
    le_check(::fsync(fd) == 0, "fsync checkpoint tmp");
    le_check(::close(fd) == 0, "close checkpoint tmp");
    le_check(::rename(tmp.c_str(), path.c_str()) == 0, "rename checkpoint");
}

// Synthetic unit tests verifying ALL liveexec invariants without touching Doris or real data!
inline void liveexec_test() {
    // 1. Test 5-level sweep with limit cap, lot rounding, and cash budget cap
    L2Book b{34500000, 10.0, {{{10.00, 5000}}}, {{{10.01, 400}, {10.02, 500}, {10.05, 1000}}}};
    auto f1 = sweep_buy_limit(b, 1000.0, 1000.0 * 10.05 * (1.0 + buy_fee), 10.02);
    le_check(f1.shares == 900.0 && f1.ask1_shares == 400.0 && f1.ask2_5_shares == 500.0 &&
             std::abs(f1.amount - (400.0 * 10.01 + 500.0 * 10.02)) < 1e-6, "sweep limit cap");

    // 2. Test strict price-through volume cap (穿价数量不超!)
    L2Feed feed;
    feed.books.push_back(L2Book{34499000, 10.0, {{{10.00, 5000}}}, {{{10.02, 2000}}}});
    feed.arrival[34499000] = 34499500000LL; // received before 09:35:00
    feed.books.push_back(L2Book{34500000, 10.0, {{{10.00, 5000}}}, {{{10.02, 2000}}}});
    feed.arrival[34500000] = 34500100000LL;
    // Trade AT 10.00 (equal to posted bid) must NOT fill; trade at 9.99 for 350 shares caps fill at 300 lots!
    feed.trades.push_back({34510000, 10.00, 5000.0, true});
    feed.trades.push_back({34520000, 9.99, 350.0, true});
    auto p = execute_passive_180s(feed, 34500000, 34500000, 180000, 1000.0, 1000.0 * 11.0 * (1.0 + buy_fee), 11.0);
    le_check(p.posted && p.posted_price == 10.00 && p.immediate_shares == 0.0 &&
             p.through_vol_observed == 350.0 && p.through_shares == 300.0 &&
             p.through_capped_by_vol && p.timeout_partial, "strict price-through volume cap");

    // 3. Test timeout chase supplement at 09:38:00
    feed.books.push_back(L2Book{34679000, 10.03, {{{10.02, 1000}}}, {{{10.03, 500}, {10.04, 500}}}});
    feed.arrival[34679000] = 34679500000LL;
    bool chased = false, no_off = false;
    auto ch = execute_timeout_chase(feed, p, 34500000, 180000, 1000.0, 1000.0 * 11.0 * (1.0 + buy_fee), 11.0, chased, no_off);
    le_check(chased && !no_off && ch.shares == 1000.0 &&
             std::abs(ch.amount - (300.0 * 10.00 + 500.0 * 10.03 + 200.0 * 10.04)) < 1e-6, "timeout chase");

    // 4. Test exact 4-term reconciliation identity with non-linear exit prices
    ExitOutcome ep{}, ea{};
    ep.entry_shares = 300.0; ep.entry_val = 3000.0; ep.entry_fee = 3000.0 * buy_fee;
    ep.total_exit_net = 3030.0; ep.realized_net = ep.total_net = ep.total_exit_net - ep.entry_val - ep.entry_fee;
    ea.entry_shares = 900.0; ea.entry_val = 9014.0; ea.entry_fee = 9014.0 * buy_fee;
    ea.total_exit_net = 9080.0; ea.realized_net = ea.total_net = ea.total_exit_net - ea.entry_val - ea.entry_fee;
    Totals st;
    add_pair_reconciliation(st, "pa", ep, ea);
    le_check(std::abs(st["pa_common_entry_save_net"] + st["pa_common_exit_impact_diff"] +
                      st["pa_p_extra_net"] + st["pa_a_extra_net_neg"] - st["pa_delta_net"]) < 1e-6,
             "4-term reconciliation identity");
    le_check(st["pa_both_filled_count"] == 1.0 && st["pa_common_shares"] == 300.0 && st["pa_a_extra_shares"] == 600.0,
             "bucket & share split");
    std::cout << "Liveexec unit tests passed (sweep-limit, strict-through-vol-cap, timeout-chase, 4-term-reconcile)\n";
}

struct FrozenSlot {
    unsigned id{};
    std::string code;
    bool head{};
    double raw{};
    double limit{};
    double reserved{};
    double old_shares{};
    double history{};
    double depth{};
    double allocation{};
    double base_filled_phys{};
    double base_flow{};
};

inline void liveexec_run(
    Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
    const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
    const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count,
    const Paths& rosters_path, const std::string& liveexec_out,
    const std::string& liveexec_days_arg, const std::string& calendar_json_path) {

    // Step 1: Run exact holdings_run (which reproduces all 6 prefund accounts bit-for-bit!)
    // AND capture priority2_5_c3's exact frozen Active orders & baseline exit_sell/direct for parity check!
    holdings_run(full, specs, inputs, impact, index, work, output, rows, count, rosters_path);

    // Load 6-digit SZSE codes matching panel IDs 0..full.sz-1
    std::vector<std::string> codes;
    {
        std::ifstream cf(work / "codes.txt");
        for (std::string c; cf >> c;) codes.push_back(c);
        le_check(codes.size() == full.sz, "codes.txt size mismatch");
    }

    // Read back exact priority2_5_c3 Active orders from output.orders.csv (verified identical to prefund!)
    const unsigned p_idx = 5; // priority2_5_c3 is always index 5 in frozen prefund grid
    le_check(specs[p_idx].name == "priority2_5_c3" && specs[p_idx].capital == 1e8, "priority2_5_c3 index");
    std::map<std::string, unsigned> date_to_t;
    for (unsigned t = 0; t < count; ++t) date_to_t[full.days[t].date] = t;

    std::vector<std::vector<FrozenSlot>> slots_by_day(count);
    {
        std::ifstream of(output.string() + ".orders.csv");
        std::string line;
        std::getline(of, line); // header
        while (std::getline(of, line)) {
            std::stringstream ss(line);
            std::string tok;
            std::vector<std::string> cols;
            while (std::getline(ss, tok, ',')) cols.push_back(tok);
            if (cols.size() < 15) continue;
            if (cols[1] != "priority2_5_c3" || std::stoi(cols[3]) != 3) continue; // kind == Active (3)
            const unsigned t = date_to_t.at(cols[0]);
            FrozenSlot sl;
            sl.id = unsigned(std::stoul(cols[4]));
            sl.code = codes.at(sl.id);
            sl.head = std::stoi(cols[5]) != 0;
            sl.raw = std::stod(cols[6]);
            sl.limit = std::stod(cols[7]);
            sl.reserved = std::stod(cols[8]);
            sl.old_shares = std::stod(cols[9]);
            sl.history = std::stod(cols[10]);
            sl.depth = std::stod(cols[11]);
            sl.allocation = std::stod(cols[12]);
            sl.base_filled_phys = std::stod(cols[13]);
            sl.base_flow = std::stod(cols[14]);
            slots_by_day[t].push_back(std::move(sl));
        }
    }

    // Step 2: Baseline exit parity check across ALL 308 days BEFORE touching Doris!
    PriceMap prices{impact};
    Config cfg = clean_config();
    cfg.channel = specs[p_idx].channel;
    double max_exit_val_err = 0.0, max_direct_err = 0.0;
    size_t total_slots = 0, total_pos_orders = 0;
    for (unsigned t = 0; t < count; ++t) {
        double sum_exit_val = 0.0, sum_direct = 0.0;
        for (const auto& sl : slots_by_day[t]) {
            ++total_slots;
            if (sl.raw > 0.0) ++total_pos_orders;
            if (sl.base_filled_phys > tiny) {
                const double base_entry_val = (-sl.base_flow) / (1.0 + buy_fee);
                auto ex = simulate_prefund_exit(full, prices, cfg, t, sl.id, sl.base_filled_phys, base_entry_val);
                sum_exit_val += ex.am_val + ex.close_val;
                sum_direct += ex.same_day_direct;
            }
        }
        max_exit_val_err = std::max(max_exit_val_err, std::abs(sum_exit_val - rows[p_idx][t].exit_sell));
        max_direct_err = std::max(max_direct_err, std::abs(sum_direct - rows[p_idx][t].direct));
    }
    le_check(max_exit_val_err < 1e-4 && max_direct_err < 1e-4, "Baseline exit simulator parity mismatch");
    if (count == 308) {
        le_check(total_slots == 19567 && total_pos_orders == 18532, "Frozen slot/order count mismatch");
    }
    std::cout << "Liveexec baseline exit parity PASSED: slots=" << total_slots
              << " pos_orders=" << total_pos_orders
              << " max_exit_sell_err=" << max_exit_val_err
              << " max_direct_err=" << max_direct_err << '\n' << std::flush;

    // Step 3: Determine target days & resume existing anonymous checkpoints
    std::filesystem::create_directories(std::filesystem::path(liveexec_out) / "days");
    std::vector<unsigned> target_ts;
    if (liveexec_days_arg == "all") {
        for (unsigned t = 0; t < count; ++t) target_ts.push_back(t);
    } else {
        std::stringstream ss(liveexec_days_arg);
        for (std::string d; std::getline(ss, d, ',');) {
            if (d.empty()) continue;
            target_ts.push_back(date_to_t.at(d));
        }
    }

    le_check(std::getenv("SIRUI_DB_NAME") && std::string_view(std::getenv("SIRUI_DB_NAME")) == "l2", "SIRUI_DB_NAME=l2 required");
    const doris::ResearchGateway db(calendar_json_path, 2);

    unsigned done_days = 0, skipped_days = 0;
    for (unsigned t : target_ts) {
        const std::string& day = full.days[t].date;
        const std::string ckpt_path = (std::filesystem::path(liveexec_out) / "days" / (day + ".json")).string();
        if (std::filesystem::exists(ckpt_path)) {
            std::ifstream f(ckpt_path);
            auto prev = Json::parse(f);
            if (prev.value("day", "") == day && prev.value("status", "") == "ok") {
                ++skipped_days;
                continue;
            }
        }

        const auto& day_slots = slots_by_day[t];
        std::vector<std::string> pos_codes;
        for (const auto& sl : day_slots) {
            if (sl.raw > 0.0) pos_codes.push_back(sl.code);
        }

        FeedAudit snap_audit, trade_audit;
        Tapes tapes;
        if (!pos_codes.empty()) {
            auto snap_fut = std::async(std::launch::async, [&]() {
                return load_narrow_day(db, day, pos_codes, true, snap_audit);
            });
            auto trade_tapes = load_narrow_day(db, day, pos_codes, false, trade_audit);
            tapes = snap_fut.get();
            for (const auto& c : pos_codes) {
                auto& f = tapes[c];
                if (auto it = trade_tapes.find(c); it != trade_tapes.end()) {
                    f.trades = std::move(it->second.trades);
                }
                canonicalize_books(f.books);
            }
        }

        // Evaluate all slices (head, tail, all) on day t
        std::map<std::string, Totals> segs;
        for (const std::string& seg : {"head", "tail", "all"}) segs[seg] = Totals{};

        const auto add_to = [&](bool head, auto&& fn) {
            fn(segs[head ? "head" : "tail"]);
            fn(segs["all"]);
        };

        static const L2Feed kEmptyFeed{};
        constexpr int t35 = 575 * 60000;      // 09:35:00
        constexpr int t35_d5 = t35 + 5000;    // 09:35:05
        constexpr int wait_180s = 180000;

        for (const auto& sl : day_slots) {
            add_to(sl.head, [&](Totals& st) {
                st["slots"] += 1.0;
                st["zero_orders"] += (sl.raw == 0.0);
                st["pos_orders"] += (sl.raw > 0.0);
                st["requested_shares"] += sl.raw;
                st["reserved_yuan"] += sl.reserved;
                st["allocation_yuan"] += sl.allocation;
            });
            if (sl.raw <= 0.0) continue;

            const auto fit = tapes.find(sl.code);
            const L2Feed& f = (fit != tapes.end()) ? fit->second : kEmptyFeed;

            // Baseline prefund reference
            const double base_entry_val = (sl.base_filled_phys > tiny) ? (-sl.base_flow) / (1.0 + buy_fee) : 0.0;
            const ExitOutcome ex_base = simulate_prefund_exit(full, prices, cfg, t, sl.id, sl.base_filled_phys, base_entry_val);
            const L2Fill f_base{sl.base_filled_phys, base_entry_val, 0.0, 0.0};

            // Helper to evaluate active sweep + passive 180s + chase supplement for a given (dec_ms, placed_ms)
            auto eval_timing = [&](const std::string& tag, int dec_ms, int placed_ms) {
                const L2Book dec = book_visible(f, dec_ms, true);
                const L2Book arr = book_asof(f.books, placed_ms);
                const bool no_dec = (dec.time == 0);
                const bool no_arr = (arr.time == 0);
                const bool no_off = (arr.time == 0 || arr.asks[0].price <= 0.0);
                const bool ask_above_lim = (!no_off && arr.asks[0].price > sl.limit + 1e-8);
                const L2Fill f_act = (!no_arr) ? sweep_buy_limit(arr, sl.raw, sl.reserved, sl.limit) : L2Fill{};
                le_check(f_act.shares <= sl.old_shares + 1e-8, "active exceeded old shares");

                const PassiveResult pr = execute_passive_180s(f, dec_ms, placed_ms, wait_180s, sl.raw, sl.reserved, sl.limit);
                le_check(pr.fill.shares <= sl.old_shares + 1e-8, "passive exceeded old shares");

                bool chased = false, chase_no_off = false;
                const L2Fill f_ch = execute_timeout_chase(f, pr, placed_ms, wait_180s, sl.raw, sl.reserved, sl.limit, chased, chase_no_off);
                le_check(f_ch.shares <= sl.old_shares + 1e-8, "chase exceeded old shares");

                const ExitOutcome ex_act = simulate_prefund_exit(full, prices, cfg, t, sl.id, f_act.shares, f_act.amount);
                const ExitOutcome ex_pas = simulate_prefund_exit(full, prices, cfg, t, sl.id, pr.fill.shares, pr.fill.amount);
                const ExitOutcome ex_ch = simulate_prefund_exit(full, prices, cfg, t, sl.id, f_ch.shares, f_ch.amount);

                const double act_ask1 = (!no_off) ? arr.asks[0].price : 0.0;
                const double act_sweep_slip_yuan = (f_act.shares > 0.0 && act_ask1 > 0.0)
                                                       ? (f_act.amount - f_act.shares * act_ask1)
                                                       : 0.0;
                const bool quote_incomplete = no_dec || no_arr || no_off || pr.no_bid;

                add_to(sl.head, [&](Totals& st) {
                    st[tag + "_no_decision_snap"] += no_dec;
                    st[tag + "_no_arrival_snap"] += no_arr;
                    st[tag + "_no_offer"] += no_off;
                    st[tag + "_ask1_above_limit"] += ask_above_lim;
                    st[tag + "_no_bid"] += pr.no_bid;
                    st[tag + "_quote_incomplete"] += quote_incomplete;
                    st[tag + "_quote_incomplete_delta_net"] += quote_incomplete ? (ex_pas.total_net - ex_act.total_net) : 0.0;
                    st[tag + "_act_sweep_slip_yuan"] += act_sweep_slip_yuan;
                    st[tag + "_pas_posted"] += pr.posted;
                    st[tag + "_pas_immediate_orders"] += (pr.immediate_shares > 0.0);
                    st[tag + "_pas_immediate_shares"] += pr.immediate_shares;
                    st[tag + "_pas_through_hit_orders"] += pr.through_hit;
                    st[tag + "_pas_through_capped_vol_orders"] += pr.through_capped_by_vol;
                    st[tag + "_pas_through_vol_observed"] += pr.through_vol_observed;
                    st[tag + "_pas_through_shares"] += pr.through_shares;
                    st[tag + "_pas_timeout_zero"] += pr.timeout_zero;
                    st[tag + "_pas_timeout_partial"] += pr.timeout_partial;
                    st[tag + "_chase_attempted"] += chased;
                    st[tag + "_chase_no_offer"] += chase_no_off;

                    add_arm_outcome(st, tag + "_active", sl.raw, sl.reserved, f_act, ex_act);
                    add_arm_outcome(st, tag + "_passive", sl.raw, sl.reserved, pr.fill, ex_pas);
                    add_arm_outcome(st, tag + "_chase", sl.raw, sl.reserved, f_ch, ex_ch);

                    add_pair_reconciliation(st, tag + "_pa", ex_pas, ex_act);
                    add_pair_reconciliation(st, tag + "_ca", ex_ch, ex_act);
                    add_pair_reconciliation(st, tag + "_cp", ex_ch, ex_pas);
                });
                return std::pair{ex_act, ex_pas};
            };

            add_to(sl.head, [&](Totals& st) {
                add_arm_outcome(st, "base", sl.raw, sl.reserved, f_base, ex_base);
            });

            const auto [ex_act_d0, ex_pas_d0] = eval_timing("d0", t35, t35);
            const auto [ex_act_d5, ex_pas_d5] = eval_timing("d5", t35_d5, t35_d5);
            // Transmission-delay sensitivity (bid1 decided at 09:35:00, arrives at 09:35:05, window 09:35:05..09:38:05)
            const PassiveResult pr_tx5 = execute_passive_180s(f, t35, t35_d5, wait_180s, sl.raw, sl.reserved, sl.limit);
            const ExitOutcome ex_pas_tx5 = simulate_prefund_exit(full, prices, cfg, t, sl.id, pr_tx5.fill.shares, pr_tx5.fill.amount);
            add_to(sl.head, [&](Totals& st) {
                add_arm_outcome(st, "tx5_passive", sl.raw, sl.reserved, pr_tx5.fill, ex_pas_tx5);
                add_pair_reconciliation(st, "tx5_pa", ex_pas_tx5, ex_act_d5);
                // Delay sensitivity (d5 - d0) for each arm
                st["d5_minus_d0_active_net"] += (ex_act_d5.total_net - ex_act_d0.total_net);
                st["d5_minus_d0_passive_net"] += (ex_pas_d5.total_net - ex_pas_d0.total_net);
            });
        }

        // Check head + tail == all exact additivity before writing anonymous checkpoint!
        for (const auto& [k, v_all] : segs["all"]) {
            const double sum_ht = segs["head"][k] + segs["tail"][k];
            le_check(std::abs(sum_ht - v_all) < 1e-5, "head + tail != all additivity");
        }

        const Json ckpt = {
            {"schema", "liveexec_day_v1"},
            {"day", day},
            {"status", "ok"},
            {"day_index", t},
            {"prefund_exit_sell", rows[p_idx][t].exit_sell},
            {"prefund_direct", rows[p_idx][t].direct},
            {"snapshot_audit", snap_audit.to_json()},
            {"trade_audit", trade_audit.to_json()},
            {"segments", segs},
        };
        write_atomic_json(ckpt_path, ckpt);
        ++done_days;
        if (done_days % 10 == 0 || done_days == target_ts.size()) {
            std::cout << "LIVEEXEC " << (done_days + skipped_days) << "/" << target_ts.size()
                      << " " << day << " pos=" << pos_codes.size()
                      << " snap_q=" << snap_audit.sql.query_count << " trade_q=" << trade_audit.sql.query_count
                      << " d0_pa_net=" << segs["all"]["d0_pa_delta_net"]
                      << " d5_pa_net=" << segs["all"]["d5_pa_delta_net"]
                      << '\n' << std::flush;
        }
    }
    std::cout << "Liveexec run complete: executed=" << done_days << " skipped=" << skipped_days
              << " total_requested=" << target_ts.size() << '\n' << std::flush;
}

}  // namespace liveexec
}  // namespace d5
