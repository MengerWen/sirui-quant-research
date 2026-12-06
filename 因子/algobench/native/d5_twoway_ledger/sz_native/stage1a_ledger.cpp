#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <numeric>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>
// Phase 2 signed quote-window ledger, extended with the W1 same-stock T0 mode.
#include <functional>
#include <set>
#include <string_view>
#include <utility>

// Build: c++ -std=c++20 -O2 -pthread scale_ledger.cpp -o scale_ledger
// W1 reuses the signed 52-field Phase 2 projections and only replaces exit evidence.
// For each session, the aligned file contains little-endian bytes in this order:
//   char[10] ISO day, uint32 row count, uint16[4] inclusive minute-end bounds,
//   uint32[row count] security IDs, then four float64s per security:
//   morning turnover and max high, closing turnover and max high.
// Use all 30 provider bars in each quote window: 11:01..11:30 and 14:28..14:57.
// Use two NaNs for a window with incomplete evidence. Security IDs index codes
// in their declared order, with one six-digit A-share code per line.
// Config columns retain the legacy order; W1 appends the external reserve fraction.

namespace {
constexpr double capital = 100000000.;
constexpr double buy_fee = .00009;
constexpr double sell_fee = .00059;
constexpr double im_side_fee = .0000115;
constexpr double tiny = 1.e-6;
constexpr int num_fields = 52;
constexpr int max_stocks = 10000;
constexpr std::string_view normal_end = "2026-06-30";

enum class Market { szse, sse_main, sse_star };

bool known_date(std::string_view date) {
    constexpr std::string_view digits = "0123456789";
    return date.size() == 10 && date[4] == '-' && date[7] == '-' &&
        date.substr(0, 4).find_first_not_of(digits) == std::string_view::npos &&
        date.substr(5, 2).find_first_not_of(digits) == std::string_view::npos &&
        date.substr(8, 2).find_first_not_of(digits) == std::string_view::npos &&
        date >= "2024-07-01" && date <= "2026-10-30";
}

enum Field {
    factor, close_mark, reference, open_mark, limit_up, limit_down, volume, retired,
    executable, weight_index, weight_index_liquid, weight_market_liquid,
    beta, log_cap, industry, daily_turnover, sig_morning, sig_close, quote_start,
    cap_entry = 42, cap_morning, cap_close, cap_close_alt,
    min_entry, max_entry, min_morning, max_morning, min_close, max_close
};

using Stock = std::array<double, num_fields>;
struct Day {
    std::string date;
    double settle, old_settle, multiplier, margin_rate, roll_bp, roll, activity;
    std::vector<Stock> rows;
    std::array<std::vector<double>, 5> bases;
    std::vector<double> median_rank;
    std::array<double, 2> benchmark_return{};
    std::array<double, 2> benchmark_coverage{};
    std::vector<unsigned> observed;
    std::array<std::vector<unsigned>, 6> top;
    std::array<std::vector<int>, 3> size_bands;
    std::array<double, 6> crowd = {};
    std::array<std::vector<unsigned>, 2> t0_top;
    unsigned index_members{};
    unsigned sse_members{};
    std::array<unsigned, 2> sse_candidates{};
    std::array<unsigned, 2> szse_candidates{};
    std::vector<std::array<double, 4>> aligned;
};

struct Config {
    std::string name;
    int pool{}, channel{}, exit{}, gate{}, passive{};
    double stock{}, hedge{}, slip{}, participation{};
    int adaptation_window{};
    int adaptation_after{};
    double k{};
    int close_cap_alt{};
    std::vector<double> schedule;
    std::vector<int> gate_schedule;
    bool strict_t0{};
    double external_reserve{};
    int basket{}, percentile{5};
    bool market_high{true};
};

struct Result {
    double nav{}, cash{}, stock_value{}, margin{}, future_vm{}, future_fee{}, future_roll{};
    double hedge_target{}, hedge_actual{}, beta_coverage{}, gate_scale{}, target_stock{};
    double wanted_buy{}, buy{}, due_sell{}, sell{}, matched_sell{}, locked_block{};
    double base_buy{}, base_sell{}, stock_fee{}, retired_writeoff{}, active_value{};
    double potential{}, pre_buy_cash{}, active_position{}, realized_stock{};
    double blocked_limit{}, blocked_quote{}, blocked_trade{}, clip_cash{};
    double equity_identity_error{};
    double external_cash{}, spot_nav{}, margin_shortfall{};
    double exit_residual_shares{}, inventory_clipped_shares{};
    double matched_gross_mid{}, matched_price_cost{}, matched_fee{}, matched_buy{};
    double new_carry_value{}, new_carry_mid_pnl{}, new_carry_price_cost{}, new_carry_buy_fee{};
    double prior_carry_open{}, prior_carry_end{}, prior_carry_proceeds{}, prior_carry_fee{};
    double prior_carry_gap{}, prior_missing_open_yuan{}, prior_disposal_mid{}, prior_disposal_price_cost{};
    double base_value{}, previous_base_value{}, base_fee{}, base_pnl{};
    double actual_index_industry_gap{}, target_index_industry_gap{};
    double actual_csi1000_industry_gap{}, target_csi1000_industry_gap{};
    double actual_log_cap_gap{}, target_log_cap_gap{}, actual_csi1000_log_cap_gap{}, target_csi1000_log_cap_gap{};
    double holdings{}, attempted{}, hits{}, old_hits{}, members{}, high_intersection{}, eligible{};
    double identity_error{}, base_off_target_weight{}, base_effective_names{};
};
using Matrix = std::vector<std::vector<Result>>;

double nz(double x) { return std::isfinite(x) ? x : 0.; }
bool positive(double x) { return std::isfinite(x) && x > 0.; }
double lots(double n) { return std::floor(std::max(0., n) / 100. + 1.e-9) * 100.; }

template<typename T>
void read_exact(std::istream& f, T& value) {
    f.read(reinterpret_cast<char*>(&value), sizeof(value));
    if (!f) throw std::runtime_error("Incomplete projection");
}

double base_weight(const Day& day, int basket, unsigned id) {
    if (basket == 0) return positive(day.rows[id][weight_index]) ? 1. / day.index_members : 0.;
    return day.bases.at(basket - 1).at(id);
}

void setup_day(Day& day) {
    for (int pool = 0; pool < 3; ++pool) {
        auto& bands = day.size_bands[pool];
        bands.assign(day.rows.size(), -1);
        std::vector<unsigned> by_size;
        for (auto i : day.observed) {
            const auto& s = day.rows[i];
            if (positive(s[weight_index + pool]) && std::isfinite(s[log_cap]) &&
                std::isfinite(s[industry]) && s[industry] >= 0.) by_size.push_back(i);
        }
        std::stable_sort(by_size.begin(), by_size.end(), [&](unsigned a, unsigned b) {
            return day.rows[a][log_cap] < day.rows[b][log_cap];
        });
        for (unsigned k = 0; k < by_size.size(); ++k) {
            const auto id = by_size[k];
            bands[id] = static_cast<int>(day.rows[id][industry]) * 3 +
                        static_cast<int>(3 * k / by_size.size());
        }
        for (int channel = 0; channel < 2; ++channel) {
            auto& top = day.top[pool * 2 + channel];
            double pool_amount = 0.;
            for (auto i : day.observed) {
                const auto& s = day.rows[i];
                if (!positive(s[weight_index + pool])) continue;
                pool_amount += std::max(0., nz(s[daily_turnover]));
                if (std::isfinite(s[sig_morning + channel]) && positive(s[reference]) &&
                    positive(s[executable])) top.push_back(i);
            }
            std::stable_sort(top.begin(), top.end(), [&](unsigned a, unsigned b) {
                return day.rows[a][sig_morning + channel] > day.rows[b][sig_morning + channel];
            });
            top.resize((top.size() + 19) / 20);
            double g2_amount = 0.;
            for (const auto i : top) g2_amount += std::max(0., nz(day.rows[i][daily_turnover]));
            day.crowd[pool * 2 + channel] = pool_amount > 0. ? g2_amount / pool_amount :
                std::numeric_limits<double>::quiet_NaN();
        }
    }
}

Day read_day(const std::filesystem::path& root, const std::string& date, unsigned nstocks) {
    if (!known_date(date)) throw std::runtime_error("Date scope: " + date);
    std::ifstream f(root / (date + ".bin"), std::ios::binary);
    char raw_date[10];
    uint32_t rows, fields;
    std::array<double,7> tail;
    read_exact(f,raw_date);
    read_exact(f,rows);
    read_exact(f,fields);
    read_exact(f,tail);
    if (std::string(raw_date,10) != date || fields != num_fields || rows > nstocks)
        throw std::runtime_error("Projection header differs: " + date);
    Day day;
    day.date=date;
    day.settle=tail[0]; day.old_settle=tail[1]; day.multiplier=tail[2]; day.margin_rate=tail[3];
    day.roll_bp=tail[4]; day.roll=tail[5]; day.activity=tail[6];
    if (!positive(day.settle) || !positive(day.multiplier) || day.margin_rate != .15 ||
        day.roll_bp != (day.roll ? 2. : 0.) || (day.roll && !positive(day.old_settle)))
        throw std::runtime_error("IM source contract differs: " + date);
    Stock missing{};
    missing.fill(std::numeric_limits<double>::quiet_NaN());
    day.rows.assign(nstocks,missing);
    day.observed.resize(rows);
    for (auto& i : day.observed) read_exact(f,i);
    if (std::adjacent_find(day.observed.begin(),day.observed.end(),std::greater_equal<>())
        != day.observed.end()) throw std::runtime_error("Projection symbols out of order");
    for (const auto i : day.observed) read_exact(f,day.rows.at(i));
    if (f.peek() != std::char_traits<char>::eof()) throw std::runtime_error("Trailing bytes");
    setup_day(day);
    return day;
}

std::vector<Market> read_markets(const std::filesystem::path& path, std::size_t count) {
    std::ifstream input(path);
    std::vector<Market> markets;
    std::set<std::string> codes;
    for (std::string code; input >> code;) {
        if (code.size() != 6 || code.find_first_not_of("0123456789") != std::string::npos ||
            !codes.insert(code).second) throw std::runtime_error("Invalid security code: " + code);
        if (code.starts_with("00") || code.starts_with("30")) {
            markets.push_back(Market::szse);
        } else if (code.starts_with("688") || code.starts_with("689")) {
            markets.push_back(Market::sse_star);
        } else if (code.starts_with("60")) {
            markets.push_back(Market::sse_main);
        } else {
            throw std::runtime_error("Unsupported A-share board: " + code);
        }
    }
    if (markets.size() != count) throw std::runtime_error("Security roster length differs");
    return markets;
}

void prepare_t0(Day& day, const std::vector<Market>& markets, const std::filesystem::path& root) {
    std::ifstream input(root / (day.date + ".bin"), std::ios::binary);
    char date[10];
    std::uint32_t count;
    std::array<std::uint16_t, 4> minute_ends;
    read_exact(input, date);
    read_exact(input, count);
    read_exact(input, minute_ends);
    constexpr std::array<std::uint16_t, 4> expected{661, 690, 868, 897};
    if (std::string_view(date, sizeof(date)) != day.date || count != day.observed.size() ||
        minute_ends != expected)
        throw std::runtime_error("Aligned-window header differs: " + day.date);
    if (!positive(day.activity))
        throw std::runtime_error("Missing market activity: " + day.date);
    for (const unsigned id : day.observed) {
        std::uint32_t actual;
        read_exact(input, actual);
        if (id != actual) throw std::runtime_error("Aligned-window security order differs: " + day.date);
    }
    day.aligned.resize(day.rows.size());
    std::array<std::array<std::vector<unsigned>, 2>, 2> ranked;
    for (const auto id : day.observed) {
        auto& aligned = day.aligned[id];
        read_exact(input, aligned);
        for (int offset : {0, 2}) {
            const auto amount = aligned[offset];
            const auto high = aligned[offset + 1];
            if ((std::isnan(amount) && std::isnan(high)) ||
                (std::isfinite(amount) && amount >= 0. && positive(high))) continue;
            throw std::runtime_error("Invalid aligned-window evidence: " + day.date);
        }
        const auto& row = day.rows[id];
        if (!positive(row[weight_index])) continue;
        ++day.index_members;
        const bool shanghai = markets[id] != Market::szse;
        day.sse_members += shanghai;
        if (!positive(row[weight_market_liquid]) || !positive(row[reference]) ||
            !positive(row[executable])) continue;
        for (int channel = 0; channel < 2; ++channel) {
            // The signed score columns are G2 for Shenzhen and SSE+ for Shanghai.
            if (std::isfinite(row[sig_morning + channel])) ranked[channel][shanghai].push_back(id);
        }
    }
    if (input.peek() != std::char_traits<char>::eof() || !day.index_members)
        throw std::runtime_error("Aligned-window input or CSI 2000 membership differs: " + day.date);
    for (int channel = 0; channel < 2; ++channel) {
        for (auto& candidates : ranked[channel]) {
            std::stable_sort(candidates.begin(), candidates.end(), [&](unsigned a, unsigned b) {
                return day.rows[a][sig_morning + channel] > day.rows[b][sig_morning + channel];
            });
            if (candidates.empty()) continue;
            const auto size = (candidates.size() + 19) / 20;
            const double cutoff = day.rows[candidates[size - 1]][sig_morning + channel];
            auto& selected = day.t0_top[channel];
            for (const unsigned id : candidates) {
                if (day.rows[id][sig_morning + channel] < cutoff) break;
                selected.push_back(id);
                if (markets[id] == Market::szse) ++day.szse_candidates[channel];
                else ++day.sse_candidates[channel];
            }
        }
    }
}

double rank_state(const std::vector<double>& history, std::size_t d, std::size_t win) {
    if (d < win+40) return .5;
    double mean = std::accumulate(history.begin()+d-win,history.begin()+d,0.) / win;
    std::size_t start = d > 252+win ? d-252-win : 0;
    int n=0, below=0;
    for (std::size_t i=start+win;i<=d-win;++i) {
        const double past=std::accumulate(history.begin()+i-win,history.begin()+i,0.)/win;
        if (!std::isfinite(past)) continue;
        ++n;
        below+=past<=mean;
    }
    return n && std::isfinite(mean) ? static_cast<double>(below)/n : .5;
}

struct Risk {
    std::vector<double> activity, volatility;
    std::array<std::vector<double>, 6> crowded;
};

Risk state_ranks(const std::vector<Day>& data) {
    Risk rank;
    std::vector<double> total, vol, mark(data.front().rows.size());
    std::array<std::vector<double>,6> crowd_series;
    for (const auto& d : data) {
        total.push_back(std::log(d.activity));
        double weighted=0., sum=0.;
        for (const auto i : d.observed) {
            const auto& s=d.rows[i];
            if (positive(s[weight_index]) && positive(s[close_mark]) && positive(mark[i])) {
                weighted+=s[weight_index]*(s[close_mark]/mark[i]-1.);
                sum+=s[weight_index];
            }
            if (positive(s[close_mark])) mark[i]=s[close_mark];
        }
        vol.push_back(sum>0. ? std::pow(weighted/sum,2) : 0.);
        for (int i=0;i<6;++i) crowd_series[i].push_back(d.crowd[i]);
    }
    for (std::size_t d=0;d<data.size();++d) {
        rank.activity.push_back(rank_state(total,d,20));
        rank.volatility.push_back(rank_state(vol,d,20));
        for (int i=0;i<6;++i) rank.crowded[i].push_back(rank_state(crowd_series[i],d,20));
    }
    return rank;
}

double gate_of(const Config& c, const Risk& risk, std::size_t d) {
    const int gate=c.gate_schedule.empty() ? c.gate : c.gate_schedule[d];
    double activity=1., crowding=1.;
    if (gate & 1) {
        const double a=risk.activity[d], v=risk.volatility[d];
        activity=a<=.1 || v>=.95 ? .25 : (a<=.25 || v>=.80 ? .5 : 1.);
    }
    if (gate & 2) {
        const double r=risk.crowded[c.pool*2+c.channel][d];
        crowding=r>=.95 ? .25 : (r>=.80 ? .5 : 1.);
    }
    return std::min(activity,crowding);
}

struct Book {
    struct Lot {
        unsigned i;
        int due;
        double quantity;
        double basis;
        double entry_mid{};
    };
    double cash=capital;
    double external_cash{};
    double reserved_margin=0.;
    double prev_nav=capital;
    double prev_settle=0.;
    int shorts=0;
    std::vector<double> base, avail, marks;
    std::vector<Lot> active;
    double prior_base_value{};
    std::array<std::vector<double>,3> used;
    const std::vector<Market>& markets;
    const Day* current_day{};
    int accounting_day{};

