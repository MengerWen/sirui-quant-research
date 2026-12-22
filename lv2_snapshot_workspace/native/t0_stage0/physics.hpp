#pragma once
#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <limits>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>
#include <tuple>
#include <vector>

namespace t0 {
using I = std::int64_t;
using U = std::uint64_t;
using View = std::string_view;
constexpr I sec = 1'000'000'000, ms = sec / 1000, minute = sec * 60;
constexpr I start = 555 * minute, close = 900 * minute;
constexpr I missing = std::numeric_limits<I>::min();
constexpr I scale = 1'000'000; // Share prices, turnover, and book cost in micro-bp.
constexpr std::size_t intervals = 90;
constexpr std::array<I, 5> tickets{50000, 100000, 200000, 500000, 1000000};
constexpr std::array<I, 23> limits{0, 1000, 10000, 100000, ms, 2*ms, 5*ms,
    10*ms, 20*ms, 50*ms, 100*ms, 200*ms, 500*ms, sec, 2*sec, 5*sec,
    10*sec, 30*sec, 60*sec, 300*sec, 900*sec, 3600*sec, 86400*sec};

inline void require(bool ok, const char* what) {
    if (!ok) throw std::runtime_error(what);
}

inline I integer(View s) {
    I result = 0;
    const auto [end, error] = std::from_chars(s.data(), s.data() + s.size(), result);
    require(error == std::errc{} && end == s.data() + s.size() && result >= 0, "invalid integer");
    return result;
}

inline bool null(View s) { return s == "\\N" || s == "NULL"; }

inline I fraction(View digits, unsigned places) {
    require(!digits.empty() && digits.size() <= places && digits.front() != '-', "invalid precision");
    I f = integer(digits);
    for (auto i = digits.size(); i < places; ++i) f *= 10;
    return f;
}

inline I decimal(View s) {
    if (null(s)) return missing;
    const auto p = s.find('.');
    const I base = integer(s.substr(0, p));
    const I f = p == View::npos ? 0 : fraction(s.substr(p + 1), 6);
    require(base <= (INT64_MAX - f) / scale, "decimal overflow");
    return base * scale + f;
}

inline std::chrono::sys_days date_value(View day) {
    using namespace std::chrono;
    require(day.size() == 10 && day[4] == '-' && day[7] == '-', "invalid ISO date");
    const year_month_day d(year(integer(day.substr(0,4))), month(integer(day.substr(5,2))),
                           std::chrono::day(integer(day.substr(8,2))));
    require(d.ok() && int(d.year()) >= 1971 && int(d.year()) <= 2261, "invalid date");
    return sys_days(d);
}

inline void validate_day(View day) {
    require(day >= "2024-01-02" && day <= "2025-09-30", "outside development");
    (void)date_value(day);
}

inline I timestamp(View s, View day, bool receive = false) {
    if (null(s) && receive) return missing;
    require(s.size() >= 19 && s[10] == ' ' && s[13] == ':' && s[16] == ':', "invalid timestamp");
    const I h = integer(s.substr(11,2)), m = integer(s.substr(14,2)), b = integer(s.substr(17,2));
    require(h < 24 && m < 60 && b < 60, "invalid clock");
    I ns = (h * 3600 + m * 60 + b) * sec;
    if (s.size() > 19) {
        require(s[19] == '.', "invalid time separator");
        ns += fraction(s.substr(20), 9);
    }
    if (s.substr(0,10) != day) {
        require(receive, "event on wrong date");
        ns += (date_value(s.substr(0,10)) - date_value(day)).count() * 86400 * sec;
    }
    return ns;
}

inline std::string clock_text(I seconds) {
    require(seconds >= 0 && seconds < 86400, "invalid seconds");
    char out[32];
    std::snprintf(out, sizeof(out), "%02d:%02d:%02d", int(seconds/3600), int(seconds/60%60), int(seconds%60));
    return out;
}

// Prefixes are exclusive, as in the signed SZSE series. Keep the exact close.
inline const auto cutoffs = [] {
    std::vector<I> v{560 * minute, 565 * minute};
    for (int i=570; i<=600; ++i) v.push_back(i*minute);
    for (int i=605; i<=690; i+=5) v.push_back(i*minute);
    for (int i=780; i<=880; i+=5) v.push_back(i*minute);
    for (int i=881; i<=897; ++i) v.push_back(i*minute);
    v.push_back(close);
    require(v.size() == intervals, "wrong cutoff count");
    return v;
}();

inline std::size_t bin(I stamp) {
    require(stamp >= start && stamp <= close, "time outside session");
    if (stamp == close) return intervals - 1;
    return std::upper_bound(cutoffs.begin(), cutoffs.end(), stamp) - cutoffs.begin();
}

inline int phase(I t) {
    if (t < 565*minute) return 0;
    if (t < 570*minute) return 1;
    if (t < 690*minute) return 2;
    if (t < 780*minute) return 3;
    if (t < 897*minute) return 4;
    return 5;
}

struct Clock {
    U rows{}, r_null{}, other_day{}, early{}, equal{}, causal{}, in_window{};
    std::array<U,23> latency{};
    U received{}, same_second{}, same_10ms{}, same_stamp{};
    void sample(I e, I r) {
        ++rows;
        if (r == missing) { ++r_null; return; }
        early += r < e;
        equal += r == e;
        if (r < 0 || r >= 86400*sec) { ++other_day; return; }
        if (r < e) return;
        ++causal;
        in_window += r <= close;
        ++latency[std::lower_bound(limits.begin(), limits.end(), r-e) - limits.begin()];
    }
    // Consecutive same-stock arrivals sorted by R. The denominator excludes first arrivals.
    void pulse(I previous, I now) {
        if (previous == missing) return;
        ++received;
        same_second += previous / sec == now / sec;
        same_10ms += previous / (10*ms) == now / (10*ms);
        same_stamp += previous == now;
    }
};

struct Stock {
    std::string code, group;
    U trades{};
    I up{}, down{};
    bool st{};
};

struct Level {
    I price{}, qty{}; // Both in millionths, as returned by DECIMAL fields.
    bool operator==(const Level&) const = default;
};
using Ladder = std::array<Level,10>;
struct Snapshot {
    I e{}, r{};
    std::array<I,2> cancel{};
    std::array<I,2> total_qty{missing,missing};
    I turnover = missing, volume = missing;
    bool official{};
    std::array<Ladder,2> levels{}; // ask for a buy, bid for a sell
    bool operator==(const Snapshot&) const = default;
};

struct SnapshotClock {
    I e{}, r{};
    std::array<I,2> cancel{};
    I turnover = missing, volume = missing;
    bool official{};
    bool operator==(const SnapshotClock&) const = default;
};

struct SnapshotBook {
    I e{};
    std::array<I,2> total_qty{missing,missing};
    std::array<Ladder,2> levels{};
    bool operator==(const SnapshotBook&) const = default;
};

struct Sweep {
    std::array<U,5> count{}, cost{}, insufficient{}, matched_cost{};
    U known{}, empty{}, unknown{}, locked{};
};
struct Book {
    std::array<Sweep,2> sides{};
    U valid{}, crossed{}, half_spread{}, sampled{}, ambiguous{};
};

struct SnapshotStats {
    Clock clock;
    U pulse_rows{}, occupied_s{}, occupied_10ms{};
    Book book;
    std::array<U,2> delta{}, compared{}, reset{}, absent{};
    U conflicts{}, unofficial{}, turnover_delta{}, turnover_comparisons{}, volume_reset{};
};

enum class Kind : unsigned { order, trade, cancel };
struct Event {
    I e{}, r{}, channel{}, seq{}, qty{}, price{}, id{}, ask{};
    Kind kind{};
    int side{}; // 0 buy, 1 sell, 2 undirected
    bool operator==(const Event&) const = default;
};

struct Flow {
    U submissions{}, observed_money{}, residual_money{}, active_money{}, active_trades{};
    U cancels{}, cancel_money{}, pairs_1s{}, pairs_1500ms{}, with_prior_1s{}, with_prior_1500ms{};
    std::array<U,6> ages{};
    std::array<U,4> opened{}, ended{}, live{};
};

struct EventStats {
    std::array<Clock,3> clocks;
    std::array<Flow,2> sides;
    std::array<U,5> gaps{};
    U duplicate{}, neutral_trades{}, neutral_money{}, reverse_time{}, isolated_gap{};
};

template<class Stats> using Series = std::array<Stats,intervals>;
Series<SnapshotStats> snapshots(const Stock&, std::vector<Snapshot>&);
Series<SnapshotStats> snapshots_split(const Stock&, std::vector<SnapshotClock>&, std::vector<SnapshotBook>&);
Series<EventStats> events(std::vector<Event>&);
} // namespace t0
