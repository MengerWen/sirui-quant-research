#pragma once

#include "doris_stream.hpp"
#include "panel.hpp"

#include <arrow/ipc/api.h>
#include <algorithm>
#include <array>
#include <semaphore>
#include <span>
#include <thread>

namespace b2 {
namespace ds = sirui::doris_stream;
namespace pub = sirui::publication;
namespace fs = std::filesystem;
using Json = ds::Json;
using Columns = std::map<std::string, std::vector<std::string>, std::less<>>;
using Header = std::array<std::uint64_t, 4>;
using FactorRow = std::array<double, 344>;
using ComputeSlots = std::counting_semaphore<16>;
inline constexpr std::uint64_t mib = 1ULL << 20;
inline constexpr std::uint64_t gib = 1ULL << 30;
inline constexpr std::uint64_t max_reply = 16 * mib;
inline constexpr std::uint64_t response_graph_limit = 48 * gib;
inline constexpr std::uint64_t f40_graph_limit = 24 * gib;
inline constexpr std::uint64_t default_stock_bytes_per_row = 20'000;

inline std::uint64_t fused_stock_overlap_bytes(std::uint64_t base, std::uint64_t row_bytes,
    std::uint64_t response, std::uint64_t iceberg, bool default_native_budget = false) {
    constexpr auto auxiliary = 4 * gib;
    // F40 can run with the fused impact reducers. It joins before BBO,
    // which starts after the response index and repost scratch are released.
    const auto f40_peak = iceberg + response / 2 + auxiliary;
    // The default live estimate already funds the row-derived graph budget.
    // In the BBO phase count that portion once, while retaining at least
    // 5,000 bytes per input row, channel evidence, and the fixed allowance.
    const auto graph_in_row_estimate = default_native_budget ? std::min(response, row_bytes * 3 / 4) : 0;
    const auto bbo_row_workspace = default_native_budget ? base - graph_in_row_estimate : row_bytes;
    const auto bbo_peak = response + bbo_row_workspace + auxiliary;
    return std::max({base, f40_peak, bbo_peak});
}

inline std::uint64_t stock_overlap_workspace(std::uint64_t row_bytes,
        std::uint64_t evidence, std::uint64_t response) {
    // The raw-row estimate already funds part of the graph and workspace.
    return row_bytes - std::min(response, row_bytes * 3 / 4) + evidence + 4 * gib;
}

inline void require(bool good, std::string_view reason) {
    if (!good) throw std::invalid_argument(std::string(reason));
}

inline void checked(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

template<class T>
T checked(arrow::Result<T> result) {
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return std::move(result).ValueUnsafe();
}

inline std::string path_text(const fs::path& path) {
    const auto u8 = path.u8string();
    return {u8.begin(), u8.end()};
}

inline fs::path utf8_path(std::string_view path) {
    return fs::u8path(path);
}

Json read_json(const fs::path& path, std::uint64_t limit = 64 * mib);
fs::path resolve(const fs::path& root, const Json& object, const char* key);
fs::path signed_file(const fs::path& root, const Json& binding);
Json signed_json(const fs::path& root, const Json& binding, std::uint64_t max_bytes = 64 * mib);
std::string digest_of(const Json& value);
Json prepare_options(const fs::path& config);
Json prepare_reference(const fs::path& config);
std::shared_ptr<arrow::RecordBatch> read_packet(std::string_view bytes);
Json decode_stock(std::string_view bytes, const std::string& day, const std::string& code,
                  const Columns& columns, bool infer_string);
Json comparable_stock(const Json& stock);
Json production_audit(const std::string& day, const ds::Codes& codes,
                      const std::map<std::string, Json>& stocks);
void write_parquet(const fs::path& path, const std::vector<std::string>& names,
                   const std::vector<Json>& rows, bool panel = false);
double missing_factor();
std::string factor_row_sha256(const FactorRow& row);
std::shared_ptr<arrow::Buffer> encode_panel(const std::string& day, const ds::Codes& codes,
    const std::vector<std::string>& names, std::span<const FactorRow> rows);

class FastDecoder {
public:
    explicit FastDecoder(const Json& manifest);
    FactorRow decode(std::string_view bytes) const;

private:
    std::map<std::string, std::array<int, 2>, std::less<>> old_;
    std::array<std::size_t, 48> cancel_{};
    std::array<std::size_t, 24> depth_{};
};

// Both transports feed the same four-field decoder while the response is alive.
class FastProbe {
public:
    FastProbe(const fs::path& library, const std::string& sha256, const fs::path& executable,
        unsigned workers, std::uint64_t memory);
    ~FastProbe();
    FastProbe(const FastProbe&) = delete;
    FastProbe& operator=(const FastProbe&) = delete;
    FactorRow score(const ds::Envelope& pages, const std::vector<std::string>& options,
        std::uint64_t reserved_bytes, const FastDecoder& decoder, bool overlap,
        ComputeSlots* idle_slots, bool early_bbo);
    void stop();
    void finish();
    std::uint64_t pipe_bytes() const;

private:
    struct Transport;
    std::unique_ptr<Transport> transport_;
};

// Owns only the directly launched probe. The caller drains stdout on a second
// thread while submitting requests on stdin. Stderr stays in the guard log.
class Probe {
public:
    Probe(const fs::path& executable, const std::vector<std::string>& args);
    ~Probe();
    Probe(const Probe&) = delete;
    Probe& operator=(const Probe&) = delete;
    void send(const Header& header, const std::string& options, const ds::Envelope& envelope);
    bool receive(Header& header, std::string& bytes);
    void close_input();
    void stop() noexcept;
    int wait();

private:
    struct Process;
    std::unique_ptr<Process> process_;
};
}  // namespace b2