    explicit Book(unsigned n, const std::vector<Market>& venues, double reserve = 0.)
        : external_cash(reserve), base(n), avail(n), marks(n), markets(venues) {
        for(auto& u:used) u.resize(n);
    }

    double free(const Config& c) const {
        return std::max(0., cash - (c.strict_t0 ? 0. : reserved_margin));
    }

    double round_order(double raw, unsigned id, const Config& c) const {
        if (c.strict_t0 && markets[id] == Market::sse_star) {
            const double whole = std::floor(raw + 1.e-9);
            return whole >= 200. ? whole : 0.;
        }
        return lots(raw);
    }

    double capacity(const Stock& stock, unsigned id, int window, const Config& c) const {
        if (c.strict_t0 && window > 0) return current_day->aligned[id][2 * (window - 1)];
        return stock[cap_entry + window + (window == 2 ? c.close_cap_alt : 0)];
    }

    double price(const Stock& s, unsigned id, int w, bool buy, const Config& c, Result* a) const {
        const auto k=quote_start+8*w;
        const double bid=s[k], ask=s[k+1], mid=s[k+2];
        if (!positive(bid) || !positive(ask) || !positive(mid) || bid>ask ||
            s[k+3+static_cast<int>(buy)]!=0. || s[k+5]!=0. || s[k+6]!=0. || s[k+7]!=0.) {
            if (a) ++a->blocked_quote;
            return 0.;
        }
        if (!positive(s[executable]) || !positive(s[volume]) || !positive(s[factor]) ||
            !positive(capacity(s, id, w, c))) {
            if (a) ++a->blocked_trade;
            return 0.;
        }
        const double px = buy ? ask + (c.slip - 1.) * std::max(0., ask - mid)
                              : bid - (c.slip - 1.) * std::max(0., mid - bid);
        const double high = c.strict_t0 && w > 0 ? current_day->aligned[id][2 * w - 1]
                                                  : s[max_entry + 2 * w];
        if (!positive(px)) return 0.;
        if ((buy && positive(s[limit_up]) &&
             (px>=s[limit_up]-tiny || s[min_entry+2*w]>=s[limit_up]-tiny)) ||
            (!buy && positive(s[limit_down]) &&
             (px<=s[limit_down]+tiny || high<=s[limit_down]+tiny))) {
            if (a) ++a->blocked_limit;
            return 0.;
        }
        return px;
    }

