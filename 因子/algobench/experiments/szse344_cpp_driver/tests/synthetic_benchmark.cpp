#include "opening_replay.hpp"
#include "priority_pool.hpp"

#include <arrow/api.h>

#include <algorithm>
#include <array>
#include <bit>
#include <fstream>
#include <future>
#include <iomanip>
#include <iostream>
#include <optional>
#include <random>
#include <sys/resource.h>
#include <time.h>

namespace {
using namespace b2;
using namespace szse344;
constexpr auto ms = INT64_C(1000000), second = 1000 * ms, opening = (9 * 3600 + 30 * 60) * second;
constexpr int ordinary = 3, heavy = 4, mixed_day = 5, ordinary_day = 6, ordinary_campaign = 7;
constexpr auto day_base = INT64_C(1704153600000000000);

struct Fixture {
    std::vector<Event> events;
    std::int64_t time = opening - second, seq = 0;
    bool large;

    std::int64_t submit(bool buy, std::int64_t price, std::int64_t qty) {
        const auto id = 5'000'000'000LL + (++seq * 1'000'003 + (large ? heavy : ordinary) * 1021) % 1'000'000'007;
        events.push_back({Kind::order, seq, 7, time, qty, price, id, 0, 0, buy ? "B" : "S", "L"});
        return id;
    }
    void cancel(std::int64_t id, std::int64_t qty) {
        events.push_back({Kind::cancel, ++seq, 7, time, qty, 0, id, 0, 0, {}, {}});
    }
    void trade(std::int64_t buy, std::int64_t sell, std::int64_t price, std::int64_t qty) {
        events.push_back({Kind::trade, ++seq, 7, time, qty, price, 0, buy, sell, {}, {}});
    }

