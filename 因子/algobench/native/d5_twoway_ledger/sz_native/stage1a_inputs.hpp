// Included by the derived W1 ledger inside its internal namespace.
constexpr int unknown_industry = 31;

int group_of(const Stock& stock) {
    const double value = stock[industry];
    return std::isfinite(value) && value >= 0. && value < unknown_industry ?
        static_cast<int>(value) : unknown_industry;
}

std::vector<double> choose_concentrated(const Day& day, int count, bool neutral) {
    const unsigned size = day.rows.size();
    std::vector<unsigned> candidates;
    std::array<unsigned, 32> index_counts{};
    for (const auto i : day.observed) {
        const auto& stock = day.rows[i];
        if (positive(stock[weight_index])) ++index_counts[group_of(stock)];
        if (positive(day.median_rank[i]) && positive(stock[reference]) &&
            positive(stock[executable]) && !positive(stock[retired])) candidates.push_back(i);
    }
    std::stable_sort(candidates.begin(), candidates.end(), [&](unsigned a, unsigned b) {
        return day.median_rank[a] > day.median_rank[b];
    });
    if (candidates.size() < static_cast<unsigned>(count))
        throw std::runtime_error("Insufficient prior liquidity coverage on " + day.date);
    std::vector<double> weights(size);
    if (!neutral) {
        for (int i = 0; i < count; ++i) weights[candidates[i]] = 1. / count;
        return weights;
    }

    std::array<std::vector<unsigned>, 32> choices;
    for (const auto id : candidates) choices[group_of(day.rows[id])].push_back(id);
    std::array<int, 32> slots{};
    int assigned = 0;
    for (int k = 0; k <= unknown_industry; ++k) {
        if (!index_counts[k]) continue;
        if (choices[k].empty())
            throw std::runtime_error("CSI 2000 industry has no known eligible stock on " + day.date);
        ++slots[k];
        ++assigned;
    }

    for (; assigned < count; ++assigned) {
        int best = -1;
        double biggest_deficit = -std::numeric_limits<double>::infinity();
        for (int k = 0; k <= unknown_industry; ++k) {
            if (!index_counts[k] || choices[k].size() <= static_cast<unsigned>(slots[k])) continue;
            const double deficit = count * double(index_counts[k]) / day.index_members - slots[k];
            if (deficit > biggest_deficit) {
                best = k;
                biggest_deficit = deficit;
            }
        }
        if (best < 0) throw std::runtime_error("Not enough industry-constrained liquid stocks");
        ++slots[best];
    }

    for (int k = 0; k <= unknown_industry; ++k)
        for (int i = 0; i < slots[k]; ++i)
            weights[choices[k][i]] = double(index_counts[k]) / day.index_members / slots[k];
    return weights;
}

void prepare_baskets(std::vector<Day>& data, const std::filesystem::path& path) {
    std::ifstream in(path, std::ios::binary);
    std::array<std::vector<double>, 4> month_weights;
    std::string month;
    std::vector<double> marks(data.front().rows.size());
    for (auto& day : data) {
        char date[10];
        std::uint32_t size;
        read_exact(in, date);
        read_exact(in, size);
        if (std::string_view(date, 10) != day.date || size != day.observed.size())
            throw std::runtime_error("PIT roster scope mismatch");
        const auto n = day.rows.size();
        day.median_rank.resize(n);
        day.bases[0].resize(n);
        unsigned n_small = 0;
        for (const auto i : day.observed) {
            std::uint32_t id;
            std::uint8_t member;
            double rank;
            read_exact(in, id);
            read_exact(in, member);
            read_exact(in, rank);
            if (i != id || member > 1)
                throw std::runtime_error("PIT roster row order");
            const auto& stock = day.rows[id];
            if ((rank > 2. / 3 && !positive(stock[retired])) != positive(stock[weight_market_liquid]))
                throw std::runtime_error("Market-high mask mismatch " + day.date);
            day.median_rank[id] = rank;
            day.bases[0][id] = member && !positive(stock[retired]);
            n_small += day.bases[0][id] > 0.;
        }
        if (!n_small) throw std::runtime_error("Missing CSI 1000 roster");
        for (auto& weight : day.bases[0]) weight /= n_small;

        if (month != day.date.substr(0, 7)) {
            month = day.date.substr(0, 7);
            for (int j = 0; j < 4; ++j)
                month_weights[j] = choose_concentrated(day, j % 2 ? 500 : 300, j >= 2);
        }
        // A delisted position receives a zero target; its former weight is left in cash
        // until the next scheduled selection, independently of subsequent outcomes.
        for (int j = 0; j < 4; ++j) {
            day.bases[j + 1] = month_weights[j];
            for (const auto i : day.observed)
                if (positive(day.rows[i][retired])) day.bases[j + 1][i] = 0.;
        }

        // Membership changes monthly. Daily sector weights use only the day's
        // published-as-effective roster and lagged industry classification.
        std::array<unsigned, 32> index_groups{};
        for (const auto i : day.observed)
            if (positive(day.rows[i][weight_index])) ++index_groups[group_of(day.rows[i])];
        for (int b = 3; b <= 4; ++b) {
            std::array<unsigned, 32> eligible{};
            for (const auto i : day.observed)
                if (day.bases[b][i] > 0.) ++eligible[group_of(day.rows[i])];
            for (unsigned i = 0; i < n; ++i) {
                if (day.bases[b][i] <= 0.) continue;
                const auto g = group_of(day.rows[i]);
                day.bases[b][i] = eligible[g] ? double(index_groups[g]) / day.index_members / eligible[g] : 0.;
            }
        }
        for (const auto i : day.observed) {
            const auto& stock = day.rows[i];
            const double previous = positive(stock[reference]) ? stock[reference] * stock[factor] : marks[i];
            const double last = stock[close_mark];
            if (positive(previous) && positive(last)) {
                for (int b = 0; b < 2; ++b) {
                    const double weight = base_weight(day, b, i);
                    day.benchmark_return[b] += weight * (last / previous - 1.);
                    day.benchmark_coverage[b] += weight;
                }
            }
            if (positive(last)) marks[i] = last;
        }
        for (const auto coverage : day.benchmark_coverage)
            if (coverage < .98 || coverage > 1. + tiny)
                throw std::runtime_error("Index mark coverage below 98% " + day.date);
    }
    if (in.peek() != std::char_traits<char>::eof()) throw std::runtime_error("PIT roster trailing data");
}