    double max_value(const Stock& s, unsigned i, int w, const Config& c) const {
        return std::max(0., c.participation*nz(capacity(s, i, w, c))-used[w][i]);
    }

    double fill(const Stock& s, unsigned i, int w, bool buy, double want, double budget,
                const Config& c, Result& r, double& fill_value, bool base_order=false) {
        fill_value=0.;
        if (!(want>tiny)) return 0.;
        const double px=price(s, i, w, buy, c, base_order ? nullptr : &r);
        if (px<=0.) return 0.;
        const double fee=buy ? buy_fee : sell_fee;
        const double cap=max_value(s,i,w,c);
        double raw=std::min(want*s[factor],cap/px);
        if (buy) {
            const double cash_limited=std::min(free(c),budget)/(px*(1.+fee));
            if (!base_order && cash_limited+tiny<raw) ++r.clip_cash;
            raw=round_order(std::min(raw,cash_limited), i, c);
        } else {
            raw=std::floor(raw+1.e-7);
            if (raw+tiny < want*s[factor]) raw=round_order(raw, i, c);
            // Only a complete holding liquidation can use a sub-minimum sell order.
            if (c.strict_t0 && markets[i] == Market::sse_star && raw < 200. &&
                (!base_order || base[i] * s[factor] > raw + tiny)) return 0.;
        }
        if (raw<1.) return 0.;
        const double final=raw/s[factor];
        if (final>want+tiny) throw std::runtime_error("Overfilled wanted shares");
        fill_value=raw*px;
        const double charge=fill_value*fee;
        cash+=(buy ? -fill_value : fill_value)-charge;
        r.stock_fee+=charge;
        if (base_order) r.base_fee += charge;
        used[w][i]+=fill_value;
        if (used[w][i]>c.participation*capacity(s, i, w, c)+tiny || cash < -tiny)
            throw std::runtime_error("Cash or stock participation breach");
        return final;
    }

    void exit_due(const Day& day, int t, int w, const Config& c, Result& r) {
        for(auto& l:active) {
            if(l.quantity<=tiny || l.due>t) continue;
            const auto& s=day.rows[l.i];
            r.due_sell+=l.quantity*marks[l.i];
            double value=0.;
            const double q=fill(s,l.i,w,false,l.quantity,0.,c,r,value);
            if (q>tiny) {
                const double basis=l.basis*q/l.quantity;
                r.realized_stock+=value*(1.-sell_fee)-basis;
                r.sell+=value;
                l.basis-=basis;
                l.quantity-=q;
                if (c.strict_t0) {
                    r.prior_carry_proceeds += value;
                    r.prior_carry_fee += value * sell_fee;
                    const double unit_mid = s[quote_start + 8 * w + 2] * s[factor];
                    const double anchor = positive(s[open_mark]) ? s[open_mark] : marks[l.i];
                    r.prior_disposal_mid += q * (unit_mid - anchor);
                    r.prior_disposal_price_cost += q * unit_mid - value;
                }
            }
        }
    }

