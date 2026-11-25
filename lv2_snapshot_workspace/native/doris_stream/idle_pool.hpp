#pragma once

#include <chrono>
#include <condition_variable>
#include <functional>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <vector>

namespace sirui::doris_stream::detail {

// The caller owns SQL admission separately. A connection becomes active only after
// admission and a fresh trading-window check, so waiting workers cannot hide idle
// connections from the reaper.
template <typename Handle> class IdlePool {
public:
    using ClockCheck = std::function<bool()>;

    IdlePool(std::size_t size, ClockCheck closing, std::chrono::milliseconds poll = std::chrono::seconds(1))
        : slots_(size), closing_(std::move(closing)), poll_(poll), reaper_([this] { reap(); }) {}

    ~IdlePool() {
        {
            std::lock_guard lock(mutex_);
            stopping_ = true;
        }
        changed_.notify_one();
    }

    class Lease {
    public:
        Lease(const Lease&) = delete;
        Lease& operator=(const Lease&) = delete;
        ~Lease() { pool_.put(index_, std::move(handle)); }

        Handle handle;

    private:
        friend class IdlePool;
        Lease(IdlePool& pool, std::size_t index, Handle connection)
            : handle(std::move(connection)), pool_(pool), index_(index) {}
        IdlePool& pool_;
        std::size_t index_;
    };

    Lease take() {
        std::lock_guard lock(mutex_);
        std::size_t free = slots_.size();
        for (std::size_t i = 0; i < slots_.size(); ++i) {
            if (slots_[i].busy) continue;
            if (free == slots_.size() || slots_[i].idle) free = i;
            if (slots_[i].idle) break;
        }
        if (free == slots_.size()) throw std::logic_error("Doris connection taken without worker admission");
        auto& slot = slots_[free];
        slot.busy = true;
        if (slot.idle) --idle_;
        return Lease(*this, free, std::move(slot.idle));
    }

private:
    struct Slot {
        Handle idle{};
        bool busy = false;
    };

    bool closing() const noexcept {
        try {
            return closing_();
        } catch (...) {
            return true;
        }
    }

    void put(std::size_t index, Handle handle) {
        {
            std::lock_guard lock(mutex_);
            auto& slot = slots_[index];
            slot.busy = false;
            if (handle && !closing()) {
                slot.idle = std::move(handle);
                ++idle_;
            }
        }
        changed_.notify_one();
    }

    void reap() {
        std::unique_lock lock(mutex_);
        while (!stopping_) {
            changed_.wait(lock, [this] { return stopping_ || idle_; });
            if (stopping_ || closing()) {
                for (auto& slot : slots_) slot.idle.reset();
                idle_ = 0;
            } else {
                changed_.wait_for(lock, poll_, [this] { return stopping_; });
            }
        }
    }

    std::vector<Slot> slots_;
    ClockCheck closing_;
    std::chrono::milliseconds poll_;
    std::mutex mutex_;
    std::condition_variable changed_;
    std::size_t idle_ = 0;
    bool stopping_ = false;
    std::jthread reaper_;
};
}
