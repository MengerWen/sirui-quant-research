#include "page_stock_stream.hpp"
#include "page_core.hpp"

#include <array>
#include <bit>
#include <charconv>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <iostream>
#include <limits>
#include <memory>
#include <mutex>
#include <optional>
#include <semaphore>
#include <stdexcept>
#include <string>
#include <string_view>
#include <syncstream>
#include <thread>
#include <vector>

namespace {
constexpr std::uint64_t max_payload = 256ULL * 1024 * 1024;
constexpr std::uint64_t max_options = 16384;
constexpr std::uint64_t parallel_iceberg_bytes = 8ULL * 1024 * 1024 * 1024;
static_assert(std::endian::native == std::endian::little);

std::uint64_t number(std::string_view arg) {
    std::uint64_t value;
    const auto result = std::from_chars(arg.data(), arg.data() + arg.size(), value);
    if (result.ec != std::errc{} || result.ptr != arg.data() + arg.size()) {
        throw std::invalid_argument("invalid stock stream resource limit");
    }
    return value;
}

struct Request {
    std::uint64_t ordinal, bytes;
    std::string options;
    std::vector<char> pages;
};

class StockStream {
    using ComputeSlots = std::counting_semaphore<16>;
    static void release_slot(ComputeSlots* slots) { slots->release(); }

public:
    StockStream(std::uint64_t limit, bool parallel_iceberg, std::uint64_t workers)
        : limit_(limit), parallel_iceberg_(parallel_iceberg), slots_(workers) {}

    void receive() {
        std::uint64_t expected_ordinal = 0;
        for (;;) {
            std::array<std::uint64_t, 4> header{};
            std::cin.read(reinterpret_cast<char*>(header.data()), sizeof(header));
            if (std::cin.gcount() == 0 && std::cin.eof()) return;
            const auto [ordinal, budget, options, pages] = header;
            if (!std::cin || ordinal != expected_ordinal++ || options == 0 || options > max_options
                    || pages == 0 || pages > max_payload || budget > limit_ || budget < pages + options) {
                throw std::invalid_argument("stock stream header or memory admission differs");
            }
            {
                std::unique_lock lock(state_);
                available_.wait(lock, [&] { return stopped_ || budget <= limit_ - active_; });
                if (stopped_) return;
                active_ += budget;
            }
            Request request{ordinal, budget, std::string(options, '\0'), std::vector<char>(pages)};
            if (!std::cin.read(request.options.data(), request.options.size())
                    || !std::cin.read(request.pages.data(), request.pages.size())) {
                throw std::runtime_error("truncated stock stream payload");
            }
            {
                std::lock_guard lock(state_);
                if (stopped_) return;
                queue_.push_back(std::move(request));
            }
            ready_.notify_one();
        }
    }

    void worker() {
        for (;;) {
            Request request;
            {
                std::unique_lock lock(state_);
                ready_.wait(lock, [&] { return stopped_ || finished_ || !queue_.empty(); });
                if (stopped_ || queue_.empty()) return;
                request = std::move(queue_.front());
                queue_.pop_front();
            }
            slots_.acquire();
            const std::unique_ptr<ComputeSlots, decltype(&release_slot)> slot(&slots_, release_slot);
            try {
                execute(request);
            } catch (const std::exception& error) {
                fail(request.ordinal, error.what());
            } catch (...) {
                fail(request.ordinal, "native stock worker failed");
            }
            {
                std::lock_guard lock(state_);
                active_ -= request.bytes;
            }
            available_.notify_one();
        }
    }

    void finish(std::ptrdiff_t additional_workers) {
        if (additional_workers) slots_.release(additional_workers);
        std::lock_guard lock(state_);
        finished_ = true;
        ready_.notify_all();
    }

    bool success() {
        std::lock_guard lock(state_);
        return !stopped_;
    }

