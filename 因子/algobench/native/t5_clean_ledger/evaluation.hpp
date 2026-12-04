// Included after the Stage 1A writer. All returns and intervals use 242 trading days.
namespace evaluation {
constexpr double year = 242.;
constexpr std::size_t hac_lag = 5;

struct RiskSeries {
    double mean{}, lo{}, hi{}, sharpe{}, drawdown{}, compounded{};
};

RiskSeries summarize(const std::vector<double>& daily, const std::vector<double>& equity_returns) {
    const auto n = daily.size();
    if (n < 2 || n != equity_returns.size()) throw std::runtime_error("Insufficient segment");
    const double center = std::accumulate(daily.begin(),daily.end(),0.) / n;
    double sum_squared = 0.;
    for (const auto value : daily) sum_squared += (value-center)*(value-center);
    double variance = sum_squared / n;
    // Bartlett-weighted Newey–West on the paired daily excess, with fixed lag five.
    for (std::size_t lag=1; lag<=hac_lag && lag<n; ++lag) {
        double product = 0.;
        for (std::size_t i=lag; i<n; ++i) product += (daily[i]-center)*(daily[i-lag]-center);
        variance += 2. * (1. - double(lag)/(hac_lag+1)) * product / n;
    }
    const double half_width = 1.959963984540054 * std::sqrt(std::max(0.,variance)/n);
    double equity = 1., peak = 1., max_drawdown = 0.;
    for (const auto value : equity_returns) {
        equity *= 1.+value;
        peak = std::max(peak,equity);
        max_drawdown = std::min(max_drawdown,equity/peak-1.);
    }
    return {year*center,year*(center-half_width),year*(center+half_width),
            sum_squared > 0. ? std::sqrt(year*(n-1)/sum_squared)*center : missing_value(),
            max_drawdown,equity-1.};
}

void json_number(std::ostream& f, double value) {
    if (std::isfinite(value)) f << value;
    else f << "null";
}

void json_risk(std::ostream& f, const RiskSeries& s, const char* ratio) {
    f << "{\"annual\":" << s.mean << ",\"hac95\":[" << s.lo << ',' << s.hi << "],\"" << ratio << "\":";
    json_number(f,s.sharpe);
    f << ",\"drawdown\":" << s.drawdown << ",\"compounded\":" << s.compounded << '}';
}

struct Segment {
    std::string_view name, first, last;
};
constexpr std::array segments{
    Segment{"all","2024-07-01","2026-10-30"},
    Segment{"dev_oof","2024-07-01","2025-09-30"},
    Segment{"seen","2025-10-09","2026-06-30"},
    Segment{"normal","2024-07-01","2026-06-30"},
    Segment{"stress","2026-07-01","2026-10-30"},
    Segment{"2026-07","2026-07-01","2026-07-31"},
    Segment{"first20","2024-07-01","2024-07-26"},
    Segment{"normal_after_first20","2024-07-29","2026-06-30"}
};

const std::vector<Result>& passive_for(const Config& arm, const std::vector<Config>& configs,
                                      const Matrix& matrix) {
    for (std::size_t j=0; j<configs.size(); ++j) {
        const auto& other = configs[j];
        if (other.passive && other.stock == .95 && other.cash_rate == arm.cash_rate &&
            other.corrections == arm.corrections) return matrix[j];
    }
    throw std::runtime_error("T5 cohort lacks matching 95/5 passive");
}

bool report_segment(std::ostream& f, const Segment& segment, const Config& arm,
                    const std::vector<Day>& days, const std::vector<Result>& active,
                    const std::vector<Result>& passive, bool comma) {
    std::vector<double> net, index, base95, e_index, e_base, x_index, x_base;
    double turnover=0., turnover_total=0., matched=0., direct=0., direct_money=0., matched_money=0.;
    double new_carry=0., old_carry=0., gap=0., post_open=0., cash_drag=0., interest=0., tracking=0.;
    double carry_money=0., submitted=0., buys=0., sells=0., before_hist=0., before_funding=0., fill_lost=0.;
    double missing_hist=0., partial=0., partial_ceil=0., empty=0., unknown=0., fallback=0.;
    double worst_error=0., min_index_cover=1., ending_carry=0., cash_weight=0.;
    std::array<double,3> retry_amount{};
    for (std::size_t i=0; i<days.size(); ++i) {
        const auto& d=days[i];
        if (d.date < segment.first || d.date > segment.last) continue;
        const auto& r=active[i];
        const double nav=i>0 ? active[i-1].nav : capital;
        const double nav95=i>0 ? passive[i-1].nav : capital;
        const double ri=d.benchmark_return[0];
        const double rp=passive[i].nav/nav95-1.;
        const double ra=r.nav/nav-1.;
        net.push_back(ra);
        index.push_back(ri);
        base95.push_back(rp);
        e_index.push_back(ra-ri);
        e_base.push_back(ra-rp);
        x_index.push_back((1.+ra)/(1.+ri)-1.);
        x_base.push_back((1.+ra)/(1.+rp)-1.);

        const double direct_pnl = r.matched_gross_mid - r.matched_price_cost - r.matched_fee;
        const double new_pnl = r.new_carry_mid_pnl - r.new_carry_price_cost - r.new_carry_buy_fee;
        const double old_pnl = r.prior_carry_end - r.prior_carry_open + r.prior_carry_proceeds - r.prior_carry_fee;
        const double opening_weight = i>0 ? r.opening_cash/nav : 1.-arm.stock;
        const double cash_pnl = r.interest/nav;
        const double missed = opening_weight*ri-cash_pnl;
        const double residual = r.base_pnl/nav-(1.-opening_weight)*ri;
        const double reconciliation = (direct_pnl+new_pnl+old_pnl)/nav-missed+residual-(ra-ri);
        if (std::abs(reconciliation) > 1.e-9)
            throw std::runtime_error("T5 excess identity differs on " + d.date);
        worst_error = std::max(worst_error,std::abs(reconciliation));
        min_index_cover = std::min(min_index_cover,d.benchmark_coverage[0]);
        turnover += (r.buy+r.sell)/nav;
        turnover_total += (r.buy+r.sell+r.base_buy+r.base_sell)/nav;
        matched += r.matched_buy/nav;
        matched_money += r.matched_buy;
        direct += direct_pnl/nav;
        direct_money += direct_pnl;
        new_carry += new_pnl/nav;
        old_carry += old_pnl/nav;
        gap += r.prior_carry_gap/nav;
        post_open += (old_pnl-r.prior_carry_gap)/nav;
        carry_money += new_pnl + old_pnl;
        ending_carry = r.active_value;
        cash_drag += missed;
        cash_weight += opening_weight;
        interest += cash_pnl;
        tracking += residual;
        buys += r.buy;
        sells += r.sell;
        submitted += r.submitted_buy;
        before_hist += r.buy_lag_clipped;
        before_funding += r.buy_funding_clipped;
        fill_lost += r.buy_fill_shortfall;
        missing_hist += r.missing_history;
        partial += r.partial_sell_count;
        partial_ceil += r.partial_sell_amount_ceiling;
        empty += r.empty_sell_count;
        unknown += r.unknown_sell_count;
        fallback += r.same_day_fallback_sales;
        for (unsigned w=0; w<3; ++w) retry_amount[w] += r.retry_sales[w];
    }
    const auto n=net.size();
    if (n<2) return comma;
    if (comma) f << ',';
    const double scale=year/n;
    f << "\n\"" << segment.name << "\":{\"n\":" << n << ",\"account\":";
    json_risk(f,summarize(net,net),"sharpe");
    f << ",\"index\":";
    json_risk(f,summarize(index,index),"sharpe");
    f << ",\"passive95\":";
    json_risk(f,summarize(base95,base95),"sharpe");
    f << ",\"vs_index\":";
    json_risk(f,summarize(e_index,x_index),"information_ratio");
    f << ",\"vs_95\":";
    json_risk(f,summarize(e_base,x_base),"information_ratio");
    f << ",\"turnover_two_side_daily\":" << turnover/n
      << ",\"turnover_including_base_daily\":" << turnover_total/n
      << ",\"matched_turnover_one_side_daily\":" << matched/n
      << ",\"matched_m_bp\":";
    json_number(f, matched > tiny ? direct/matched*10000. : missing_value());
    f << ",\"matched_m_trade_weighted_bp\":";
    json_number(f, matched_money > tiny ? direct_money/matched_money*10000. : missing_value());
    f << ",\"direct_annual\":" << scale*direct
      << ",\"d_annual\":" << -scale*(new_carry+old_carry)
      << ",\"d_sum_bp\":" << -(new_carry+old_carry)*10000.
      << ",\"d_new_annual\":" << -scale*new_carry
      << ",\"d_gap_annual\":" << -scale*gap
      << ",\"d_after_open_annual\":" << -scale*post_open
      << ",\"carry_pnl_yuan\":" << carry_money << ",\"ending_carry_yuan\":" << ending_carry
      << ",\"cash_drag_annual\":" << scale*cash_drag
      << ",\"cash_weight_daily\":" << cash_weight/n
      << ",\"cash_yield_annual_contribution\":" << scale*interest
      << ",\"base_tracking_residual_annual\":" << scale*tracking
      << ",\"active_buy_yuan\":" << buys << ",\"active_sell_yuan\":" << sells
      << ",\"submitted_buy_reference_yuan\":" << submitted
      << ",\"buy_presizing_clipped_reference_yuan\":" << before_hist
      << ",\"buy_prior_funding_clipped_reference_yuan\":" << before_funding
      << ",\"buy_fill_shortfall_reference_yuan\":" << fill_lost
      << ",\"missing_history_active_orders\":" << missing_hist
      << ",\"partial_bid_sell_attempts\":" << partial
      << ",\"partial_bid_sell_capacity_ceiling_yuan\":" << partial_ceil
      << ",\"empty_bid_sell_attempts\":" << empty
      << ",\"unknown_sell_attempts\":" << unknown
      << ",\"same_day_fallback_sales_yuan\":" << fallback
      << ",\"prior_lot_retry_sales_yuan\":[" << retry_amount[0] << ',' << retry_amount[1] << ',' << retry_amount[2] << ']'
      << ",\"min_index_mark_coverage\":" << min_index_cover
      << ",\"max_excess_identity_error\":" << worst_error << '}';
    return true;
}
} // namespace evaluation

void write_evaluation(const std::filesystem::path& dest, const std::vector<Day>& days,
                      const std::vector<Config>& configs, const Matrix& matrix) {
    std::ofstream f(dest);
    f << std::setprecision(16) << "{\"annualization\":" << evaluation::year
      << ",\"hac_lag\":" << evaluation::hac_lag << ",\"arms\":[";
    bool first=true;
    for (std::size_t j=0; j<configs.size(); ++j) {
        const auto& arm=configs[j];
        if (arm.passive) continue;
        if (!first) f << ',';
        first=false;
        if (arm.name.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789-") !=
            std::string::npos) throw std::runtime_error("Invalid T5 account label");
        f << "\n{\"name\":\"" << arm.name << "\",\"mask\":" << arm.corrections
          << ",\"stock\":" << arm.stock << ",\"cash_rate\":" << arm.cash_rate << ",\"periods\":{";
        bool comma=false;
        const auto& passive=evaluation::passive_for(arm,configs,matrix);
        for (const auto& segment : evaluation::segments)
            comma=evaluation::report_segment(f,segment,arm,days,matrix[j],passive,comma);
        f << "}}";
    }
    f << "\n]}\n";
    if (!f) throw std::runtime_error("T5 evaluation write failed");
}
