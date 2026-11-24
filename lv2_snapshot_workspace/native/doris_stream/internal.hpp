#pragma once

#include "doris_stream.hpp"

#include <stdexcept>

namespace sirui::doris_stream::detail {

template <typename T> T value(arrow::Result<T> result) {
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return std::move(result).ValueUnsafe();
}

inline void check(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

std::int64_t timestamp_ns(const std::string&);
std::string timestamp_text(std::int64_t);
std::size_t weighted_width(const Plan&, const Codes&, std::size_t offset, std::size_t count, std::uint64_t budget);
const std::vector<std::string>& default_columns(const std::string&);
std::pair<Query, Query> bisect(const Query&);
std::map<std::string, StockTable> parse_groups(const Query&, const arrow::Buffer&, const Options&, Metrics&);
Table project_for_envelope(const StockTable&, const std::string&, bool compact, bool shanghai);
void write_u64(std::ostream&, std::uint64_t);
std::string little_endian(std::uint64_t);

}
