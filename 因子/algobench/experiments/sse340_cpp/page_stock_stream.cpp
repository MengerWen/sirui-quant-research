#include "page_stock_stream.hpp"

#include "opening_scored_orders.hpp"
#include "page_core.hpp"
#include "sse_page_envelope.hpp"

#include <arrow/buffer.h>

#include <algorithm>
#include <atomic>
#include <bit>
#include <charconv>
#include <chrono>
#include <csignal>
#include <condition_variable>
#include <deque>
#include <iostream>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <time.h>

extern "C" void scipy_openblas_set_num_threads64_(int);

namespace sse340 {
namespace {

using Clock = std::chrono::steady_clock;
static_assert(std::endian::native == std::endian::little);

std::uint64_t number(std::string_view text) {
    std::uint64_t value;
    const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), value);
    if (error != std::errc{} || end != text.data() + text.size())
        throw std::invalid_argument("invalid stock stream resource limit");
    return value;
}

std::uint64_t thread_cpu() {
    timespec stamp{};
    if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &stamp))
        throw std::runtime_error("cannot read stock worker CPU clock");
    return std::uint64_t(stamp.tv_sec) * second + stamp.tv_nsec;
}

struct Job {
    std::uint64_t ordinal, reserved, graph, rows, wait_ns;
    std::shared_ptr<arrow::Buffer> pages;
};

class Stream {
public:
    Stream(const char* runtime, std::string_view authorized_sha, unsigned initial, std::uint64_t memory,
           std::uint64_t bytes_per_row, std::uint64_t heavy_rows, bool detailed)
        : runtime_(runtime, authorized_sha), slots_(initial), limit_(memory), bytes_per_row_(bytes_per_row),
          heavy_rows_(heavy_rows), detailed_(detailed) {}

    void receive() {
        std::uint64_t ordinal = 0;
        for (;;) {
            StreamHeader header{};
            std::cin.read(reinterpret_cast<char*>(header.data()), sizeof(header));
            if (std::cin.gcount() == 0 && std::cin.eof()) return;
            const auto [id, rows, graph_override, bytes] = header;
            if (!std::cin || id != ordinal++ || bytes == 0 || bytes > max_envelope_bytes)
                throw std::invalid_argument("invalid or truncated stock stream header");
            const auto graph = graph_override ? graph_override : default_graph_bytes;
            if (rows > max_stock_rows || graph > max_graph_bytes ||
                stream_fixed_bytes + bytes + graph + rows * bytes_per_row_ > limit_) {
                discard(bytes);
                error(id, 1, "stock exceeds row, graph or stream memory admission");
                continue;
            }
            const auto reserved = stream_fixed_bytes + bytes + graph + rows * bytes_per_row_;
            const auto started = Clock::now();
            {
                std::unique_lock lock(state_);
                admission_.wait(lock, [&] { return reserved <= limit_ - active_; });
                active_ += reserved;
            }
            const auto wait_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - started).count();
            auto pages = arrow::AllocateBuffer(bytes);
            if (!pages.ok()) throw std::runtime_error(pages.status().ToString());
            auto input = std::move(pages).ValueUnsafe();
            if (!std::cin.read(reinterpret_cast<char*>(input->mutable_data()), bytes))
                throw std::invalid_argument("truncated stock stream payload");
            {
                const std::lock_guard lock(state_);
                jobs_.push_back({id, reserved, graph, rows, static_cast<std::uint64_t>(wait_ns), std::move(input)});
            }
            ready_.notify_one();
        }
    }

    void worker() {
        for (;;) {
            Job job;
            {
                std::unique_lock lock(state_);
                ready_.wait(lock, [&] { return done_ || !jobs_.empty(); });
                if (jobs_.empty()) return;
                job = std::move(jobs_.front());
                jobs_.pop_front();
            }
            slots_.acquire();
            const auto concurrent = scorers_.fetch_add(1, std::memory_order_relaxed) + 1;
            try {
                execute(job, concurrent);
            } catch (const std::exception& failure) {
                // A closed output pipe terminates the serving process via SIGPIPE.
                error(job.ordinal, 1, failure.what());
            }
            scorers_.fetch_sub(1, std::memory_order_relaxed);
            slots_.release();
            job.pages.reset();
            {
                const std::lock_guard lock(state_);
                active_ -= job.reserved;
            }
            admission_.notify_one();
        }
    }

    void finish(unsigned extra) {
        if (extra) slots_.release(extra);
        {
            const std::lock_guard lock(state_);
            done_ = true;
        }
        ready_.notify_all();
    }

    void error(std::uint64_t ordinal, std::uint64_t status, std::string_view message) {
        message = message.substr(0, 4096);
        write({ordinal, status, message.size(), 0}, message);
    }