    void rebalance(const Day& d, const Config& c, double pct, Result& r) {
        const double nominal=prev_nav*pct;
        std::vector<double> gap(base.size());
        double request=0.;
        for (const auto i:d.observed) {
            const auto& s=d.rows[i];
            if (!positive(s[reference]) || !positive(s[factor])) continue;
            const double weight = c.strict_t0 ?
                base_weight(d, c.basket, i) : nz(s[weight_index+c.pool]);
            const double target = round_order(nominal * weight / s[reference], i, c) / s[factor];
            gap[i]=target-base[i];
            if (gap[i]<-tiny) {
                double value=0.;
                const double q=fill(s,i,0,false,std::min(-gap[i],avail[i]),0.,c,r,value,true);
                base[i]-=q;
                avail[i]-=q;
                r.base_sell+=value;
            } else {
                request+=std::max(0.,gap[i])*s[reference]*s[factor]*(1.+buy_fee);
            }
        }
        const double scale=request>0. ? std::min(1.,free(c)/request) : 0.;
        for (const auto i:d.observed) {
            if (gap[i]<=tiny) continue;
            const auto& s=d.rows[i];
            const double spend=gap[i]*s[reference]*s[factor]*(1.+buy_fee)*scale;
            double value=0.;
            base[i]+=fill(s,i,0,true,gap[i],spend,c,r,value,true);
            r.base_buy+=value;
        }
    }

    void signal(const Day& d, int t, const Config& c, double stock_target, Result& r) {
        std::vector<unsigned> ranked;
        const bool frozen_w1 = c.basket == 0 && c.market_high && c.percentile == 5;
        if (c.strict_t0) {
            for (auto id : d.observed) {
                const auto& row = d.rows[id];
                if (!positive(base_weight(d, c.basket, id))) continue;
                ++r.members;
                const bool high = positive(row[weight_market_liquid]);
                r.high_intersection += high;
                if ((c.market_high && !high) || !positive(row[reference]) ||
                    !positive(row[executable]) || !std::isfinite(row[sig_morning + c.channel])) continue;
                ranked.push_back(id);
            }
            r.eligible = ranked.size();
            if (!frozen_w1 && !ranked.empty()) {
                std::stable_sort(ranked.begin(), ranked.end(), [&](unsigned a, unsigned b) {
                    return d.rows[a][sig_morning + c.channel] > d.rows[b][sig_morning + c.channel];
                });
                const auto n = (ranked.size() * c.percentile + 99) / 100;
                const double cutoff = d.rows[ranked[n - 1]][sig_morning + c.channel];
                ranked.erase(std::find_if(ranked.begin() + n, ranked.end(), [&](unsigned id) {
                    return d.rows[id][sig_morning + c.channel] < cutoff;
                }), ranked.end());
            }
        }
        const auto& highs = c.strict_t0 ? (frozen_w1 ? d.t0_top[c.channel] : ranked)
                                        : d.top[c.pool*2+c.channel];
        if (highs.empty()) return;
        const double allocation=std::max(0.,prev_nav*(1.-stock_target)*r.gate_scale);
        const double unit=allocation/highs.size();
        r.wanted_buy=allocation;
        r.pre_buy_cash=free(c);
        const double buy_free_before=std::min(free(c),allocation);
        std::vector<int> weak_order;
        if (c.exit==1) {
            const auto& group=d.size_bands[c.pool];
            for(const auto i:d.observed) {
                if (avail[i]>tiny && group[i]>=0 && std::isfinite(d.rows[i][sig_morning+c.channel]) &&
                    std::find(highs.begin(),highs.end(),i)==highs.end()) weak_order.push_back(i);
            }
            std::stable_sort(weak_order.begin(),weak_order.end(),[&](int a,int b) {
                return d.rows[a][sig_morning+c.channel]<d.rows[b][sig_morning+c.channel];
            });
        }
        double remaining=allocation;
        for(const auto i:highs) {
            const auto& s=d.rows[i];
            if (price(s, i, 0, true, c, nullptr)>0.) r.potential+=max_value(s,i,0,c);
            if (unit<=tiny) continue;
            double budget=std::min({buy_free_before/highs.size(),remaining,free(c)});
            if (c.exit==1) {
                int group=d.size_bands[c.pool][i];
                double released=0.;
                if(group>=0) {
                    for (const auto j:weak_order) {
                        if (d.size_bands[c.pool][j]!=group || avail[j]<=tiny) continue;
                        const auto& weak=d.rows[j];
                        if (!positive(weak[reference])) continue;
                        const double target=std::min(unit-released,remaining);
                        if (target<=tiny) break;
                        double value=0.;
                        const double want=lots(target/weak[reference])/weak[factor];
                        const double cut=fill(weak,j,0,false,std::min(want,avail[j]),0.,c,r,value);
                        base[j]-=cut;
                        avail[j]-=cut;
                        r.matched_sell+=value;
                        released+=value*(1.-sell_fee);
                    }
                }
                // Match actual sale proceeds, preserving the stock sleeve. The remaining cash is retained.
                budget=std::min({released,remaining,free(c)});
                if (stock_target<=tiny) budget=std::min({buy_free_before/highs.size(),remaining,free(c)});
            }
            double value=0.;
            const double requested = round_order(unit / s[reference], i, c) / s[factor];
            const double want = c.strict_t0 ? std::min(requested, avail[i]) : requested;
            if (c.strict_t0) {
                r.inventory_clipped_shares += (requested - want) * s[factor];
                r.attempted += requested > tiny;
                r.old_hits += requested > want + tiny;
            }
            const double new_qty=fill(s,i,0,true,want,budget,c,r,value);
            if (new_qty<=tiny) continue;
            r.buy+=value;
            ++r.hits;
            remaining-=value*(1.+buy_fee);
            const double cost=value*(1.+buy_fee);
            if (c.exit==0 || c.exit==1) {
                active.push_back({i,t+1,new_qty,cost,s[quote_start + 2] * s[factor]});
            } else {
                active.push_back({i,t+c.exit-1,new_qty,cost});
            }
        }
    }

    void same_day_exit(const Day& d, int t, int w, const Config& c, Result& r, std::size_t prior) {
        for (std::size_t i=prior;i<active.size();++i) {
            auto& l=active[i];
            const auto& s=d.rows[l.i];
            const double want=std::min(l.quantity,avail[l.i]);
            r.due_sell+=l.quantity*marks[l.i];
            if (c.strict_t0) {
                if ((l.quantity - want) * s[factor] > tiny)
                    throw std::runtime_error("T0 buy exceeded old deliverable shares: " + d.date);
            } else {
                r.locked_block += (l.quantity - want) * marks[l.i];
            }
            double value=0.;
            const double sold=fill(s,l.i,w,false,want,0.,c,r,value);
            // Sell old shares and put the same quantity of today's buy in the base sleeve.
            avail[l.i]-=sold;
            const double share=l.quantity>0. ? sold/l.quantity : 0.;
            r.realized_stock+=value*(1.-sell_fee)-l.basis*share;
            if (c.strict_t0 && sold > tiny) {
                const double entry_cash = l.basis * share / (1. + buy_fee);
                const double exit_mid = s[quote_start + 8 * w + 2] * s[factor];
                r.matched_buy += entry_cash;
                r.matched_gross_mid += sold * (exit_mid - l.entry_mid);
                r.matched_price_cost += entry_cash - sold * l.entry_mid + sold * exit_mid - value;
                r.matched_fee += entry_cash * buy_fee + value * sell_fee;
            }
            l.quantity-=sold;
            if (c.strict_t0) r.exit_residual_shares += l.quantity * s[factor];
            l.basis*=1.-share;
            r.sell+=value;
            if(l.due!=t+1 || base[l.i]+tiny<avail[l.i]) throw std::runtime_error("T+1 inventory");
        }
    }

