#pragma once
#include <array>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <limits>
#include <map>
#include <optional>
#include <string>
#include <vector>
#include "json.hpp"

namespace eval_core {
using Json = nlohmann::ordered_json;
using Day = std::string;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();
constexpr auto dev_end = "2025-09-30";

struct Stamp {
    Day date;
    int minute{}; // HHMM, Beijing exchange clock
    int second{}; // optional sub-minute time (0..59)
    auto operator<=>(const Stamp&) const = default;
};
struct Key {
    Stamp time;
    std::string code;
    auto operator<=>(const Key&) const = default;
};
struct Signal { Key key; double score{missing}; };
struct Panel {
    Key key;
    Stamp label_time; // when the forward label is actually observable
    double bid{missing}, ask{missing}, bid_size{missing}, ask_size{missing};
    double lower{missing}, upper{missing};
    std::optional<bool> halted;
    Day industry_date;
    std::string industry, regime;
    std::vector<double> styles;
    double volatility{missing}, liquidity{missing}, market_cap{missing};
    double forward_return{missing}; // on a common, executable holding horizon
};
struct Input {
    std::vector<Day> calendar; // official trading days, including predecessor
    std::vector<Signal> signals;
    std::vector<Panel> panel;
};
struct Config {
    bool tail_window{true};
    double fee{0.0003}, impact{0.001}, max_participation{0.1};
    double session_seconds{14400}, reference_tau{60};
    std::vector<double> q_grid{10000, 100000, 1000000, 10000000, 100000000};
    std::vector<double> tau_grid{60, 300, 1800};
    std::uint64_t seed{20261207};
    std::size_t placebo_repetitions{32};
};
struct Position {
    Key key;
    bool halt_known{}, buyable{}, sellable{}, industry_known{};
    std::array<double,3> score{}, weight{};
};
struct Realized {
    Stamp decision, observed;
    std::array<double,3> returns{}, ic{}, turnover{};
    std::array<std::size_t,3> valid{}, missing_count{};
    std::vector<Position> positions;
    std::vector<Panel> rows;
};
struct Daily {
    Day date;
    std::array<double,3> returns{}, ic{}, turnover{};
};
struct Result {
    std::vector<Position> positions;
    std::vector<Realized> cohorts;
    std::vector<Daily> daily;
};
struct CausalGate { bool passed{}; double max_abs_diff{}; std::size_t comparisons{}; };
struct PlaceboGate { bool passed{}; double ic{missing}; double tstat{missing}; std::size_t n{}; };
using Evaluator = std::function<Result(const Input&, const Config&, const Stamp&)>;
bool tail_minute(int minute);
bool tradeable(const Panel&, bool buy);
void validate(const Input&);
void validate_config(const Config&);
Result evaluate(const Input&, const Config&, const Stamp& cutoff = {dev_end,2359,59});
CausalGate causal_gate(const Input&, const Config&, Evaluator engine = evaluate);
std::array<PlaceboGate,2> placebo_gates(const Input&, const Config&);
Json attribution(const Result&);
Json conditional_slices(const Result&);
Json regime_decay(const Result&, const std::string& rule, const std::string& valid_when);
Json capacity_surface(const Result&, const Config&);
Json audit_invariants();
Json evidence_card(const Input&, const Config&, const Json& metadata);
Input read_input(const Json& manifest, const std::filesystem::path& root);
Config parse_config(const Json&);
void write_json(const std::filesystem::path&, const Json&);
} // namespace eval_core
