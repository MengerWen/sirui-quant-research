#include "../sse_priority_pool.hpp"

#include <atomic>
#include <future>
#include <iostream>

namespace {
using namespace sse340::driver;
using Pool = PriorityPool;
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
    pool.submit(0, Pool::StockClass::heavy, 10, {}, [&] {
        heavy_started.set_value();
        unblock_heavy.wait();
    });
    heavy_started.get_future().wait();
    pool.begin(1, 10, 60, [] {});
    pool.submit(1, Pool::StockClass::light, 10, {}, [&] {
        light_started.set_value();
        unblock_light.wait();
    });
    light_started.get_future().wait();
    pool.submit(1, Pool::StockClass::light, 10, {}, [&] {
        other_started.set_value();
        unblock_other.wait();
    });
    other_started.get_future().wait();
    pool.submit(1, Pool::StockClass::light, 10, {}, [&] { waiting_light_position = order++; });
    pool.submit(0, Pool::StockClass::heavy, 10, {}, [&] { priority_position = order++; }, 2);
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
    pool.submit(0, Pool::StockClass::heavy, 60, {buffer}, [&] {
        started.set_value();
        unblock_job.wait();
    }, 1, 5);
    started.get_future().wait();
    auto next = next_started.get_future();
    pool.submit(0, Pool::StockClass::normal, 30, {buffer}, [&] { next_started.set_value(); });
    const bool blocked = next.wait_for(20ms) == std::future_status::timeout;
    release_job.set_value();
    next.get();
    pool.seal(0);
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    const auto metrics = pool.metrics();
    require(blocked && metrics.at("memory_backpressure_waits") == 1 && metrics.at("peak_reserved_bytes") == 85,
        "shared memory budget failed to hold admission");
    std::cout << metrics.dump() << '\n';
}

void memory_blocked_head() {
    Pool pool(4, 100, 2);
    std::promise<void> heavy_started, finish_heavy, light_started, next_day_started;
    const auto unblock_heavy = finish_heavy.get_future();
    auto light = light_started.get_future();
    auto next_day = next_day_started.get_future();
    pool.begin(0, 10, 90, [] {});
    pool.submit(0, Pool::StockClass::heavy, 60, {}, [&] {
        heavy_started.set_value();
        unblock_heavy.wait();
    });
    heavy_started.get_future().wait();
    pool.submit(0, Pool::StockClass::normal, 50, {}, [] {}, 1, 0, false, 50);
    pool.submit(0, Pool::StockClass::normal, 20, {}, [&] { light_started.set_value(); }, 1, 0, false, 20);
    const bool started_under_pressure = light.wait_for(2s) == std::future_status::ready;
    pool.begin(1, 10, 40, [] {});
    pool.submit(1, Pool::StockClass::light, 10, {}, [&] { next_day_started.set_value(); });
    const bool overlapped = next_day.wait_for(2s) == std::future_status::ready;
    finish_heavy.set_value();
    pool.seal(0);
    pool.seal(1);
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    require(started_under_pressure && overlapped && pool.metrics().at("next_day_starts_during_oldest_heavy") == 1,
        "front reservation blocked runnable same-day and next-day stocks");
}

void dynamic_borrow() {
    std::promise<void> started, next_started, begin_phase, phase_ready, finish;
    auto next = next_started.get_future();
    auto phase = phase_ready.get_future();
    Pool pool(16, 120, 2);
    pool.begin(0, 10, 60, [] {});
    int used = 0;
    pool.submit(0, Pool::StockClass::heavy, 10, {}, [&] {
        started.set_value();
        begin_phase.get_future().wait();
        {
            sse340::OpeningWorkerLease workers(&pool.idle_slots(), 15);
            used = workers.count();
            phase_ready.set_value();
        }
        finish.get_future().wait();
    }, 1, 0, true);
    started.get_future().wait();
    pool.begin(1, 10, 60, [] {});
    pool.submit(1, Pool::StockClass::light, 10, {}, [&] { next_started.set_value(); });
    begin_phase.set_value();
    phase.wait();
    const bool protected_between_phases = next.wait_for(20ms) == std::future_status::timeout;
    finish.set_value();
    pool.seal(0);
    pool.seal(1);
    pool.close();
    while (auto item = pool.next_publication()) pool.published(item->reservation);
    require(used == 16 && protected_between_phases && next.wait_for(0ms) == std::future_status::ready,
        "oldest heavy stock did not retain access to the shared worker pool");
}