    void mark(const Day& d, const Config& c, Result& r) {
        for(const auto i:d.observed) if (positive(d.rows[i][close_mark])) marks[i]=d.rows[i][close_mark];
        auto value_at=[&](unsigned i,double q) {
            if (q<=tiny) return 0.;
            if (!positive(marks[i])) throw std::runtime_error("Missing held mark: "+d.date);
            const auto& s=d.rows[i];
            const double amount=q*marks[i];
            r.stock_value+=amount;
            if (std::isfinite(s[beta])) {
                r.beta_coverage+=amount;
                return amount*s[beta];
            }
            return 0.;
        };
        double b=0.;
        for(unsigned i=0;i<base.size();++i) b+=value_at(i,base[i]);
        r.base_value = r.stock_value;
        r.previous_base_value = prior_base_value;
        r.base_pnl = r.base_value - prior_base_value + r.base_sell - r.base_buy - r.base_fee;
        prior_base_value = r.base_value;
        if (c.strict_t0) {
            // Unknown industry is a separate bucket. Omitted market caps have a separate weight denominator.
            constexpr int unknown = 31;
            std::array<double, 32> target{}, actual{}, csi2000{}, csi1000{};
            double target_cap=0., actual_cap=0., ix_cap=0., small_cap=0.;
            double target_known=0., actual_known=0., ix_known=0., small_known=0., total_squared=0.;
            for (unsigned i = 0; i < base.size(); ++i) {
                const auto& s = d.rows[i];
                const double wt = base_weight(d, c.basket, i);
                const double wa = r.base_value > 0. ? base[i] * marks[i] / r.base_value : 0.;
                const double wi = base_weight(d, 0, i), ws = base_weight(d, 1, i);
                const int group = std::isfinite(s[industry]) && s[industry] >= 0. && s[industry] < unknown
                                  ? static_cast<int>(s[industry]) : unknown;
                target[group] += wt;
                actual[group] += wa;
                csi2000[group] += wi;
                csi1000[group] += ws;
                r.holdings += base[i] > tiny;
                if (wt == 0.) r.base_off_target_weight += wa;
                total_squared += wa * wa;
                if (std::isfinite(s[log_cap])) {
                    target_cap += wt * s[log_cap]; target_known += wt;
                    actual_cap += wa * s[log_cap]; actual_known += wa;
                    ix_cap += wi * s[log_cap]; ix_known += wi;
                    small_cap += ws * s[log_cap]; small_known += ws;
                }
            }
            for (int k = 0; k <= unknown; ++k) {
                r.target_index_industry_gap = std::max(r.target_index_industry_gap, std::abs(target[k] - csi2000[k]));
                r.actual_index_industry_gap = std::max(r.actual_index_industry_gap, std::abs(actual[k] - csi2000[k]));
                r.target_csi1000_industry_gap = std::max(r.target_csi1000_industry_gap, std::abs(target[k] - csi1000[k]));
                r.actual_csi1000_industry_gap = std::max(r.actual_csi1000_industry_gap, std::abs(actual[k] - csi1000[k]));
            }
            r.base_effective_names = total_squared > 0. ? 1. / total_squared : 0.;
            const double missing = std::numeric_limits<double>::quiet_NaN();
            r.target_log_cap_gap = target_known && ix_known ? target_cap / target_known - ix_cap / ix_known : missing;
            r.actual_log_cap_gap = actual_known && ix_known ? actual_cap / actual_known - ix_cap / ix_known : missing;
            r.target_csi1000_log_cap_gap = target_known && small_known ? target_cap / target_known - small_cap / small_known : missing;
            r.actual_csi1000_log_cap_gap = actual_known && small_known ? actual_cap / actual_known - small_cap / small_known : missing;
        }
        for(const auto& l:active) {
            b+=value_at(l.i,l.quantity);
            r.active_value+=l.quantity*marks[l.i];
            if (c.strict_t0 && l.due == accounting_day + 1) {
                r.new_carry_value += l.quantity * marks[l.i];
                r.new_carry_mid_pnl += l.quantity * (marks[l.i] - l.entry_mid);
                const double purchase = l.basis / (1. + buy_fee);
                r.new_carry_price_cost += purchase - l.quantity * l.entry_mid;
                r.new_carry_buy_fee += purchase * buy_fee;
            } else if (c.strict_t0) {
                r.prior_carry_end += l.quantity * marks[l.i];
            }
        }
        r.hedge_target=c.hedge*std::max(0.,b);
        double& collateral = c.strict_t0 ? external_cash : cash;
        const double keep=shorts;
        if (shorts) {
            r.future_vm=(prev_settle-(d.roll ? d.old_settle : d.settle))*d.multiplier*shorts;
            collateral+=r.future_vm;
        }
        const double per_contract=d.settle*d.multiplier;
        const int desired=static_cast<int>(std::floor(r.hedge_target/per_contract));
        auto cost=[&](int next) {
            if (d.roll) {
                const double old=keep*nz(d.old_settle)*d.multiplier;
                const double fresh=next*per_contract;
                return (old+fresh)*im_side_fee+std::min(old,fresh)*d.roll_bp/10000.;
            }
            return std::abs(next-keep)*per_contract*im_side_fee;
        };
        shorts=desired;
        if (c.strict_t0) {
            r.margin_shortfall = std::max(0., cost(desired) + desired * per_contract * d.margin_rate -
                                             collateral);
        }
        while (shorts > 0 && cost(shorts) + shorts * per_contract * d.margin_rate > collateral) --shorts;
        if (d.roll) {
            r.future_roll=std::min(keep*nz(d.old_settle)*d.multiplier,shorts*per_contract)*d.roll_bp/10000.;
        }
        r.future_fee=cost(shorts)-r.future_roll;
        collateral-=cost(shorts);
        reserved_margin=shorts*per_contract*d.margin_rate;
        prev_settle=d.settle;
        if (!c.strict_t0 && collateral + tiny < reserved_margin)
            throw std::runtime_error("Futures margin breach: "+d.date);
        r.hedge_actual=shorts*per_contract;
        r.margin=reserved_margin;
        r.cash=cash;
        r.spot_nav = cash + r.stock_value;
        r.external_cash = external_cash;
        r.nav = r.spot_nav + r.external_cash;
        if (!positive(r.nav) || !positive(r.spot_nav)) throw std::runtime_error("Nonpositive equity");
        prev_nav = c.strict_t0 ? r.spot_nav : r.nav;
    }

