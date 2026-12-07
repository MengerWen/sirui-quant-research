#pragma once

#include <json.hpp>
#include <filesystem>
#include <string>
#include <vector>
#include <array>
#include <string_view>

namespace research_os {
using Json = nlohmann::json;
namespace fs = std::filesystem;
using Matrix = std::vector<std::vector<double>>;

inline constexpr std::array<std::string_view, 5> sources{
    "l2_orderbook", "l1_bar", "fundamental_pit", "cross_asset", "composite"};
inline constexpr std::array<std::string_view, 5> horizons{
    "intraday_sec_min", "intraday_session", "overnight_t1", "multi_day_2_10", "swing_10p"};
inline constexpr std::array<std::string_view, 5> channels{
    "twap_vwap", "active_limit", "passive_queue", "auction", "inventory_t0"};
inline constexpr std::array<std::string_view, 5> roles{
    "alpha", "risk", "cost_execution", "capacity", "structural_diagnostic"};
inline constexpr std::array<std::string_view, 3> axes{"horizon_bucket", "execution_channel", "role"};
inline constexpr std::array<std::string_view, 2> quadrants{"explore", "exploit"};

Json parse_json(std::string_view text);
Json read_json(const fs::path& path);
void validate_card(const Json& card);
std::vector<double> eigenvalues(Matrix matrix);
double effective_tests(const std::vector<double>& spectrum);
double expected_max_sharpe(double n_eff, double sigma);
double deflated_sharpe(double sr, double benchmark, std::size_t observations,
                       double skewness, double kurtosis);
Json statistics(const std::vector<Json>& cards);
Json coverage(const std::vector<Json>& cards);

// Registry is the authoritative ordered collection; ledger is its checked projection.
struct State {
    std::vector<Json> cards;
    std::vector<Json> hypotheses;
};
State load_state(const fs::path& root);
bool ingest(const fs::path& root, const Json& card);
std::string dashboard(const State& state, const fs::path& state_dir = {});
void write_dashboard(const fs::path& output, const State& state, const fs::path& state_dir);
}
