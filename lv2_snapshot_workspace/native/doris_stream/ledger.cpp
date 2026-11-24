#include "doris_stream.hpp"

#include <openssl/rand.h>
#include <algorithm>
#include <fstream>
#include <cstdio>
#include <limits>
#include <stdexcept>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#endif

namespace sirui::doris_stream {
namespace {
namespace fs = std::filesystem;

std::uint64_t pid() {
#ifdef _WIN32
    return GetCurrentProcessId();
#else
    return getpid();
#endif
}

std::string unique_token() {
    std::array<unsigned char, 16> random{};
    if (RAND_bytes(random.data(), random.size()) != 1)
        throw std::runtime_error("could not generate a ledger token");
    std::string token;
    token.reserve(32);
    for (auto byte : random) {
        token += "0123456789abcdef"[byte >> 4];
        token += "0123456789abcdef"[byte & 15];
    }
    return token;
}

class FileLock {
public:
    explicit FileLock(const fs::path& path) {
#ifdef _WIN32
        handle_ = CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (handle_ == INVALID_HANDLE_VALUE) throw std::runtime_error("could not open resource ledger lock");
        if (!LockFileEx(handle_, LOCKFILE_EXCLUSIVE_LOCK, 0, 1, 0, &offset_)) {
            CloseHandle(handle_);
            throw std::runtime_error("could not lock resource ledger");
        }
#else
        fd_ = open(path.c_str(), O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (fd_ == -1) throw std::runtime_error("could not open resource ledger lock");
        int status;
        do { status = flock(fd_, LOCK_EX); } while (status < 0 && errno == EINTR);
        if (status < 0) {
            close(fd_);
            throw std::runtime_error("could not lock resource ledger");
        }
#endif
    }

    ~FileLock() {
#ifdef _WIN32
        UnlockFileEx(handle_, 0, 1, 0, &offset_);
        CloseHandle(handle_);
#else
        close(fd_);
#endif
    }

    FileLock(const FileLock&) = delete;
    FileLock& operator=(const FileLock&) = delete;

private:
#ifdef _WIN32
    HANDLE handle_;
    OVERLAPPED offset_{};
#else
    int fd_;
#endif
};

void save_state(const fs::path& path, const Json& state) {
    const auto temporary = path.parent_path() / (unique_token() + ".tmp");
    try {
        std::ofstream output(temporary, std::ios::binary);
        output.exceptions(std::ios::badbit | std::ios::failbit);
        output << state.dump();
        output.close();
#ifdef _WIN32
        if (!MoveFileExW(temporary.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
            throw std::runtime_error("could not replace resource ledger state");
#else
        fs::rename(temporary, path);
#endif
    } catch (...) {
        std::error_code ignored;
        fs::remove(temporary, ignored);
        throw;
    }
}

std::uint64_t quantity(const Json& value) {
    if (!value.is_number_integer() || value < 0) throw std::runtime_error("invalid resource ledger quantity");
    return value.get<std::uint64_t>();
}

std::pair<unsigned, std::uint64_t> used(const Json& state) {
    std::uint64_t slots = 0, memory = 0;
    const auto maximum_slots = quantity(state.at("workers"));
    const auto maximum_memory = quantity(state.at("memory_budget_bytes"));
    const auto& leases = state.at("leases");
    if (!leases.is_object()) throw std::runtime_error("invalid ledger leases");
    for (const auto& [token, lease] : leases.items()) {
        const auto leased_slots = quantity(lease.at("slots"));
        const auto leased_memory = quantity(lease.at("memory_bytes"));
        if (!leased_slots || leased_slots > maximum_slots - slots || leased_memory > maximum_memory - memory)
            throw std::runtime_error("resource ledger state exceeds owner allocation");
        slots += leased_slots;
        memory += leased_memory;
    }
    return {static_cast<unsigned>(slots), memory};
}
}

struct ResourceLedger::Storage {
    fs::path path;
    unsigned workers;
    std::uint64_t memory;

    Json read() const {
        const auto file = path / "state.json";
        if (fs::exists(file)) {
            std::ifstream input(file);
            auto state = Json::parse(input);
            if (state.at("workers") != workers || state.at("memory_budget_bytes") != memory)
                throw std::runtime_error("resource ledger configuration differs from active owner");
            return state;
        }
        return {{"workers", workers}, {"memory_budget_bytes", memory}, {"leases", Json::object()},
            {"peak_slots", 0}, {"peak_reserved_bytes", 0}};
    }

    void write(const Json& state) const { save_state(path / "state.json", state); }

    void release(const std::string& token, bool child) const {
        const FileLock lock(path / "lock");
        auto state = read();
        if (child) {
            if (!state.contains("child_admission") || state.at("child_admission").at("token") != token)
                throw std::runtime_error("resource ledger child admission ownership changed");
            state.erase("child_admission");
        } else if (!state.at("leases").erase(token)) {
            throw std::runtime_error("unknown resource ledger lease");
        }
        write(state);
    }
};

struct ResourceLedger::Lease::State {
    std::shared_ptr<const Storage> storage;
    std::string token;
    unsigned slots;
    std::uint64_t memory;
    bool child;
    bool active = false;

    ~State() {
        if (!active) return;
        try { storage->release(token, child); } catch (const std::exception& error) {
            std::fprintf(stderr, "resource ledger lease %s could not be released: %s\n", token.c_str(), error.what());
        }
    }
};

ResourceLedger::Lease::Lease(std::unique_ptr<State> state) : state_(std::move(state)) {}
ResourceLedger::Lease::Lease(Lease&&) noexcept = default;
ResourceLedger::Lease& ResourceLedger::Lease::operator=(Lease&&) noexcept = default;
ResourceLedger::Lease::~Lease() = default;
const std::string& ResourceLedger::Lease::token() const { return state_->token; }
unsigned ResourceLedger::Lease::slots() const { return state_->slots; }
std::uint64_t ResourceLedger::Lease::memory_bytes() const { return state_->memory; }

void ResourceLedger::Lease::release() {
    if (!state_ || !state_->active) throw std::runtime_error("resource ledger lease already released");
    state_->storage->release(state_->token, state_->child);
    state_->active = false;
}

ResourceLedger::ResourceLedger(fs::path path, unsigned workers, std::uint64_t memory_bytes) {
    if (path.empty() || !workers || workers > 16 || !memory_bytes)
        throw std::invalid_argument("resource ledger requires a local path, 1..16 slots and positive memory");
    path = fs::weakly_canonical(path);
    if (std::find(path.begin(), path.end(), "hdd-store") != path.end())
        throw std::invalid_argument("resource ledger requires a local path");
    fs::create_directories(path);
    storage_ = std::make_shared<Storage>(Storage{std::move(path), workers, memory_bytes});
}

std::optional<ResourceLedger::Lease> ResourceLedger::try_acquire(unsigned slots, std::uint64_t memory,
    std::string label, bool allow_fewer, std::optional<std::uint64_t> headroom, std::string admission_token) const {
    if (!slots || slots > storage_->workers) throw std::invalid_argument("invalid resource slot request");
    const FileLock lock(storage_->path / "lock");
    auto state = storage_->read();
    if (state.contains("child_admission") && state.at("child_admission").at("token") != admission_token)
        return std::nullopt;
    const auto [used_slots, used_memory] = used(state);
    auto available = storage_->memory - used_memory;
    if (headroom) available = std::min(available, *headroom);
    unsigned granted = std::min(slots, storage_->workers - used_slots);
    if (allow_fewer) {
        if (memory) granted = static_cast<unsigned>(std::min<std::uint64_t>(granted, available / memory));
        memory *= granted;
    } else if (granted != slots || memory > available) {
        return std::nullopt;
    }
    if (!granted) return std::nullopt;
    const auto token = unique_token();
    auto holder = std::make_unique<Lease::State>(Lease::State{storage_, token, granted, memory, false});
    state["leases"][token] = {{"pid", pid()}, {"slots", granted}, {"memory_bytes", memory}, {"label", label}};
    state["peak_slots"] = std::max(quantity(state.at("peak_slots")), std::uint64_t(used_slots) + granted);
    state["peak_reserved_bytes"] = std::max(quantity(state.at("peak_reserved_bytes")), used_memory + memory);
    storage_->write(state);
    holder->active = true;
    return Lease(std::move(holder));
}

std::optional<ResourceLedger::Lease> ResourceLedger::try_child_admission() const {
    const FileLock lock(storage_->path / "lock");
    auto state = storage_->read();
    if (state.contains("child_admission")) return std::nullopt;
    const auto token = unique_token();
    auto holder = std::make_unique<Lease::State>(Lease::State{storage_, token, 0, 0, true});
    state["child_admission"] = {{"pid", pid()}, {"token", token}};
    storage_->write(state);
    holder->active = true;
    return Lease(std::move(holder));
}

Json ResourceLedger::snapshot() const {
    const FileLock lock(storage_->path / "lock");
    auto state = storage_->read();
    const auto [slots, memory] = used(state);
    state["active_slots"] = slots;
    state["reserved_bytes"] = memory;
    return state;
}

std::uint64_t scope_memory_headroom(std::uint64_t reserve) {
#ifdef __linux__
    std::ifstream cgroups("/proc/self/cgroup");
    std::string line;
    while (std::getline(cgroups, line)) {
        if (!line.starts_with("0::/")) continue;
        const fs::path mount("/sys/fs/cgroup");
        auto path = (mount / line.substr(4)).lexically_normal();
        if (path != mount && path.lexically_relative(mount).native().starts_with("..")) return 0;
        std::optional<std::uint64_t> best;
        for (; path != mount.parent_path(); path = path.parent_path()) {
            std::ifstream limit(path / "memory.max"), usage(path / "memory.current");
            std::string maximum;
            std::uint64_t current = 0;
            if (limit >> maximum && maximum != "max" && usage >> current) {
                const auto bytes = std::stoull(maximum);
                const auto headroom = bytes > current ? bytes - current : 0;
                best = std::min<std::uint64_t>(best.value_or(headroom), headroom);
            }
        }
        return best && *best > reserve ? *best - reserve : 0;
    }
#else
    (void)reserve;
#endif
    return 0;
}
}
