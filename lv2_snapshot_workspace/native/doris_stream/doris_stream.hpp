#pragma once

#include <arrow/api.h>

#include "../../../third_party/nlohmann-json/json.hpp"

#include <array>
#include <chrono>
#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <ostream>
#include <set>
#include <stop_token>
#include <string>
#include <vector>

namespace sirui::doris_stream {

using Json = nlohmann::json;
using Codes = std::vector<std::string>;
using Table = std::shared_ptr<arrow::Table>;

inline constexpr std::size_t hard_rows = 1'000'000;
inline constexpr std::size_t hard_bytes = 64 << 20;
inline constexpr std::size_t opening_bytes = 256 << 20;
inline constexpr unsigned max_query_workers = 16;

struct TablePlan {
    std::string name;
    std::vector<std::string> columns;
    Json intervals = Json::array();
};

struct Query {
    std::string date;
    Codes codes;
    TablePlan table;
    std::optional<std::string> upper_bound;

    Json spec() const;
    std::string sql() const;
};

struct Plan {
    std::string date;
    Codes codes;
    Codes priority;
    std::vector<TablePlan> tables;
    std::optional<std::string> upper_bound;
    std::size_t width = 80;
    unsigned max_gap = 1000;
    bool adaptive = true;
    std::map<std::string, double> workload;
    double workload_target = 1;
    std::map<std::string, std::uint64_t> l1_trade_counts;
    std::map<std::string, std::uint64_t> l1_page_budgets;

    static Plan from_json(const Json& value);
    std::vector<Codes> blocks() const;
    std::vector<Codes> starting_pages() const;
    std::vector<Codes> table_pages(const Codes& stocks, const std::string& table) const;
};

struct Metrics;
struct Options {
    std::size_t max_rows = hard_rows;
    std::size_t max_bytes = hard_bytes;
    unsigned query_workers = 2;
    unsigned retries = 2;
    std::chrono::milliseconds backoff{50};
    bool pandas_infer_string = false;
    std::uint64_t page_bytes = 768ULL << 20;
    std::uint64_t inflight_bytes = 3ULL * max_query_workers * hard_bytes;
    // Zero uses the measured single-stream latency prediction instead.
    double first_row_target_seconds = 0;
    std::stop_token stop;
    // Optional synchronous aggregate observer, serialized by the scheduler.
    // One completed task (including retries); split=true for a SQL budget split.
    std::function<void(const Query&, const Metrics&, bool split)> query_observer;
};

struct Metrics {
    std::uint64_t queries = 0, read_rows = 0, bytes = 0, retained_rows = 0;
    std::uint64_t retries = 0, splits = 0, completed_pages = 0, stocks = 0;
    std::uint64_t max_completed_query_rows = 0, max_completed_query_bytes = 0;
    double drain_seconds = 0, lock_wait_seconds = 0, trading_window_wait_seconds = 0;
    double parse_seconds = 0, group_seconds = 0, wall_seconds = 0;
    std::uint64_t binary_wire_bytes = 0;
    std::uint64_t text_wire_bytes = 0;
    std::uint64_t connection_opens = 0;
    double first_row_seconds = 0, after_first_row_seconds = 0;
    unsigned peak_query_workers = 0, concurrency_increases = 0, concurrency_decreases = 0;

    void add(const Metrics& other);
    Json json() const;
};

enum class ReadState { complete, budget, retryable };
struct StockTable {
    Table table;
    std::set<std::string> promoted_integers;
    bool missing = false;
    bool pandas_fallback = false;
};

struct ReadResult {
    ReadState state = ReadState::complete;
    std::shared_ptr<arrow::Buffer> payload;
    std::string diagnostic;
    std::map<std::string, StockTable> stocks{};
    std::uint64_t retained_capacity = 0;
};

using Fetch = std::function<ReadResult(const Query&, const Options&, Metrics&)>;
enum class DorisTransport { binary, legacy_tsv, text_fast };
Fetch replay_source(const std::map<std::string, std::filesystem::path>& tables);
Fetch doris_source(const std::filesystem::path& calendar, unsigned workers,
                   const std::filesystem::path& prepared_client);
Fetch doris_source(const std::filesystem::path& calendar, unsigned workers,
                   const std::filesystem::path& prepared_client, DorisTransport);

class ResourceLedger {
public:
    class Lease {
    public:
        Lease(Lease&&) noexcept;
        Lease& operator=(Lease&&) noexcept;
        ~Lease();
        Lease(const Lease&) = delete;
        Lease& operator=(const Lease&) = delete;

        const std::string& token() const;
        unsigned slots() const;
        std::uint64_t memory_bytes() const;
        void release();

    private:
        friend class ResourceLedger;
        struct State;
        explicit Lease(std::unique_ptr<State> state);
        std::unique_ptr<State> state_;
    };

    ResourceLedger(std::filesystem::path path, unsigned workers, std::uint64_t memory_bytes);
    std::optional<Lease> try_acquire(unsigned slots, std::uint64_t memory_bytes,
        std::string label, bool allow_fewer = false, std::optional<std::uint64_t> headroom = {},
        std::string admission_token = {}) const;
    std::optional<Lease> try_child_admission() const;
    Json snapshot() const;

private:
    struct Storage;
    std::shared_ptr<const Storage> storage_;
};

std::uint64_t scope_memory_headroom(std::uint64_t reserve_bytes);

struct Stock {
    std::string date, code;
    std::map<std::string, StockTable> tables;
};

using Consumer = std::function<void(Stock)>;
Metrics stream(const Plan&, const Fetch&, const Consumer&, const Options& = {},
               const ResourceLedger* = nullptr);

std::shared_ptr<arrow::Schema> schema_for(const std::vector<std::string>& columns);
Json input_identities(const Stock&, bool pandas_infer_string = false);
// Arrow 原始值的规范指纹，保留重复行。旧的有序凭证继续使用 input_identities。
Json input_multiset_identities(const Stock&);
std::string identities_sha256(const Json&);
std::string sse_input_sha256(const Stock&, const Json& phase, bool pandas_infer_string = false,
                             const Json& input_recovery = nullptr);
void verify_sha256(const std::string& observed, const std::string& expected);
std::string sha256(std::string_view);

enum class EnvelopeFormat { szpages1, szpages2, szpages3, shpages1 };
using ChannelRow = std::array<std::int64_t, 5>;
struct Envelope {
    std::vector<std::shared_ptr<arrow::Buffer>> segments;
    std::uint64_t size = 0;
    void write(std::ostream&) const;
};

Envelope opening_envelope(const Stock&, EnvelopeFormat, const std::vector<ChannelRow>& = {},
                          std::int64_t batch_rows = 65'536);

}  // namespace sirui::doris_stream
