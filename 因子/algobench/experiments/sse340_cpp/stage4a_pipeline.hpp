#pragma once

#include "stage4a_clock.hpp"

#include <condition_variable>
#include <deque>
#include <mutex>
#include <thread>

namespace sse340::driver {

enum class Phase { extract, clock_build, clock_encode, clock_publish, score, source_publish, merge, final_verify, io, count };
using Tick = std::chrono::steady_clock::time_point;

class PhaseTrace {
public:
    static Tick now() { return std::chrono::steady_clock::now(); }
    void record(Phase phase, Tick first, Tick last = now());
    Json profile(bool live, bool async) const;

private:
    using Span = std::pair<Tick, Tick>;
    mutable std::mutex mutex_;
    std::array<std::vector<Span>, static_cast<std::size_t>(Phase::count)> spans_;
};

std::unique_ptr<pub::ObjectStore> instrument_store(std::unique_ptr<pub::ObjectStore> backend,
    PhaseTrace& trace, Integer corrupt_channel, unsigned delay_ms);

class ClockPublication {
public:
    ClockPublication(pub::ReceiptStore& store, PhaseTrace& trace, const std::string& day, const fs::path& checkpoint,
        bool async);
    ~ClockPublication();
    bool ready() const;
    void submit(std::shared_ptr<const BuiltClock> clock);
    Json finish();

private:
    void close();
    void publish(const BuiltClock& clock);
    void worker();
    Json load() const;

    pub::ReceiptStore& store_;
    PhaseTrace& trace_;
    const std::string day_, relative_;
    const fs::path checkpoint_;
    Json clocks_ = Json::object();
    std::exception_ptr failure_;
    std::mutex mutex_;
    std::condition_variable pending_;
    std::deque<std::shared_ptr<const BuiltClock>> queue_;
    bool closed_ = false;
    std::jthread worker_;
};

}  // namespace sse340::driver
