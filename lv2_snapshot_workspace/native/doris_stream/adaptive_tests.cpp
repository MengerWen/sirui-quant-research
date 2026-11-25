#include "adaptive.hpp"
#include "deadline.hpp"

#include <atomic>
#include <bit>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <future>
#include <iostream>
#include <thread>
#ifdef __linux__
#include <sys/socket.h>
#include <unistd.h>
#endif

namespace ds = sirui::doris_stream;
namespace detail = ds::detail;
using namespace std::chrono;

namespace {
void require(bool value, const char* reason) {
    if (!value) throw std::runtime_error(reason);
}

ds::Plan make_plan(unsigned size, unsigned width) {
    ds::Codes codes;
    for (unsigned i = 0; i < size; ++i) {
        char code[7];
        std::snprintf(code, sizeof(code), "%06u", 300'001 + i);
        codes.emplace_back(code);
    }
    return ds::Plan::from_json({{"date", "2026-03-19"}, {"codes", codes}, {"code_range_page_size", width}});
}

constexpr detail::OperatingWindow open{2, 120.0, 0.0};

ds::Metrics measured(std::size_t n, std::uint64_t rows) {
    ds::Metrics m;
    m.queries = 1;
    m.read_rows = m.max_completed_query_rows = n * rows;
    m.bytes = m.max_completed_query_bytes = m.read_rows * 75;
    m.first_row_seconds = .016;
    m.after_first_row_seconds = m.bytes / 311.6e6;
    return m;
}

void pagination() {
    auto plan = make_plan(2'716, 80);
    for (const auto& code : plan.codes) plan.l1_trade_counts.emplace(code, 31'700);
    plan.l1_page_budgets = {{"order", 520'000}, {"trade", 885'000}, {"cancel", 1'750'000}};
    std::size_t old_queries = 0;
    for (const auto& codes : plan.starting_pages())
        for (const auto& table : plan.tables) old_queries += plan.table_pages(codes, table.name).size();
    require(old_queries == 383, "synthetic historical layout did not start from 383 SQL pages");

    const std::map<std::string, std::uint64_t> row_rates{{"order", 5'000}, {"trade", 2'700}, {"cancel", 1'000}};
    std::map<std::string, ds::Codes> reads;
    std::mutex mutex;
    std::promise<void> bootstrap_consumed;
    const auto bootstrap = bootstrap_consumed.get_future().share();
    const ds::Fetch fetch = detail::LiveFetch{[&](const ds::Query& q, const ds::Options& o, ds::Metrics& m) {
        if (q.codes.front() >= plan.codes[80])
            require(bootstrap.wait_for(seconds(2)) == std::future_status::ready, "bootstrap was not consumed");
        m = measured(q.codes.size(), row_rates.at(q.table.name));
        require(m.bytes <= o.max_bytes && m.read_rows <= o.max_rows, "predicted page exceeded a hard limit");
        std::lock_guard lock(mutex);
        auto& codes = reads[q.table.name];
        codes.insert(codes.end(), q.codes.begin(), q.codes.end());
        ds::ReadResult result;
        result.retained_capacity = 3 * m.bytes;
        return result;
    }, [] { return open; }};
    ds::Codes delivered;
    const auto metrics = ds::stream(plan, fetch, [&](const ds::Stock& row) {
        delivered.push_back(row.code);
        if (delivered.size() == 80) bootstrap_consumed.set_value();
    });
    require(delivered == plan.codes && metrics.stocks == plan.codes.size(), "adaptive consumer lost ordered coverage");
    require(metrics.queries < 115 && metrics.splits == 0 &&
            metrics.max_completed_query_rows <= ds::hard_rows && metrics.max_completed_query_bytes <= ds::hard_bytes,
        "larger pages failed to reduce SQL count below the 115-page baseline without exceeding a budget");
    for (auto& [table, codes] : reads) {
        std::sort(codes.begin(), codes.end());
        require(codes == plan.codes, "physical layout lost or reread a SQL range");
    }

    detail::PageSizer sizing;
    sizing.observe(measured(80, 5'000), 80 * 31'701.);
    const auto ordinary = sizing.width(plan, plan.codes, {}, 120);
    const auto ordinary_bytes = ordinary * 5'000 * 75;
    require(ordinary_bytes >= (45ULL << 20) && ordinary_bytes <= (55ULL << 20),
        "healthy link did not converge to a 45–55 MiB page");
    const auto near = sizing.width(plan, plan.codes, {}, .027);
    require(ordinary > near && near > 1 && sizing.width(plan, plan.codes, {}, .016) == 1,
        "approaching the trading window did not constrain page transfer time");
    detail::PageSizer row_bound;
    auto narrow_projection = measured(80, 5'000);
    narrow_projection.bytes = 2 * narrow_projection.read_rows;
    row_bound.observe(narrow_projection, 80 * 31'701.);
    require(row_bound.width(plan, plan.codes, {}, 120) * 5'000 <= ds::hard_rows,
        "row-limited projection exceeded one million rows");
    std::cout << "adaptive page simulation: " << old_queries << " -> " << metrics.queries
              << " SQL, " << metrics.read_rows << " modeled rows, healthy page "
              << ordinary_bytes / double(1 << 20) << " MiB, near-cutoff width " << ordinary << " -> " << near << '\n';
}

void retained_budget_spike() {
    auto plan = make_plan(320, 24);
    for (auto& table : plan.tables) table.columns = {"code", "qty", "price"};
    const auto& heavy = plan.codes[100];
    const std::map<std::string, std::uint64_t> row_rates{{"order", 5'000}, {"trade", 2'700}, {"cancel", 1'000}};
    std::atomic_size_t heavy_queries{};
    std::atomic_size_t queries{};
    const ds::Fetch fetch = detail::LiveFetch{[&](const ds::Query& q, const ds::Options& o, ds::Metrics& m) {
        ++queries;
        std::string rows;
        for (const auto& code : q.codes)
            rows += code + "\t9007199254740993\t-0\n" + code + "\t7\t0.10000000000000002\n";
        m = measured(q.codes.size(), row_rates.at(q.table.name));
        ds::ReadResult result;
        result.stocks = detail::parse_groups(q, *arrow::Buffer::FromString(std::move(rows)), o, m);
        // Mocks the capacity reported by text_fast while keeping the Arrow
        // data small enough to check every emitted row in the contract test.
        result.retained_capacity = 3 * m.bytes;
        if (q.table.name == "order" && std::binary_search(q.codes.begin(), q.codes.end(), heavy)) {
            result.retained_capacity += 145ULL << 20;
            ++heavy_queries;
        }
        return result;
    }, [] { return open; }};

    std::vector<std::string> identities;
    auto reference = plan;
    reference.adaptive = false;
    ds::Options roomy;
    roomy.page_bytes = 2ULL << 30;
    ds::stream(reference, fetch, [&](const ds::Stock& stock) {
        identities.push_back(ds::input_identities(stock).dump());
    }, roomy);

    heavy_queries = 0;
    queries = 0;
    std::size_t delivered = 0;
    const auto metrics = ds::stream(plan, fetch, [&](const ds::Stock& stock) {
        require(stock.code == plan.codes.at(delivered), "budget recovery duplicated or dropped a stock");
        require(ds::input_identities(stock).dump() == identities.at(delivered++),
            "budget recovery changed the input identity bytes");
        const auto& table = stock.tables.at("order").table;
        const auto qty = std::static_pointer_cast<arrow::Int64Array>(table->GetColumnByName("qty")->chunk(0));
        const auto price = std::static_pointer_cast<arrow::DoubleArray>(table->GetColumnByName("price")->chunk(0));
        require(qty->Value(0) == 9'007'199'254'740'993LL && qty->Value(1) == 7 &&
            std::bit_cast<std::uint64_t>(price->Value(0)) == 0x8000000000000000ULL &&
            std::bit_cast<std::uint64_t>(price->Value(1)) == 0x3fb999999999999bULL,
            "budget recovery changed Arrow integer or floating-point bytes");
    });
    require(heavy_queries > 1 && metrics.splits > 0 && metrics.queries == queries &&
            delivered == plan.codes.size() && metrics.retained_rows == 6 * delivered,
        "density spike did not exercise recovery or recovery counted discarded rows as retained");
    std::cout << "default retained budget recovered a density spike with " << metrics.queries
              << " SQL and bit-identical Arrow rows\n";
}

void irreducible_retained_budget() {
    auto plan = make_plan(2, 2);
    plan.tables.resize(1);
    plan.tables.front().columns = {"code", "qty"};
    ds::Options options;
    options.page_bytes = 1ULL << 20;
    std::uint64_t capacity = 768ULL << 10;
    std::atomic_size_t queries{};
    const ds::Fetch fetch = detail::LiveFetch{[&](const ds::Query& query, const ds::Options&, ds::Metrics& m) {
        ++queries;
        m = measured(query.codes.size(), 1);
        m.retained_rows = m.read_rows;
        ds::ReadResult result;
        // Each stock keeps an eight-byte slice of a much larger allocation,
        // as can happen when legacy TSV groups share backing buffers.
        const auto schema = ds::schema_for(query.table.columns);
        std::shared_ptr<arrow::Buffer> backing(detail::value(arrow::AllocateBuffer(capacity)));
        std::size_t offset = 0;
        for (const auto& code : query.codes) {
            const std::int64_t qty = 17;
            std::memcpy(backing->mutable_data() + offset, &qty, sizeof(qty));
            arrow::ArrayVector columns{
                detail::value(arrow::MakeArrayFromScalar(arrow::StringScalar(code), 1)),
                std::make_shared<arrow::Int64Array>(1, arrow::SliceBuffer(backing, offset, sizeof(qty)))};
            result.stocks.emplace(code, ds::StockTable{arrow::Table::Make(schema, std::move(columns)), {}});
            offset += sizeof(qty);
        }
        return result;
    }, [] { return open; }};
    const auto metrics = ds::stream(plan, fetch, [](const ds::Stock&) {}, options);
    require(metrics.queries == 1 && metrics.stocks == 2 && metrics.retained_rows == 2,
        "shared Arrow backing allocation was charged more than once");

    capacity = options.page_bytes + 64;
    queries = 0;
    try {
        ds::stream(plan, fetch, [](const ds::Stock&) { throw std::runtime_error("consumed rejected stock"); }, options);
        throw std::runtime_error("missing hard retained budget rejection");
    } catch (const std::runtime_error& error) {
        require(std::string_view(error.what()) == "one table's retained Arrow pages exceed its memory budget",
            "hard retained budget rejection was lost");
    }
    require(queries == 2, "hard retained budget did not narrow to a single stock");
}

void bisection() {
    auto plan = make_plan(8, 8);
    plan.tables.resize(1);
    ds::Options options;
    options.max_rows = 4;
    options.max_bytes = 300;
    options.inflight_bytes = detail::working_bytes(options.max_bytes);
    const ds::Fetch fetch = detail::LiveFetch{[](const ds::Query& q, const ds::Options& o, ds::Metrics& m) {
        m = measured(q.codes.size(), 1);
        if (m.read_rows > o.max_rows || m.bytes > o.max_bytes) {
            m.max_completed_query_bytes = m.max_completed_query_rows = 0;
            return ds::ReadResult{ds::ReadState::budget, {}, {}};
        }
        return ds::ReadResult{};
    }, [] { return open; }};
    ds::Codes delivered;
    const auto metrics = ds::stream(plan, fetch, [&](const ds::Stock& row) { delivered.push_back(row.code); }, options);
    require(delivered == plan.codes && metrics.splits == 1 && metrics.queries == 3 &&
        metrics.max_completed_query_rows == 4 && metrics.peak_query_workers == 1,
        "adaptive budget pressure lost stable bisection or exceeded memory capacity");
}

void concurrency() {
    detail::Concurrency control(0);
    control.capacity(2);
    const auto feed = [&](unsigned count, double first = .016, double stretch = 1.) {
        constexpr std::array sizes{4e6, 49e6, 11e6, 37e6, 7e6};
        for (unsigned i = 0; i < count; ++i) {
            const auto bytes = sizes[i % sizes.size()];
            const auto wall = .016 + bytes / 300e6;
            control.observe({0, bytes, first, stretch * wall - first}, control.epoch(), true);
        }
    };
    feed(2);
    control.probe(2);
    require(control.level() == 1, "controller promoted before measuring the single-flow baseline");
    feed(1);
    control.probe(1);
    require(control.level() == 1, "controller probed without queued work");
    control.probe(2);
    require(control.level() == 2, "nonuniform pages did not trigger a probe after three observations");
    feed(3);
    require(control.increases() == 1, "nonuniform pages did not validate a real throughput gain");
    // 首行延迟突升时，无需等吞吐窗口填满。
    control.observe({0, 20e6, .030, .010}, control.epoch(), false);
    require(control.level() == 1 && control.decreases() == 1, "P95 baseline did not reject a first-row spike");

    control.capacity(0);
    require(control.level() == 0, "trading window did not stop dispatch");
    control.capacity(2);
    control.probe(2);
    require(control.level() == 1, "thaw reused concurrency observations");
    feed(3);
    control.probe(2);
    require(control.level() == 2, "controller did not relearn after thaw");
    feed(3, .016, 2. / 1.06);
    require(control.level() == 1 && control.decreases() == 2 && control.increases() == 1,
        "controller did not reject a trial yielding only six percent more throughput");
    for (unsigned i = 0; i < 8; ++i) {
        control.probe(2);
        require(control.level() == 1, "failed probe retried before cooldown");
        feed(1);
    }
    control.probe(2);
    feed(3);
    require(control.level() == 2 && control.increases() == 2, "backoff blocked a later healthy probe");
    control.capacity(1);
    require(control.level() == 1 && control.decreases() == 3, "lowered memory/account capacity did not clamp dispatch");

    detail::Concurrency small_pages(0);
    small_pages.capacity(2);
    for (int i = 0; i < 3; ++i) small_pages.observe({0, 4096., .016, 0.}, small_pages.epoch(), true);
    small_pages.probe(2);
    for (int i = 0; i < 3; ++i) small_pages.observe({0, 4096., .016, 0.}, small_pages.epoch(), true);
    require(small_pages.increases() == 1, "single-read small pages did not contribute first-row throughput");
}

ds::Plan one_stock_queries(unsigned size, unsigned width) {
    auto plan = make_plan(size, width);
    plan.tables.resize(1);
    plan.tables.front().columns = {"code", "qty", "price"};
    plan.adaptive = false;
    plan.l1_page_budgets = {{"order", 2'000}};
    for (const auto& code : plan.codes) plan.l1_trade_counts[code] = 1;
    return plan;
}

void concurrent_dispatch() {
    const auto plan = one_stock_queries(192, 64);
    const auto exercise = [&](unsigned requested, unsigned quota, unsigned memory_slots, unsigned expected) {
        ds::Options options;
        options.query_workers = requested;
        options.inflight_bytes = memory_slots * detail::working_bytes(options.max_bytes);
        options.first_row_target_seconds = .020;
        std::atomic_uint active{}, peak{};
        const ds::Fetch fetch = detail::LiveFetch{[&](const ds::Query& q, const ds::Options&, ds::Metrics& m) {
            const auto running = ++active;
            auto high = peak.load();
            while (high < running && !peak.compare_exchange_weak(high, running)) {}
            require(running <= expected, "dispatcher exceeded its account or memory ceiling");
            std::this_thread::sleep_for(milliseconds(3));
            m = measured(q.codes.size(), 1'000 + 8'000 * (q.codes.front().back() - '0'));
            if (q.codes.front() >= plan.codes[128]) m.first_row_seconds = .035;
            --active;
            return ds::ReadResult{};
        }, [=] { return detail::OperatingWindow{quota, 120., 0.}; }};
        const auto metrics = ds::stream(plan, fetch, [](ds::Stock) {}, options);
        require(metrics.queries == plan.codes.size() && peak == expected && metrics.peak_query_workers == expected &&
                metrics.concurrency_increases == expected - 1 && metrics.concurrency_decreases >= expected - 1,
            "dispatcher failed to climb to the admitted width and yield to late latency");
        std::cout << "query workers " << requested << ", account " << quota << ", memory " << memory_slots
                  << ": peak " << peak << ", promotions " << metrics.concurrency_increases
                  << ", reductions " << metrics.concurrency_decreases << '\n';
    };
    exercise(4, 4, 16, 4);
    exercise(6, 4, 16, 4);
    exercise(6, 6, 16, 6);
    exercise(8, 6, 16, 6);
    exercise(8, 8, 16, 8);
    exercise(8, 8, 2, 2);
}

void cross_window_pipeline() {
    const auto plan = one_stock_queries(32, 16);
    const auto& tail = plan.codes[15];
    const auto& head = plan.codes[16];
    std::array<std::atomic_uint, 32> reads{};
    std::promise<void> next_started;
    auto next = next_started.get_future();
    std::atomic_bool tail_finished{};
    const auto fetch = [&](bool overlap) {
        return ds::Fetch(detail::LiveFetch{[&, overlap](const ds::Query& q, const ds::Options& o, ds::Metrics& m) {
            const auto& code = q.codes.front();
            ++reads.at(std::stoul(code) - std::stoul(plan.codes.front()));
            // 第一窗口的最后一条 SQL 等到下一窗口开始派发后才结束。
            if (overlap && code == tail) {
                require(next.wait_for(seconds(2)) == std::future_status::ready,
                    "the freed SQL slot waited for the previous window's long tail");
                tail_finished = true;
            } else if (overlap && code == head) {
                require(!tail_finished, "prefetch missed the long-tail overlap");
                next_started.set_value();
            }
            m = measured(q.codes.size(), 1'000 + 6'000 * (code.back() - '0'));
            auto payload = arrow::Buffer::FromString(code + "\t9007199254740993\t-0\n" +
                code + "\t7\t0.10000000000000002\n");
            ds::ReadResult result;
            result.stocks = detail::parse_groups(q, *payload, o, m);
            std::this_thread::sleep_for(milliseconds(2));
            return result;
        }, [] { return open; }});
    };
    std::vector<std::string> reference;
    ds::Options serial;
    serial.query_workers = 1;
    ds::stream(plan, fetch(false), [&](const ds::Stock& stock) {
        reference.push_back(ds::input_identities(stock).dump());
    }, serial);
    for (auto& count : reads) count = 0;
    std::size_t delivered = 0;
    const auto result = ds::stream(plan, fetch(true), [&](const ds::Stock& stock) {
        require(stock.code == plan.codes[delivered] && ds::input_identities(stock).dump() == reference[delivered],
            "cross-window prefetch changed output order or bits");
        ++delivered;
    });
    require(tail_finished && result.completed_pages == 2 && result.peak_query_workers == 2 &&
            delivered == plan.codes.size() && result.queries == plan.codes.size() &&
            std::all_of(reads.begin(), reads.end(), [](const auto& count) { return count == 1; }),
        "prefetch lost, duplicated or serialized a cross-window query");
    std::cout << "long-tail boundary: 2 live SQL slots, 32 ordered stocks and 32 reads, all input identities equal\n";
}

void cross_window_failure() {
    const auto plan = one_stock_queries(32, 16);
    std::promise<void> tail_started;
    auto tail = tail_started.get_future();
    std::atomic_uint queries{};
    std::atomic_bool cancelled{};
    const ds::Fetch fetch = detail::LiveFetch{[&](const ds::Query& q, const ds::Options& o, ds::Metrics& m) {
        ++queries;
        if (q.codes.front() == plan.codes[15]) {
            std::mutex mutex;
            std::condition_variable_any changed;
            std::unique_lock lock(mutex);
            tail_started.set_value();
            changed.wait_for(lock, o.stop, seconds(5), [] { return false; });
            cancelled = o.stop.stop_requested();
            throw std::runtime_error("cancelled current window");
        }
        if (q.codes.front() == plan.codes[16]) {
            require(tail.wait_for(seconds(2)) == std::future_status::ready, "previous tail never started");
            throw std::runtime_error("first error in lookahead");
        }
        m = measured(q.codes.size(), 5'000);
        std::this_thread::sleep_for(milliseconds(2));
        return ds::ReadResult{};
    }, [] { return open; }};
    const auto begin = steady_clock::now();
    try {
        ds::stream(plan, fetch, [](ds::Stock) {});
        throw std::runtime_error("missing prefetched error");
    } catch (const std::runtime_error& e) {
        require(std::string_view(e.what()) == "first error in lookahead", "lookahead lost the first fatal error");
    }
    require(cancelled && queries == 17 && steady_clock::now() - begin < seconds(2),
        "first error did not cancel the other window or stop subsequent SQL");
}

void cancellation() {
    auto plan = make_plan(1, 1);
    plan.adaptive = false;  // Give the first two queries simultaneous admission.
    std::promise<void> reading;
    const auto reader = reading.get_future();
    std::atomic_bool stopped{};
    std::atomic_uint queries{};
    const auto begin = steady_clock::now();
    try {
        ds::stream(plan, [&](const ds::Query& q, const ds::Options& o, ds::Metrics&) -> ds::ReadResult {
            ++queries;
            if (q.table.name == "order") {
                require(reader.wait_for(seconds(2)) == std::future_status::ready, "in-flight sibling never started");
                throw std::runtime_error("first fatal error");
            }
            require(q.table.name == "trade", "queued SQL dispatched after fatal error");
            std::mutex mutex;
            std::condition_variable_any changed;
            std::unique_lock lock(mutex);
            reading.set_value();
            changed.wait_for(lock, o.stop, seconds(4), [] { return false; });
            stopped = o.stop.stop_requested();
            throw std::runtime_error("sibling aborted");
        }, [](ds::Stock) { throw std::runtime_error("consumed incomplete stock"); });
        throw std::runtime_error("missing fatal failure");
    } catch (const std::runtime_error& e) {
        require(std::string_view(e.what()) == "first fatal error", "original fatal error was replaced");
    }
    require(stopped && queries == 2 && steady_clock::now() - begin < seconds(2),
        "first error did not interrupt its active peer before joining");
}

#ifdef __linux__
void socket_cancellation() {
    int pair[2];
    require(!::socketpair(AF_UNIX, SOCK_STREAM, 0, pair), "could not create offline socket pair");
    struct SocketPair {
        int* fd;
        ~SocketPair() { ::close(fd[0]); ::close(fd[1]); }
    } sockets{pair};
    std::stop_source stop;
    std::promise<void> blocked;
    auto waiting = blocked.get_future();
    auto active = std::async(std::launch::async, [&] {
        detail::Deadline deadline(steady_clock::now() + seconds(4), stop.get_token(),
            [&] { ::shutdown(pair[0], SHUT_RDWR); });
        blocked.set_value();
        char byte;
        const auto n = ::recv(pair[0], &byte, 1, 0);
        return n == 0 && !deadline.finish();
    });
    require(waiting.wait_for(seconds(2)) == std::future_status::ready, "offline cursor never blocked");
    stop.request_stop();
    require(active.wait_for(seconds(1)) == std::future_status::ready && active.get(),
        "Deadline failed to shut down the active socket on cancellation");
}
#endif
}

int main() {
    try {
        pagination();
        retained_budget_spike();
        irreducible_retained_budget();
        bisection();
        concurrency();
        concurrent_dispatch();
        cross_window_pipeline();
        cross_window_failure();
        cancellation();
#ifdef __linux__
        socket_cancellation();
#endif
        std::cout << "page budgets, throughput and latency control, trade reset and first-error cancellation passed\n";
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
