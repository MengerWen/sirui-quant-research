// Included by the signed Stage 1A ledger immediately before Book.
enum Correction : unsigned {
    direction = 1, retry = 2, align_entry = 4, lagged_size = 8
};

double missing_value() {
    return std::numeric_limits<double>::quiet_NaN();
}

double execution_capacity(const Day& day, unsigned id, int window, bool aligned_entry) {
    if (window == 0) return aligned_entry ? day.support[id][0] : day.rows[id][cap_entry];
    return day.aligned[id][2 * (window - 1)];
}

void read_support(Day& day, const std::filesystem::path& root) {
    std::ifstream input(root / (day.date + ".bin"), std::ios::binary);
    char date[10];
    std::uint32_t count;
    read_exact(input, date);
    read_exact(input, count);
    if (std::string_view(date, sizeof(date)) != day.date || count != day.observed.size())
        throw std::runtime_error("T5 support header mismatch: " + day.date);
    for (const unsigned id : day.observed) {
        std::uint32_t actual;
        read_exact(input, actual);
        if (id != actual) throw std::runtime_error("T5 support key mismatch: " + day.date);
    }
    day.support.resize(day.rows.size());
    for (const auto id : day.observed) read_exact(input, day.support[id]);
    if (input.peek() != std::char_traits<char>::eof()) throw std::runtime_error("Trailing T5 support");
}

// A warmup contains only historical capacity observations, not simulated days.
using CapacityDay = std::vector<std::array<double,4>>;
constexpr unsigned capacity_lookback = 20;
constexpr unsigned capacity_min_periods = 10;

std::vector<CapacityDay> read_capacity_warmup(const std::filesystem::path& work,
                                              unsigned n, std::string_view first) {
    std::ifstream input(work / "capacity-warmup.bin", std::ios::binary);
    if (!input) return {}; // adapter reports unavailable warmup explicitly
    std::uint32_t count, width;
    read_exact(input, count); read_exact(input, width);
    if (count > capacity_lookback || width != n || !count)
        throw std::runtime_error("Invalid capacity warmup shape");
    std::vector<CapacityDay> history(count, CapacityDay(n));
    std::string previous;
    for (auto& rows : history) {
        char date[10]; read_exact(input, date);
        const std::string stamp(date, sizeof(date));
        if (stamp.substr(0,8)!="2024-06-" || stamp.substr(8).find_first_not_of("0123456789")!=std::string::npos || stamp <= previous || stamp >= first || stamp < "2024-06-03" || stamp > "2024-06-28")
            throw std::runtime_error("Non-PIT capacity warmup date");
        previous = stamp;
        for (auto& row : rows) read_exact(input, row);
    }
    if (input.peek() != std::char_traits<char>::eof())
        throw std::runtime_error("Trailing capacity warmup");
    return history;
}

void set_lagged_capacity(std::vector<Day>& days,
                         const std::vector<CapacityDay>& warmup = {},
                         unsigned min_periods = capacity_min_periods) {
    if (!min_periods || min_periods > capacity_lookback || warmup.size() > capacity_lookback)
        throw std::runtime_error("Invalid capacity history configuration");
    std::array<double, capacity_lookback> values{};
    for (std::size_t t = 0; t < days.size(); ++t) {
        auto& day = days[t];
        day.lagged.resize(day.rows.size());
        const auto end = warmup.size() + t;
        const auto begin = end > capacity_lookback ? end - capacity_lookback : 0;
        for (const auto id : day.observed) {
            for (unsigned key = 0; key < day.lagged[id].size(); ++key) {
                auto& median = day.lagged[id][key];
                median = missing_value();
                const bool aligned_entry = key == 3;
                const int window = aligned_entry ? 0 : key;
                std::size_t count = 0;
                for (std::size_t j = begin; j < end; ++j) {
                    double amount;
                    if (j < warmup.size()) {
                        if (id >= warmup[j].size()) throw std::runtime_error("Warmup universe mismatch");
                        amount = warmup[j][id][key];
                    } else {
                        const auto& historical = days[j-warmup.size()];
                        if (!std::binary_search(historical.observed.begin(), historical.observed.end(), id)) continue;
                        amount = execution_capacity(historical, id, window, aligned_entry);
                    }
                    // Zero turnover is an inactive/suspended observation.
                    if (!positive(amount)) continue;
                    values[count++] = amount;
                }
                if (count < min_periods) continue;
                auto middle = values.begin() + count/2;
                std::nth_element(values.begin(), middle, values.begin()+count);
                median = count % 2 ? *middle : *middle / 2. + *std::max_element(values.begin(), middle) / 2.;
            }
        }
    }
}

enum class QuoteStatus { usable, coverage, empty, partial };

