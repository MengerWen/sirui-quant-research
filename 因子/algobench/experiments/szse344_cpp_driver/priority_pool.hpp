#pragma once

#include "driver.hpp"

#include <condition_variable>
#include <deque>
#include <mutex>

namespace b2 {
// A1 and the stock workers share compute slots. Publication shares only the
// memory budget and has its own bounded queue.
class PrioritySlotPool {
public:
    enum class StockClass { heavy, normal, light };
    static constexpr std::uint64_t heavy_stock_bytes = 8 * gib;
    using Work = std::function<void()>;
    using Buffers = std::vector<std::shared_ptr<arrow::Buffer>>;
    using Score = std::function<void(const Work& input_ready)>;
    class StockOverlap {
    public:
        StockOverlap() = default;
        ~StockOverlap();
        StockOverlap(const StockOverlap&) = delete;
        StockOverlap& operator=(const StockOverlap&) = delete;
        explicit operator bool() const { return pool_ != nullptr; }
        std::uint64_t extra_bytes() const { return bytes_; }

    private:
        friend class PrioritySlotPool;
        StockOverlap(PrioritySlotPool& pool, std::size_t day, std::uint64_t bytes)
            : pool_(&pool), day_(day), bytes_(bytes) {}
        PrioritySlotPool* pool_ = nullptr;
        std::size_t day_ = 0;
        std::uint64_t bytes_ = 0;
    };

    struct Publication {
        Work work;
        std::uint64_t reservation;
    };

    PrioritySlotPool(unsigned slots, std::uint64_t bytes, unsigned prefetch_days,
                     unsigned publishers = 2, bool ordered_publication = false);
    ~PrioritySlotPool();
    void begin(std::size_t day, std::uint64_t bytes, std::uint64_t compute_limit, Work publish);
    void submit(std::size_t day, StockClass kind, std::uint64_t score_bytes, Buffers buffers, Score work,
                unsigned slots = 1, std::uint64_t input_bytes = 0, bool protect_borrowing = false);
    StockOverlap try_stock_overlap(std::size_t day, std::uint64_t minimum_bytes, std::uint64_t desired_bytes);
    void seal(std::size_t day);
    void acquire_extraction(unsigned slots, std::uint64_t bytes, std::size_t day);
    void release_extraction(unsigned slots, std::uint64_t bytes);
    ds::Metrics stream(const ds::Plan& plan, const ds::Fetch& fetch, const ds::Consumer& consume, ds::Options options) const;
    std::optional<Publication> next_publication();
    void published(std::uint64_t reservation);
    void close();
    bool fail(std::exception_ptr error);
    void check();
    Json metrics();
    ComputeSlots& idle_slots() { return permits_; }

private:
    using Clock = std::chrono::steady_clock;
    // Track S checks for this many idle permits before starting bounded BBO and F40.
    static constexpr unsigned native_overlap_helpers = 13;
    struct Stock {
        std::uint64_t bytes, score_bytes;
        Buffers buffers;
        Score work;
        unsigned slots;
        bool protect_borrowing;
        bool waited_for_memory = false;
    };
    struct Day {
        std::size_t index;
        Publication publication;
        std::array<std::deque<Stock>, 3> stocks;
        std::uint64_t compute_limit, compute_bytes = 0;
        unsigned pending = 0;
        bool sealed = false;
    };
    void worker();
    void rethrow() const;
    void ready();
    void observe();
    void admit(std::uint64_t bytes);
    void input_ready(std::size_t index, Stock& stock);
    void release_stock_overlap(std::size_t index, std::uint64_t bytes);
    void release_input_locked(Buffers& buffers);
    bool can_retain(std::uint64_t bytes, std::uint64_t graph = 0) const;
    bool scoring_admitted(const Stock& stock) const;
    bool priority_waiting() const;
    bool take_slots(unsigned count);
    bool take_scoring_slots(unsigned count, bool probe_only = false);
    void return_slots(unsigned count);
    template<class Ready> void wait_for_slots(std::unique_lock<std::mutex>& lock, Ready ready);
    Day& day(std::size_t index);

    const unsigned slots_, prefetch_, publishers_;
    const bool ordered_publication_;
    const std::uint64_t bytes_;
    ComputeSlots permits_;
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
    unsigned protected_slots_ = 0;
    unsigned overlap_scoring_slots_ = 0;
    unsigned service_waiters_ = 0, scoring_ = 0, peak_scoring_ = 0, publishing_ = 0, peak_publishing_ = 0;
    std::uint64_t memory_ = 0, graph_memory_ = 0, peak_memory_ = 0, memory_waits_ = 0;
    std::uint64_t scoring_shared_memory_waits_ = 0, scoring_day_memory_waits_ = 0;
    std::uint64_t scoring_memory_with_idle_permit_waits_ = 0, scoring_memory_with_busy_permit_waits_ = 0;
    std::uint64_t priority_starts_ = 0, priority_overtakes_ = 0, priority_reclaims_ = 0;
    std::uint64_t protected_stock_starts_ = 0;
    std::uint64_t borrowed_ = 0, borrowed_during_heavy_ = 0, returned_ = 0;
    std::optional<std::size_t> extracting_;
    bool stock_overlap_active_ = false, closed_ = false, stopped_ = false;
    std::exception_ptr error_;
    std::stop_source stop_;
    std::vector<std::jthread> workers_;
};
}  // namespace b2
