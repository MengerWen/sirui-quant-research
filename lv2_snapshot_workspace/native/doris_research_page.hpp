#pragma once

#include "../../third_party/nlohmann-json/json.hpp"
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <semaphore>
#include <string>
#include <string_view>
#include <vector>

namespace doris {
using Clock = std::chrono::steady_clock;
using Json = nlohmann::json;
constexpr std::size_t max_rows = 1'000'000;
constexpr std::size_t max_bytes = 64 * 1024 * 1024;
constexpr int query_timeout_seconds = 120;
constexpr int max_local_query_workers = 3;

struct QueryMetrics {
    std::uint64_t query_count = 0, read_rows = 0, bytes_read = 0;
    std::uint64_t max_completed_query_rows = 0, max_completed_query_bytes = 0;
    double drain_seconds = 0, sql_first_byte_seconds = 0, transfer_after_first_byte_seconds = 0;
    double sql_lock_wait_seconds = 0, trading_window_wait_seconds = 0;
    double dispatch_wait_seconds = 0;
};

struct Page {
    std::unique_ptr<char[]> bytes;
    std::size_t size;
    bool exceeded;
    std::string_view view() const { return {bytes.get(), size}; }
};

class ResearchGateway {
public:
    explicit ResearchGateway(const std::string& calendar_path, int query_workers = 2,
                             const std::string& prepared_mysql = {});
    int query_workers() const { return query_workers_; }
    Page read(const Json& spec, QueryMetrics& metrics) const;

private:
    Json calendar_;
    std::string login_, database_;
    std::string mysql_client_;
    std::vector<std::string> mysql_environment_;
    const int query_workers_;
    mutable std::counting_semaphore<max_local_query_workers> dispatch_;
};

std::string capture(const std::vector<std::string>& arguments);
}  // namespace doris
