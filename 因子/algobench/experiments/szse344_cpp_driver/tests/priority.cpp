#include "priority_pool.hpp"
#include "internal.hpp"

#include <atomic>
#include <future>
#include <iostream>
#include <latch>

namespace {
using namespace b2;
using Pool = PrioritySlotPool;
using namespace std::chrono_literals;

void priority() {
    std::promise<void> heavy_started, light_started, other_started, release_heavy, release_light, release_other;
    const auto unblock_heavy = release_heavy.get_future();
    const auto unblock_light = release_light.get_future();
    const auto unblock_other = release_other.get_future();
    std::atomic<unsigned> order{};
    unsigned priority_position = 9, waiting_light_position = 9;
    Pool pool(3, 120, 2);
    pool.begin(0, 10, 60, [] {});
    pool.submit(0, Pool::StockClass::heavy, 10, {}, [&](const Pool::Work&) {
        heavy_started.set_value();
        unblock_heavy.wait();
    });
    heavy_started.get_future().wait();
    pool.begin(1, 10, 60, [] {});
    pool.submit(1, Pool::StockClass::light, 10, {}, [&](const Pool::Work&) {
        light_started.set_value();
        unblock_light.wait();
    });
    light_started.get_future().wait();
    pool.submit(1, Pool::StockClass::light, 10, {}, [&](const Pool::Work&) {
        other_started.set_value();
        unblock_other.wait();
    });
    other_started.get_future().wait();
    pool.submit(1, Pool::StockClass::light, 10, {}, [&](const Pool::Work&) { waiting_light_position = order++; });
    pool.submit(0, Pool::StockClass::heavy, 10, {}, [&](const Pool::Work&) { priority_position = order++; }, 2);
    pool.seal(0);
    pool.seal(1);
    pool.close();
    release_light.set_value();
    release_other.set_value();
    while (order.load() == 0) std::this_thread::yield();
    release_heavy.set_value();
    while (auto next = pool.next_publication()) pool.published(next->reservation);
    const auto metrics = pool.metrics();
    require(priority_position == 0 && waiting_light_position == 1 && metrics.at("priority_0_overtakes") == 1 &&
        metrics.at("priority_0_reclaims") == 2 && metrics.at("next_day_starts_during_oldest_heavy") >= 2,
        "next-day light work took a slot ahead of oldest-date priority work");
    std::cout << metrics.dump() << '\n';
}

void memory() {
    std::promise<void> release_job, started, next_started;
    const auto unblock_job = release_job.get_future();
    Pool pool(2, 100, 2);
    pool.begin(0, 10, 90, [] {});
    // Two stocks share a single 10-byte Arrow allocation, as two A1 slices can.
    const auto buffer = arrow::Buffer::FromString("0123456789");
    pool.submit(0, Pool::StockClass::heavy, 60, {buffer}, [&](const Pool::Work&) {
        started.set_value();
        unblock_job.wait();
    });
    started.get_future().wait();
    auto next = next_started.get_future();
    pool.submit(0, Pool::StockClass::normal, 30, {buffer}, [&](const Pool::Work&) { next_started.set_value(); });
    const bool blocked = next.wait_for(20ms) == std::future_status::timeout;
    release_job.set_value();
    next.get();
    pool.seal(0);
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    const auto metrics = pool.metrics();
    require(blocked && metrics.at("memory_backpressure_waits") == 1 && metrics.at("peak_reserved_bytes") == 80
            && metrics.at("scoring_shared_memory_waits") == 1
            && metrics.at("scoring_memory_with_idle_permit_waits") == 1
            && metrics.at("scoring_memory_with_busy_permit_waits") == 0,
        "shared memory budget failed to hold admission");
    std::cout << metrics.dump() << '\n';
}

void full_slots() {
    Pool pool(16, 64, 2);
    pool.begin(0, 1, 32, [] {});
    pool.acquire_extraction(4, 1, 0);
    std::latch scored(12), release(1);
    for (int i = 0; i < 12; ++i)
        pool.submit(0, Pool::StockClass::normal, 1, {}, [&](const Pool::Work&) {
            scored.count_down();
            release.wait();
        });
    scored.wait();
    const auto metrics = pool.metrics();
    release.count_down();
    pool.release_extraction(4, 1);
    pool.seal(0);
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    require(metrics.at("peak_active_slots") == 16 && metrics.at("peak_scoring_slots") == 12,
        "ready stocks did not fill the slots remaining after A1 reservation");
    std::cout << "reserved 4 A1 slots and ran 12 ready stock scores concurrently\n";
}

void native_slot_handback() {
    Pool pool(4, 64, 2);
    pool.begin(0, 1, 32, [] {});
    pool.acquire_extraction(1, 1, 0);
    std::promise<bool> borrowed;
    std::promise<void> release_native, release_heavy, light_started;
    auto native_done = release_native.get_future();
    auto heavy_done = release_heavy.get_future();
    pool.submit(0, Pool::StockClass::heavy, 1, {}, [&](const Pool::Work&) {
        const auto acquired = pool.idle_slots().try_acquire_for(50ms);
        borrowed.set_value(acquired);
        native_done.wait();
        if (acquired) pool.idle_slots().release();
        heavy_done.wait();
    }, 2);
    const auto acquired = borrowed.get_future().get();
    auto light = light_started.get_future();
    pool.submit(0, Pool::StockClass::light, 1, {}, [&](const Pool::Work&) { light_started.set_value(); });
    const auto kept_cap = light.wait_for(30ms) == std::future_status::timeout;
    release_native.set_value();
    const auto handed_back = light.wait_for(250ms) == std::future_status::ready;
    release_heavy.set_value();
    pool.release_extraction(1, 1);
    pool.seal(0);
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    require(acquired && kept_cap && handed_back, "native helper bypassed or failed to return the shared slot");
    std::cout << "A1 and two stock reservations left one shared native permit; queued scoring resumed on handback\n";
}

void release_input_before_scoring() {
    Pool pool(3, 100, 2);
    std::latch preparing(1), finish_input(1), finish_heavy(1);
    pool.begin(0, 10, 90, [] {});
    pool.submit(0, Pool::StockClass::heavy, 55, {arrow::Buffer::FromString("0123456789")},
        [&](const Pool::Work& input_ready) {
            preparing.count_down();
            finish_input.wait();
            input_ready();
            finish_heavy.wait();
        }, 1, 75);
    pool.seal(0);
    preparing.wait();
    auto next = std::async(std::launch::async, [&] { pool.begin(1, 10, 90, [] {}); });
    const bool blocked = next.wait_for(20ms) == std::future_status::timeout;
    finish_input.count_down();
    const bool admitted = next.wait_for(1s) == std::future_status::ready;
    finish_heavy.count_down();
    next.get();
    pool.seal(1);
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    require(blocked && admitted && pool.metrics().at("peak_reserved_bytes") == 95,
        "Arrow and reread reservations outlived input preparation or bypassed the memory budget");
    std::cout << "next date admitted after input release while the heavy graph stayed reserved\n";
}

void protect_native_borrowing() {
    Pool pool(5, 100, 2);
    std::latch heavy_started(1), begin_borrowing(1), give_back(1);
    std::promise<unsigned> acquired;
    std::promise<void> younger_started;
    auto younger = younger_started.get_future();
    pool.begin(0, 10, 80, [] {});
    pool.submit(0, Pool::StockClass::heavy, 60, {}, [&](const Pool::Work&) {
        heavy_started.count_down();
        begin_borrowing.wait();
        unsigned slots = 0;
        while (slots < 2 && pool.idle_slots().try_acquire_for(100ms)) ++slots;
        acquired.set_value(slots);
        give_back.wait();
        if (slots) pool.idle_slots().release(slots);
    }, 2, 0, true);
    pool.seal(0);
    heavy_started.wait();
    pool.begin(1, 10, 80, [] {});
    pool.acquire_extraction(1, 5, 1);
    pool.submit(1, Pool::StockClass::normal, 5, {}, [&](const Pool::Work&) { younger_started.set_value(); });
    const bool started_before_borrowing = younger.wait_for(1s) == std::future_status::ready;
    begin_borrowing.count_down();
    const auto borrowed = acquired.get_future().get();
    give_back.count_down();
    const bool resumed = younger.wait_for(1s) == std::future_status::ready;
    pool.release_extraction(1, 5);
    pool.seal(1);
    pool.close();
    while (auto next = pool.next_publication()) pool.published(next->reservation);
    require(started_before_borrowing && borrowed == 2 && resumed
            && pool.metrics().at("next_day_extraction_overlap_seconds") > 0,
        "next-day scoring or extraction stalled during the heavy stock's low-core phase");
}

void shared_reread_memory() {
    const auto replay = [](bool shared) {
        constexpr auto mib = 1ULL << 20;
        constexpr auto gib = 1ULL << 30;
        constexpr auto budget = 85 * gib;
        constexpr auto reread = 256 * mib;
        Pool pool(12, budget - (shared ? reread : 0), 2);
        std::latch heavy_started(1), finish_heavy(1), finish_normal(1);
        std::atomic_uint active{};
        pool.begin(0, 2 * gib, 83 * gib, [] {});
        pool.acquire_extraction(2, 4 * gib, 0);
        pool.submit(0, Pool::StockClass::heavy, 76 * gib, {}, [&](const Pool::Work&) {
            heavy_started.count_down();
            finish_heavy.wait();
        }, 2);
        heavy_started.wait();
        for (int i = 0; i < 8; ++i)
            pool.submit(0, Pool::StockClass::normal, 160 * mib, {}, [&](const Pool::Work&) {
                ++active;
                finish_normal.wait();
            }, 1, 160 * mib + (shared ? 0 : reread));
        const auto deadline = std::chrono::steady_clock::now() + 1s;
        while (active < 8 && pool.metrics().at("memory_backpressure_waits") == 0 &&
                std::chrono::steady_clock::now() < deadline)
            std::this_thread::yield();
        const auto before_release = active.load();
        finish_normal.count_down();
        finish_heavy.count_down();
        pool.release_extraction(2, 4 * gib);
        pool.seal(0);
        pool.close();
        while (auto next = pool.next_publication()) pool.published(next->reservation);
        const auto metrics = pool.metrics();
        require(metrics.at("peak_reserved_bytes").get<std::uint64_t>() + (shared ? reread : 0) <= budget,
            "reread workspace exceeded the campaign cap");
        return std::pair(before_release, metrics.at("memory_backpressure_waits").get<unsigned>());
    };
    const auto [old_slots, old_waits] = replay(false);
    const auto [new_slots, new_waits] = replay(true);
    require(old_slots < 8 && old_waits > 0 && new_slots == 8 && new_waits == 0,
        "shared reread workspace did not remove unnecessary admission waits");
    std::cout << "76 GiB graph: normal concurrency " << old_slots << " -> " << new_slots
        << "; memory waits " << old_waits << " -> " << new_waits << '\n';

    const auto rows = 1'252'879ULL;
    const auto row_bytes = rows * 20'000;
    const auto serial = 50 * gib;
    const auto fused = fused_stock_overlap_bytes(serial, row_bytes, response_graph_limit, f40_graph_limit);
    const auto legacy = std::max(fused, response_graph_limit + f40_graph_limit + 4 * gib);
    const auto peak_with = [](std::uint64_t heavy) {
        constexpr auto cap = 85 * gib;
        constexpr auto extraction = 5 * gib + 512 * mib;
        constexpr auto normal = 320 * mib;
        Pool pool(16, cap, 1);
        pool.begin(0, 64 * mib, cap, [] {});
        pool.acquire_extraction(2, extraction, 0);
        std::promise<void> running, finish_heavy, finish_normal;
        auto pending_heavy = finish_heavy.get_future();
        auto pending_normal = finish_normal.get_future().share();
        std::atomic<unsigned> active{};
        pool.submit(0, Pool::StockClass::heavy, heavy, {}, [&](const Pool::Work&) {
            running.set_value();
            pending_heavy.wait();
        }, 2);
        running.get_future().wait();
        for (unsigned i = 0; i < 12; ++i) {
            pool.submit(0, Pool::StockClass::normal, normal, {}, [&](const Pool::Work&) {
                ++active;
                pending_normal.wait();
            });
        }
        const auto deadline = std::chrono::steady_clock::now() + 1s;
        while (active < 12 && pool.metrics().at("memory_backpressure_waits") == 0 &&
                std::chrono::steady_clock::now() < deadline) std::this_thread::yield();
        const auto together = active.load();
        const auto live = pool.metrics();
        finish_heavy.set_value();
        finish_normal.set_value();
        pool.release_extraction(2, extraction);
        pool.seal(0);
        pool.close();
        while (auto publication = pool.next_publication()) pool.published(publication->reservation);
        const auto done = pool.metrics();
        require(done.at("peak_reserved_bytes").get<std::uint64_t>() <= cap, "high-row ledger exceeded the cap");
        return std::tuple(together, live.at("memory_backpressure_waits").get<unsigned>(),
            live.at("peak_reserved_bytes").get<std::uint64_t>());
    };
    const auto [legacy_active, legacy_waits, legacy_peak] = peak_with(legacy);
    const auto [fused_active, fused_waits, fused_peak] = peak_with(fused);
    require(legacy_active < 12 && legacy_waits > 0 && fused_active == 12 && fused_waits == 0,
        "sequential native graph lifetimes should admit twelve ordinary stocks beside the heavy stock");
    std::cout << rows << " row-equivalent reservation: old/new bytes " << legacy << '/' << fused
        << ", pool peak " << legacy_peak << '/' << fused_peak << ", waits " << legacy_waits << '/' << fused_waits << '\n';
}

void extreme_day_reservation() {
    constexpr auto cap = 85 * gib;
    constexpr auto day_cap = 80 * gib;
    constexpr auto extraction = 2 * gib;
    constexpr std::uint64_t heavy_rows = 1'252'879;
    constexpr std::uint64_t row_bytes = heavy_rows * default_stock_bytes_per_row;
    constexpr auto graph = row_bytes * 3 / 4;
    constexpr unsigned medium_stocks = 8, ordinary_stocks = 2'848 - medium_stocks - 1;
    constexpr auto medium_bytes = 254'000ULL * default_stock_bytes_per_row;
    constexpr auto ordinary_bytes = 5'900ULL * default_stock_bytes_per_row;

    const auto replay = [&](std::uint64_t heavy_bytes) {
        Pool pool(16, cap, 1);
        pool.begin(0, 160 * mib, day_cap, [] {});
        pool.acquire_extraction(4, extraction, 0);
        std::latch heavy_started(1), finish_heavy(1), finish_medium(1), ordinary_done(ordinary_stocks);
        std::atomic<unsigned> medium_started{};
        pool.submit(0, Pool::StockClass::heavy, heavy_bytes, {}, [&](const Pool::Work&) {
            heavy_started.count_down();
            finish_heavy.wait();
        }, 2);
        heavy_started.wait();
        for (unsigned i = 0; i < medium_stocks; ++i) {
            pool.submit(0, Pool::StockClass::normal, medium_bytes, {}, [&](const Pool::Work&) {
                ++medium_started;
                finish_medium.wait();
            });
        }
        for (unsigned i = 0; i < ordinary_stocks; ++i) {
            pool.submit(0, Pool::StockClass::light, ordinary_bytes, {}, [&](const Pool::Work&) {
                ordinary_done.count_down();
            });
        }
        const auto deadline = std::chrono::steady_clock::now() + 2s;
        while (medium_started < medium_stocks && pool.metrics().at("scoring_day_memory_waits") == 0 &&
                std::chrono::steady_clock::now() < deadline) std::this_thread::yield();
        const auto started = medium_started.load();
        finish_medium.count_down();
        ordinary_done.wait();
        finish_heavy.count_down();
        pool.release_extraction(4, extraction);
        pool.seal(0);
        pool.close();
        while (auto publication = pool.next_publication()) pool.published(publication->reservation);
        return std::pair(started, pool.metrics());
    };

    const auto [old_started, old_metrics] = replay(fused_stock_overlap_bytes(row_bytes, row_bytes, graph, graph));
    const auto [started, metrics] = replay(fused_stock_overlap_bytes(row_bytes, row_bytes, graph, graph, true));
    const auto waits = [](const Json& value) {
        return value.at("scoring_memory_with_idle_permit_waits").get<unsigned>();
    };
    std::cout << "extreme day peak bytes " << old_metrics.at("peak_reserved_bytes") << " -> "
        << metrics.at("peak_reserved_bytes") << "; idle-permit waits " << waits(old_metrics) << " -> "
        << waits(metrics) << '\n';
    require(old_started < medium_stocks && waits(old_metrics) > 0 && old_metrics.at("scoring_shared_memory_waits") == 0,
        "extreme-day fixture did not reproduce single-day memory backpressure with idle slots");
    require(started == medium_stocks && metrics.at("memory_backpressure_waits") == 0
        && metrics.at("peak_reserved_bytes").get<std::uint64_t>() <= cap,
        "extreme-day reservation blocked scoring despite available slots");
}

void same_day_borrowing() {
    constexpr unsigned slots = 16, ordinary = 19, first_batch_count = 4;
    Pool pool(slots, 85 * gib, 1);
    std::latch heavy_started(1), begin_borrowing(1), helpers_acquired(1), release_heavy(1);
    std::atomic<unsigned> started{}, finished{};
    std::promise<void> first_batch, ordinary_done;
    auto first_ready = first_batch.get_future();
    auto all_done = ordinary_done.get_future();
    unsigned helpers = 0;
    pool.begin(0, 160 * mib, 80 * gib, [] {});
    pool.acquire_extraction(4, 2 * gib, 0);
    pool.submit(0, Pool::StockClass::heavy, 55 * gib, {}, [&](const Pool::Work&) {
        heavy_started.count_down();
        begin_borrowing.wait();
        while (helpers < slots - 1 && pool.idle_slots().try_acquire_for(10ms)) ++helpers;
        helpers_acquired.count_down();
        release_heavy.wait();
        if (helpers) pool.idle_slots().release(helpers);
    }, 1, 0, true);
    heavy_started.wait();
    for (unsigned i = 0; i < ordinary; ++i) {
        pool.submit(0, i % 2 ? Pool::StockClass::normal : Pool::StockClass::light, gib, {},
            [&](const Pool::Work&) {
                if (++started == first_batch_count) first_batch.set_value();
                helpers_acquired.wait();
                if (++finished == ordinary) ordinary_done.set_value();
            });
    }
    const bool filled_while_serial = first_ready.wait_for(1s) == std::future_status::ready;
    pool.release_extraction(4, 2 * gib);
    pool.seal(0);
    pool.close();
    begin_borrowing.count_down();
    const bool drained_before_heavy = all_done.wait_for(1s) == std::future_status::ready;
    release_heavy.count_down();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    require(filled_while_serial && helpers == slots - first_batch_count - 1 && drained_before_heavy,
        "ordinary stocks failed to overlap heavy scoring while leaving enough borrowable permits");
    const auto metrics = pool.metrics();
    require(metrics.at("memory_backpressure_waits") == 0
            && metrics.at("scoring_memory_with_idle_permit_waits") == 0,
        "overlapping heavy and ordinary stocks must preserve zero memory backpressure");
}

void bounded_overlap_leaves_room_for_streaming_scores() {
    constexpr unsigned slots = 16, ordinary = 2'847;
    Pool pool(slots, 85 * gib, 2);
    std::promise<void> overlap_ready, ordinary_done;
    std::latch finish_heavy(1);
    std::atomic<unsigned> scored{};
    pool.begin(0, 160 * mib, 80 * gib, [] {});
    pool.acquire_extraction(4, 2 * gib, 0);
    pool.submit(0, Pool::StockClass::heavy, 50 * gib, {}, [&](const Pool::Work& input_ready) {
        input_ready();
        const auto overlap = pool.try_stock_overlap(0, 8 * gib, 30 * gib);
        overlap_ready.set_value();
        finish_heavy.wait();
        require(static_cast<bool>(overlap), "heavy lost bounded overlap");
    }, 1, 0, true);
    overlap_ready.get_future().wait();
    pool.release_extraction(4, 2 * gib);
    unsigned helpers = 0;
    while (helpers < slots && pool.idle_slots().try_acquire_for(10ms)) ++helpers;
    // Simulate the native helpers holding every exposed permit while the
    // ordinary queue drains. Release an incorrect count so the test can exit.
    if (helpers != 13 && helpers) pool.idle_slots().release(helpers);
    for (unsigned i = 0; i < ordinary; ++i) {
        // The priority range arrives first. Later pages contain the larger normal
        // stock at the queue head and then the ordinary pool.
        pool.submit(0, Pool::StockClass::normal, i == 0 ? 2 * gib : 160 * mib, {},
            [&](const Pool::Work&) {
                if (++scored == ordinary) ordinary_done.set_value();
            });
    }
    pool.seal(0);
    pool.close();
    const bool drained = ordinary_done.get_future().wait_for(2s) == std::future_status::ready;
    if (helpers == 13) pool.idle_slots().release(helpers);
    finish_heavy.count_down();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    const auto metrics = pool.metrics();
    std::cout << "bounded overlap streaming drained=" << drained << ", native helpers=" << helpers << ", day waits="
        << metrics.at("scoring_day_memory_waits") << ", idle-permit waits="
        << metrics.at("scoring_memory_with_idle_permit_waits") << '\n';
    require(drained && helpers == 13 && metrics.at("memory_backpressure_waits") == 0
            && metrics.at("scoring_memory_with_idle_permit_waits") == 0,
        "bounded overlap blocked ordinary scoring until the heavy stock finished");
    for (unsigned i = 0; i < slots; ++i)
        require(pool.idle_slots().try_acquire_for(10ms), "overlap did not return a scoring permit");
    require(!pool.idle_slots().try_acquire(), "overlap returned too many scoring permits");
}

void ordinary_campaign() {
    using Clock = std::chrono::steady_clock;
    constexpr unsigned days = 5, slots = 16, stocks = 32;
    Pool pool(slots, 256, 2);
    const auto start = Clock::now();
    std::jthread publisher([&] {
        while (auto publication = pool.next_publication()) {
            publication->work();
            pool.published(publication->reservation);
        }
    });
    for (unsigned day = 0; day < days; ++day) {
        pool.begin(day, 1, 128, [] { std::this_thread::sleep_for(5ms); });
        pool.acquire_extraction(4, 1, day);
        for (unsigned stock = 0; stock < stocks; ++stock) {
            // 普通日的取数优先股仍可排在前面，评分照常与其他股票并发。
            pool.submit(day, stock == 0 ? Pool::StockClass::heavy : Pool::StockClass::light, 1, {},
                [stock](const Pool::Work&) { std::this_thread::sleep_for(stock == stocks - 1 ? 30ms : 8ms); });
        }
        pool.release_extraction(4, 1);
        pool.seal(day);
    }
    pool.close();
    publisher.join();
    const auto wall = std::chrono::duration<double, std::milli>(Clock::now() - start).count();
    const auto metrics = pool.metrics();
    std::cout << "ordinary five-day drain ms " << wall << "; peak scoring slots " << metrics.at("peak_scoring_slots")
        << "; cross-day overlap s " << metrics.at("cross_day_overlap_seconds") << std::endl;
    require(metrics.at("peak_scoring_slots") == slots && metrics.at("stock_compute_overlap_seconds") > 0
        && metrics.at("next_day_extraction_overlap_seconds") > 0 && metrics.at("compute_publish_overlap_seconds") > 0
        && metrics.at("protected_stock_starts") == 0
        && metrics.at("memory_backpressure_waits") == 0,
        "ordinary scores stopped filling the pool or lost cross-day overlap");
}

void independent_publication() {
    Pool pool(3, 100, 2);
    std::latch heavy_started(1), finish_heavy(1);
    std::latch upload_started(2), finish_upload(1);
    std::atomic_uint finished{};
    pool.begin(0, 10, 70, [&] { finished |= 1; });
    pool.submit(0, Pool::StockClass::heavy, 25, {}, [&](const Pool::Work&) {
        heavy_started.count_down();
        finish_heavy.wait();
    });
    pool.seal(0);
    heavy_started.wait();
    // Both younger dates become publishable while the oldest stock still scores.
    const auto publish = [&] {
        auto publication = pool.next_publication();
        publication->work();
        pool.published(publication->reservation);
    };
    const auto slow_upload = [&] {
        upload_started.count_down();
        finish_upload.wait();
        finished |= 2;
    };
    pool.begin(1, 10, 70, slow_upload);
    pool.submit(1, Pool::StockClass::normal, 10, {}, [](const Pool::Work&) {});
    pool.seal(1);
    auto one = std::async(std::launch::async, publish);
    pool.begin(2, 10, 70, slow_upload);
    pool.submit(2, Pool::StockClass::normal, 10, {}, [](const Pool::Work&) {});
    pool.seal(2);
    auto two = std::async(std::launch::async, publish);
    upload_started.wait();
    auto slot = pool.idle_slots().try_acquire_for(100ms);
    if (slot) pool.idle_slots().release();
    pool.begin(3, 10, 70, [] {});
    std::promise<void> scored;
    auto score = scored.get_future();
    pool.submit(3, Pool::StockClass::normal, 10, {}, [&](const Pool::Work&) { scored.set_value(); });
    pool.seal(3);
    const bool scored_during_upload = score.wait_for(1s) == std::future_status::ready && finished == 0;
    finish_upload.count_down();
    finish_heavy.count_down();
    one.get();
    two.get();
    pool.close();
    while (auto publication = pool.next_publication()) {
        publication->work();
        pool.published(publication->reservation);
    }
    const auto metrics = pool.metrics();
    require(slot && scored_during_upload && finished == 3 && metrics.at("peak_publication_workers") == 2 &&
            metrics.at("next_day_starts_during_oldest_heavy") == 3 && metrics.at("peak_reserved_bytes") <= 100,
        "slow publication took a compute slot or blocked a later date");
    std::cout << "two stalled publications left compute capacity for a fourth date\n";
}

ds::Plan live_plan(unsigned size, unsigned width) {
    ds::Codes codes;
    for (unsigned i = 0; i < size; ++i) codes.push_back(std::to_string(300001 + i));
    return ds::Plan::from_json({{"date", "2026-03-19"}, {"codes", codes}, {"code_range_page_size", width}});
}

void live_dispatch() {
    namespace detail = ds::detail;
    constexpr detail::OperatingWindow open{2, 120.0, 0.0};
    Pool pool(3, 100, 2);
    auto plan = live_plan(2716, 80);
    for (const auto& code : plan.codes) plan.l1_trade_counts.emplace(code, 31700);
    plan.l1_page_budgets = {{"order", 520000}, {"trade", 885000}, {"cancel", 1750000}};
    const std::map<std::string, std::uint64_t> rows{{"order", 5000}, {"trade", 2700}, {"cancel", 1000}};
    const ds::Fetch fetch = detail::LiveFetch{[&](const ds::Query& query, const ds::Options& options, ds::Metrics& m) {
        m.queries = 1;
        m.read_rows = m.max_completed_query_rows = query.codes.size() * rows.at(query.table.name);
        m.bytes = m.max_completed_query_bytes = m.read_rows * 75;
        m.first_row_seconds = .016;
        m.after_first_row_seconds = m.bytes / 311.6e6;
        require(m.bytes <= options.max_bytes && m.read_rows <= options.max_rows, "SQL page exceeded its cap");
        return ds::ReadResult{};
    }, [=] { return open; }};
    const ds::Fetch wrapped = [&](const ds::Query& q, const ds::Options& o, ds::Metrics& m) { return fetch(q, o, m); };
    ds::Codes control, delivered;
    const auto old = pool.stream(plan, wrapped, [&](ds::Stock stock) { control.push_back(stock.code); }, {});
    const auto adaptive = pool.stream(plan, fetch, [&](ds::Stock stock) { delivered.push_back(stock.code); }, {});
    require(fetch.target<detail::LiveFetch>() && !wrapped.target<detail::LiveFetch>() &&
            control == plan.codes && delivered == plan.codes && old.stocks == plan.codes.size() &&
            adaptive.stocks == plan.codes.size() && old.peak_query_workers >= 1 && old.peak_query_workers <= 2 &&
            adaptive.peak_query_workers >= 1 && adaptive.peak_query_workers <= 2 && adaptive.queries >= 40 && adaptive.queries <= 60 &&
            adaptive.queries < old.queries,
        "live pagination lost ordered coverage or the P75 query/concurrency improvement: " +
            std::to_string(old.queries) + "/" + std::to_string(old.peak_query_workers) + " -> " +
            std::to_string(adaptive.queries) + "/" + std::to_string(adaptive.peak_query_workers));
    std::cout << "Doris live dispatch: " << old.queries << " -> " << adaptive.queries
              << " simulated SQL queries, peak query workers " << adaptive.peak_query_workers << '\n';

    // Use equal-sized queries to let the paired throughput measurements
    // promote concurrency in the actual Doris dispatcher.
    auto paired = live_plan(96, 64);
    paired.tables.resize(1);
    paired.adaptive = false;
    paired.l1_page_budgets = {{"order", 2000}};
    for (const auto& code : paired.codes) paired.l1_trade_counts[code] = 1;
    ds::Options limits;
    limits.first_row_target_seconds = .020;
    const ds::Fetch equal_queries = detail::LiveFetch{[](const ds::Query&, const ds::Options&, ds::Metrics& m) {
        std::this_thread::sleep_for(5ms);
        m.queries = 1;
        m.read_rows = m.max_completed_query_rows = 100;
        m.bytes = m.max_completed_query_bytes = 7500;
        m.first_row_seconds = .016;
        return ds::ReadResult{};
    }, [=] { return open; }};
    const auto controlled = pool.stream(paired, equal_queries, [](ds::Stock) {}, limits);
    require(controlled.queries == paired.codes.size() && controlled.peak_query_workers == 2 &&
            controlled.concurrency_increases == 1, "the live dispatcher did not promote to the shared SQL ceiling");
    std::cout << "Doris paired throughput promoted to two SQL workers\n";

    auto cancelled = live_plan(1, 1);
    std::promise<void> reading;
    std::atomic_bool stopped{};
    std::atomic_uint queries{};
    const ds::Fetch blocking = detail::LiveFetch{[&](const ds::Query&, const ds::Options& options, ds::Metrics&)
            -> ds::ReadResult {
        if (++queries == 1) reading.set_value();
        std::condition_variable_any changed;
        std::mutex mutex;
        std::unique_lock lock(mutex);
        changed.wait_for(lock, options.stop, 4s, [] { return false; });
        stopped = options.stop.stop_requested();
        throw std::runtime_error("SQL read interrupted");
    }, [=] { return open; }};
    auto stream = std::async(std::launch::async, [&] {
        return pool.stream(cancelled, blocking, [](ds::Stock) { throw std::logic_error("incomplete stock consumed"); }, {});
    });
    auto started = reading.get_future();
    const bool entered = started.wait_for(1s) == std::future_status::ready;
    pool.fail(std::make_exception_ptr(std::runtime_error("first campaign failure")));
    const bool returned = stream.wait_for(1s) == std::future_status::ready;
    bool cancelled_stream = false, preserved_cause = false;
    try { (void)stream.get(); }
    catch (const std::runtime_error&) { cancelled_stream = true; }
    try { pool.check(); }
    catch (const std::runtime_error& error) { preserved_cause = std::string_view(error.what()) == "first campaign failure"; }
    require(entered && returned && stopped && cancelled_stream && preserved_cause && queries == 1,
        "campaign failure did not cancel the active live read before dispatching another query");
    std::cout << "campaign failure cancelled an in-flight read and kept the first exception\n";
}
}  // namespace

int main() {
    try {
        priority();
        memory();
        full_slots();
        native_slot_handback();
        release_input_before_scoring();
        protect_native_borrowing();
        shared_reread_memory();
        extreme_day_reservation();
        ordinary_campaign();
        same_day_borrowing();
        bounded_overlap_leaves_room_for_streaming_scores();
        independent_publication();
        live_dispatch();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