    void fail(std::uint64_t ordinal, std::string_view error) {
        {
            std::lock_guard lock(state_);
            if (stopped_) return;
            stopped_ = true;
        }
        ready_.notify_all();
        available_.notify_all();
        write(ordinal, 1, error.data(), error.size(), 0);
    }

private:
    void execute(const Request& request) {
        std::vector<const char*> config;
        for (std::size_t i = 0; i < request.options.size();) {
            const auto end = request.options.find('\0', i);
            if (end == std::string::npos || end == i) throw std::invalid_argument("invalid stock stream options");
            config.push_back(request.options.data() + i);
            i = end + 1;
        }
        const void* output = nullptr;
        std::int64_t length = 0;
        void* lease = nullptr;
        const auto started = std::chrono::steady_clock::now();
        std::unique_lock auxiliary(auxiliary_, std::defer_lock);
        const bool early_bbo = !config.empty() && std::string_view(config.back()) == "allow-early-bbo";
        const bool overlap_reserved = early_bbo || (!config.empty() && std::string_view(config.back()) == "allow-heavy-overlap");
        if (overlap_reserved) config.pop_back();
        constexpr std::string_view helper_prefix = "reserve-heavy-helpers=";
        std::uint64_t helper_limit = 0;
        if (overlap_reserved && !config.empty() && std::string_view(config.back()).starts_with(helper_prefix)) {
            helper_limit = number(std::string_view(config.back()).substr(helper_prefix.size()));
            config.pop_back();
            if (helper_limit > 8) throw std::invalid_argument("heavy stock helper limit exceeds eight");
        }
        const bool overlap = parallel_iceberg_ && overlap_reserved && request.bytes >= parallel_iceberg_bytes
            && auxiliary.try_lock() && slots_.try_acquire();
        const std::unique_ptr<ComputeSlots, decltype(&release_slot)> extra(overlap ? &slots_ : nullptr, release_slot);
        if (auxiliary.owns_lock() && !overlap) auxiliary.unlock();
        std::ptrdiff_t reserved = 0;
        const auto return_helpers = [&](ComputeSlots* slots) { if (reserved) slots->release(reserved); };
        const std::unique_ptr<ComputeSlots, decltype(return_helpers)> helpers(
            overlap && helper_limit ? &slots_ : nullptr, return_helpers);
        if (helpers) {
            while (reserved < static_cast<std::ptrdiff_t>(helper_limit) && helpers->try_acquire()) ++reserved;
        }
        std::optional<ComputeSlots> stock_helpers;
        if (reserved) stock_helpers.emplace(reserved);
        if (helper_limit) {
            std::osyncstream(std::clog) << "SZSE344_HEAVY_HELPERS " << request.ordinal << " "
                << helper_limit << " " << reserved << '\n';
        }
        auto* available_helpers = stock_helpers ? &*stock_helpers : &slots_;
        const auto* mode = overlap ? "opening-four-sources-parallel-iceberg" : "opening-four-sources";
        if (szse344_page_run_with_slots(request.pages.data(), request.pages.size(), mode,
                config.size(), config.data(), &output, &length, &lease, overlap ? available_helpers : nullptr,
                overlap && early_bbo)) {
            fail(request.ordinal, szse344_page_last_error());
            return;
        }
        const auto release = [](void* owner) { szse344_page_release(owner); };
        const std::unique_ptr<void, decltype(release)> held(lease, release);
        const auto duration = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - started);
        write(request.ordinal, 0, output, length, duration.count());
    }

    void write(std::uint64_t ordinal, std::uint64_t status, const void* data, std::uint64_t length, std::uint64_t nanoseconds) {
        std::lock_guard lock(output_);
        const std::array header{ordinal, status, length, nanoseconds};
        std::cout.write(reinterpret_cast<const char*>(header.data()), sizeof(header));
        std::cout.write(static_cast<const char*>(data), length);
        std::cout.flush();
        if (!std::cout) throw std::runtime_error("stock stream output closed");
    }

    const std::uint64_t limit_;
    const bool parallel_iceberg_;
    ComputeSlots slots_;
    std::uint64_t active_ = 0;
    bool stopped_ = false, finished_ = false;
    std::mutex state_, output_, auxiliary_;
    std::condition_variable ready_, available_;
    std::deque<Request> queue_;
};
}  // namespace

int run_opening_stock_stream(int argc, char** argv) {
    if (argc < 4 || argc > 6) {
        std::cerr << "opening-stock-stream requires workers and bytes; optional final worker count and parallel-iceberg\n";
        return 1;
    }
    try {
        const auto workers = number(argv[2]), memory = number(argv[3]);
        const bool parallel_iceberg = argc > 4 && std::string_view(argv[argc - 1]) == "parallel-iceberg";
        const auto option_count = argc - static_cast<int>(parallel_iceberg);
        if (option_count > 5) throw std::invalid_argument("unexpected stock stream option");
        const auto final_workers = option_count == 5 ? number(argv[4]) : workers;
        if (workers < 1 || final_workers < workers || final_workers > 16 || memory == 0)
            throw std::invalid_argument("invalid stock stream resource limit");
        std::cin.tie(nullptr);
        std::ios::sync_with_stdio(false);
        StockStream stream(memory, parallel_iceberg, workers);
        std::vector<std::jthread> tasks;
        tasks.reserve(final_workers);
        std::ptrdiff_t added = 0;
        try {
            for (std::uint64_t i = 0; i < workers; ++i) tasks.emplace_back([&] { stream.worker(); });
            stream.receive();
            if (stream.success()) {
                for (auto i = workers; i < final_workers; ++i) {
                    tasks.emplace_back([&] { stream.worker(); });
                    ++added;
                }
            }
        } catch (const std::exception& error) {
            stream.fail(std::numeric_limits<std::uint64_t>::max(), error.what());
        }
        stream.finish(added);
        for (auto& task : tasks) task.join();
        return stream.success() ? 0 : 1;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
