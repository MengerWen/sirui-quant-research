#include "priority_pool.hpp"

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
    });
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
    require(blocked && metrics.at("memory_backpressure_waits") == 1 && metrics.at("peak_reserved_bytes") == 80,
        "shared memory budget failed to hold admission");
    std::cout << metrics.dump() << '\n';
}

void full_slots() {
    Pool pool(16, 64, 2);
    pool.begin(0, 1, 32, [] {});
    pool.acquire_service(4, 1, 0);
    std::latch scored(12), release(1);
    for (int i = 0; i < 12; ++i)
        pool.submit(0, Pool::StockClass::normal, 1, {}, [&] {
            scored.count_down();
            release.wait();
        });
    scored.wait();
    const auto metrics = pool.metrics();
    release.count_down();
    pool.release_service(4, 1, false);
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
    pool.acquire_service(1, 1, 0);
    std::promise<bool> borrowed;
    std::promise<void> release_native, release_heavy, light_started;
    auto native_done = release_native.get_future();
    auto heavy_done = release_heavy.get_future();
    pool.submit(0, Pool::StockClass::heavy, 1, {}, [&] {
        const auto acquired = pool.idle_slots().try_acquire_for(50ms);
        borrowed.set_value(acquired);
        native_done.wait();
        if (acquired) pool.idle_slots().release();
        heavy_done.wait();
    }, 2);
    const auto acquired = borrowed.get_future().get();
    auto light = light_started.get_future();
    pool.submit(0, Pool::StockClass::light, 1, {}, [&] { light_started.set_value(); });
    const auto kept_cap = light.wait_for(30ms) == std::future_status::timeout;
    release_native.set_value();
    const auto handed_back = light.wait_for(250ms) == std::future_status::ready;
    release_heavy.set_value();
    pool.release_service(1, 1, false);
    pool.seal(0);
    pool.close();
    while (auto publication = pool.next_publication()) pool.published(publication->reservation);
    require(acquired && kept_cap && handed_back, "native helper bypassed or failed to return the shared slot");
    std::cout << "A1 and two stock reservations left one shared native permit; queued scoring resumed on handback\n";
}
}  // namespace

int main() {
    try {
        priority();
        memory();
        full_slots();
        native_slot_handback();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
