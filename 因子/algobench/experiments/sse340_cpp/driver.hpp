#pragma once

#include "doris_stream.hpp"
#include "page_stock_stream.hpp"
#include "panel.hpp"
#include "page_core.hpp"
#include "sse_clock_map.hpp"
#include "sse_opening_depth.hpp"

#include <arrow/io/api.h>
#include <arrow/ipc/api.h>

namespace sse340::driver {

namespace ds = sirui::doris_stream;
namespace pub = sirui::publication;
namespace fs = std::filesystem;
using Json = ds::Json;
using Batch = std::shared_ptr<arrow::RecordBatch>;
using Columns = std::map<std::string, std::vector<std::string>, std::less<>>;
inline constexpr std::uint64_t mib = 1ULL << 20, gib = 1ULL << 30;

inline void require(bool good, std::string_view error) {
    if (!good) throw std::invalid_argument(std::string(error));
}

inline void check(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

template<class T>
T checked(arrow::Result<T> result) {
    check(result.status());
    return std::move(result).ValueUnsafe();
}

std::string read_bytes(const fs::path& path, std::size_t limit);
fs::path resolve(const fs::path& directory, const Json& object, const char* field);
fs::path signed_path(const fs::path& directory, const Json& binding);
Json signed_json(const fs::path& directory, const Json& binding);
std::string digest(const Json& value);

struct ChannelClock {
    Integer number;
    std::string source_sha;
    std::vector<Integer> observed, births, residuals;
};
using ChannelClocks = std::map<Integer, ChannelClock>;
ChannelClocks read_clocks(const fs::path& directory, const Json& clocks, const std::string& day);
Integer midnight(const std::string& day);
ds::Envelope encode_stock(const ds::Stock& stock, const Window& window, const ChannelClock& clock,
    const std::string& phase, std::int64_t batch_rows);

Json decode_stock(std::string_view bytes, const Columns& columns, const std::string& code,
    const Window& window, Integer channel, const std::string& clock_sha);
void write_parquet(const fs::path& path, const std::string& day, const ds::Codes& codes,
    const std::map<std::string, Json>& stocks, std::string_view source,
    const std::vector<std::string>& factor_columns, bool audit);
std::shared_ptr<arrow::Buffer> fast_parquet(const std::string& day, const ds::Codes& codes,
    const std::vector<std::string>& columns, const std::vector<OpeningFactorRow>& rows,
    std::span<const PublicQvAudit> public_audits = {});
std::shared_ptr<arrow::Buffer> contiguous_stock(const ds::Envelope& pages);
OpeningFactorRow decode_factor_row(std::string_view bytes, const Columns& columns, const std::string& code,
    const Window& window, Integer channel, const std::string& clock_sha);
std::string factor_row_sha(const OpeningFactorRow& row, const std::vector<std::string>& columns);

class Probe {
public:
    Probe(const fs::path& path, std::vector<std::string> arguments);
    ~Probe();
    Probe(const Probe&) = delete;
    Probe& operator=(const Probe&) = delete;
    void send(const StreamHeader& header, const ds::Envelope& pages);
    bool receive(StreamHeader& header, StreamTimings& timings, std::string& payload);
    // Read after the input sender and the response receiver have both stopped.
    std::uint64_t pipe_bytes() const;
    void close_input();
    void stop() noexcept;
    int wait();

private:
    struct Process;
    std::unique_ptr<Process> process_;
};

}  // namespace sse340::driver
