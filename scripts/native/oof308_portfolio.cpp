// Share the signed E-clock formulas and panel wire contract with Stage 1.
#include "stage1_eclock_features.inc"

#include <atomic>
#include <ctime>
#include <mutex>
#include <sstream>

namespace c3 {
constexpr int development_end = 20250930;
constexpr double buy_fee = .00009, sell_fee = .00059;
constexpr std::array<int, 5> blend_grid{2, 5, 10, 15, 20};
constexpr std::array<int, 4> gate_grid{5, 10, 15, 20};
constexpr std::array<int, 3> budget_bps{100, 250, 500};

struct Pair {
    double x{}, y{}, xx{}, yy{}, xy{};
    std::size_t n{};
    void add(double a, double b) {
        x += a;
        y += b;
        xx += a*a;
        yy += b*b;
        xy += a*b;
        ++n;
    }
    double correlation() const {
        if (n < 3) return missing;
        const double a = xx - x*x/n, b = yy - y*y/n;
        return a > 0 && b > 0 ? std::clamp((xy-x*y/n)/std::sqrt(a*b), -1., 1.) : missing;
    }
};

struct Ordered {
    Vector values;
    std::vector<std::uint32_t> order;
    explicit Ordered(Vector data) : values(std::move(data)) {
        for (std::uint32_t i = 0; i < values.size(); ++i) {
            if (std::isfinite(values[i])) order.push_back(i);
        }
        std::sort(order.begin(), order.end(), [&](auto a, auto b) { return values[a] < values[b]; });
    }
    void ranks_on(const Ordered& other, Vector& ranks) const {
        std::size_t count = 0;
        for (std::size_t i = 0; i < order.size();) {
            std::size_t stop = i + 1;
            const auto x = values[order[i]];
            while (stop < order.size() && values[order[stop]] == x) ++stop;
            std::size_t ties = 0;
            for (auto j = i; j < stop; ++j) ties += std::isfinite(other.values[order[j]]);
            const double rank = count + (ties + 1.) / 2;
            for (auto j = i; j < stop; ++j) ranks[order[j]] = rank;
            count += ties;
            i = stop;
        }
    }
};

struct Correlations {
    double pearson, spearman;
    std::size_t pairs;
};

Correlations compare(const Ordered& left, const Ordered& right, Vector& a, Vector& b) {
    Pair raw, ranked;
    left.ranks_on(right, a);
    right.ranks_on(left, b);
    // Anchor the raw moments at an observed common pair for large-offset columns.
    double x0 = 0., y0 = 0.;
    for (std::size_t i = 0; i < a.size(); ++i) {
        const double x = left.values[i], y = right.values[i];
        if (!std::isfinite(x) || !std::isfinite(y)) continue;
        if (!raw.n) { x0 = x; y0 = y; }
        raw.add(x-x0, y-y0);
        ranked.add(a[i], b[i]);
    }
    return {raw.correlation(), ranked.correlation(), raw.n};
}

template<class Function>
void parallel(std::size_t count, unsigned workers, Function function) {
    std::atomic_size_t next{};
    std::exception_ptr failure;
    std::mutex mutex;
    std::vector<std::jthread> threads;
    for (unsigned i = 0; i < workers; ++i) {
        threads.emplace_back([&] {
            try {
                for (auto j = next++; j < count; j = next++) function(j);
            } catch (...) {
                std::lock_guard lock(mutex);
                if (!failure) failure = std::current_exception();
                next.store(count);
            }
        });
    }
    threads.clear();
    if (failure) std::rethrow_exception(failure);
}

void dedup(const Panel& panel, std::ostream& out, unsigned workers) {
    std::vector<std::size_t> candidate_index, legacy_index;
    for (std::size_t i = base_width; i < panel.columns.size(); ++i) {
        if (panel.columns[i].starts_with("old:")) legacy_index.push_back(i);
        if (panel.columns[i].starts_with("cand:")) candidate_index.push_back(i);
    }
    if (legacy_index.size() != 340 || candidate_index.empty() || panel.ordinal != panel.columns.size()
        || panel.days.size() != 308 || panel.days.front().date != start || panel.days.back().date != development_end)
        throw std::runtime_error("exact 308-session x 340-column scope required");
    const auto values = [&](std::size_t c) {
        Vector result;
        for (const auto& day : panel.days) {
            const auto& v = day.columns[c];
            result.insert(result.end(), v.begin(), v.end());
        }
        return Ordered(std::move(result));
    };
    std::vector<std::optional<Ordered>> legacy(legacy_index.size());
    parallel(legacy.size(), workers, [&](auto i) { legacy[i].emplace(values(legacy_index[i])); });
    std::vector<std::vector<Correlations>> metrics(candidate_index.size());
    parallel(metrics.size(), workers, [&](auto i) {
        const auto candidate = values(candidate_index[i]);
        Vector a(candidate.values.size()), b(candidate.values.size());
        for (const auto& old : legacy) metrics[i].push_back(compare(candidate, *old, a, b));
    });
    out << "candidate,old,pearson,spearman,pairs\n";
    for (std::size_t i = 0; i < metrics.size(); ++i) {
        for (std::size_t j = 0; j < legacy.size(); ++j) {
            const auto& x = metrics[i][j];
            out << panel.columns[candidate_index[i]].substr(5) << ',' << panel.columns[legacy_index[j]].substr(4)
                << ',' << x.pearson << ',' << x.spearman << ',' << x.pairs << '\n';
        }
    }
}

struct Candidate {
    std::string name, roles;
    std::vector<std::pair<std::size_t, int>> sources;
};

std::size_t field(const Panel& p, const std::string& name) {
    const auto at = std::find(p.columns.begin(), p.columns.end(), name);
    if (at == p.columns.end()) throw std::runtime_error("missing field " + name);
    return at - p.columns.begin();
}

std::vector<Candidate> candidates(const Panel& p, std::istream& spec) {
    std::vector<Candidate> result;
    for (std::string line; std::getline(spec, line);) {
        std::istringstream stream(line);
        Candidate candidate;
        stream >> candidate.name >> candidate.roles;
        for (std::string name; stream >> name;) {
            const int direction = name.starts_with("-") ? -1 : 1;
            if (direction < 0) name.erase(0, 1);
            const auto at = std::find(names.begin(), names.end(), name);
            const auto source = at != names.end() ? std::size_t(at - names.begin()) : names.size() + field(p, name);
            candidate.sources.emplace_back(source, direction);
        }
        if (candidate.sources.empty()) throw std::runtime_error("empty candidate");
        result.push_back(std::move(candidate));
    }
    return result;
}

Vector percentile(const Vector& values) {
    Vector observed, ranks(values.size(), 0.);
    Index loc;
    for (std::size_t i = 0; i < values.size(); ++i) {
        if (std::isfinite(values[i])) {
            observed.push_back(values[i]);
            loc.push_back(i);
        }
    }
    if (observed.empty()) return ranks;
    const auto raw = c1::average_rank(observed);
    for (std::size_t i = 0; i < loc.size(); ++i) ranks[loc[i]] = (raw[i] - .5) / loc.size() - .5;
    return ranks;
}

Index head(const Vector& scores, int count) {
    Index order(scores.size());
    std::iota(order.begin(), order.end(), 0);
    count = std::min(count, int(order.size()));
    std::partial_sort(order.begin(), order.begin()+count, order.end(), [&](auto a, auto b) {
        return scores[a] != scores[b] ? scores[a] > scores[b] : a < b;
    });
    order.resize(count);
    return order;
}

struct Result {
    double net{}, turn{}, failure{};
    void add(const Result& x) { net += x.net; turn += x.turn; failure += x.failure; }
    Result scale(double x) const { return {net*x, turn*x, failure*x}; }
};

Result average(const std::vector<Result>& rows, const Index& selected) {
    Result result;
    for (auto i : selected) result.add(rows[i]);
    return result.scale(1. / selected.size());
}

void row(std::ostream& out, int date, int mature, const Candidate& c, char role, const char* horizon,
         int budget, int setting, Result b, Result n, double changed, int observed,
         const std::array<double, 4>& legs = {}, double random_net = missing,
         double constituent_rank_corr = missing) {
    out << date << ',' << mature << ',' << c.name << ',' << role << ',' << horizon << ',' << budget << ','
        << setting << ',' << b.net << ',' << n.net << ',' << b.turn << ',' << n.turn << ','
        << b.failure << ',' << n.failure << ',' << changed << ',' << observed;
    for (const double x : legs) out << ',' << x;
    out << ',' << random_net << ',' << constituent_rank_corr << '\n';
}

Vector factor_values(const Day& day, const Features& state, const Candidate& candidate, const Index& pool,
                     double* constituent_rank_corr = nullptr) {
    Vector result(pool.size()), observed(pool.size());
    std::vector<Ordered> prior;
    for (const auto& [j, sign] : candidate.sources) {
        const auto& column = j < names.size() ? state.x[j] : day.columns[j - names.size()];
        for (std::size_t i = 0; i < pool.size(); ++i) observed[i] = column[pool[i]];
        if (candidate.sources.size() == 1) return observed;
        const auto rank = percentile(observed);
        for (std::size_t i = 0; i < pool.size(); ++i) {
            result[i] += std::isfinite(observed[i]) ? sign * rank[i] : missing;
        }
        if (constituent_rank_corr) {
            auto& current = prior.emplace_back(observed);
            Vector a(observed.size()), b(observed.size());
            for (std::size_t k = 0; k+1 < prior.size(); ++k) {
                const auto paired = compare(current, prior[k], a, b);
                if (paired.pairs >= 30 && std::isfinite(paired.spearman)) {
                    *constituent_rank_corr = std::fmax(*constituent_rank_corr, std::abs(paired.spearman));
                }
            }
        }
    }
    return result;
}

struct Replay {
    Index pool;
    Vector base_rank;
    std::vector<Result> outcomes;
    int mature{};
};

Replay replay(const Panel& p, const Day& day, std::size_t h) {
    Replay result;
    const auto col = [&](const char* prefix) {
        return field(p, std::string(prefix) + horizons[h]);
    };
    const auto net_col = col("net_"), turn_col = col("turn_"), fail_col = col("fail_"), mature_col = col("mature_");
    Vector base;
    for (std::size_t r = 0; r < day.size(); ++r) {
        const auto score = day.columns[b0morning+h][r];
        if (!std::isfinite(score)) continue;
        result.pool.push_back(r);
        base.push_back(score);
        result.outcomes.push_back({day.columns[net_col][r], day.columns[turn_col][r], day.columns[fail_col][r]});
        result.mature = std::max(result.mature, int(day.columns[mature_col][r]));
    }
    result.base_rank = percentile(base);
    if (base.empty()) throw std::runtime_error("no signed B0 scores");
    return result;
}

void intraday(std::ostream& out, const Day& day, const Features& features, const Candidate& c,
              const Replay& r, std::size_t h, int budget) {
    const auto k = int((std::int64_t(budget)*r.pool.size()+9999)/10000);
    const auto original = head(r.base_rank, k);
    const auto base = average(r.outcomes, original);
    const auto raw = factor_values(day, features, c, r.pool);
    const auto observed = std::count_if(raw.begin(), raw.end(), [](auto x) { return std::isfinite(x); });
    if (c.roles.contains('A')) {
        row(out, day.date, r.mature, c, 'A', horizons[h], budget, 0, base, base, 0, observed);
        const auto rank = percentile(raw);
        Vector score(rank.size());
        std::vector<bool> previously(rank.size());
        for (auto i : original) previously[i] = true;
        for (const int sign : {-1, 1}) for (const int w : blend_grid) {
            const double weight = w / 100.;
            for (std::size_t i = 0; i < rank.size(); ++i) score[i] = (1-weight)*r.base_rank[i] + sign*weight*rank[i];
            const auto selected = head(score, k);
            const auto changed = std::count_if(selected.begin(), selected.end(), [&](auto i) { return !previously[i]; });
            row(out, day.date, r.mature, c, 'A', horizons[h], budget, sign*w, base,
                average(r.outcomes, selected), double(changed)/k, observed);
        }
    }
    if (!c.roles.contains('G') && (h != 1 || !c.roles.contains('C'))) return;
    Index eligible;
    for (auto i : original) if (std::isfinite(raw[i])) eligible.push_back(i);
    row(out, day.date, r.mature, c, 'C', horizons[h], budget, 0, base, base, 0, eligible.size(), {}, base.net);
    for (const int sign : {-1, 1}) {
        if (sign < 0 && c.roles.contains('G')) continue;
        std::sort(eligible.begin(), eligible.end(), [&](auto a, auto b) {
            return raw[a] != raw[b] ? sign*raw[a] > sign*raw[b] : a < b;
        });
        auto shuffled = eligible;
        std::sort(shuffled.begin(), shuffled.end());
        std::mt19937 rng(std::uint32_t(day.date) + 308u);
        std::shuffle(shuffled.begin(), shuffled.end(), rng);
        for (const int w : gate_grid) {
            const auto count = std::min(std::size_t(k*w/100), eligible.size());
            Result kept;
            Result random;
            double drawn = 0.;
            std::vector<bool> removed(raw.size()), can_remove(raw.size()), drawn_removed(raw.size());
            for (std::size_t i = 0; i < eligible.size(); ++i) {
                can_remove[eligible[i]] = true;
                if (i < count) {
                    removed[eligible[i]] = true;
                    drawn_removed[shuffled[i]] = true;
                }
            }
            const double probability = count ? double(count)/eligible.size() : 0.;
            for (auto i : original) {
                if (!removed[i]) kept.add(r.outcomes[i]);
                if (!drawn_removed[i]) drawn += r.outcomes[i].net;
                random.add(r.outcomes[i].scale(1. - (can_remove[i] ? probability : 0.)));
            }
            row(out, day.date, r.mature, c, 'C', horizons[h], budget, sign*w,
                random.scale(1./k), kept.scale(1./k), double(count)/k, eligible.size(), {}, drawn/k);
        }
    }
}

int maturity_group(int day) {
    if (day <= development_end) return day / 100;
    return day <= 20260630 ? 300002 : 300003;
}

void overnight(std::ostream& out, const Panel& p, std::size_t t, const Features& features,
               const Candidate& c, const Replay& r) {
    const auto& day = p.days[t];
    Index pool;
    for (auto i : r.pool) {
        if (day.columns[Column::close][i] > 0 && day.columns[volume][i] > 0) pool.push_back(i);
    }
    double constituent_rank_corr = missing;
    const auto raw = factor_values(day, features, c, pool, &constituent_rank_corr);
    for (const int duration : {1, 3}) {
        if (t+duration >= p.days.size() || maturity_group(day.date) != maturity_group(p.days[t+duration].date))
            continue;
        for (int direction : {-1, 1}) {
            Vector scores;
            Index available;
            for (std::size_t i = 0; i < raw.size(); ++i) if (std::isfinite(raw[i])) {
                available.push_back(pool[i]);
                scores.push_back(direction*raw[i]);
            }
            if (scores.size() < 30) continue;
            const auto selected = head(scores, (scores.size()+19)/20);
            std::array<double, 4> legs{-buy_fee, 0., 0., 0.};
            for (auto i : selected) {
                const int security = day.columns[code][available[i]];
                double value = 1.;
                for (int j = 1; j <= duration; ++j) {
                    const auto& future = p.days[t+j];
                    const double multiple = ratio(future.by_name(security, Column::close), future.by_name(security, prev_close));
                    const double next = multiple > 0 ? value*multiple : missing;
                    legs[j] += (next-value-(j == duration ? sell_fee*next : 0.)) / selected.size();
                    value = next;
                }
            }
            const double net = std::accumulate(legs.begin(), legs.end(), 0.);
            row(out, day.date, p.days[t+duration].date, c, 'B', duration == 1 ? "t1" : "t3",
                500, direction, {}, {net, 0., 0.}, 0., available.size(), legs, missing, constituent_rank_corr);
        }
    }
}

void evaluate_grid(const Panel& p, std::istream& spec, std::ostream& out, unsigned workers) {
    const auto choices = candidates(p, spec);
    std::vector<CommonFlow> history(p.days.size());
    parallel(p.days.size(), workers, [&](auto t) { history[t] = common_flow(p.days[t], p, t); });
    std::vector<std::string> daily(p.days.size());
    parallel(p.days.size(), workers, [&](auto t) {
        const auto& day = p.days[t];
        const auto state = features(p, history, t);
        const auto morning = replay(p, day, 0), closing = replay(p, day, 1);
        std::ostringstream stream;
        stream << std::setprecision(17);
        for (const auto& c : choices) {
            for (const int budget : budget_bps) {
                if (c.roles.contains('A') || c.roles.contains('G')) intraday(stream, day, state, c, morning, 0, budget);
                if (c.roles.contains('A') || c.roles.contains('C') || c.roles.contains('G'))
                    intraday(stream, day, state, c, closing, 1, budget);
            }
            if (c.roles.contains('B')) overnight(stream, p, t, state, c, closing);
        }
        daily[t] = std::move(stream).str();
    });
    out << "date,mature,candidate,role,horizon,budget_bps,setting,base,net,base_turn,turn,base_fail,fail,"
           "changed,observed,leg0,leg1,leg2,leg3,random_net,constituent_rank_corr\n";
    for (const auto& data : daily) out << data;
}

bool valid_date(int day) {
    const auto session = std::chrono::year(day/10000) / (day/100%100) / (day%100);
    return start <= day && day <= end && session.ok();
}

struct TrainingRow {
    std::vector<double> delta;
    int ready;
};

struct Selection {
    int setting{}, samples{};
};

Selection calibrate(std::span<const int> days, std::span<const int> settings,
                    std::span<const TrainingRow> trials, int cutoff, unsigned minimum) {
    Vector total(settings.size());
    Selection result;
    for (std::size_t t = 0; t < trials.size(); ++t) {
        if (days[t] >= cutoff || days[t] > development_end) break;
        const auto& row = trials[t];
        if (!row.ready || row.ready >= cutoff || row.ready > development_end) continue;
        if (!std::all_of(row.delta.begin(), row.delta.end(), [](auto x) { return std::isfinite(x); })) continue;
        for (std::size_t i = 0; i < settings.size(); ++i) total[i] += row.delta[i];
        ++result.samples;
    }
    if (unsigned(result.samples) < minimum) return result;
    double best = 0.;
    for (std::size_t i = 0; i < settings.size(); ++i) {
        const auto choice = settings[i];
        if (total[i] > best || (total[i] == best &&
                std::pair{std::abs(choice), choice} < std::pair{std::abs(result.setting), result.setting})) {
            best = total[i];
            result.setting = choice;
        }
    }
    return result;
}

void walk_forward(std::istream& input, std::ostream& out) {
    if (read<std::array<char, 8>>(input) != std::array{'C','3','W','F','0','0','0','1'})
        throw std::runtime_error("invalid calibration signature");
    const auto number_days = read<std::uint32_t>(input), count = read<std::uint32_t>(input);
    const auto minimum = read<std::uint32_t>(input);
    if (!number_days || number_days > 566 || !count || count > 5000 || !minimum)
        throw std::runtime_error("invalid calibration shape");
    std::vector<int> days(number_days);
    std::map<int, int> months;
    int previous = 0;
    for (auto& d : days) {
        d = read<std::int32_t>(input);
        if (!valid_date(d) || d <= previous) throw std::runtime_error("invalid calibration date");
        previous = d;
        if (d <= development_end) months.try_emplace(d/100, d);
    }
    out << "trial,month,cutoff,setting,samples\n";
    for (std::uint32_t i = 0; i < count; ++i) {
        const auto width = read<std::uint32_t>(input);
        if (!width || width > 11) throw std::runtime_error("invalid calibration grid width");
        std::vector<int> settings(width);
        for (auto& setting : settings) {
            setting = read<std::int32_t>(input);
            if (setting < -20 || setting > 20) throw std::runtime_error("invalid calibration setting");
        }
        if (!std::is_sorted(settings.begin(), settings.end()) ||
            std::adjacent_find(settings.begin(), settings.end()) != settings.end() ||
            std::find(settings.begin(), settings.end(), 0) == settings.end())
            throw std::runtime_error("calibration grid requires distinct sorted weights and zero");
        std::vector<TrainingRow> trials(number_days);
        for (std::size_t t = 0; t < number_days; ++t) {
            auto& row = trials[t];
            row.ready = read<std::int32_t>(input);
            if (row.ready && (row.ready < days[t] || !valid_date(row.ready)))
                throw std::runtime_error("invalid valuation date");
            row.delta.resize(width);
            if (!input.read(reinterpret_cast<char*>(row.delta.data()), width * sizeof(double)))
                throw std::runtime_error("short calibration input");
        }
        for (const auto& [month, cutoff] : months) {
            const auto rule = calibrate(days, settings, trials, cutoff, minimum);
            out << i << ',' << month << ',' << cutoff << ',' << rule.setting << ',' << rule.samples << '\n';
        }
        const auto frozen = calibrate(days, settings, trials, development_end+1, minimum);
        out << i << ",0," << development_end+1 << ',' << frozen.setting << ',' << frozen.samples << '\n';
    }
    if (input.peek() != EOF) throw std::runtime_error("trailing calibration input");
}
}  // namespace c3

