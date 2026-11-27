#include "wire.hpp"

#include <algorithm>
#include <charconv>
#include <cmath>
#include <map>
#include <queue>
#include <set>
#include <stdexcept>
#include <tuple>

namespace sirui::pit {
namespace {
constexpr Timestamp day_ns = 86'400'000'000'000;
constexpr Timestamp shanghai_offset = 28'800'000'000'000;
using detail::read_count;
using detail::read_coverage;
using detail::write_coverage;

double decay(std::size_t sessions, int half_life) {
    return half_life == 0 ? 1. : std::exp2(-static_cast<double>(sessions) / half_life);
}

struct Median {
    std::multiset<double> lower;
    std::multiset<double> upper;

    void add(double point) {
        if (lower.empty() || point <= *lower.rbegin()) lower.insert(point);
        else upper.insert(point);
        if (lower.size() < upper.size()) lower.insert(upper.extract(upper.begin()));
        if (lower.size() > upper.size() + 1) upper.insert(lower.extract(std::prev(lower.end())));
    }

    double value() const {
        return lower.size() == upper.size() ? (*lower.rbegin() + *upper.begin()) / 2. : *lower.rbegin();
    }
};

struct BucketState {
    Coverage coverage;
    std::uint64_t supported_days = 0;
    double effective_days = 0;
    std::vector<Bin> histogram;
    std::map<int, long double> log_mass;
    std::map<double, long double> exact_mass;
    Median expanding_median;
};

struct State {
    std::array<BucketState, buckets.size()> data;
    Coverage unbucketed;
};

template<class T>
void attenuate(std::map<T, long double>& table, double scale) {
    for (auto it = table.begin(); it != table.end();) {
        it->second *= scale;
        if (it->second == 0) it = table.erase(it);
        else ++it;
    }
}

void attenuate(State& state, double scale) {
    if (scale == 1.) return;
    for (auto& b : state.data) {
        b.effective_days *= scale;
        for (auto& bin : b.histogram) {
            bin.weight *= scale;
            bin.weighted_sum *= scale;
            bin.weighted_square_sum *= scale;
        }
        attenuate(b.log_mass, scale);
        attenuate(b.exact_mass, scale);
    }
}

template<class T>
struct Rank {
    T key;
    bool near_boundary;
};

template<class T>
Rank<T> quantile(const std::map<T, long double>& mass, double probability, std::uint64_t days) {
    long double total = 0;
    for (const auto& [key, weight] : mass) total += weight;
    const long double target = probability * total;
    // The frozen ABI rounds normalized point weights and compensated prefixes
    // to binary64. Around a rank boundary defer to the ABI on the exact lane.
    const auto tolerance = total * 32 * std::numeric_limits<double>::epsilon() * days;
    long double prefix = 0;
    for (const auto& [key, weight] : mass) {
        const auto prior = prefix;
        prefix += weight;
        if (prefix >= target)
            return {key, prefix - target <= tolerance || target - prior <= tolerance};
    }
    return {mass.rbegin()->first, true};
}

struct Entry {
    DailySummary summary;
    std::size_t session;
    Timestamp effective;
};

struct Later {
    bool operator()(const Entry* a, const Entry* b) const {
        return std::tie(a->effective, a->session, a->summary.identity.revision) >
            std::tie(b->effective, b->session, b->summary.identity.revision);
    }
};

struct Checkpoint {
    std::size_t decision_index;
    State state;
};

template<class T>
Json write_mass(const std::map<T, long double>& mass) {
    Json result = Json::array();
    for (const auto& [key, value] : mass) {
        std::array<char, 96> buffer;
        const auto [end, error] = std::to_chars(buffer.data(), buffer.data() + buffer.size(),
            value, std::chars_format::hex);
        if (error != std::errc{}) throw std::runtime_error("cannot encode checkpoint mass");
        result.push_back({key, std::string(buffer.data(), end)});
    }
    return result;
}

template<class T>
void read_mass(const Json& source, std::map<T, long double>& mass) {
    if (!source.is_array()) throw std::invalid_argument("invalid checkpoint mass table");
    for (const auto& row : source) {
        if (!row.is_array() || row.size() != 2) throw std::invalid_argument("invalid checkpoint mass row");
        const auto key = row[0].get<T>();
        const auto token = row[1].get<std::string_view>();
        long double value;
        const auto [end, error] = std::from_chars(token.data(), token.data() + token.size(),
            value, std::chars_format::hex);
        if (error != std::errc{} || end != token.data() + token.size() || !std::isfinite(value) || value <= 0 ||
            (!mass.empty() && key <= mass.rbegin()->first))
            throw std::invalid_argument("invalid checkpoint mass");
        mass.emplace_hint(mass.end(), key, value);
    }
}

Json write_state(const State& state) {
    Json rows = Json::array();
    for (const auto& b : state.data) {
        Json bins = Json::array();
        for (const auto& bin : b.histogram)
            bins.push_back({bin.count, bin.weight, bin.weighted_sum, bin.weighted_square_sum});
        rows.push_back({{"coverage", write_coverage(b.coverage)}, {"histogram", std::move(bins)},
            {"supported_days", b.supported_days}, {"effective_days", b.effective_days},
            {"log_mass", write_mass(b.log_mass)}, {"exact_mass", write_mass(b.exact_mass)},
            {"lower", b.expanding_median.lower}, {"upper", b.expanding_median.upper}});
    }
    return {{"unbucketed", write_coverage(state.unbucketed)}, {"data", std::move(rows)}};
}

State read_state(const Json& source, std::size_t width) {
    State state;
    state.unbucketed = read_coverage(source.at("unbucketed"));
    const auto& rows = source.at("data");
    if (!rows.is_array() || rows.size() != state.data.size()) throw std::invalid_argument("invalid checkpoint buckets");
    for (std::size_t i = 0; i < state.data.size(); ++i) {
        auto& bucket = state.data[i];
        const auto& row = rows.at(i);
        bucket.coverage = read_coverage(row.at("coverage"));
        bucket.supported_days = read_count(row.at("supported_days"));
        bucket.effective_days = row.at("effective_days").get<double>();
        if (!std::isfinite(bucket.effective_days) || bucket.effective_days < 0 ||
            bucket.supported_days > bucket.coverage.defined_stocks)
            throw std::invalid_argument("invalid checkpoint day counts");
        const auto& bins = row.at("histogram");
        if (!bins.is_array() || bins.size() != width) throw std::invalid_argument("invalid checkpoint histogram width");
        for (const auto& bin : bins) {
            if (!bin.is_array() || bin.size() != 4) throw std::invalid_argument("invalid checkpoint histogram row");
            auto& out = bucket.histogram.emplace_back();
            detail::add_bin(out, {read_count(bin[0]), bin[1].get<double>(), bin[2].get<double>(), bin[3].get<double>()}, 1.);
            if (out.weight < 0 || out.weighted_sum < 0 || out.weighted_square_sum < 0)
                throw std::invalid_argument("invalid checkpoint histogram moments");
        }
        read_mass(row.at("log_mass"), bucket.log_mass);
        read_mass(row.at("exact_mass"), bucket.exact_mass);
        bucket.expanding_median.lower = row.at("lower").get<std::multiset<double>>();
        bucket.expanding_median.upper = row.at("upper").get<std::multiset<double>>();
        const auto& lower = bucket.expanding_median.lower;
        const auto& upper = bucket.expanding_median.upper;
        if (lower.size() < upper.size() || lower.size() > upper.size() + 1 ||
            (!upper.empty() && *lower.rbegin() > *upper.begin()))
            throw std::invalid_argument("invalid checkpoint median heaps");
    }
    return state;
}

Json active_receipts(const std::map<std::size_t, const Entry*>& active) {
    Json result = Json::array();
    for (const auto& [day, entry] : active) result.push_back({day, entry->summary.sha256});
    return result;
}

}  // namespace

struct Reducer::Impl {
    Series series;
    Metric definition;
    Window window;
    std::map<Day, std::size_t> sessions;
    std::map<std::size_t, std::map<std::uint64_t, Entry>> journal;
    std::priority_queue<const Entry*, std::vector<const Entry*>, Later> pending;
    std::map<std::size_t, const Entry*> active;
    std::vector<std::pair<Timestamp, std::size_t>> decisions;
    std::vector<Checkpoint> checkpoints;
    State state;
    mutable Work work;
    bool failed = false;

