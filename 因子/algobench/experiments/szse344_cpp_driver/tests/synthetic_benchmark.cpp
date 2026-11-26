#include "opening_replay.hpp"
#include "priority_pool.hpp"

#include <arrow/api.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <bit>
#include <fstream>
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
constexpr int ordinary = 3, heavy = 4, mixed_day = 5, ordinary_day = 6;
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
        "usage: szse344_synthetic_benchmark FIXTURES MANIFEST CORE OUTPUT_BITS WORKERS -1|3|4|5|6");
    const fs::path fixture = argv[1];
    const auto input = read(fixture / "input.json");
    const auto config = read(fixture / "options.json").at("stocks");
    const auto plan = ds::Plan::from_json(input.at("plan"));
    const FastDecoder decoder(read(argv[2]));
    const fs::path library = argv[3];
    const auto threads = std::stoi(argv[5]);
    const auto shape = std::stoi(argv[6]);
    require(threads >= 1 && threads <= 16
            && (shape == -1 || shape == ordinary || shape == heavy || shape == mixed_day || shape == ordinary_day),
        "invalid benchmark workload or worker count");
    const auto wall_start = seconds(CLOCK_MONOTONIC);
    FastProbe probe(library, pub::hash_file(library).sha256, {}, 1, 8 * gib);
    std::ofstream output(argv[4], std::ios::binary);
    if (!output) throw std::runtime_error("cannot open output");
    double wall = 0., cpu = 0.;
    std::size_t stocks = 0;
    const auto score = [&](ds::Stock stock, int profile, ComputeSlots* slots) {
        const bool large = profile == heavy;
        const auto pages = ds::opening_envelope(stock, ds::EnvelopeFormat::szpages3);
        auto options = config.at(stock.code).get<std::vector<std::string>>();
        if (profile >= 0) {
            options[0] = "50000000";
            options[3] = large ? "0.2" : "0.4";
            options[4] = "3.0";
            options[26] = std::to_string(large ? 8 * gib : 4 * gib);
            options[34] = std::to_string(large ? 2 * gib : 128 * mib);
            if (large) {
                // 冻结签名开头两个 float64 参数设为 0.3 秒和 4000 条事件。
                for (int index = 5; index <= 9; ++index) {
                    options[index].replace(0, 32, "333333333333d33f000000000040af40");
                }
                options[39] = "0.002";
                options[25] = "400000000";
            }
        }
        return probe.score(pages, options, 8 * gib, decoder, false, slots, false);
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
    if (shape == mixed_day || shape == ordinary_day) {
        constexpr std::size_t stock_count = 2'848;
        std::vector<std::array<double, 344>> rows(stock_count);
        double heavy_wall = 0.0, heavy_finished = 0.0;
        std::atomic<double> last_ordinary_finished{0.0};
        PrioritySlotPool pool(threads, 85 * gib, 1);
        // 两种整池负载共用调度和计时边界。混排仅将第一只普通股换为重股。
        std::optional<ds::Stock> big;
        if (shape == mixed_day) big.emplace(make_stock(codes.front(), heavy, plan));
        const auto start_cpu = seconds(CLOCK_PROCESS_CPUTIME_ID);
        const auto start = seconds(CLOCK_MONOTONIC);
        pool.begin(0, 160 * mib, 80 * gib, [] {});
        if (big) pool.submit(0, PrioritySlotPool::StockClass::heavy, 55 * gib, {},
            [&, stock = std::move(*big)](const auto&) mutable {
                const auto began = seconds(CLOCK_MONOTONIC);
                rows[0] = score(std::move(stock), heavy, &pool.idle_slots());
                heavy_finished = seconds(CLOCK_MONOTONIC);
                heavy_wall = heavy_finished - began;
            }, 1, 0, true);
        const std::size_t first_ordinary = big ? 1 : 0;
        for (auto i = first_ordinary; i < rows.size(); ++i) {
            pool.submit(0, PrioritySlotPool::StockClass::normal, 160 * mib, {},
                [&, i](const auto&) {
                    rows[i] = score(make_stock(codes[(i - first_ordinary) % codes.size()], ordinary, plan), ordinary, nullptr);
                    const auto finished = seconds(CLOCK_MONOTONIC);
                    auto previous = last_ordinary_finished.load(std::memory_order_relaxed);
                    while (previous < finished && !last_ordinary_finished.compare_exchange_weak(
                            previous, finished, std::memory_order_relaxed)) {}
                });
        }
        pool.seal(0);
        pool.close();
        while (auto publication = pool.next_publication()) pool.published(publication->reservation);
        wall = seconds(CLOCK_MONOTONIC) - start;
        cpu = seconds(CLOCK_PROCESS_CPUTIME_ID) - start_cpu;
        const auto metrics = pool.metrics();
        require(metrics.at("memory_backpressure_waits") == 0
                && metrics.at("scoring_memory_with_idle_permit_waits") == 0, "mixed day encountered backpressure");
        for (const auto& row : rows) emit(row);
        const auto ordinary_finished = last_ordinary_finished.load(std::memory_order_relaxed);
        if (big) {
            std::cout << "heavy_wall=" << heavy_wall
                << " ordinary_tail=" << std::max(0.0, ordinary_finished - heavy_finished)
                << " heavy_only_tail=" << std::max(0.0, heavy_finished - ordinary_finished) << '\n';
        }
        std::cout << "memory_waits=0 idle_permit_memory_waits=0\n";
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
