#pragma once

#include "doris_stream.hpp"

#include <span>
#include <stdexcept>
#include <variant>

namespace sirui::doris_stream::detail {

template <typename T> T value(arrow::Result<T> result) {
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return std::move(result).ValueUnsafe();
}

inline void check(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

std::int64_t timestamp_ns(std::string_view);
std::int64_t timestamp_ns(unsigned year, unsigned month, unsigned day,
    unsigned hour, unsigned minute, unsigned second, std::int64_t fraction);
std::string timestamp_text(std::int64_t);
std::size_t weighted_width(const Plan&, const Codes&, std::size_t offset, std::size_t count, std::uint64_t budget);
double density_weight(const Plan&, const std::string& code);
const std::vector<std::string>& default_columns(const std::string&);
std::pair<Query, Query> bisect(const Query&);
std::map<std::string, StockTable> parse_groups(const Query&, const arrow::Buffer&, const Options&, Metrics&);

struct DateTime {
    unsigned year, month, day, hour, minute, second;
    unsigned microsecond;
};

using Cell = std::variant<std::monostate, std::int64_t, std::uint64_t, double, float, DateTime, std::string_view>;

class BinaryPage {
public:
    BinaryPage(const Query&, const Options&);
    ~BinaryPage();
    bool append(std::span<const Cell>, std::size_t wire_bytes, std::size_t legacy_bytes);
    ReadResult finish(Metrics&);

private:
    struct State;
    std::unique_ptr<State> state_;
};

struct OperatingWindow {
    unsigned account_workers;
    double seconds_left;
    double wait_seconds;
};

struct LiveFetch {
    Fetch read;
    std::function<OperatingWindow()> window;
    ReadResult operator()(const Query& q, const Options& o, Metrics& m) const { return read(q, o, m); }
};

Fetch mysql_source(const std::filesystem::path& calendar, unsigned workers,
    DorisTransport, const std::filesystem::path& prepared_client);
Table project_for_envelope(const StockTable&, const std::string&, bool compact, bool shanghai);
void write_u64(std::ostream&, std::uint64_t);
std::string little_endian(std::uint64_t);

}