    void build() {
        struct Order {
            std::int64_t id, quantity;
        };
        submit(true, 99'500, 800);
        submit(false, 100'500, 800);
        const auto width = large ? std::array{1000, 1000} : std::array{64, 56};
        const auto waves = large ? 152 : 4;
        std::mt19937 random(615 + (large ? heavy : ordinary));
        for (int wave = 0; wave < waves; ++wave) {
            const auto begin = opening + (large ? 2 * second + wave * 1900 * ms : (10 + 6 * wave) * second);
            time = begin;
            std::array<std::vector<Order>, 2> old, replacements;
            for (std::size_t side = 0; side < width.size(); ++side) {
                for (int index = 0; index < width[side]; ++index) {
                    const auto quantity = large && index % 3 ? 600 + index % 19 : 100 + index % 19;
                    old[side].push_back({submit(side == 0, side == 0 ? 99'600 : 100'400, quantity), quantity});
                }
                std::shuffle(old[side].begin(), old[side].end(), random);
            }
            // 让重股盘口移动落在撤单及替代单的候选窗内，保留 10 ms 时间格。
            for (int step = 0; step < 36; ++step) {
                if (large) time = begin + (960 + (step / 12) * 10) * ms;
                else time += 10 * ms;
                const auto bid = submit(true, 99'700 + step % 3 * 100, 100 + step);
                const auto ask = submit(false, 100'300 - step % 3 * 100, 100 + step);
                cancel(bid, 100 + step);
                cancel(ask, 100 + step);
            }
            const auto replacement = [&](std::size_t side, int index) {
                const auto quantity = 91 + (index + wave) % 17;
                const auto price = side == 0 ? 99'600 + index % 3 * 100 : 100'400 - index % 3 * 100;
                replacements[side].push_back({submit(side == 0, price, quantity), quantity});
            };
            time = begin + second;
            for (std::size_t side = 0; side < width.size(); ++side) {
                for (int i = 0; i < width[side] / 2; ++i) replacement(side, i);
            }
            time += 10 * ms;
            for (std::size_t side = 0; side < width.size(); ++side) {
                for (const auto& order : old[side]) cancel(order.id, order.quantity);
            }
            time += 10 * ms;
            for (std::size_t side = 0; side < width.size(); ++side) {
                for (int i = width[side] / 2; i < width[side]; ++i) replacement(side, i);
            }
            time += 200 * ms;
            for (const auto& side : replacements) for (const auto& order : side) cancel(order.id, order.quantity);
            time = begin + (large ? 1400 * ms : 2 * second);
            for (int i = 0; i < 12; ++i) {
                const auto passive = submit(false, 100'300, 250);
                const auto aggressor = submit(true, 100'300, 120);
                trade(aggressor, passive, 100'300, 120);
                time += 10 * ms;
                cancel(passive, 130);
                const auto refill = submit(false, 100'300, 250);
                time += 10 * ms;
                const auto follow = submit(true, 100'300, 60);
                trade(follow, refill, 100'300, 60);
                time += 10 * ms;
                cancel(refill, 190);
            }
        }
    }
};

ds::Stock make_stock(std::string code, int shape, const ds::Plan& plan) {
    Fixture fixture{{}, opening - second, 0, shape == heavy};
    fixture.build();
    if (shape == heavy) {
        require(fixture.events.size() == 1'252'482, "unexpected heavy fixture row count");
        std::clog << "synthetic_rows=" << fixture.events.size() << '\n';
    }
    ds::Stock stock{plan.date, code, {}};
    for (const auto& table : plan.tables) {
        const auto kind = table.name == "order" ? Kind::order : table.name == "trade" ? Kind::trade : Kind::cancel;
        const auto schema = ds::schema_for(table.columns);
        auto fields = checked(arrow::RecordBatchBuilder::Make(schema, arrow::default_memory_pool()));
        const auto append = [&]<typename Builder, typename Value>(int& position, const Value& value) {
            checked(fields->GetFieldAs<Builder>(position++)->Append(value));
        };
        for (const auto& event : fixture.events) {
            if (event.kind != kind) continue;
            int i = 0;
            append.operator()<arrow::Int64Builder>(i, event.sequence);
            append.operator()<arrow::Int32Builder>(i, static_cast<std::int32_t>(event.channel));
            append.operator()<arrow::StringBuilder>(i, code);
            append.operator()<arrow::Int64Builder>(i, event.quantity);
            if (kind != Kind::cancel) append.operator()<arrow::DoubleBuilder>(i, event.price / 10000.0);
            append.operator()<arrow::TimestampBuilder>(i, event.timestamp + day_base);
            append.operator()<arrow::StringBuilder>(i, kind == Kind::order ? event.side.value() : std::string_view{});
            if (kind == Kind::trade) {
                append.operator()<arrow::Int64Builder>(i, event.bid);
                append.operator()<arrow::Int64Builder>(i, event.ask);
            } else append.operator()<arrow::Int64Builder>(i, event.id);
            if (kind == Kind::order) append.operator()<arrow::StringBuilder>(i, event.order_type.value());
        }
        auto batch = checked(fields->Flush());
        stock.tables.emplace(table.name, ds::StockTable{checked(arrow::Table::FromRecordBatches({std::move(batch)})), {}});
    }
    return stock;
}

double seconds(clockid_t clock) {
    timespec now{};
    if (clock_gettime(clock, &now) != 0) throw std::runtime_error("clock_gettime");
    return static_cast<double>(now.tv_sec) + 1e-9 * static_cast<double>(now.tv_nsec);
}

Json read(const fs::path& file) {
    std::ifstream input(file);
    if (!input) throw std::runtime_error("cannot read fixture");
    return Json::parse(input);
}

}  // namespace

int main(int argc, char** argv) try {
    using namespace b2;
    if (argc != 7) throw std::invalid_argument(
        "usage: szse344_synthetic_benchmark FIXTURES MANIFEST CORE OUTPUT_BITS WORKERS -1|3|4|5|6|7");
    const fs::path fixture = argv[1];
    const auto input = read(fixture / "input.json");
    const auto config = read(fixture / "options.json").at("stocks");
    const auto plan = ds::Plan::from_json(input.at("plan"));
    const FastDecoder decoder(read(argv[2]));
    const fs::path library = argv[3];
    const auto threads = std::stoi(argv[5]);
    const auto shape = std::stoi(argv[6]);
    require(threads >= 1 && threads <= 16
            && (shape == -1 || (shape >= ordinary && shape <= ordinary_campaign))
            && (shape != mixed_day || threads == 16),
        "invalid benchmark workload or worker count");
    const auto wall_start = seconds(CLOCK_MONOTONIC);
    FastProbe probe(library, pub::hash_file(library).sha256, {}, 1, 8 * gib);
    std::ofstream output(argv[4], std::ios::binary);
    if (!output) throw std::runtime_error("cannot open output");
    double wall = 0., cpu = 0.;
    std::size_t stocks = 0;
    const auto score = [&](ds::Stock stock, int profile, ComputeSlots* slots, std::uint64_t bounded_bbo = 0) {
        const bool large = profile == heavy;
        const auto pages = ds::opening_envelope(stock, ds::EnvelopeFormat::szpages3);
        auto options = config.at(stock.code).get<std::vector<std::string>>();
        if (profile >= 0) {
            options[0] = "50000000";
            options[3] = large ? "0.2" : "0.4";
            options[4] = "3.0";
            options[26] = std::to_string(large ? (shape == mixed_day ? response_graph_limit : 8 * gib) : 4 * gib);
            options[34] = std::to_string(large ? (shape == mixed_day ? f40_graph_limit : 2 * gib) : 128 * mib);
            if (large) {
                // 冻结签名开头两个 float64 参数设为 0.3 秒和 4000 条事件。
                for (int index = 5; index <= 9; ++index) {
                    options[index].replace(0, 32, "333333333333d33f000000000040af40");
                }
                options[39] = "0.002";
                options[25] = "400000000";
            }
        }
        if (bounded_bbo) options.push_back(std::to_string(bounded_bbo));
        return probe.score(pages, options, 8 * gib, decoder, bounded_bbo != 0, slots, bounded_bbo != 0);
    };
    const auto emit = [&](const auto& row) {
        require(row.size() == 344, "unexpected factor count");
        for (const auto value : row) {
            const auto bits = std::bit_cast<std::uint64_t>(value);
            output.write(reinterpret_cast<const char*>(&bits), sizeof(bits));
        }
        ++stocks;
    };
    const auto verify = [&](ds::Stock stock) {
        const auto borrowed = threads - 1;
        ComputeSlots slots(borrowed);
        const auto start = seconds(CLOCK_MONOTONIC);
        const auto start_cpu = seconds(CLOCK_PROCESS_CPUTIME_ID);
        const auto row = score(std::move(stock), shape, &slots);
        cpu += seconds(CLOCK_PROCESS_CPUTIME_ID) - start_cpu;
        wall += seconds(CLOCK_MONOTONIC) - start;
        for (int i = 0; i < borrowed; ++i) {
            require(slots.try_acquire_for(std::chrono::milliseconds(100)), "lost native permit");
        }
        require(!slots.try_acquire(), "unexpected additional native permit");
        emit(row);
    };
    constexpr std::array codes{"000001", "000003", "300001"};
    if (shape >= mixed_day) {
        const bool mixed = shape == mixed_day;
        const auto days = shape == ordinary_campaign ? 5U : 1U;
        const auto per_day = days == 5 ? 2'884U : 2'848U;
        std::vector<FactorRow> rows(days * per_day);
        double heavy_wall = 0.0, heavy_finished = 0.0;
        std::vector<double> ordinary_finished(mixed ? per_day - 1 : 0);
        PrioritySlotPool pool(threads, 85 * gib - 256 * mib, 2);
        std::optional<ds::Stock> big;
        if (mixed) big.emplace(make_stock(codes.front(), heavy, plan));
        const auto start_cpu = seconds(CLOCK_PROCESS_CPUTIME_ID);
        const auto start = seconds(CLOCK_MONOTONIC);
        std::promise<std::uint64_t> overlap_budget;
        std::uint64_t bounded_bbo = 0;
        std::jthread publisher([&] {
            try {
                while (auto publication = pool.next_publication()) pool.published(publication->reservation);
            } catch (...) {
                pool.fail(std::current_exception());
            }
        });
        try {
            for (unsigned day = 0; day < days; ++day) {
                const auto fetch_slots = std::min(4, threads - 1);
                pool.begin(day, 160 * mib, 80 * gib, [] {});
                pool.acquire_extraction(fetch_slots, 2 * gib, day);
                const unsigned first = mixed ? 1 : 0;
                if (mixed) {
                    // Match the W14 priority-first reservation, including its explicit graph floors.
                    constexpr auto base = response_graph_limit + 2 * gib;
                    const auto workspace = stock_overlap_workspace(1'252'482 * default_stock_bytes_per_row, 0,
                        response_graph_limit);
                    const auto f40 = f40_graph_limit + workspace;
                    const auto minimum = std::max(response_graph_limit + workspace, f40 + response_graph_limit / 2);
                    pool.submit(day, PrioritySlotPool::StockClass::heavy, base, {},
                        [&, stock = std::move(*big), f40, minimum](const auto& input_ready) mutable {
                            const auto began = seconds(CLOCK_MONOTONIC);
                            input_ready();
                            const auto lease = pool.try_stock_overlap(0, minimum - base, 80 * gib - base);
                            const auto limit = lease ? std::min(response_graph_limit, base + lease.extra_bytes() - f40) : 0;
                            overlap_budget.set_value(limit);
                            rows[0] = score(std::move(stock), heavy, &pool.idle_slots(), limit);
                            heavy_finished = seconds(CLOCK_MONOTONIC);
                            heavy_wall = heavy_finished - began;
                        }, 1, 0, true);
                    auto ready = overlap_budget.get_future();
                    require(ready.wait_for(std::chrono::seconds(10)) == std::future_status::ready,
                        "priority stock did not request overlap");
                    bounded_bbo = ready.get();
                }
                for (auto stock = first; stock < per_day; ++stock) {
                    const auto i = day * per_day + stock;
                    pool.submit(day, PrioritySlotPool::StockClass::normal, mixed && stock == first ? 2 * gib : 160 * mib, {},
                        [&, i, stock](const auto&) {
                            rows[i] = score(make_stock(codes[stock % codes.size()], ordinary, plan), ordinary, nullptr);
                            if (mixed) ordinary_finished[stock - 1] = seconds(CLOCK_MONOTONIC);
                        });
                }
                pool.release_extraction(fetch_slots, 2 * gib);
                pool.seal(day);
            }
        } catch (...) {
            pool.fail(std::current_exception());
        }
        pool.close();
        publisher.join();
        pool.check();
        wall = seconds(CLOCK_MONOTONIC) - start;
        cpu = seconds(CLOCK_PROCESS_CPUTIME_ID) - start_cpu;
        const auto metrics = pool.metrics();
        for (const auto& row : rows) emit(row);
        if (mixed) {
            const auto last_ordinary = *std::max_element(ordinary_finished.begin(), ordinary_finished.end());
            const auto before_heavy = std::count_if(ordinary_finished.begin(), ordinary_finished.end(),
                [&](double finished) { return finished < heavy_finished; });
            std::cout << "heavy_wall=" << heavy_wall << " bounded_bbo_bytes=" << bounded_bbo
                << " ordinary_before_heavy=" << before_heavy
                << " ordinary_tail=" << std::max(0.0, last_ordinary - heavy_finished)
                << " heavy_only_tail=" << std::max(0.0, heavy_finished - last_ordinary) << '\n';
        }
        std::cout << metrics.dump() << '\n';
    } else if (shape < 0) {
        const auto fetch = ds::replay_source({{"order", fixture / "order.tsv"}, {"trade", fixture / "trade.tsv"},
                                             {"cancel", fixture / "cancel.tsv"}});
        ds::stream(plan, fetch, verify);
    } else if (shape == ordinary) {
        for (int i = 0; i < 8; ++i) {
            for (const auto* code : codes) verify(make_stock(code, shape, plan));
        }
    } else {
        verify(make_stock("000001", shape, plan));
    }
    struct rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("getrusage");
    std::cout << std::setprecision(9) << "wall=" << wall << " cpu=" << cpu << " rss_KiB=" << usage.ru_maxrss
        << " total_wall=" << seconds(CLOCK_MONOTONIC) - wall_start << " stocks=" << stocks << " columns=344\n";
    if (!output || !stocks) throw std::logic_error("missing output");
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