void borrow_during_sealed_tail() {
    Pool pool(4, 100, 2);
    std::promise<void> heavy_started, finish_heavy, short_started, finish_short, second_started;
    const auto unblock_heavy = finish_heavy.get_future();
    const auto unblock_short = finish_short.get_future();
    auto short_work = short_started.get_future();
    auto second = second_started.get_future();
    pool.begin(0, 10, 60, [] {});
    pool.submit(0, Pool::StockClass::heavy, 10, {}, [&] {
        heavy_started.set_value();
        unblock_heavy.wait();
    }, 1, 0, true, 100'000);
    heavy_started.get_future().wait();
    pool.seal(0);
    pool.begin(1, 10, 60, [] {});
    pool.submit(1, Pool::StockClass::normal, 10, {}, [&] {
        short_started.set_value();
        unblock_short.wait();
    }, 1, 0, false, 9'000);
    const bool overlapped = short_work.wait_for(2s) == std::future_status::ready;
    pool.submit(1, Pool::StockClass::normal, 10, {}, [&] { second_started.set_value(); }, 1, 0, false, 8'000);
    const bool bounded = second.wait_for(20ms) == std::future_status::timeout;
    finish_short.set_value();
    const bool next_ran = second.wait_for(2s) == std::future_status::ready;
    finish_heavy.set_value();
    pool.seal(1);
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    require(overlapped && bounded && next_ran && pool.metrics().at("next_day_starts_during_oldest_heavy") == 2,
        "sealed heavy tail did not share exactly one of four workers with the next day");
}

void matching_memory() {
    std::promise<void> entered, release, second_ready, handoff, resized;
    auto unblock = release.get_future();
    auto second = second_ready.get_future();
    auto shrink = handoff.get_future();
    auto done = resized.get_future();
    Pool pool(3, 120, 1, 70);
    pool.begin(0, 10, 30, [] {});
    pool.submit(0, Pool::StockClass::heavy, 10, {}, [&] {
        pool.match_graph(60, [&](auto bytes, const auto& resize) {
            require(bytes == 60, "wrong heavy graph quota");
            entered.set_value();
            shrink.wait();
            const bool returned = resize(30);
            resized.set_value();
            require(returned, "matching lease did not return unused memory");
            unblock.wait();
        });
    });
    entered.get_future().wait();
    pool.submit(0, Pool::StockClass::normal, 10, {}, [&] {
        pool.match_graph(40, [&](auto bytes, const auto&) {
            require(bytes == 40, "wrong second graph quota");
            second_ready.set_value();
        });
    });
    const auto deadline = std::chrono::steady_clock::now() + 2s;
    while (std::chrono::steady_clock::now() < deadline && pool.metrics().at("matching_backpressure_waits") == 0
            && second.wait_for(1ms) == std::future_status::timeout) {}
    const bool blocked = second.wait_for(0ms) == std::future_status::timeout;
    handoff.set_value();
    done.wait();
    const bool admitted_after_shrink = second.wait_for(2s) == std::future_status::ready;
    release.set_value();
    pool.seal(0);
    pool.close();
    while (auto item = pool.next_publication()) pool.published(item->reservation);
    const auto metrics = pool.metrics();
    require(blocked && admitted_after_shrink
            && metrics.at("peak_matching_reserved_bytes") == 70 && metrics.at("matching_backpressure_waits") == 1
            && metrics.at("peak_reserved_bytes") <= 120,
        "matching graph reservations did not borrow and return bounded workspace");
}

void matching_memory_gate() {
    sse340::OpeningBboMemoryGate gate(100, 80);
    std::promise<void> ready;
    auto started = ready.get_future();
    gate.acquire(15);
    auto pending = std::async(std::launch::async, [&] {
        ready.set_value();
        gate.acquire(30);
        gate.release(30);
    });
    started.wait();
    const bool blocked = pending.wait_for(20ms) == std::future_status::timeout;
    gate.finish_f40();
    pending.get();
    gate.release(15);
    require(blocked && gate.waits() == 1, "overlap did not wait for live F40 workspace to return");
}

void matching_memory_demand() {
    constexpr std::int64_t mib = 1LL << 20;
    std::vector<std::int64_t> requests;
    sse340::OpeningBboMemoryGate gate(64 * mib, 0, true, [&](auto bytes) {
        requests.push_back(bytes);
        return bytes <= 16 * mib;
    });
    gate.acquire(1 * mib);
    gate.acquire(7 * mib);
    gate.acquire(1 * mib);
    bool refused = false;
    try {
        gate.acquire(8 * mib);
    } catch (const sse340::OpeningBudgetExceeded&) {
        refused = true;
    }
    gate.release(9 * mib);
    require(refused && gate.available() == 64 * mib && gate.peak_bytes() == 9 * mib &&
        requests == std::vector<std::int64_t>{8 * mib, 16 * mib, 24 * mib},
        "live graph charge failed to reuse or return its reservation");
}

void next_date_heavy_head_start(bool pressure) {
    constexpr std::uint64_t gib = 1ULL << 30;
    Pool pool(16, 96 * gib, 2, 60 * gib);
    std::promise<void> oldest_started, finish_oldest, newer_started, finish_newer;
    auto oldest_hold = finish_oldest.get_future();
    auto newer_hold = finish_newer.get_future();
    auto newer_ready = newer_started.get_future();
    pool.begin(0, 0, gib, [] {});
    pool.submit(0, Pool::StockClass::heavy, gib, {}, [&] {
        pool.match_graph((pressure ? 36 : 18) * gib, [&](auto, const auto&) {
            oldest_started.set_value();
            oldest_hold.wait();
        });
    }, 2, 0, true, 570'000);
    oldest_started.get_future().wait();
    pool.seal(0);
    pool.begin(1, 0, gib, [] {});
    pool.submit(1, Pool::StockClass::heavy, gib, {}, [&] {
        newer_started.set_value();
        newer_hold.wait();
    }, 2, 0, true, 770'000);
    pool.seal(1);
    const bool overlapped = newer_ready.wait_for(pressure ? 100ms : 2s) == std::future_status::ready;
    finish_oldest.set_value();
    finish_newer.set_value();
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    require(overlapped != pressure, "next heavy stock did not respect the shared graph pool watermark");
}

void one_free_slot_dispatch() {
    Pool pool(4, 100, 2, 60);
    sse340::OpeningWorkerLease occupied(&pool.idle_slots(), 3);
    require(occupied.count() == 4, "fixture could not reserve three workers");
    pool.begin(0, 0, 40, [] {});
    pool.begin(1, 0, 40, [] {});
    std::promise<void> scored, finish_short_page, next_scored;
    auto ready = scored.get_future();
    auto hold = finish_short_page.get_future();
    auto next = next_scored.get_future();
    pool.submit(0, Pool::StockClass::heavy, 1, {}, [] {}, 2, 0, true, 200'000);
    pool.submit(0, Pool::StockClass::light, 1, {}, [&] {
        scored.set_value();
        hold.wait();
    }, 1, 0, false, 2'000);
    const bool used = ready.wait_for(2s) == std::future_status::ready;
    pool.submit(0, Pool::StockClass::light, 1, {}, [&] { next_scored.set_value(); }, 1, 0, false, 2'000);
    finish_short_page.set_value();
    const bool yielded = next.wait_for(100ms) != std::future_status::ready;
    occupied.release();
    pool.seal(0);
    pool.seal(1);
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    require(used, "two-slot head blocked short work from using the only available slot");
    require(yielded, "consecutive short jobs prevented a two-slot head from accumulating permits");
}

void sealed_clock_memory() {
    Pool pool(2, 100, 2);
    pool.begin(0, 70, 30, [] {}, 65);
    pool.seal(0, 10);
    // 首日 COMMIT 保持在途，第二日可以使用已归还的建钟留量。
    const auto first = pool.next_publication();
    require(first && first->reservation == 5, "panel reservation differs from the sealed day");
    pool.begin(1, 70, 30, [] {}, 65);
    pool.release_publication_memory(10);
    pool.published(first->reservation);
    pool.seal(1, 20);
    pool.release_publication_memory(20);
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    const auto metrics = pool.metrics();
    require(metrics.at("memory_backpressure_waits") == 0 &&
        metrics.at("unused_clock_reservation_returned_bytes") == 100 &&
        metrics.at("peak_reserved_bytes") == 85, "sealed dates did not return unused clock memory");
}
}  // namespace

int main() {
    try {
        priority();
        memory();
        memory_blocked_head();
        dynamic_borrow();
        borrow_during_sealed_tail();
        matching_memory();
        matching_memory_gate();
        matching_memory_demand();
        next_date_heavy_head_start(false);
        next_date_heavy_head_start(true);
        one_free_slot_dispatch();
        sealed_clock_memory();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
