#pragma once

#include "pit_calibration.hpp"

#include <json.hpp>
#include <filesystem>

namespace sirui::pit {

using Json = nlohmann::json;
Series read_series(const Json& document);
Json write_series(const Series& series);
DayIdentity read_identity(const Json& document);
std::vector<StockRun> read_stocks(const Json& document);
Json write_day(const DailySummary& day);
DailySummary read_day(const Json& document);
Json write_result(const Result& result);
Json phase1_evidence(const std::filesystem::path& directory);
Json kernel_bootstrap_evidence(const std::filesystem::path& directory, const std::filesystem::path& daily_file);

namespace detail {
std::string sha256(std::string_view bytes);
std::string summary_digest(const DailySummary& day);
void validate_series(const Series& series);
void validate_identity(const DayIdentity& identity);
void add_coverage(Coverage& left, const Coverage& right);
Json write_coverage(const Coverage& coverage);
Coverage read_coverage(const Json& value);
std::uint64_t read_count(const Json& value);
void add_bin(Bin& left, const Bin& right, double scale);
}

}  // namespace sirui::pit