    Result run_day(const Day& d, int t, const Config& c, double pct, double gate) {
        Result r;
        current_day = &d;
        accounting_day = t;
        if (c.strict_t0) {
            for (const auto& l : active) {
                const auto& s = d.rows[l.i];
                r.prior_carry_open += l.quantity * marks[l.i];
                if (positive(s[open_mark])) {
                    r.prior_carry_gap += l.quantity * (s[open_mark] - marks[l.i]);
                } else {
                    r.prior_missing_open_yuan += l.quantity * marks[l.i];
                    if (positive(s[reference]) && positive(s[factor]))
                        r.prior_carry_gap += l.quantity * (s[reference] * s[factor] - marks[l.i]);
                }
            }
        }
        r.target_stock=pct;
        r.gate_scale=gate;
        for (auto& u:used) std::fill(u.begin(),u.end(),0.);
        for (const auto i:d.observed) {
            if (positive(d.rows[i][reference]) && positive(d.rows[i][factor]))
                marks[i]=d.rows[i][reference]*d.rows[i][factor];
            if (!positive(d.rows[i][retired])) continue;
            r.retired_writeoff+=base[i]*marks[i];
            base[i]=0.;
        }
        for (auto& l:active) if (positive(d.rows[l.i][retired])) {
            r.retired_writeoff+=l.quantity*marks[l.i];
            l.quantity=0.;
        }
        avail=base;
        const int exit_window=1+c.channel;
        if (c.exit==0 || c.exit==1) exit_due(d,t,0,c,r);
        rebalance(d,c,pct,r);
        const std::size_t previous_size=active.size();
        if (!c.passive) signal(d,t,c,pct,r);
        if (c.exit==0) same_day_exit(d,t,exit_window,c,r,previous_size);
        if (c.exit>=2) exit_due(d,t,exit_window,c,r);
        active.erase(std::remove_if(active.begin(),active.end(),
                                    [](const auto& l){return l.quantity<=tiny;}),active.end());
        const double previous_nav = prev_nav;
        mark(d,c,r);
        if (c.strict_t0) {
            const double direct = r.matched_gross_mid - r.matched_price_cost - r.matched_fee;
            const double new_carry = r.new_carry_mid_pnl - r.new_carry_price_cost - r.new_carry_buy_fee;
            const double old_carry = r.prior_carry_end - r.prior_carry_open +
                                     r.prior_carry_proceeds - r.prior_carry_fee;
            r.identity_error = r.spot_nav - previous_nav - r.base_pnl - direct - new_carry - old_carry;
            if (std::abs(r.identity_error) > 0.01)
                throw std::runtime_error("P&L identity failed: " + d.date);
        }
        for (double n:base) if(n < -tiny) throw std::runtime_error("Negative shares");
        r.active_position=active.size();
        return r;
    }
};

std::vector<Result> run(const std::vector<Day>& data, const Config& c, const Risk& risk,
                        const std::vector<Market>& markets) {
    Book book(static_cast<unsigned>(data.front().rows.size()), markets, c.external_reserve * capital);
    std::vector<Result> res;
    res.reserve(data.size());
    for (unsigned t=0;t<data.size();++t) {
        const auto& day=data[t];
        double pct=c.schedule.empty() ? c.stock : c.schedule[t];
        if (c.adaptation_window>0 && t>=static_cast<unsigned>(std::max(c.adaptation_window,c.adaptation_after))) {
            double cap=0., want=0., filled=0.;
            for (std::size_t h=t-c.adaptation_window;h<t;++h) {
                const auto& past=res[h];
                cap+=past.potential/past.nav;
                want+=past.wanted_buy/past.nav;
                filled+=past.buy/past.nav;
            }
            if (want>0.) {
                const double utilization=std::clamp(filled/want,.10,1.);
                const double cash=c.k*cap/c.adaptation_window*utilization;
                pct=1.-std::clamp(cash,.05,.50);
            }
        }
        const double prev_cash=book.cash;
        const double prev_external = book.external_cash;
        auto r=book.run_day(day,static_cast<int>(t),c,pct,gate_of(c,risk,t));
        const double stock_flow=r.base_sell+r.matched_sell+r.sell-r.base_buy-r.buy;
        const double future_flow = r.future_vm - r.future_fee - r.future_roll;
        const double spot_error = r.cash - (prev_cash + stock_flow - r.stock_fee +
                                             (c.strict_t0 ? 0. : future_flow));
        const double external_error = r.external_cash - (prev_external + (c.strict_t0 ? future_flow : 0.));
        r.equity_identity_error = std::max(std::abs(spot_error), std::abs(external_error));
        if (r.equity_identity_error>.01) throw std::runtime_error(c.name+": unbalanced cash");
        res.push_back(r);
    }
    return res;
}

std::vector<Config> configs(const std::filesystem::path& path, std::size_t dates, bool strict_t0) {
    std::vector<Config> c;
    std::ifstream in(path);
    for(std::string line; std::getline(in,line);) {
        if(line.empty()) continue;
        std::istringstream f(line);
        Config a;
        if (!(f>>a.name>>a.pool>>a.channel>>a.exit>>a.gate>>a.passive>>a.stock>>a.hedge>>
                a.slip>>a.participation>>a.adaptation_window>>a.k>>a.close_cap_alt>>a.adaptation_after)) throw std::runtime_error(line);
        a.strict_t0 = strict_t0;
        if (strict_t0) {
            if (!(f >> a.external_reserve) || a.pool != 0 || a.exit != 0 || a.gate < 0 || a.gate > 1 ||
                a.adaptation_window || a.adaptation_after || a.close_cap_alt ||
                (a.external_reserve != 0. && a.external_reserve != .15 && a.external_reserve != .25) ||
                (a.external_reserve == 0. && a.hedge != 0.))
                throw std::runtime_error("W1 config outside contract: " + a.name);
        }
        if (strict_t0 && (!(f >> a.basket >> a.percentile >> a.market_high) ||
            a.basket < 0 || a.basket > 5 ||
            (a.percentile != 1 && a.percentile != 2 && a.percentile != 5)))
            throw std::runtime_error("Stage 1A configuration: " + a.name);
        for(double x; f>>x;) a.schedule.push_back(x);
        if (!f.eof() || (strict_t0 && !a.schedule.empty()))
            throw std::runtime_error("Unexpected config values: " + a.name);
        if (a.schedule.size()==dates*2) {
            for (std::size_t i=dates;i<a.schedule.size();++i) {
                if (a.schedule[i]<0. || a.schedule[i]>3. || std::floor(a.schedule[i])!=a.schedule[i])
                    throw std::runtime_error("Gate schedule");
                a.gate_schedule.push_back(static_cast<int>(a.schedule[i]));
            }
            a.schedule.resize(dates);
        }
        if (a.pool<0 || a.pool>2 || a.channel<0 || a.channel>1 ||
            a.exit<0 || a.exit>4 || a.gate<0 || a.gate>3 || !(a.stock>=0. && a.stock<=1.) ||
            !(a.hedge>=0. && a.hedge<=1.) || !(a.slip>=1.) || !(a.participation>0. && a.participation<=.1) ||
            a.close_cap_alt<0 || a.close_cap_alt>1 || a.adaptation_after<0 ||
            (a.schedule.size()!=0 && a.schedule.size()!=dates))
            throw std::runtime_error("Config outside contract: "+a.name);
        if (a.passive && a.adaptation_window)
            throw std::runtime_error("Adaptive baseline must use realized target schedule");
        c.push_back(std::move(a));
    }
    if (c.empty()) throw std::runtime_error("No accounts");
    return c;
}

std::vector<double> benchmark(const std::vector<Day>& data, bool strict_t0) {
    std::vector<double> marks(data.front().rows.size());
    std::vector<double> results;
    double nav=capital;
    for (const auto& day:data) {
        double ret=0., valued=0.;
        for (const auto i:day.observed) {
            const auto& row=day.rows[i];
            const double weight = strict_t0 ?
                (positive(row[weight_index]) ? 1. / day.index_members : 0.) : nz(row[weight_index]);
            const double prev=positive(row[reference]) ? row[reference]*row[factor] : marks[i];
            const double close=row[close_mark];
            if (weight>0. && positive(close) && positive(prev)) {
                ret+=weight*(close/prev-1.);
                valued+=weight;
            }
            if (positive(close)) marks[i]=close;
        }
        if (valued<.98 || valued>1.+tiny)
            throw std::runtime_error("Index valuation coverage below 98%: "+day.date);
        nav*=1.+ret;
        results.push_back(nav);
    }
    return results;
}

void write_results(const std::filesystem::path& dest, const std::vector<Day>& data,
                   const std::vector<Config>& c, const Matrix& matrix, const Risk& risk) {
    std::ofstream out(dest);
    out<<std::setprecision(16);
    out<<"account,date,nav,cash,stock_value,margin,future_vm,future_fee,future_roll,"
       <<"hedge_target,hedge_actual,beta_coverage,gate_scale,target_stock,wanted_buy,buy,"
       <<"due_sell,sell,matched_sell,locked_block,base_buy,base_sell,stock_fee,retired_writeoff,"
       <<"active_value,potential,pre_buy_cash,active_position,realized_stock,blocked_limit,"
       <<"blocked_quote,blocked_trade,clip_cash,cash_error,index_nav,activity_rank,vol_rank,crowd_rank";
    const bool strict_t0 = c.front().strict_t0;
    if (strict_t0)
        out << ",spot_nav,external_cash,margin_shortfall,exit_residual_shares,inventory_clipped_shares,"
               "csi2000_members,sse_members,szse_candidates,sse_candidates";
    out << '\n';
    const auto bas=benchmark(data, strict_t0);
    for (std::size_t j=0;j<c.size();++j) {
        for (std::size_t i=0;i<data.size();++i) {
            const auto& r=matrix[j][i];
            out<<c[j].name<<','<<data[i].date<<','<<r.nav<<','<<r.cash<<','<<r.stock_value<<','
               <<r.margin<<','<<r.future_vm<<','<<r.future_fee<<','<<r.future_roll<<','<<r.hedge_target<<','
               <<r.hedge_actual<<','<<r.beta_coverage<<','<<r.gate_scale<<','<<r.target_stock<<','
               <<r.wanted_buy<<','<<r.buy<<','<<r.due_sell<<','<<r.sell<<','<<r.matched_sell<<','
               <<r.locked_block<<','<<r.base_buy<<','<<r.base_sell<<','<<r.stock_fee<<','
               <<r.retired_writeoff<<','<<r.active_value<<','<<r.potential<<','<<r.pre_buy_cash<<','
               <<r.active_position<<','<<r.realized_stock<<','<<r.blocked_limit<<','<<r.blocked_quote
               <<','<<r.blocked_trade<<','<<r.clip_cash<<','<<r.equity_identity_error<<','<<bas[i]
               <<','<<risk.activity[i]<<','<<risk.volatility[i]<<','
               <<risk.crowded[c[j].pool*2+c[j].channel][i];
            if (strict_t0) {
                const auto& day = data[i];
                out << ',' << r.spot_nav << ',' << r.external_cash << ',' << r.margin_shortfall
                    << ',' << r.exit_residual_shares << ',' << r.inventory_clipped_shares
                    << ',' << day.index_members << ',' << day.sse_members
                    << ',' << day.szse_candidates[c[j].channel] << ',' << day.sse_candidates[c[j].channel];
            }
            out << '\n';
        }
    }
    if (!out) throw std::runtime_error("Could not write result file");
}


void write_periods(const std::filesystem::path& destination, const std::vector<Day>& days,
                   const std::vector<Config>& configs, const Matrix& matrix) {
    const auto normal = std::upper_bound(days.begin(), days.end(), normal_end,
        [](std::string_view date, const Day& day) { return date < day.date; });
    const auto split = static_cast<std::size_t>(normal - days.begin());
    using Bounds = std::pair<std::size_t, std::size_t>;
    const std::array<Bounds, 3> segments{{{0, days.size()}, {0, split}, {split, days.size()}}};
    const std::array<std::string_view, 3> names{"all", "normal", "tail"};
    std::ofstream out(destination);
    out << std::setprecision(16)
        << "account,period,days,first_date,last_date,initial_spot_yuan,initial_external_yuan,"
           "stock_target,channel,gate,passive,spot_return,total_return,max_drawdown,worst_day_bp,"
           "net_pnl_yuan,mean_daily_bp,mean_excess_bp,excess_sharpe,relative_drawdown,"
           "buy_yuan,sell_yuan,locked_block_yuan,execution_residual_days,end_active_value,"
           "peak_margin_yuan,im_vm_yuan,im_cost_yuan,margin_shortfall_days,scaled_days,szse_score_days,"
           "sse_score_days,first_day_nav_yuan,final_nav_yuan,external_equity_at_end,max_cash_error_yuan\n";
    for (std::size_t j = 0; j < configs.size(); ++j) {
        const auto& c = configs[j];
        const auto& arm = matrix[j];
        const auto paired = std::find_if(configs.begin(), configs.end(), [&](const Config& base) {
            return base.passive && base.stock == c.stock && base.channel == c.channel &&
                base.slip == c.slip && base.participation == c.participation && base.hedge == c.hedge &&
                base.external_reserve == c.external_reserve;
        });
        if (paired == configs.end()) throw std::runtime_error("Missing matched passive account: " + c.name);
        const auto& base = matrix[static_cast<std::size_t>(paired - configs.begin())];
        const double initial_nav = capital * (1. + c.external_reserve);
        for (std::size_t window = 0; window < segments.size(); ++window) {
            const auto [begin, end] = segments[window];
            if (begin == end) continue;
            double before = begin ? arm[begin - 1].nav : initial_nav;
            double before_base = begin ? base[begin - 1].nav : initial_nav;
            const double start = before;
            const double start_spot = begin ? arm[begin - 1].spot_nav : capital;
            const double start_base = before_base;
            double peak = start, drawdown = 0., worst = std::numeric_limits<double>::infinity();
            double relative_peak = 1., relative_drawdown = 0.;
            double daily_sum = 0., excess_sum = 0., excess_squares = 0.;
            double buy = 0., sell = 0., locked = 0., margin = 0., vm = 0., costs = 0., error = 0.;
            unsigned residual_days = 0, shortfall_days = 0, scaled_days = 0, sse_days = 0, szse_days = 0;
            for (auto day = begin; day < end; ++day) {
                const auto& result = arm[day];
                const double daily = result.nav / before - 1.;
                const double excess = daily - (base[day].nav / before_base - 1.);
                daily_sum += daily;
                excess_sum += excess;
                excess_squares += excess * excess;
                before = result.nav;
                before_base = base[day].nav;
                peak = std::max(peak, result.nav);
                drawdown = std::max(drawdown, 1. - result.nav / peak);
                const double relative = (result.nav / start) / (base[day].nav / start_base);
                relative_peak = std::max(relative_peak, relative);
                relative_drawdown = std::max(relative_drawdown, 1. - relative / relative_peak);
                worst = std::min(worst, daily);
                buy += result.buy;
                sell += result.sell;
                locked += result.locked_block;
                margin = std::max(margin, result.margin);
                vm += result.future_vm;
                costs += result.future_fee + result.future_roll;
                error = std::max(error, result.equity_identity_error);
                residual_days += result.exit_residual_shares > tiny;
                shortfall_days += result.margin_shortfall > tiny;
                scaled_days += result.gate_scale < 1.;
                szse_days += days[day].szse_candidates[c.channel] > 0;
                sse_days += days[day].sse_candidates[c.channel] > 0;
            }
            const auto count = end - begin;
            const auto& last = arm[end - 1];
            const double variance = count > 1 ?
                (excess_squares - excess_sum * excess_sum / count) / (count - 1) : 0.;
            out << c.name << ',' << names[window] << ',' << count << ',' << days[begin].date << ','
                << days[end - 1].date << ',' << capital << ',' << c.external_reserve * capital << ','
                << c.stock << ',' << (c.channel == 0 ? "morning" : "close") << ',' << c.gate << ',' << c.passive
                << ',' << last.spot_nav / start_spot - 1. << ',' << last.nav / start - 1. << ','
                << drawdown << ',' << worst * 10000. << ',' << last.nav - start << ','
                << daily_sum / count * 10000. << ',' << excess_sum / count * 10000. << ',';
            if (variance > 1.e-26) out << excess_sum / count * std::sqrt(252. / variance);
            out << ',' << relative_drawdown << ',' << buy << ',' << sell << ',' << locked << ','
                << residual_days << ',' << last.active_value << ',' << margin << ',' << vm << ',' << costs
                << ',' << shortfall_days << ',' << scaled_days << ',' << szse_days << ',' << sse_days << ','
                << start << ',' << last.nav << ',' << last.external_cash << ',' << error << '\n';
        }
    }
    if (!out) throw std::runtime_error("Could not write periods file");
}

void self_test() {
    const std::vector<Market> no_markets;
    Stock s{};
    s[factor]=1.; s[reference]=10.; s[volume]=10000.; s[executable]=1.;
    s[limit_up]=11.; s[limit_down]=9.;
    s[quote_start]=9.99; s[quote_start+1]=10.01; s[quote_start+2]=10.;
    s[cap_entry]=100000.; s[min_entry]=9.9; s[max_entry]=10.1;
    s[quote_start+8]=10.09; s[quote_start+9]=10.11; s[quote_start+10]=10.1;
    s[cap_morning]=1000000.; s[min_morning]=10.; s[max_morning]=10.2;
    s[close_mark]=10.1; s[beta]=1.;
    Config c;
    c.slip=1.; c.participation=.10; c.hedge=1.;
    Book b(1, no_markets);
    Result r;
    b.base[0]=b.avail[0]=500.;
    b.marks[0]=10.;
    double value=0.;
    double qty=b.fill(s,0,0,true,5000.,1.e6,c,r,value);
    if (qty!=900. || std::abs(value-9009.)>tiny || b.avail[0]!=500.)
        throw std::runtime_error("Buy participation or T+1 fixture");
    b.active.push_back({0,1,qty,value*(1.+buy_fee)});
    Day d;
    d.date="2024-07-01"; d.rows={s}; d.observed={0}; d.settle=5000.; d.multiplier=200.;
    d.margin_rate=.15;
    b.same_day_exit(d,0,1,c,r,0);
    if (b.base[0]!=500. || b.avail[0]!=0. || b.active[0].quantity!=400. ||
        std::abs(r.sell-5045.)>tiny || std::abs(r.locked_block-4000.)>tiny)
        throw std::runtime_error("Same-stock old-share fixture");
    b.shorts=2; b.prev_settle=4950.; d.old_settle=4975.; d.roll=1.; d.roll_bp=2.;
    b.mark(d,c,r);
    if (r.future_vm!=-10000. || std::abs(r.future_fee-22.885)>tiny || r.margin!=0.)
        throw std::runtime_error("IM old leg or collateral fixture");
    c.slip=2.; r=Result{};
    if (std::abs(b.price(s, 0, 0, true, c, &r)-10.02)>tiny)
        throw std::runtime_error("Stress spread fixture");
    s[min_entry]=11.;
    if (b.price(s, 0, 0, true, c, &r)!=0. || r.blocked_limit!=1)
        throw std::runtime_error("Price-limit fixture");
    std::cout<<"cash, T+1 old-share replacement, participation, IM rollover and price-limit fixture passed\n";
}
#include "stage1a_inputs.hpp"
} // namespace

