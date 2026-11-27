#include "driver.hpp"
#include "../szse344_cpp/page_core.hpp"

#include <atomic>
#include <cstring>
#include <mutex>
#ifndef _WIN32
#include <dlfcn.h>
#endif

namespace b2 {
namespace {
// The existing Track S header declares this export with C++ linkage. Use the
// Linux LP64 libstdc++ symbol and the real header's function pointer type.
constexpr char slots_export[] = "_Z27szse344_page_run_with_slotsPKvlPKciPKS2_PS0_PlPPvPSt18counting_semaphoreILl16EEb";

class PageCore {
public:
    PageCore(const fs::path& path, const std::string& sha256) {
        ds::verify_sha256(pub::hash_file(path).sha256, sha256);
#ifndef _WIN32
        handle_ = dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
        if (!handle_) throw std::runtime_error(dlerror());
        try {
            run_ = symbol<decltype(run_)>("szse344_page_run");
            run_with_slots_ = reinterpret_cast<decltype(run_with_slots_)>(dlsym(handle_, slots_export));
            release_ = symbol<decltype(release_)>("szse344_page_release");
            error_ = symbol<decltype(error_)>("szse344_page_last_error");
        } catch (...) {
            dlclose(handle_);
            throw;
        }
#else
        throw std::invalid_argument("page_core is a Linux ELF; use the subprocess transport on Windows");
#endif
    }

    ~PageCore() {
#ifndef _WIN32
        dlclose(handle_);
#endif
    }

    FactorRow score(const ds::Envelope& pages, const std::vector<std::string>& options,
            const FastDecoder& decoder, bool overlap, ComputeSlots* idle_slots, bool early_bbo) const {
        require(!idle_slots || run_with_slots_ != nullptr, "page core lacks the Track S shared-slot ABI");
        auto bytes = std::make_unique_for_overwrite<char[]>(pages.size);
        std::size_t offset = 0;
        for (const auto& segment : pages.segments) {
            std::memcpy(bytes.get() + offset, segment->data(), segment->size());
            offset += segment->size();
        }
        require(offset == pages.size, "wrong stock envelope extent");
        std::array<const char*, 48> args{};
        const auto count = early_bbo ? 48 : 47;
        require(options.size() == static_cast<std::size_t>(count), "wrong fast probe option count");
        for (std::size_t i = 0; i < options.size(); ++i) args[i] = options[i].c_str();
        const void* output = nullptr;
        std::int64_t length = 0;
        void* lease = nullptr;
        const auto* mode = overlap ? (early_bbo ? "opening-four-sources-fast-parallel-iceberg-bounded-bbo"
                                               : "opening-four-sources-fast-parallel-iceberg")
                                   : "opening-four-sources-fast";
        const auto status = idle_slots
            ? run_with_slots_(bytes.get(), pages.size, mode, count, args.data(),
                              &output, &length, &lease, idle_slots, false)
            : run_(bytes.get(), pages.size, mode, count, args.data(), &output, &length, &lease);
        if (status) throw std::runtime_error(error_());
        const std::unique_ptr<void, decltype(release_)> owned(lease, release_);
        require(output && lease && length > 0 && length <= static_cast<std::int64_t>(max_reply),
                "invalid in-process stock response");
        return decoder.decode({static_cast<const char*>(output), static_cast<std::size_t>(length)});
    }

private:
#ifndef _WIN32
    template<class T> T symbol(const char* name) const {
        dlerror();
        auto pointer = dlsym(handle_, name);
        if (const auto* error = dlerror()) throw std::runtime_error(error);
        require(pointer != nullptr, "missing page core export");
        return reinterpret_cast<T>(pointer);
    }
    void* handle_{};
#endif
    decltype(&szse344_page_run) run_{};
    decltype(&szse344_page_run_with_slots) run_with_slots_{};
    decltype(&szse344_page_release) release_{};
    decltype(&szse344_page_last_error) error_{};
};

struct Connection {
    Connection(const fs::path& path, std::uint64_t memory, bool overlap)
        : probe(path, overlap ?
            std::vector<std::string>{"opening-stock-stream", "2", std::to_string(memory), "parallel-iceberg", "production-fast"} :
            std::vector<std::string>{"opening-stock-stream", "1", std::to_string(memory), "production-fast"}) {}
    Probe probe;
    std::uint64_t ordinal = 0;
};
}  // namespace

struct FastProbe::Transport {
    fs::path executable;
    std::uint64_t memory;
    std::unique_ptr<PageCore> core;
    std::mutex mutex;
    std::array<std::vector<std::shared_ptr<Connection>>, 2> idle;
    std::vector<std::shared_ptr<Connection>> connections;
    bool stopped = false;
    std::atomic_uint64_t pipe_bytes{};
};

FastProbe::FastProbe(const fs::path& library, const std::string& sha256, const fs::path& executable,
        unsigned workers, std::uint64_t memory) : transport_(std::make_unique<Transport>()) {
    transport_->executable = executable;
    transport_->memory = memory;
    for (auto& connections : transport_->idle) connections.reserve(workers);
    if (!library.empty()) transport_->core = std::make_unique<PageCore>(library, sha256);
    else require(!executable.empty(), "fast subprocess transport requires a probe");
}

FastProbe::~FastProbe() = default;

FactorRow FastProbe::score(const ds::Envelope& pages, const std::vector<std::string>& options,
        std::uint64_t reserved, const FastDecoder& decoder, bool overlap, ComputeSlots* idle_slots, bool early_bbo) {
    if (transport_->core) return transport_->core->score(pages, options, decoder, overlap, idle_slots, early_bbo);
    auto& idle = transport_->idle[overlap];
    std::shared_ptr<Connection> connection;
    {
        const std::lock_guard lock(transport_->mutex);
        require(!transport_->stopped, "fast probe stopped");
        if (!idle.empty()) {
            connection = std::move(idle.back());
            idle.pop_back();
        } else {
            connection = std::make_shared<Connection>(transport_->executable, transport_->memory, overlap);
            transport_->connections.push_back(connection);
        }
    }
    std::string parameters;
    for (const auto& option : options) parameters += option + '\0';
    if (overlap) parameters += std::string("allow-heavy-overlap") + '\0';
    const auto id = connection->ordinal++;
    connection->probe.send({id, reserved, parameters.size(), pages.size}, parameters, pages);
    Header header{};
    std::string bytes;
    require(connection->probe.receive(header, bytes), "fast probe stopped before returning a stock");
    if (header[1]) throw std::runtime_error("fast probe rejected a stock: " + bytes);
    require(header[0] == id, "wrong fast probe response ordinal");
    transport_->pipe_bytes += 2 * sizeof(Header) + parameters.size() + pages.size + bytes.size();
    auto result = decoder.decode(bytes);
    {
        const std::lock_guard lock(transport_->mutex);
        idle.push_back(std::move(connection));
    }
    return result;
}

void FastProbe::stop() {
    const std::lock_guard lock(transport_->mutex);
    transport_->stopped = true;
    for (const auto& connection : transport_->connections) connection->probe.stop();
}

void FastProbe::finish() {
    for (auto& idle : transport_->idle) {
        for (const auto& connection : idle) {
            connection->probe.close_input();
            require(connection->probe.wait() == 0, "fast probe failed at shutdown");
        }
        idle.clear();
    }
}

std::uint64_t FastProbe::pipe_bytes() const { return transport_->pipe_bytes.load(); }
}  // namespace b2