private:
    static void discard(std::uint64_t bytes) {
        std::array<char, 8192> scratch;
        while (bytes) {
            const auto size = std::min<std::uint64_t>(bytes, scratch.size());
            if (!std::cin.read(scratch.data(), size)) throw std::invalid_argument("truncated rejected stock payload");
            bytes -= size;
        }
    }

    void execute(Job& job, unsigned concurrent) {
        StreamTimings timings{};
        timings[admission_wait_ns] = job.wait_ns;
        timings[concurrent_stocks] = concurrent;
        OpeningScoreResources resources{static_cast<Integer>(job.graph),
            (job.rows >= heavy_rows_ || job.graph > default_graph_bytes) ? &slots_ : nullptr, &timings,
            static_cast<Integer>(job.rows)};
        const auto started = Clock::now();
        const auto cpu = thread_cpu();
        const auto packet = opening_full_page(std::move(job.pages), runtime_, resources, detailed_, &timings);
        timings[stock_thread_cpu_ns] = thread_cpu() - cpu;
        if (packet->size() > static_cast<Integer>(stream_max_reply))
            throw std::length_error("stock stream reply exceeds byte limit");
        const auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - started).count();
        write({job.ordinal, 0, static_cast<std::uint64_t>(packet->size()), static_cast<std::uint64_t>(elapsed)},
              std::string_view(reinterpret_cast<const char*>(packet->data()), packet->size()), &timings);
    }

    void write(const StreamHeader& header, std::string_view payload, const StreamTimings* timings = nullptr) {
        const std::lock_guard lock(output_);
        std::cout.write(reinterpret_cast<const char*>(header.data()), sizeof(header));
        if (timings) std::cout.write(reinterpret_cast<const char*>(timings->data()), sizeof(*timings));
        std::cout.write(payload.data(), payload.size()).flush();
        if (!std::cout) throw std::runtime_error("stock stream stdout closed");
    }

    const OpeningRuntime runtime_;
    OpeningWorkerSlots slots_;
    const std::uint64_t limit_, bytes_per_row_, heavy_rows_;
    const bool detailed_;
    std::atomic<unsigned> scorers_{0};
    std::uint64_t active_ = 0;
    bool done_ = false;
    std::mutex state_, output_;
    std::condition_variable admission_, ready_;
    std::deque<Job> jobs_;
};

}  // namespace

std::string_view calibrated_runtime_sha(int& argc, char** argv) {
    if (argc < 5 || std::string_view(argv[argc - 1]) != "--allow-calibrated-runtime") return {};
    if (std::string_view(argv[argc - 3]) != "--expected-runtime-sha256")
        throw std::invalid_argument("calibrated runtime requires an expected SHA-256");
    const std::string_view sha(argv[argc - 2]);
    if (sha.size() != 64 || sha.find_first_not_of("0123456789abcdef") != sha.npos)
        throw std::invalid_argument("invalid calibrated runtime SHA-256");
    argc -= 3;
    return sha;
}

int run_opening_stock_stream(int argc, char** argv) {
    try {
        const auto authorized_sha = calibrated_runtime_sha(argc, argv);
        if (argc != 8 && argc != 9)
            throw std::invalid_argument("usage: opening-stock-stream RUNTIME INITIAL FINAL MEMORY_BYTES BYTES_PER_ROW HEAVY_ROWS [--audit]");
        if (argc == 9 && std::string_view(argv[8]) != "--audit")
            throw std::invalid_argument("unknown stock stream option");
        const auto initial = number(argv[3]), final = number(argv[4]), memory = number(argv[5]);
        const auto per_row = number(argv[6]), heavy = number(argv[7]);
        if (!initial || final < initial || final > 16 || !memory || memory > (90ULL << 30)
            || per_row < 4096 || per_row > 1'000'000)
            throw std::invalid_argument("invalid stock stream resource limits");
        std::ios::sync_with_stdio(false);
        std::cin.tie(nullptr);
        std::signal(SIGPIPE, SIG_DFL);
        scipy_openblas_set_num_threads64_(1);
        Stream stream(argv[2], authorized_sha, initial, memory, per_row, heavy, argc == 9);
        std::vector<std::jthread> workers;
        workers.reserve(final);
        unsigned added = 0;
        try {
            for (unsigned i = 0; i < initial; ++i) workers.emplace_back([&] { stream.worker(); });
            stream.receive();
            while (initial + added < final) {
                workers.emplace_back([&] { stream.worker(); });
                ++added;
            }
        } catch (const std::exception& error) {
            stream.finish(added);
            workers.clear();
            stream.error(stream_fatal_ordinal, 2, error.what());
            return 1;
        }
        stream.finish(added);
        workers.clear();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "sse340_page_probe: " << error.what() << '\n';
        return 1;
    }
}
}  // namespace sse340