    Impl(Series input, const std::vector<Day>& calendar, Window options)
        : series(std::move(input)), definition(metric(series.market, series.metric)), window(options) {
        detail::validate_series(series);
        constexpr std::array half_lives{0, 5, 10, 20, 40, 60, 120};
        if (std::ranges::find(half_lives, window.half_life) == half_lives.end() ||
            (window.exact && !series.retain_exact) || window.checkpoint_every == 0)
            throw std::invalid_argument("invalid window or unavailable exact lane");
        if (calendar.empty() || std::adjacent_find(calendar.begin(), calendar.end(),
                std::greater_equal<>()) != calendar.end())
            throw std::invalid_argument("trading calendar must be strictly increasing and nonempty");
        for (const auto day : calendar) {
            format_day(day);
            sessions.emplace(day, sessions.size());
        }
        state = empty();
    }

    State empty() const {
        State result;
        for (auto& b : result.data) b.histogram.resize(series.edges.size() + 1);
        return result;
    }

    void apply(const Entry& entry, std::size_t session) {
        const auto scale = decay(session - entry.session - 1, window.half_life);
        detail::add_coverage(state.unbucketed, entry.summary.unbucketed);
        for (std::size_t i = 0; i < state.data.size(); ++i) {
            const auto& day = entry.summary.data[i];
            auto& b = state.data[i];
            detail::add_coverage(b.coverage, day.coverage);
            if (day.coverage.defined_stocks == 0) continue;
            ++b.supported_days;
            b.effective_days += scale;
            for (std::size_t j = 0; j < b.histogram.size(); ++j)
                detail::add_bin(b.histogram[j], day.histogram[j], scale);
            if (definition.estimator == Estimator::kernel_median && window.half_life == 0) {
                b.expanding_median.add(day.exact.front().value);
                continue;
            }
            if (scale == 0.) continue;
            if (!window.exact) {
                for (const auto& bin : day.sketch) b.log_mass[bin.index] += static_cast<long double>(bin.weight) * scale;
            }
            if (window.half_life != 0 ? (window.exact || definition.estimator != Estimator::log_quantile)
                                      : (!window.exact && definition.estimator != Estimator::log_quantile)) {
                for (const auto& point : day.exact)
                    b.exact_mass[point.value] += static_cast<long double>(point.weight) * scale;
            }
        }
    }