int main(int argc, char** argv) {
    try {
        const auto time = std::chrono::steady_clock::now();
        if (argc < 5 || argc > 6) throw std::runtime_error("dedup|grid|calibrate INPUT OUTPUT WORKERS [SPEC]");
        const std::string mode = argv[1];
        const int workers = std::stoi(argv[4]);
        if (workers < 1 || workers > 16) throw std::runtime_error("worker count outside 1..16");
        std::ifstream input(argv[2], std::ios::binary);
        std::ofstream result(argv[3]);
        result << std::setprecision(17);
        if (mode == "calibrate" && argc == 5) {
            c3::walk_forward(input, result);
        } else {
            auto panel = load(input, mode == "dedup");
            if (panel.days.front().date != start) throw std::runtime_error("date below C3 scope");
            for (const auto& day : panel.days) {
                if (!c3::valid_date(day.date)) throw std::runtime_error("invalid calendar date");
            }
            if (mode == "dedup" && argc == 5) {
                c3::dedup(panel, result, workers);
            } else if (mode == "grid" && argc == 6) {
                std::ifstream spec(argv[5]);
                if (!spec) throw std::runtime_error("cannot open experiment spec");
                c3::evaluate_grid(panel, spec, result, workers);
            } else {
                throw std::runtime_error("invalid command");
            }
        }
        result.flush();
        if (!result) throw std::runtime_error("output failed");
        std::cerr << "wall_seconds=" << std::chrono::duration<double>(std::chrono::steady_clock::now()-time).count()
                  << " cpu_seconds=" << double(std::clock())/CLOCKS_PER_SEC << '\n';
        return 0;
    } catch (const std::exception& exception) {
        std::cerr << exception.what() << '\n';
        return 2;
    }
}