void write_stage1a(const std::filesystem::path& dest, const std::vector<Day>& days,
                   const std::vector<Config>& configs, const Matrix& matrix) {
    std::ofstream out(dest);
    out << std::setprecision(17);
    out << "account,date,basket,channel,passive,percentile,market_high,nav,base_buy,base_sell,"
           "base_fee,base_value,previous_base_value,base_pnl,buy,sell,stock_fee,"
           "matched_buy,matched_gross_mid,matched_price_cost,matched_fee,"
           "new_carry_value,new_carry_mid_pnl,new_carry_price_cost,new_carry_buy_fee,"
           "prior_carry_open,prior_carry_end,prior_carry_proceeds,prior_carry_fee,prior_carry_gap,prior_missing_open_yuan,"
           "prior_disposal_mid,prior_disposal_price_cost,active_value,exit_residual_shares,"
           "attempted,hits,old_hits,members,high_intersection,eligible,holdings,"
           "index_ret_2000,index_ret_1000,index_cover_2000,index_cover_1000,"
           "actual_2000_industry_gap,target_2000_industry_gap,actual_1000_industry_gap,target_1000_industry_gap,"
           "actual_2000_log_cap_gap,target_2000_log_cap_gap,actual_1000_log_cap_gap,target_1000_log_cap_gap,"
           "identity_error,cash_error,base_off_target_weight,base_effective_names\n";
    for (std::size_t j = 0; j < configs.size(); ++j) {
        const auto& c = configs[j];
        for (std::size_t i = 0; i < days.size(); ++i) {
            const auto& d = days[i];
            const auto& r = matrix[j][i];
            out << c.name << ',' << d.date << ',' << c.basket << ',' << c.channel << ',' << c.passive
                << ',' << c.percentile << ',' << c.market_high << ',' << r.nav
                << ',' << r.base_buy << ',' << r.base_sell << ',' << r.base_fee << ',' << r.base_value
                << ',' << r.previous_base_value << ',' << r.base_pnl << ',' << r.buy << ',' << r.sell
                << ',' << r.stock_fee << ',' << r.matched_buy << ',' << r.matched_gross_mid
                << ',' << r.matched_price_cost << ',' << r.matched_fee << ',' << r.new_carry_value
                << ',' << r.new_carry_mid_pnl << ',' << r.new_carry_price_cost << ',' << r.new_carry_buy_fee
                << ',' << r.prior_carry_open << ',' << r.prior_carry_end << ',' << r.prior_carry_proceeds
                << ',' << r.prior_carry_fee << ',' << r.prior_carry_gap << ',' << r.prior_missing_open_yuan << ',' << r.prior_disposal_mid
                << ',' << r.prior_disposal_price_cost << ',' << r.active_value << ',' << r.exit_residual_shares
                << ',' << r.attempted << ',' << r.hits << ',' << r.old_hits << ',' << r.members
                << ',' << r.high_intersection << ',' << r.eligible << ',' << r.holdings
                << ',' << d.benchmark_return[0] << ',' << d.benchmark_return[1] << ',' << d.benchmark_coverage[0]
                << ',' << d.benchmark_coverage[1] << ',' << r.actual_index_industry_gap
                << ',' << r.target_index_industry_gap << ',' << r.actual_csi1000_industry_gap
                << ',' << r.target_csi1000_industry_gap << ',' << r.actual_log_cap_gap << ',' << r.target_log_cap_gap
                << ',' << r.actual_csi1000_log_cap_gap << ',' << r.target_csi1000_log_cap_gap
                << ',' << r.identity_error << ',' << r.equity_identity_error << ',' << r.base_off_target_weight
                << ',' << r.base_effective_names << '\n';
        }
    }
    if (!out) throw std::runtime_error("Stage 1A daily evidence write failed");
}

