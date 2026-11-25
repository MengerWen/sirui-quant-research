#pragma once

#include "doris_stream.hpp"
#include "opening_impacts.hpp"
#include "opening_replay.hpp"
#include "publication.hpp"

#include <array>
#include <cstdint>
#include <filesystem>
#include <map>
#include <memory>
#include <semaphore>
#include <span>
#include <string>
#include <vector>

namespace szse_calibration {

namespace fs = std::filesystem;
namespace source = sirui::doris_stream;
namespace publication = sirui::publication;
using Json = nlohmann::json;
using Values = std::vector<double>;
using Observations = std::map<std::string, Values>;
inline constexpr std::int64_t second = 1'000'000'000;
inline constexpr std::int64_t opening = (9 * 3600 + 30 * 60) * second;
inline constexpr std::int64_t horizon = 3'110'000'000;
inline constexpr double ln2 = 0x1.62e42fefa39efp-1;

struct StockDay {
    std::string date, code;
    std::int64_t midnight, tick;
    Json metadata, input;
    std::vector<szse344::Event> events;
    szse344::ReplayPlan replay;
};

struct Scales {
    double wall, events, quantity, price, bbo, marketability;
    static Scales from_json(const Json&);
};

struct Support {
    Values values, weights;
    std::int64_t eligible = 0;
};
struct PathEdge {
    std::int64_t source, target;
    double quality;
    bool causal;
};
using Supports = std::map<std::string, Support>;
using Days = std::map<std::string, std::vector<Supports>>;

struct StageParameters {
    double episode_wall = 3.11, search_wall = 3.11, maximum_price = INT32_MAX, penalty = 0;
    std::int64_t episode_gap = INT32_MAX, search_gap = INT32_MAX;
    Json json(const Scales&) const;
    static StageParameters from_json(const Json&);
};

StockDay normalize(const source::Stock&, const Json& metadata, std::int64_t tick,
                   std::span<const szse344::ChannelMessage> channel);
Json scale_contract();
using WorkerSlots = std::counting_semaphore<16>;
struct PreparedStock;
std::shared_ptr<const PreparedStock> prepare_stock(const StockDay&);
std::span<const std::uint8_t> stock_marketability(const PreparedStock&);
Json kernel_observations(const StockDay&, WorkerSlots* idle_slots = nullptr,
                         const PreparedStock* prepared = nullptr, std::int64_t workspace = 1LL << 30);
Json fit_scales(const Json& dates, std::span<const Json> rows);
Observations structural_observations(const StockDay&, const Scales&, std::int64_t workspace,
                                      WorkerSlots* idle_slots = nullptr, const PreparedStock* prepared = nullptr);
void collect_book_support(Observations&, const StockDay&, const Scales&, const szse344::OpeningPrestate&,
                          WorkerSlots* idle_slots = nullptr);
Values path_support(std::span<const PathEdge>, bool bottleneck);
class GraphPool;
Observations f40_observations(const StockDay&, const Scales&, const StageParameters&,
                              std::string_view stage, GraphPool&, Json& audit,
                              WorkerSlots* idle_slots = nullptr);
std::array<Observations, 4> fixed_f40_observations(const StockDay&, const Scales&,
        const std::array<StageParameters, 4>&, GraphPool&, std::array<Json, 4>& audit,
        WorkerSlots*, std::span<const std::uint8_t> marketable_orders);

Support stock_support(Values values);
Support merge_support(std::span<const Support* const> runs);
Supports reduce_observations(Observations observations);
Support reduce_days(const Days&, const std::string& support_id);
Values quantiles(const Support&, std::span<const double> probabilities);
Json quality(const Support&);
Json structural_groups(const Days&, const std::map<std::string, std::vector<Json>>& metadata);

Json read_json(const fs::path&);
std::string hash(const Json&);
Json read_verified(const Json& reference);
Json build_runtime(const Json& contract, Json kernel, Json structural, const Json& sources);
Json verify_runtime(const Json& document, const Json& kernel, const Json& structural);
Json verify_output(publication::ObjectStore&, const std::string& prefix);
Json calibrate(const Json&, const fs::path& manifest);

}  // namespace szse_calibration