    void replay(Timestamp invalidated_at) {
        const auto retained = std::upper_bound(checkpoints.begin(), checkpoints.end(), invalidated_at,
            [&](Timestamp value, const Checkpoint& cp) { return value < decisions[cp.decision_index].first; });
        checkpoints.erase(retained, checkpoints.end());
        std::size_t first = 0;
        if (checkpoints.empty()) state = empty();
        else {
            state = checkpoints.back().state;
            first = checkpoints.back().decision_index + 1;
        }
        std::vector<const Entry*> queue;
        for (const auto& [session, entry] : active) {
            if (first == 0 || entry->effective >= decisions[first - 1].first) queue.push_back(entry);
        }
        std::sort(queue.begin(), queue.end(), [](const Entry* a, const Entry* b) { return Later{}(b, a); });
        auto next = queue.begin();
        for (std::size_t i = first; i < decisions.size(); ++i) {
            const auto [at, session] = decisions[i];
            if (i != 0) attenuate(state, decay(session - decisions[i - 1].second, window.half_life));
            while (next != queue.end() && (*next)->effective < at) {
                apply(**next++, session);
                ++work.replayed_days;
            }
        }
    }

    double frozen(std::size_t index) const {
        std::vector<std::span<const Point>> runs;
        for (const auto& [session, entry] : active) {
            const auto& points = entry->summary.data[index].exact;
            if (!points.empty()) runs.emplace_back(points);
        }
        return exact_quantile(merge_equal_runs(runs), definition.probability);
    }

