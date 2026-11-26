#pragma once

#include "stage4a_clock.hpp"
#include "opening_matching_resources.hpp"

#include <condition_variable>
#include <deque>
#include <future>
#include <mutex>
#include <thread>

namespace sse340::driver {

enum class Phase {
    extract, clock_build, clock_encode, clock_publish, score, source_publish, panel_slot_wait, clock_publish_wait,
    clock_queue_wait, clock_cpu_slot_wait, clock_object_io, commit_order_wait, cross_day, merge, final_verify, io, count
};
using Tick = std::chrono::steady_clock::time_point;

class PhaseTrace {
public:
    static Tick now() { return std::chrono::steady_clock::now(); }
    void record(Phase phase, Tick first, Tick last = now());
    void append_date(const PhaseTrace& date);
    Json profile(bool live, bool async) const;

private:
    using Span = std::pair<Tick, Tick>;
    mutable std::mutex mutex_;
    std::array<std::vector<Span>, static_cast<std::size_t>(Phase::count)> spans_;
    std::vector<Span> recent_scores_, recent_sources_;
};

std::unique_ptr<pub::ObjectStore> instrument_store(std::shared_ptr<pub::ObjectStore> backend,
    PhaseTrace& trace, Integer corrupt_channel, unsigned delay_ms);

class ClockPublicationWorkers {
public:
    explicit ClockPublicationWorkers(unsigned count);
    ~ClockPublicationWorkers();
    std::future<Json> submit(std::function<Json()> publish);

private:
    void worker();
    void close();

    std::mutex mutex_;
    std::condition_variable pending_;
    std::deque<std::packaged_task<Json()>> queue_;
    bool closed_ = false;
    std::vector<std::jthread> workers_;
};

class PriorityPool;

class PublicationCpuLease {
public:
    explicit PublicationCpuLease(PriorityPool* pool);
    ~PublicationCpuLease();
    PublicationCpuLease(const PublicationCpuLease&) = delete;
    PublicationCpuLease& operator=(const PublicationCpuLease&) = delete;

private:
    PriorityPool* pool_;
};

class ClockPublication {
public:
    ClockPublication(pub::ReceiptStore& store, PhaseTrace& trace, const std::string& day, const fs::path& checkpoint,
        bool async, ClockPublicationWorkers* workers = nullptr, PriorityPool* cpu = nullptr,
        std::function<void()> check = {}, std::function<void(std::exception_ptr)> fail = {});
    ~ClockPublication();
    bool ready() const;
    void submit(std::shared_ptr<const BuiltClock> clock);
    Json finish();

private:
    Json publish(const BuiltClock& clock);
    Json load() const;

    pub::ReceiptStore& store_;
    PhaseTrace& trace_;
    const std::string day_, relative_;
    const fs::path checkpoint_;
    Json clocks_ = Json::object();
    std::optional<ClockPublicationWorkers> own_workers_;
    ClockPublicationWorkers* workers_;
    PriorityPool* cpu_;
    std::function<void()> check_;
    std::function<void(std::exception_ptr)> fail_;
    std::mutex mutex_;
    std::exception_ptr failure_;
    std::vector<std::future<Json>> queued_;
};

}  // namespace sse340::driver
