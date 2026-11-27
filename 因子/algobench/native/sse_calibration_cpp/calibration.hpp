#pragma once

#include <functional>

#include "doris_stream.hpp"
#include "opening_candidates.hpp"
#include "opening_scored_orders.hpp"
#include "publication.hpp"
#include "../../experiments/szse344_cpp/opening_impacts.hpp"
#include "../../experiments/szse344_cpp/opening_replay.hpp"
#include "../szse_calibration_cpp/calibration.hpp"

namespace sse340 { struct F40Matching; }

namespace szse344 {
struct F40Matching;
struct F40CandidateOptions;
struct F40Episode;
}

namespace sse_calibration {

class StockWorkerSlots;

namespace fs = std::filesystem;
namespace feed = sirui::doris_stream;
namespace objects = sirui::publication;
using Json = nlohmann::json;
using sse340::Integer;
using szse_calibration::Days;
using szse_calibration::Observations;
using szse_calibration::Supports;
using szse_calibration::Values;
struct Scales {
    double wall, events, quantity, price, bbo, marketability;
    static Scales from_json(const Json&);
};
struct PathEdge { Integer source, target; double quality; bool causal; };
Values path_support(std::span<const PathEdge>, bool bottleneck);

inline constexpr std::string_view scope_sha =
    "4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666";
inline constexpr std::string_view full_dates_sha =
    "1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1";
inline constexpr std::array stage_names{"episode", "anchor", "cost", "match_1"};
inline constexpr std::array stage_quantiles{.99, .999, .05, .5};

struct StockDay {
    std::string date, code, input_sha;
    Integer tick;
    sse340::Window window;
    sse340::OpeningReplay replay;
    std::uint64_t retained_bytes() const;
};

struct ClockAxis {
    std::vector<Integer> observed, births, residuals;
};
using ChannelClocks = std::map<Integer, ClockAxis>;
ChannelClocks read_clocks(const Json& document, const std::string& date);
StockDay normalize(const feed::Stock&, const Json& phase, const ChannelClocks&, Integer tick,
                   sse340::OpeningWorkerSlots* idle_slots = nullptr);

struct Evaluation {
    std::shared_ptr<const sse340::OpeningPrestate> prestate;
    sse340::OpeningCandidateStock candidates;
    explicit Evaluation(const StockDay&);
};

struct StageParameters {
    Scales scales;
    double episode_wall = 3.11, search_wall = 3.11, maximum_price = INT32_MAX, penalty = 0;
    Integer episode_gap = INT32_MAX, search_gap = INT32_MAX;
    Json json() const;
    static StageParameters from_json(const Json&);
    void accept(std::size_t stage, const Json& quantiles);
};

Json kernel_observations(const StockDay&, const Evaluation&,
                         const sse340::OpeningScoreResources&);
Observations structural_observations(const StockDay&, const Evaluation&, const Scales&,
                                    const sse340::OpeningScoreResources&);
void collect_book_support(Observations&, const StockDay&, const Evaluation&, const Scales&,
                          sse340::OpeningWorkerSlots*);
// A fixed-upstream run can share the sorted passive legs across stages.
using F40Legs = std::optional<std::span<const sse340::F40Episode>>;

Observations f40_observations(const StockDay&, const Evaluation&, const StageParameters&,
                              std::size_t stage, const sse340::OpeningScoreResources&, Json& audit, bool selected, F40Legs legs = {});
bool same_f40_gates(const StageParameters&, const StageParameters&);
Integer f40_graph_reservation(const sse340::OpeningCandidateStock&, std::span<const sse340::F40Episode>,
    const sse340::F40CandidateOptions&, Integer maximum);
struct F40GraphStages {
    std::uint64_t scan_peak{}, fill_peak{}, solve_peak{}, returned_at_csr{}, returned_at_solve{};
};
sse340::F40Matching match_f40_staged(const sse340::OpeningCandidateStock&,
    std::span<const sse340::F40Episode>, const sse340::F40CandidateOptions&,
    szse_calibration::GraphPool&, sse340::OpeningWorkerSlots*, std::span<double>, F40GraphStages* = nullptr,
    StockWorkerSlots* scheduled_slots = nullptr, const std::function<void()>& before_long_assignment = {});
Observations admitted_f40_observations(const StockDay&, const Evaluation&, const StageParameters&,
    szse_calibration::GraphPool&, sse340::OpeningWorkerSlots*, Json& audit, bool selected,
    Observations* cost = nullptr, Json* cost_audit = nullptr, F40GraphStages* stages = nullptr,
    StockWorkerSlots* scheduled_slots = nullptr, F40Legs legs = {},
    const std::function<void()>& before_long_assignment = {});
Json kernel_values(const Json& kernel);

Json read_json(const fs::path& path);
Json read_verified(const Json& reference, const fs::path& root);
std::string hash(const Json&);
std::string hash_dates(std::span<const std::string>);
void verify_hash(const Json&, const char* field);
Json verify_runtime(const Json&);
Json verify_output(objects::ObjectStore&);
Json calibrate(const Json&, const fs::path& manifest);

}  // namespace sse_calibration