    Json contract() const {
        Json calendar = Json::array();
        for (const auto& [day, index] : sessions) calendar.push_back(day);
        return {{"series", write_series(series)}, {"calendar", std::move(calendar)},
            {"half_life", window.half_life}, {"exact", window.exact}, {"checkpoint_every", window.checkpoint_every}};
    }

    std::optional<double> estimate(std::size_t index) const {
        const auto& b = state.data[index];
        if (b.supported_days == 0 || b.effective_days == 0) return std::nullopt;
        double value;
        if (definition.estimator == Estimator::kernel_median && window.half_life == 0) {
            value = b.expanding_median.value();
        } else if (definition.estimator == Estimator::log_quantile && !window.exact) {
            const auto rank = quantile(b.log_mass, definition.probability, b.supported_days);
            if (rank.near_boundary && window.half_life == 0 && series.retain_exact) {
                ++work.exact_boundary_fallbacks;
                value = sketch_value(sketch_index(frozen(index)));
            } else {
                value = sketch_value(rank.key);
            }
        } else if (window.exact && window.half_life == 0) {
            value = frozen(index);
        } else {
            const auto rank = quantile(b.exact_mass, definition.probability, b.supported_days);
            if (rank.near_boundary && window.half_life == 0) {
                ++work.exact_boundary_fallbacks;
                value = frozen(index);
            } else {
                value = rank.key;
            }
        }
        return value;
    }
};

Reducer::Reducer(Series series, std::vector<Day> calendar, Window window)
    : impl_(std::make_unique<Impl>(std::move(series), calendar, window)) {}
Reducer::~Reducer() = default;
Reducer::Reducer(Reducer&&) noexcept = default;
Reducer& Reducer::operator=(Reducer&&) noexcept = default;

void Reducer::offer(DailySummary day) {
    auto& self = *impl_;
    if (self.failed) throw std::logic_error("restore the reducer from its accepted receipts");
    if (self.series != day.series) throw std::invalid_argument("daily summary series key differs");
    verify(day);
    const auto found = self.sessions.find(day.identity.day);
    if (found == self.sessions.end()) throw std::invalid_argument("summary day outside trading calendar");
    const auto midnight = (static_cast<Timestamp>(day.identity.day) + 1) * day_ns - shanghai_offset;
    const auto effective = std::max(day.identity.available_at, midnight - 1);
    auto& versions = self.journal[found->second];
    const auto next = versions.lower_bound(day.identity.revision);
    if (next != versions.end() && next->first == day.identity.revision) {
        if (next->second.summary.sha256 == day.sha256) return;
        throw std::invalid_argument("revision contradicts an existing receipt");
    }
    if ((next != versions.end() && next->second.summary.identity.available_at <= day.identity.available_at) ||
        (next != versions.begin() && std::prev(next)->second.summary.identity.available_at >= day.identity.available_at))
        throw std::invalid_argument("revision and availability orders conflict");
    if (!self.decisions.empty() && effective < self.decisions.back().first)
        throw std::invalid_argument("receipt could change an already-published decision");
    const auto revision = day.identity.revision;
    const auto inserted = versions.emplace_hint(next, revision, Entry{std::move(day), found->second, effective});
    try {
        self.pending.push(&inserted->second);
    } catch (...) {
        versions.erase(inserted);
        throw;
    }
}

void Reducer::advance(Timestamp decision_at) {
    auto& self = *impl_;
    if (self.failed) throw std::logic_error("restore the reducer from its accepted receipts");
    const auto found = self.sessions.find(shanghai_day(decision_at));
    if (found == self.sessions.end()) throw std::invalid_argument("decision outside trading calendar");
    if (!self.decisions.empty() && decision_at <= self.decisions.back().first)
        throw std::invalid_argument("decisions must be strictly increasing");
    const auto session = found->second;
    const auto previous_session = self.decisions.empty() ? session : self.decisions.back().second;
    self.decisions.emplace_back(decision_at, session);
    try {
        std::optional<Timestamp> invalidation;
        std::vector<const Entry*> additions;
        while (!self.pending.empty() && self.pending.top()->effective < decision_at) {
            const auto* next = self.pending.top();
            self.pending.pop();
            const auto [at, added] = self.active.try_emplace(next->session, next);
            if (!added) {
                const auto affected = at->second->effective;
                invalidation = invalidation ? std::min(*invalidation, affected) : affected;
                at->second = next;
                ++self.work.revisions;
            } else {
                additions.push_back(next);
                ++self.work.day_additions;
            }
        }
        if (invalidation) {
            self.replay(*invalidation);
        } else {
            attenuate(self.state, decay(session - previous_session, self.window.half_life));
            for (const auto* entry : additions) self.apply(*entry, session);
        }
        if (self.decisions.size() % self.window.checkpoint_every == 0) {
            if (self.checkpoints.size() == 8) self.checkpoints.erase(self.checkpoints.begin());
            self.checkpoints.push_back({self.decisions.size() - 1, self.state});
        }
    } catch (...) {
        self.failed = true;
        throw;
    }
}

Result Reducer::result() const {
    const auto& self = *impl_;
    if (self.failed || self.decisions.empty()) throw std::logic_error("no completed decision");
    Result result{self.decisions.back().first, self.active.size(), self.state.unbucketed, {}};
    for (std::size_t i = 0; i < result.data.size(); ++i) {
        const auto& b = self.state.data[i];
        const auto statistic = self.estimate(i);
        const auto value = statistic ? std::optional(parameter_value(self.definition, *statistic)) : std::nullopt;
        result.data[i] = {b.coverage, b.supported_days, b.effective_days, statistic, value, b.histogram};
    }
    return result;
}

Work Reducer::work() const { return impl_->work; }

std::string Reducer::checkpoint() const {
    const auto& self = *impl_;
    if (self.failed || self.decisions.empty()) throw std::logic_error("no completed decision to checkpoint");
    Json clock = Json::array();
    for (const auto& [at, session] : self.decisions) clock.push_back(at);
    Json payload = {{"schema", "sirui.pit-calibration.checkpoint.v1"}, {"contract", self.contract()},
        {"decisions", std::move(clock)}, {"active_receipts", active_receipts(self.active)},
        {"state", write_state(self.state)}};
    payload["sha256"] = detail::sha256(payload.dump());
    return payload.dump();
}

void Reducer::restore(std::string_view checkpoint) {
    auto& self = *impl_;
    if (self.failed || !self.decisions.empty()) throw std::logic_error("restore requires a fresh reducer");
    auto payload = Json::parse(checkpoint);
    const auto digest = payload.at("sha256").get<std::string>();
    payload.erase("sha256");
    if (digest != detail::sha256(payload.dump()) || payload.at("schema") != "sirui.pit-calibration.checkpoint.v1" ||
        payload.at("contract") != self.contract())
        throw std::invalid_argument("checkpoint hash or contract mismatch");
    std::vector<std::pair<Timestamp, std::size_t>> decisions;
    const auto& clocks = payload.at("decisions");
    if (!clocks.is_array() || clocks.empty()) throw std::invalid_argument("checkpoint has no decision");
    for (const auto& value : clocks) {
        if (!value.is_number_integer() || (value.is_number_unsigned() && read_count(value) > INT64_MAX))
            throw std::invalid_argument("invalid checkpoint clock");
        const auto at = value.get<Timestamp>();
        const auto session = self.sessions.find(shanghai_day(at));
        if (session == self.sessions.end() || (!decisions.empty() && at <= decisions.back().first))
            throw std::invalid_argument("checkpoint decision order or calendar differs");
        decisions.emplace_back(at, session->second);
    }
    auto pending = self.pending;
    decltype(self.active) active;
    while (!pending.empty() && pending.top()->effective < decisions.back().first) {
        const auto* entry = pending.top();
        active[entry->session] = entry;
        pending.pop();
    }
    if (active_receipts(active) != payload.at("active_receipts"))
        throw std::invalid_argument("checkpoint active receipts differ from the journal");
    auto state = read_state(payload.at("state"), self.series.edges.size() + 1);
    std::vector<Checkpoint> checkpoints{{decisions.size() - 1, state}};
    self.state = std::move(state);
    self.pending = std::move(pending);
    self.active = std::move(active);
    self.decisions = std::move(decisions);
    self.checkpoints = std::move(checkpoints);
}

}  // namespace sirui::pit