int main(int argc,char** argv) {
    try {
        if (argc==2 && std::string(argv[1])=="--self-test") {
            self_test();
            return 0;
        }
        const bool strict_t0 = argc == 12 && std::string_view(argv[7]) == "--stage1a";
        if (argc != 7 && !strict_t0)
            throw std::runtime_error("Usage: ledger projections calendar configurations daily_csv stocks workers "
                                     "[--w1 codes aligned_windows periods_csv]");
        const int threads=std::stoi(argv[6]);
        const int stocks=std::stoi(argv[5]);
        if (threads<1 || threads>16 || stocks<1 || stocks>max_stocks) throw std::runtime_error("Run limit");
        const auto markets = strict_t0 ? read_markets(argv[8], stocks) : std::vector<Market>{};
        std::ifstream calendar(argv[2]);
        std::vector<Day> data;
        for (std::string date; calendar>>date;) {
            if (!data.empty() && data.back().date>=date) throw std::runtime_error("Calendar order");
            data.push_back(read_day(argv[1],date,stocks));
            if (strict_t0) prepare_t0(data.back(), markets, argv[9]);
        }
        if (data.empty() || data.size()>566) throw std::runtime_error("Date count");
        if (strict_t0 && data.size() == 566 &&
            (data.front().date != "2024-07-01" || data[483].date != normal_end ||
             data[484].date <= normal_end || data.back().date != "2026-10-30"))
            throw std::runtime_error("The 566-day calendar must split into 484 normal and 82 tail days");
        if (strict_t0) prepare_baskets(data, argv[11]);
        const auto c=configs(argv[3],data.size(),strict_t0);
        const auto risk=state_ranks(data);
        Matrix matrix(c.size());
        std::vector<std::string> errors(c.size());
        std::atomic<std::size_t> next=0;
        auto work=[&]() {
            while (true) {
                const auto idx=next.fetch_add(1);
                if (idx>=c.size()) return;
                try { matrix[idx]=run(data,c[idx],risk,markets); }
                catch (const std::exception& ex) { errors[idx]=ex.what(); }
            }
        };
        std::vector<std::thread> workers;
        for (int i=1;i<threads;++i) workers.emplace_back(work);
        work();
        for (auto& t:workers) t.join();
        for (std::size_t i=0;i<c.size();++i) {
            if (!errors[i].empty()) throw std::runtime_error(c[i].name+" "+errors[i]);
        }
        write_results(argv[4],data,c,matrix,risk);
        if (strict_t0) write_stage1a(argv[10], data, c, matrix);
        std::cout<<data.size()<<" dates, "<<c.size()<<" accounts, "<<threads<<" workers\n";
    } catch (const std::exception& ex) {
        std::cerr<<ex.what()<<'\n';
        return 1;
    }
}
