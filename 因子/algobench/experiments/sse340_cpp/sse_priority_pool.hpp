#pragma once

#include "driver.hpp"
#include "opening_matching_resources.hpp"

#include <thread>

#include <condition_variable>
#include <deque>
#include <mutex>
#include <set>

namespace sse340::driver {
// Adapts the E2-B2 scheduler to SSE's shared input pages and channel sequences.
// Shares the worker slots and memory reservations with A1 and the publisher.
// The next date may use spare slots while the oldest date drains.
class PriorityPool {
public:
    enum class StockClass { heavy, normal, light };
    using Work = std::function<void()>;
    using Buffers = std::vector<std::shared_ptr<arrow::Buffer>>;
    struct Publication {
        Work work;
        std::uint64_t reservation;
    };

    PriorityPool(unsigned slots, std::uint64_t bytes, unsigned prefetch_days, std::uint64_t matching_bytes = 0);
    ~PriorityPool();
    void begin(std::size_t day, std::uint64_t bytes, std::uint64_t compute_limit, Work publish,
        std::uint64_t clock_bytes = 0);
    void submit(std::size_t day, StockClass kind, std::uint64_t bytes, Buffers buffers, Work work,
        unsigned slots = 1, std::uint64_t private_input_bytes = 0, bool priority_borrow = false,
        std::uint64_t input_rows = 0);
    OpeningWorkerSlots& idle_slots() { return permits_; }
    std::uint64_t stock_capacity() const { return bytes_; }
    std::uint64_t matching_capacity() const { return matching_bytes_; }
    void match_graph(Integer bytes, const std::function<void(Integer, const OpeningGraphResize&)>& work);
    void seal(std::size_t day, std::uint64_t retained_clock_bytes = 0);
    void acquire_service(unsigned slots, std::uint64_t bytes, std::optional<std::size_t> extraction_day);
    void release_service(unsigned slots, std::uint64_t bytes, bool publication);
    void acquire_publication_cpu();
    void release_publication_cpu();
    std::optional<Publication> next_publication();
    void release_publication_memory(std::uint64_t bytes);
    void published(std::uint64_t reservation);
    void close();
    void fail(std::exception_ptr error);
    void check();
    Json metrics();

private:
    using Clock = std::chrono::steady_clock;
    struct Stock {
        std::uint64_t bytes;
        std::uint64_t input_bytes;
        Buffers buffers;
        Work work;
        unsigned slots;
        bool priority_borrow;
        std::uint64_t input_rows;
        bool waited_for_memory = false;
        bool backfilled_short_page = false;
    };
    struct Day {
        std::size_t index;
        Publication publication;
        std::array<std::deque<Stock>, 3> stocks;
        std::uint64_t compute_limit, compute_bytes = 0;
        std::uint64_t clock_bytes = 0;
        unsigned pending = 0, active_slots = 0;
        bool sealed = false;
    };
    void worker();
    void rethrow() const;
    void ready();
    void observe();
    void admit(std::uint64_t bytes);
    bool can_retain(std::uint64_t bytes, std::uint64_t graph = 0) const;
    bool priority_waiting() const;
    bool take_slots(unsigned count);
    template<class Ready> void wait_for_slots(std::unique_lock<std::mutex>& lock, const Ready& ready);
    Day& day(std::size_t index);

    const unsigned slots_, prefetch_;
    const std::uint64_t bytes_, matching_bytes_;
    OpeningWorkerSlots permits_;
    std::mutex lock_;
    std::condition_variable changed_;
    std::deque<Day> days_;
    std::deque<Publication> ready_;
    std::map<std::size_t, unsigned> computing_, heavy_;
    std::map<const arrow::Buffer*, unsigned> retained_;
    std::multiset<std::uint64_t> pending_graphs_;
    Clock::time_point last_ = Clock::now();
    double overlap_ = 0, publish_overlap_ = 0, extraction_overlap_ = 0, cross_day_overlap_ = 0;
    unsigned active_ = 0, peak_slots_ = 0, resident_ = 0, peak_resident_ = 0;
    unsigned service_waiters_ = 0, publication_waiters_ = 0, scoring_ = 0, peak_scoring_ = 0, priority_borrowers_ = 0;
    std::uint64_t memory_ = 0, graph_memory_ = 0, peak_memory_ = 0, memory_waits_ = 0;
    std::uint64_t clock_reservation_returned_ = 0;
    std::uint64_t matching_used_ = 0, matching_peak_ = 0, matching_waits_ = 0;
    std::uint64_t priority_starts_ = 0, priority_overtakes_ = 0, priority_reclaims_ = 0;
    std::uint64_t borrowed_ = 0, borrowed_during_heavy_ = 0, returned_ = 0;
    std::optional<std::size_t> extracting_;
    bool publishing_ = false, closed_ = false, stopped_ = false;
    std::exception_ptr error_;
    std::vector<std::jthread> workers_;
};

PriorityPool::Buffers stock_buffers(const ds::Stock& stock);

}  // namespace sse340::driver