QuoteStatus side_support(const Day& day, unsigned id, int window, bool buy, bool allow_partial_morning_sell = false) {
    const auto& stock = day.rows[id];
    const auto& observation = day.support[id];
    const auto offset = quote_start + 8 * window;
    const auto extra = 3 + 3 * window;
    const double duration = window == 0 ? 60. : 1800.;
    const double absent = stock[offset + 3 + buy];
    const double both_absent = observation[extra];
    const double uncovered = stock[offset + 5];
    if (!std::isfinite(uncovered) || uncovered != 0. || stock[offset+6] != 0. ||
        stock[offset+7] != 0. || !std::isfinite(absent) ||
        !std::isfinite(both_absent) || both_absent < 0. || absent < both_absent || absent > duration)
        return QuoteStatus::coverage;
    if (absent == duration) return QuoteStatus::empty;
    if (absent > 0. && !(allow_partial_morning_sell && window == 1 && !buy))
        return QuoteStatus::partial;
    if (!positive(stock[offset + buy]) || !positive(stock[offset+2]) ||
        !positive(observation[extra + 1 + buy]))
        return QuoteStatus::coverage;
    return QuoteStatus::usable;
}

// A signed Shenzhen aggregate includes limit-down imputation at empty
// seconds. The blended bid is a conservative price, not proof of a bid.
// Require positive actual bid duration and quantity, then cap exposure to
// the supported time fraction and observed time-weighted top-of-book size.
double morning_partial_sell_cap(const Day& day, unsigned id, double price,
                                double realized_cap) {
    const double absent = day.rows[id][quote_start+8+3];
    if (!(absent > 0. && absent < 1800.)) return realized_cap;
    if (side_support(day,id,1,false,true) != QuoteStatus::usable || !positive(price)) return 0.;
    const double observed_qty = day.support[id][7];
    return std::min(realized_cap*(1800.-absent)/1800., observed_qty*price);
}

void read_score_table(const std::filesystem::path& path, std::vector<Day>& days,
                      const std::filesystem::path& codes_path, const std::vector<Market>& markets) {
    std::ifstream code_file(codes_path);
    std::vector<std::string> codes;
    for (std::string code; code_file >> code;) codes.push_back(code);
    if (codes.size() != markets.size() || !std::is_sorted(codes.begin(), codes.end()) ||
        std::adjacent_find(codes.begin(), codes.end()) != codes.end())
        throw std::runtime_error("T5 score universe mismatch");
    // Preserve all non-Shenzhen scores. Unspecified Shenzhen keys remain missing.
    for (auto& day : days)
        for (const auto id : day.observed)
            if (markets[id] == Market::szse)
                day.rows[id][sig_morning] = day.rows[id][sig_close] = missing_value();
    std::ifstream input(path);
    if (!input) throw std::runtime_error("Cannot read T5 scores");
    std::vector<std::array<unsigned, 2>> counts(days.size());
    for (std::string line; std::getline(input, line);) {
        std::istringstream row(line);
        std::string date, code, channel, trailing;
        double score;
        if (!(row >> date >> code >> channel >> score) || (row >> trailing) || !std::isfinite(score))
            throw std::runtime_error("T5 scores require date code morning|close score");
        const auto day = std::lower_bound(days.begin(), days.end(), date,
            [](const Day& value, const std::string& key) { return value.date < key; });
        const auto stock = std::lower_bound(codes.begin(), codes.end(), code);
        const unsigned id = stock - codes.begin();
        if (day == days.end() || day->date != date || stock == codes.end() || *stock != code ||
            (channel != "morning" && channel != "close") || markets[id] != Market::szse)
            throw std::runtime_error("T5 score key outside signed Shenzhen calendar/universe: " + date + " " + code);
        if (!std::binary_search(day->observed.begin(), day->observed.end(), id))
            throw std::runtime_error("T5 score key lacks a signed stock-day: " + date + " " + code);
        const auto side = static_cast<unsigned>(channel == "close");
        auto& target = day->rows[id][sig_morning + side];
        if (std::isfinite(target)) throw std::runtime_error("Duplicate T5 score " + date + " " + code);
        target = score;
        ++counts[day-days.begin()][side];
    }
    for (std::size_t i = 0; i < days.size(); ++i) {
        if (!counts[i][0] || !counts[i][1])
            throw std::runtime_error("Missing T5 score channel on " + days[i].date);
        auto& day = days[i];
        // Match 1A's per-market top 5% logic, including exact-score ties.
        day.t0_top = {};
        day.szse_candidates = {};
        day.sse_candidates = {};
        for (unsigned side = 0; side < 2; ++side) {
            for (const bool shanghai : {false, true}) {
                std::vector<unsigned> eligible;
                for (const auto id : day.observed) {
                    const auto& s = day.rows[id];
                    if ((markets[id] != Market::szse) == shanghai && positive(s[weight_index]) &&
                        positive(s[weight_market_liquid]) && positive(s[reference]) &&
                        positive(s[executable]) && std::isfinite(s[sig_morning + side]))
                        eligible.push_back(id);
                }
                std::stable_sort(eligible.begin(), eligible.end(), [&](unsigned a, unsigned b) {
                    return day.rows[a][sig_morning + side] > day.rows[b][sig_morning + side];
                });
                if (eligible.empty()) continue;
                const auto nth = eligible.begin() + (eligible.size()-1)/20;
                const double cutoff = day.rows[*nth][sig_morning + side];
                for (const auto id : eligible) {
                    if (day.rows[id][sig_morning + side] < cutoff) break;
                    day.t0_top[side].push_back(id);
                    ++(shanghai ? day.sse_candidates : day.szse_candidates)[side];
                }
            }
        }
    }
}
