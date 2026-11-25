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
}  // namespace

int main() {
    try {
        priority();
        memory();
        dynamic_borrow();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
