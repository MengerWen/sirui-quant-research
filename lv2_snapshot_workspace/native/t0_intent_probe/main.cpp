#include "../doris_research_page.hpp"
#include "execution.hpp"

#include <openssl/evp.h>
#include <charconv>
#include <future>
#include <iostream>
#include <map>
#include <string_view>
#include <utility>

namespace {
using namespace intent;
using doris::Json;
using std::string;
using std::string_view;

void require(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

string digest(string_view bytes) {
    unsigned char hash[32];
    unsigned size = 0;
    require(EVP_Digest(bytes.data(), bytes.size(), hash, &size, EVP_sha256(), nullptr) == 1 && size == 32,
            "input digest failed");
    string result;
    for (auto b : hash) {
        result += "0123456789abcdef"[b >> 4];
        result += "0123456789abcdef"[b & 15];
    }
    return result;
}

template<class T>
T number(string_view field) {
    T value{};
    auto end = field.data() + field.size();
    auto r = std::from_chars(field.data(), end, value);
    require(r.ec == std::errc{} && r.ptr == end && std::isfinite(value), "invalid numeric field");
    return value;
}

double value(string_view s) {
    return s == "NULL" || s == "\\N" || s.empty() ? -1 : number<double>(s);
}

int millis(string_view field, const string& day) {
    require(field.size() >= 19 && field.substr(0, 10) == day && field[13] == ':' && field[16] == ':',
            "event outside exact date");
    int t = 3600 * number<int>(field.substr(11,2)) + 60 * number<int>(field.substr(14,2))
            + number<int>(field.substr(17,2));
    int ms = 0;
    if (field.size() > 19) {
        require(field[19] == '.', "unexpected fractional time");
        int weight = 100;
        for (char c : field.substr(20)) {
            require(c >= '0' && c <= '9' && (weight || c == '0'), "sub-millisecond precision");
            ms += (c - '0') * weight;
            weight /= 10;
        }
    }
    return t * 1000 + ms;
}

string symbol(int i) { return std::to_string(1000000 + i).substr(1); }

Json request(const string& day, int first, int last, bool quotes) {
    std::vector<string> codes;
    for (int i = first; i <= last; ++i) codes.push_back(symbol(i));
    std::vector<string> columns{"code", "data_time", "price", "qty", "side"};
    Json windows = Json::array();
    auto add = [&](string a, string b) {
        windows.push_back({{"start_inclusive", day + " " + a}, {"end_exclusive", day + " " + b}});
    };
    if (quotes) {
        columns = {"code", "source_event_time", "last_price"};
        for (string side : {"bid", "ask"})
            for (string kind : {"price", "qty"})
                for (int i = 1; i <= 5; ++i) columns.push_back(side + "_" + kind + "_" + std::to_string(i));
        add("09:34:56", "09:39:01");
        add("15:00:00", "15:00:31");
    } else {
        add("09:35:00", "09:38:06");
    }
    return {{"table", quotes ? "snapshot" : "trade"}, {"date", day}, {"columns", columns},
            {"code_range", {codes.front(), codes.back()}}, {"codes", codes}, {"data_time_intervals", windows}};
}

struct Tape {
    std::vector<Book> books;
    std::vector<Trade> trades;
};

struct Audit {
    doris::QueryMetrics queries;
    string hashes;
    size_t accepted_rows{}, splits{};
    Json result() const {
        return {{"queries",queries.query_count}, {"accepted_rows",accepted_rows}, {"splits",splits},
                {"input_sha256",digest(hashes)}, {"transfer_bytes",queries.bytes_read},
                {"max_page_rows",queries.max_completed_query_rows}, {"max_page_bytes",queries.max_completed_query_bytes},
                {"read_seconds",queries.drain_seconds}, {"lock_seconds",queries.sql_lock_wait_seconds}};
    }
};

void consume(string_view input, const string& day, int lo, int hi, bool quotes,
             std::map<int,Tape>& tapes, Audit& audit) {
    while (!input.empty()) {
        auto newline = input.find('\n');
        auto line = input.substr(0, newline);
        input.remove_prefix(newline == string_view::npos ? input.size() : newline + 1);
        auto next = [&]() {
            require(line.data() != nullptr, "short input row");
            auto sep = line.find('\t');
            auto field = line.substr(0, sep);
            line = sep == string_view::npos ? string_view{} : line.substr(sep + 1);
            return field;
        };
        const int id = number<int>(next());
        require(id >= lo && id <= hi, "out-of-page symbol");
        const int t = millis(next(), day);
        if (quotes) {
            Book b{t, value(next())};
            for (auto* ladder : {&b.bids, &b.asks}) {
                for (auto& level : *ladder) level.price = value(next());
                for (auto& level : *ladder) level.shares = value(next());
            }
            tapes[id].books.push_back(b);
        } else {
            const double price = value(next()), shares = value(next());
            const bool sell = next() == "S";
            if (price > 0 && shares > 0) tapes[id].trades.push_back({t, price, shares, sell});
        }
        require(line.data() == nullptr, "extra input columns");
        ++audit.accepted_rows;
    }
}

void read_range(const doris::ResearchGateway& db, const string& day, int lo, int hi, bool quotes,
                std::map<int,Tape>& tapes, Audit& audit) {
    const Json spec = request(day, lo, hi, quotes);
    auto page = db.read(spec, audit.queries);
    if (page.exceeded) {
        require(lo != hi, "single security page exceeds budget");
        ++audit.splits;
        const int center = (lo + hi) / 2;
        read_range(db, day, lo, center, quotes, tapes, audit);
        read_range(db, day, center + 1, hi, quotes, tapes, audit);
        return;
    }
    audit.hashes += digest(spec.dump()) + digest(page.view());
    consume(page.view(), day, lo, hi, quotes, tapes, audit);
}

struct Stats {
    int n{}, unavailable{}, full{}, zero{}, active_full{}, chase_full{}, pair{};
    double paired_bp{}, passive_fraction{}, active_fraction{}, chase_fraction{};
    struct Mark {
        int observed{}, missing_different_qty{};
        double active{}, passive{}, chase{}, miss{}, missed_active{}, miss_cost{};
        double unpriced_exposure{}, zero_move_delta{};
        Delta p, c;
        void add(const Execution& e, double target, double ref, double mark) {
            const double scale = 10000 / (target * ref);
            const auto [a, b, h, unavailable] = e;
            if (!mark) {
                missing_different_qty += (b.shares != a.shares || h.shares != a.shares);
                unpriced_exposure += std::abs(b.shares - a.shares) / target;
                zero_move_delta += compare(b, a, target, ref, ref).total;
                return;
            }
            ++observed;
            active += (a.shares * mark - a.amount) * scale;
            passive += (b.shares * mark - b.amount) * scale;
            chase += (h.shares * mark - h.amount) * scale;
            if (!b.shares) {
                ++miss;
                missed_active += (a.shares * mark - a.amount) * scale;
                miss_cost += (h.amount - h.shares * mark) * scale;
            }
            auto accumulate = [&](Fill variant, Delta& x) {
                const auto d = compare(variant, a, target, ref, mark);
                x.common += d.common;
                x.residual += d.residual;
                x.total += d.total;
            };
            accumulate(b, p);
            accumulate(h, c);
        }
        Json result() const {
            require(std::abs(passive-active-p.total) < 1e-5 && std::abs(chase-active-c.total) < 1e-5,
                    "aggregate attribution mismatch");
            return {{"observed",observed}, {"missing_different_qty",missing_different_qty},
                    {"missing_passive_abs_exposure",unpriced_exposure}, {"missing_passive_flat_delta",zero_move_delta},
                    {"active",active}, {"passive",passive}, {"chase",chase},
                    {"passive_common",p.common}, {"passive_residual",p.residual}, {"passive_delta",p.total},
                    {"chase_common",c.common}, {"chase_residual",c.residual}, {"chase_delta",c.total},
                    {"passive_zero",miss}, {"active_on_zero",missed_active}, {"chase_cost_on_zero",miss_cost}};
        }
    };
    std::map<string,Mark> marks;
    void add(const Execution& e, double target, double ref, const std::map<string,double>& prices) {
        ++n;
        unavailable += e.unavailable;
        full += e.passive.shares == target;
        zero += e.passive.shares == 0;
        active_full += e.active.shares == target;
        chase_full += e.chase.shares == target;
        passive_fraction += e.passive.shares / target;
        active_fraction += e.active.shares / target;
        chase_fraction += e.chase.shares / target;
        if (e.active.shares == target && e.chase.shares == target) {
            ++pair;
            paired_bp += (e.active.amount - e.chase.amount) * 10000 / (target * ref);
        }
        for (auto [label, price] : prices) marks[label].add(e, target, ref, price);
    }
    Json result() const {
        Json x{{"orders",n},{"unavailable",unavailable},{"full",full},{"zero",zero},
               {"active_full",active_full},{"chase_full",chase_full},{"pair",pair},{"paired_bp",paired_bp},
               {"passive_fraction",passive_fraction},{"active_fraction",active_fraction},{"chase_fraction",chase_fraction}};
        for (const auto& [label, mark] : marks) x["marks"][label] = mark.result();
        return x;
    }
};

struct Sample {
    int seen{}, no_entry{}, no_lot{}, stale_last{}, mark_at_entry{};
    std::map<string,Stats> experiments;
    void replay(Tape& tape) {
        ++seen;
        auto& books = tape.books;
        canonicalize(books);
        const double ref = mid(asof(books, start));
        if (!ref) { ++no_entry; return; }
        const double target = std::floor(100000 / ref / 100) * 100;
        if (!target) { ++no_lot; return; }
        const Book mark = asof(books, start+240000, 5010);
        double close = 0, last = 0;
        int last_time = 0;
        for (const Book& b : books) {
            if (b.last <= 0) continue;
            if (b.time >= 54000000 && b.time < 54031000) close = b.last;
            if (b.time <= start+240000) { last = b.last; last_time = b.time; }
        }
        stale_last += last_time && last_time < start+240000-5010;
        mark_at_entry += !last_time;
        const std::map<string,double> prices{{"close",close},{"mid0939",mid(mark)},
            {"last0939",last ? last : ref}, {"close_or_last0939",close ? close : (last ? last : ref)}};
        for (int lag : {0, 5000}) {
            const int time = start + lag;
            const Book opening = asof(books, time), expiry = asof(books, time+wait_ms);
            for (bool queue : {false, true}) {
                const string name = string(queue ? "sales_" : "through_") + std::to_string(lag);
                experiments[name].add(execute(opening, expiry, tape.trades, time, target, queue),
                                      target, ref, prices);
            }
        }
    }
};

Json run(const string& date) {
    const auto begin = doris::Clock::now();
    constexpr std::array<string_view, 30> development{
        "2024-07-01", "2024-07-05", "2024-07-09", "2024-07-17", "2024-07-31",
        "2024-08-15", "2024-09-12", "2024-09-25", "2024-10-15", "2024-10-29",
        "2024-11-12", "2024-11-26", "2024-12-05", "2024-12-11", "2024-12-25",
        "2025-01-15", "2025-02-19", "2025-03-18", "2025-03-26", "2025-04-17",
        "2025-04-24", "2025-05-20", "2025-06-17", "2025-07-08", "2025-07-23",
        "2025-08-05", "2025-08-08", "2025-08-22", "2025-09-08", "2025-09-23"};
    require(std::find(development.begin(), development.end(), date) != development.end(),
            "expected a date from the V4-C2b development sample");
    require(std::getenv("SIRUI_DB_NAME") && string(std::getenv("SIRUI_DB_NAME")) == "l2",
            "requires l2 database");
    const doris::ResearchGateway db("lv2_snapshot_workspace/src/trading_holidays.json", 2);
    Audit quotes, trades;
    Sample sample;
    int candidates = 0;
    for (auto [first,last] : {std::pair{1,3999}, std::pair{300000,301999}}) {
        int width = 80;
        for (int lo = first; lo <= last;) {
            const int hi = std::min(lo + width - 1, last);
            std::map<int,Tape> snap, ticks;
            const auto prev_q = quotes.queries.bytes_read, prev_t = trades.queries.bytes_read;
            const auto rows_q = quotes.accepted_rows, rows_t = trades.accepted_rows;
            auto worker = std::async(std::launch::async, [&] {read_range(db, date, lo, hi, true, snap, quotes);});
            read_range(db, date, lo, hi, false, ticks, trades);
            worker.get();
            for (auto& [id, tape] : ticks) snap[id].trades = std::move(tape.trades);
            for (auto& [id, tape] : snap) sample.replay(tape);
            const auto bytes = std::max(quotes.queries.bytes_read-prev_q, trades.queries.bytes_read-prev_t);
            const auto rows = std::max(quotes.accepted_rows-rows_q, trades.accepted_rows-rows_t);
            const double pressure = std::max({bytes / (48. * 1024 * 1024), rows / 800000., 0.5});
            width = std::clamp(static_cast<int>((hi-lo+1)/pressure), 1, 512);
            candidates += hi-lo+1;
            lo = hi+1;
        }
    }
    require(candidates == 5999 && quotes.accepted_rows && trades.accepted_rows
            && sample.experiments.size() == 4, "incomplete source coverage");
    Json result{{"date",date},{"candidates",candidates},{"seen",sample.seen},{"no_entry",sample.no_entry},
                {"no_lot",sample.no_lot},{"stale_last",sample.stale_last},{"mark_at_entry",sample.mark_at_entry},
                {"snapshot",quotes.result()},{"trade",trades.result()}};
    for (auto& [key, stats] : sample.experiments) {
        require(stats.n + sample.no_entry + sample.no_lot == sample.seen, "intention coverage mismatch");
        result["results"][key] = stats.result();
    }
    result["seconds"] = std::chrono::duration<double>(doris::Clock::now()-begin).count();
    return result;
}
}  // namespace

int main(int argc, char** argv) try {
    require(argc == 2, "pass --test or one development date");
    intent::test_execution();
    if (string_view(argv[1]) == "--test") {
        require(millis("2024-07-01 09:35:00.125000","2024-07-01") == start+125, "time conversion failed");
        require(digest("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
                "SHA-256 check failed");
        std::cout << "fixtures passed\n";
    } else {
        std::cout << run(argv[1]).dump() << '\n';
    }
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
