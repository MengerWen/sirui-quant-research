#include "calibration.hpp"
#include "graph_pool.hpp"

#include <bit>
#include <memory_resource>

// Extend the stock cursor at its existing batch-scoring and support-only
// reduction boundaries without exporting production-private layouts.
#include "../../experiments/szse344_cpp/opening_candidates.cpp"

namespace szse_calibration {
struct PreparedStock {
    std::shared_ptr<const szse344::OpeningPrestate> tape;
    szse344::StockColumns columns;
};

namespace {
szse344::CandidateOptions candidate_options(const StockDay& day, std::int64_t workspace, bool fifo) {
    return {horizon, -1, day.tick, workspace, .1, -1., false, fifo, fifo};
}

class DistanceMemory final : public std::pmr::memory_resource {
public:
    explicit DistanceMemory(std::uint64_t limit) : limit_(limit) {}

private:
    void* do_allocate(std::size_t bytes, std::size_t align) override {
        auto used = used_.load(std::memory_order_relaxed);
        do {
            if (bytes > limit_ - used)
                throw StructuralWorkspaceExceeded("kernel distances exceed stock workspace");
        } while (!used_.compare_exchange_weak(used, used + bytes, std::memory_order_relaxed));
        try {
            return std::pmr::new_delete_resource()->allocate(bytes, align);
        } catch (...) {
            used_.fetch_sub(bytes, std::memory_order_relaxed);
            throw;
        }
    }

    void do_deallocate(void* p, std::size_t bytes, std::size_t align) override {
        std::pmr::new_delete_resource()->deallocate(p, bytes, align);
        used_.fetch_sub(bytes, std::memory_order_relaxed);
    }

    bool do_is_equal(const std::pmr::memory_resource& other) const noexcept override { return this == &other; }

    const std::uint64_t limit_;
    std::atomic<std::uint64_t> used_{0};
};

class Distance {
    using Bin = std::pair<double, std::int64_t>;
    using Run = std::pmr::vector<Bin>;
    static constexpr std::size_t batch = 8192;

public:
    explicit Distance(std::pmr::memory_resource* memory) : memory_(memory), pending_(memory), repeated_(memory) {}

    void cache_repeated_values() { repeated_.resize(1024); }

    void add(double value, std::int64_t count = 1) {
        if (!std::isfinite(value)) missing_ += count;
        else if (value == 0) zero_ += count;
        else if (value > 0) {
            positive_ += count;
            if (repeated_.empty()) {
                queue(value, count);
            } else {
                const auto slot = ::mix_key(std::bit_cast<std::uint64_t>(value)) & (repeated_.size() - 1);
                auto& previous = repeated_[slot];
                if (previous.first == value) previous.second += count;
                else {
                    if (previous.second) queue(previous.first, previous.second);
                    previous = {value, count};
                }
            }
        } else throw std::logic_error("negative calibration distance");
    }

    void absorb(Distance& other) {
        positive_ += other.positive_;
        zero_ += other.zero_;
        missing_ += other.missing_;
        other.drain();
        for (auto& run : other.runs_)
            if (!run.empty()) insert(std::move(run));
    }

    Json summary() {
        Json median = nullptr;
        if (positive_ > 0) {
            double left = 0;
            std::int64_t count = 0;
            drain();
            Run ordered(memory_);
            for (auto& run : runs_)
                if (!run.empty()) ordered = combine(std::move(ordered), std::move(run));
            for (const auto& [value, frequency] : ordered) {
                count += frequency;
                if (count > (positive_ - 1) / 2 && left == 0) left = value;
                if (count > positive_ / 2) {
                    median = positive_ % 2 ? value : (left + value) / 2;
                    break;
                }
            }
        }
        return Json::array({median, positive_, zero_, missing_});
    }

private:
    void queue(double value, std::int64_t count) {
        if (!pending_.empty() && value == pending_.back().first) pending_.back().second += count;
        else pending_.emplace_back(value, count);
        if (pending_.size() == batch) flush();
    }

    void drain() {
        for (const auto& [value, count] : repeated_)
            if (count) queue(value, count);
        Run(memory_).swap(repeated_);
        flush();
    }

    Run combine(Run first, Run second) {
        if (first.empty()) return second;
        if (second.empty()) return first;
        Run merged(memory_);
        merged.reserve(std::max(first.size(), second.size()));
        auto a = first.begin(), b = second.begin();
        while (a != first.end() && b != second.end()) {
            if (a->first < b->first) merged.push_back(*a++);
            else if (b->first < a->first) merged.push_back(*b++);
            else {
                merged.emplace_back(a->first, a->second + b->second);
                ++a;
                ++b;
            }
        }
        merged.insert(merged.end(), a, first.end());
        merged.insert(merged.end(), b, second.end());
        return merged;
    }

    void insert(Run run) {
        // Runs of comparable size merge first. Frequency addition is integral.
        auto level = std::bit_width(run.size()) - 1;
        while (level < runs_.size() && !runs_[level].empty()) {
            run = combine(std::move(runs_[level]), std::move(run));
            level = std::max(level + 1, std::bit_width(run.size()) - 1);
        }
        while (runs_.size() <= level) runs_.emplace_back(memory_);
        runs_[level] = std::move(run);
    }

    void flush() {
        if (pending_.empty()) return;
        std::sort(pending_.begin(), pending_.end());
        Run run(memory_);
        for (const auto& bin : pending_) {
            if (run.empty() || run.back().first != bin.first) run.push_back(bin);
            else run.back().second += bin.second;
        }
        pending_.clear();
        insert(std::move(run));
    }

    std::pmr::memory_resource* memory_;
    Run pending_, repeated_;
    std::vector<Run> runs_;
    std::int64_t positive_ = 0, zero_ = 0, missing_ = 0;
};
}  // namespace

std::shared_ptr<const PreparedStock> prepare_stock(const StockDay& day) {
    const auto options = candidate_options(day, 64LL << 20, true);
    szse344::validate_candidate_options(options);
    auto tape = szse344::prepare_opening_prestate(day.events, day.replay, day.midnight, true);
    auto columns = szse344::prepare(day.events, day.replay, day.midnight, options,
                                    nullptr, false, false, true, tape.get());
    szse344::prepare_candidate_windows(columns, options);
    return std::make_shared<PreparedStock>(PreparedStock{std::move(tape), std::move(columns)});
}

std::span<const std::uint8_t> stock_marketability(const PreparedStock& stock) {
    return szse344::opening_marketable_orders(*stock.tape);
}

Scales Scales::from_json(const Json& values) {
    const auto get = [&](const char* key) {
        const auto value = values.at(key).get<double>();
        if (!std::isfinite(value) || value <= 0) throw std::invalid_argument(std::string("invalid kernel: ") + key);
        return value;
    };
    return {get("theta_wall_seconds"), get("theta_events"), get("theta_qty"), get("theta_price_ticks"),
            get("theta_bbo_ticks"), get("theta_marketability_ticks")};
}

Json kernel_observations(const StockDay& day, WorkerSlots* idle_slots, const PreparedStock* prepared,
                         std::int64_t workspace) {
    using namespace szse344;
    enum Axis { bbo, events, marketability, price, quantity, wall };
    DistanceMemory memory(workspace / 2);
    const auto empty_distances = [&] {
        return std::array{Distance(&memory), Distance(&memory), Distance(&memory),
                          Distance(&memory), Distance(&memory), Distance(&memory)};
    };
    auto distances = empty_distances();
    if (!day.events.empty()) {
        const auto options = candidate_options(day, 64LL << 20, false);
        StockColumns owned;
        if (!prepared) {
            validate_candidate_options(options);
            owned = prepare(day.events, day.replay, day.midnight, options);
            prepare_candidate_windows(owned, options);
        }
        const auto& stock = prepared ? prepared->columns : owned;
        using Counters = std::pmr::vector<std::int64_t>;
        struct Part {
            decltype(distances) axes;
            Counters event_bins, wall_bins;
            double last_quantity = missing, last_log = missing;
        };
        std::array<std::optional<Part>, 16> parts;
        const auto wide = count_window_pairs(stock) >= 250'000;
        const auto event_bins = wide ? std::min<std::size_t>(262'144, day.events.size() * 2) : 0;
        const auto wall_bins = wide && stock.aligned_clock ? horizon / CandidateCursor::clock_tick_ns + 1 : 0;
        with_prepared_candidate_cursor(stock, options, [&](CandidateCursor& outer) {
            const auto worker_limit = std::clamp<std::int64_t>(workspace / (8LL << 20), 1, 16);
            score_cancel_shards(outer.p, idle_slots, worker_limit,
                "calibration_kernel_workers", [&](auto begin, auto end, auto, std::size_t worker) {
                    if (!parts[worker]) {
                        parts[worker].emplace(Part{empty_distances(), Counters(event_bins, &memory),
                                                   Counters(wall_bins, &memory)});
                        // Keep exact frequencies for recurring distances before sorting.
                        if (wide)
                            for (const auto axis : {bbo, marketability, price, quantity})
                                parts[worker]->axes[axis].cache_repeated_values();
                    }
                    auto& part = *parts[worker];
                    auto& local = part.axes;
                    CandidateCursor cursor(outer.p, stock.aligned_clock ? CandidateCursor::aligned_clock_seconds() : nullptr);
                    cursor.monotone_identity = stock.monotone_identity;
                    cursor.cancel = begin;
                    cursor.stop = end;
                    while (cursor.cancel < cursor.stop) {
                        CandidateCounts counts{};
                        cursor.advance(65536, counts.data(), [&](const CandidateRow& edge, std::int64_t) {
                            const auto& x = edge.values;
                            if (x[6] < static_cast<double>(event_bins)) ++part.event_bins[static_cast<std::size_t>(x[6])];
                            else local[events].add(x[6]);
                            if (x[0] != part.last_quantity) {
                                part.last_quantity = x[0];
                                part.last_log = std::log1p(x[0]);
                            }
                            local[quantity].add(part.last_log);
                            if (wall_bins) ++part.wall_bins[std::abs(edge.clock_delta)];
                            else local[wall].add(x[5]);
                            if (edge.flags & (1U << 6)) {
                                local[bbo].add(x[12]);
                                local[price].add(x[2]);
                            } else {
                                local[marketability].add(x[4]);
                            }
                        });
                    }
                    return true;
                });
        });
        // Each count has an exact integral weight. The final merge follows
        // ascending distance and does not depend on the dispatch schedule.
        const auto* seconds = wall_bins ? CandidateCursor::aligned_clock_seconds() : nullptr;
        for (auto& part : parts) {
            if (!part) continue;
            for (std::size_t i = 0; i < part->event_bins.size(); ++i)
                if (part->event_bins[i]) distances[events].add(static_cast<double>(i), part->event_bins[i]);
            for (std::size_t i = 0; i < part->wall_bins.size(); ++i)
                if (part->wall_bins[i]) distances[wall].add(seconds[i], part->wall_bins[i]);
            for (std::size_t i = 0; i < distances.size(); ++i) distances[i].absorb(part->axes[i]);
            part.reset();
        }
    }
    // fit enumerates the lexicographically sorted contract keys.
    Json row = Json::array({day.date, day.code});
    for (auto& distance : distances) row.push_back(distance.summary());
    return row;
}

Values path_support(std::span<const PathEdge> edges, bool bottleneck) {
    struct Node {
        std::size_t parent;
        std::size_t nodes = 0, edges = 0;
        double minimum = 1.0;
        std::uint8_t incoming = 0, outgoing = 0;
        bool valid = true;
    };
    struct Endpoint { std::int64_t id; std::size_t position; };
    std::vector<Node> graph;
    std::vector<std::size_t> ranks(2 * edges.size());
    {
        std::vector<Endpoint> endpoints;
        endpoints.reserve(ranks.size());
        for (std::size_t i = 0; i < edges.size(); ++i) {
            endpoints.push_back({edges[i].source, 2 * i});
            endpoints.push_back({edges[i].target, 2 * i + 1});
        }
        std::sort(endpoints.begin(), endpoints.end(), [](auto a, auto b) { return a.id < b.id; });
        std::size_t nodes = !endpoints.empty();
        for (std::size_t i = 1; i < endpoints.size(); ++i) nodes += endpoints[i].id != endpoints[i - 1].id;
        graph.reserve(nodes);
        for (std::size_t i = 0; i < endpoints.size(); ++i) {
            if (!i || endpoints[i].id != endpoints[i - 1].id) graph.push_back({graph.size()});
            ranks[endpoints[i].position] = graph.size() - 1;
        }
    }
    const auto root = [&](auto id) {
        while (graph[id].parent != id) {
            auto& parent = graph[id].parent;
            parent = graph[parent].parent;
            id = parent;
        }
        return id;
    };
    for (std::size_t i = 0; i < ranks.size(); i += 2) {
        const auto from = ranks[i], to = ranks[i + 1];
        graph[from].outgoing += graph[from].outgoing < 2;
        graph[to].incoming += graph[to].incoming < 2;
        const auto a = root(from), b = root(to);
        graph[std::max(a, b)].parent = std::min(a, b);
    }
    for (std::size_t i = 0; i < graph.size(); ++i) ++graph[root(i)].nodes;
    for (std::size_t i = 0; i < edges.size(); ++i) {
        const auto& edge = edges[i];
        const auto from = ranks[2 * i], to = ranks[2 * i + 1];
        auto& component = graph[root(from)];
        ++component.edges;
        component.valid &= graph[from].outgoing == 1 && graph[to].incoming == 1;
        if (bottleneck) {
            component.valid &= edge.causal && edge.quality > 0 && edge.quality <= 1;
            component.minimum = std::min(component.minimum, edge.quality);
        }
    }
    Values result;
    for (const auto& node : graph) {
        if (node.valid && node.edges >= (bottleneck ? 2 : 1) && node.edges + 1 == node.nodes)
            result.push_back(bottleneck ? node.minimum : static_cast<double>(node.edges));
    }
    return result;
}
}  // namespace szse_calibration

namespace szse344 {
namespace {
class CalibrationBboProfile {
    struct Chase {
        double price = -1.0, value = 0.0;
    };

public:
    std::array<double, 2> amplitudes(const ResponseProfile& profile, const PairResponseInput& row,
        double score, const CandidateStock& stock, const NumpyLoop& expm1) {
        const auto directed = row.directed_price;
        const auto old = stock.floating[StockColumns::remaining_before][row.cancel];
        const auto next = stock.floating[StockColumns::submit_qty][row.replacement];
        const auto reduction = std::isfinite(old) && old > 0 && std::isfinite(next) && next >= 0
            ? std::max(old - next, 0.0) / old : 0.0;
        const auto retreat = std::max(price_.get(std::isfinite(directed) ? std::max(-directed, 0.0) : 0.0, profile.price),
                                      quantity_.get(reduction, profile.quantity));
        double chase = 0.0;
        if (directed > 0) {
            auto& entry = chase_[mix_key(std::bit_cast<std::uint64_t>(directed)) & (chase_.size() - 1)];
            if (entry.price != directed)
                entry = {directed, bbo_price_amplitude(directed, profile.price, &expm1)};
            chase = entry.value;
        }
        return {std::clamp(score * chase, 0.0, 1.0), std::clamp(score * retreat, 0.0, 1.0)};
    }

private:
    std::array<Chase, 256> chase_{};
    SaturationCache<64> price_;
    SaturationCache<1024> quantity_;
};

// Calibration needs only the maximum per directional quote. Reuse the
// production quote windows and rounded product bounds without retaining
// replacement identities or a matching graph.
class CalibrationBboSupport {
    struct PriorActions {
        std::size_t rank = std::numeric_limits<std::size_t>::max();
        bool buy = false;
        std::array<BboActionCandidate, 2> strongest{};
    };
    static constexpr std::size_t action_cache_size = 1024;

public:
    CalibrationBboSupport(const BboSpec& spec, const std::array<BboQuoteAxis, 2>& axes,
                          std::span<const std::int32_t> positions, const BboQuoteWindows& windows,
                          const std::array<std::vector<BboActionRange>, 2>& ranges,
                          const std::vector<std::int64_t>& order_ids, const std::vector<std::int64_t>& submit_sequences,
                          std::int64_t action_slots)
        : best(2 * spec.events), spec_(spec), axes_(axes), positions_(positions), windows_(windows), ranges_(ranges),
          order_ids_(order_ids), submit_sequences_(submit_sequences), kernel_(axes, positions, action_slots),
          prior_(ranges[0].empty() ? 0 : action_cache_size) {
        for (std::size_t side = 0; side < axes.size(); ++side)
            tiles_[side].resize((axes[side].ranks.size() + bbo_sweep::tile_width - 1) / bbo_sweep::tile_width);
    }

    void collect(const PairResponseInput& row, std::int64_t old, std::int64_t time, std::int64_t sequence,
                 bool buy, bool cancelled_first, const std::array<double, 2>& amplitude) {
        if (std::tie(old, time, sequence) != std::tie(old_, time_, sequence_)) {
            flush();
            old_ = old;
            time_ = time;
            sequence_ = sequence;
            buy_ = buy;
            cancelled_first_ = cancelled_first;
            rank_ = cancelled_first ? row.cancel : row.replacement;
        }
        // All candidates with this action have identical eligible quotes and
        // weights. Only the two largest rounded amplitudes can set support.
        for (std::size_t i = 0; i < amplitude.size(); ++i)
            maximum_[i] = std::max(maximum_[i], amplitude[i]);
    }

    void flush() {
        if (!(maximum_[0] > 0 || maximum_[1] > 0)) return;
        auto amplitude = std::exchange(maximum_, {});
        const bool quote_side = buy_ == spec_.own;
        const auto window = windows_.action(quote_side, cancelled_first_, rank_);
        const auto& axis = axes_[quote_side];
        const auto clipped = opening_cpp::OpeningBboWindow::clip_times(axis.timestamps, window,
            spec_.submit_timestamps[old_], spec_.terminal_timestamps[old_]);
        if (clipped.first == clipped.last) return;
        auto& tiles = tiles_[quote_side];
        const auto lower = [&](std::size_t tile) { return &tiles[tile]; };
        if ((clipped.first != window.first || clipped.last != window.last)
            && opening_cpp::OpeningBboWindow::covered(clipped, amplitude, lower)) return;
        const auto& ranges = ranges_[cancelled_first_];
        const auto* range = ranges.empty() ? nullptr : &ranges[rank_];
        if (!prior_.empty() && !cancelled_first_ && sequence_ == submit_sequences_[rank_]) {
            auto& prior = prior_[rank_ % action_cache_size];
            if (prior.rank != rank_ || prior.buy != buy_) prior = {rank_, buy_, {}};
            const BboActionCandidate candidate{old_, amplitude, 1};
            unsigned covered = 0;
            for (const auto& previous : prior.strongest)
                covered |= previous.covered_amplitudes(
                    candidate, spec_, order_ids_.data(), time_, sequence_, buy_, range);
            for (std::size_t i = 0; i < amplitude.size(); ++i) {
                if (covered & (1U << i)) amplitude[i] = 0;
                else if (amplitude[i] > prior.strongest[i].amplitude[i]) prior.strongest[i] = candidate;
            }
            if (!(amplitude[0] > 0 || amplitude[1] > 0)) return;
        }
        kernel_.consume(spec_, {}, old_, time_, sequence_, buy_, amplitude, range, &window, true, lower,
            [&](std::int64_t event, const auto&, double value, auto, auto) {
                auto& previous = best[(buy_ ? 0 : spec_.events) + event];
                if (value <= previous) return;
                const auto rank = static_cast<std::size_t>(positions_[event]);
                if (previous == 0) tiles[rank / bbo_sweep::tile_width].insert(rank % bbo_sweep::tile_width, value);
                previous = value;
            });
    }

    szse_calibration::Values best;

private:
    BboSpec spec_;
    const std::array<BboQuoteAxis, 2>& axes_;
    std::span<const std::int32_t> positions_;
    const BboQuoteWindows& windows_;
    const std::array<std::vector<BboActionRange>, 2>& ranges_;
    const std::vector<std::int64_t>& order_ids_;
    const std::vector<std::int64_t>& submit_sequences_;
    OpeningBboWindow kernel_;
    std::vector<PriorActions> prior_;
    std::array<std::vector<bbo_sweep::IncumbentTile>, 2> tiles_;
    std::int64_t old_ = -1, time_ = 0, sequence_ = 0;
    std::size_t rank_ = 0;
    bool buy_ = false, cancelled_first_ = false;
    std::array<double, 2> maximum_{};
};

// These are the two frozen calibration signatures. The residual price-free
// scan also supplies the two own/opposite BBO support collectors.
std::array<OpeningPairWinners, 2> structural_pairs(
        const szse_calibration::StockDay& day, const szse_calibration::Scales& scales,
        const szse_calibration::PreparedStock& prepared, std::int64_t workspace, szse_calibration::Values& support,
        szse_calibration::WorkerSlots* idle_slots) {
    const CandidateOptions options{szse_calibration::horizon, -1, day.tick, workspace / 4, .1, -1.,
                                   false, true, true};
    const auto& stock = prepared.columns;
    const std::array<Signature, 2> signatures{{
        {scales.wall, scales.events, scales.quantity, scales.price, 1., 1., 1., 1., -1., scales.marketability, 0, 2, 1},
        {scales.wall, scales.events, scales.quantity, scales.price, 1., 1., 1., 1., .1, scales.marketability, 0, 1, 0},
    }};
    const auto moves = opening_bbo_moves(day.events, day.replay, day.midnight, prepared.tape.get());
    std::vector<std::int64_t> time, seq;
    std::vector<double> bid, ask, delta, strength;
    std::vector<std::uint8_t> changed, limit;
    for (const auto& move : moves) {
        time.push_back(move.timestamp);
        seq.push_back(move.sequence);
        bid.push_back(static_cast<double>(move.bid));
        ask.push_back(static_cast<double>(move.ask));
        delta.push_back(static_cast<double>(move.delta));
        strength.push_back(move.strength);
        changed.push_back(move.bid_changed);
    }
    if (!std::is_sorted(time.begin(), time.end())) throw std::invalid_argument("BBO timestamps must be ordered");
    for (const auto value : stock.kind) limit.push_back(value == static_cast<int>(OrderType::limit) + 1);
    const auto& submit_sequences = stock.integer[StockColumns::submit_seq];
    const std::vector<double> submit_seq(submit_sequences.begin(), submit_sequences.end());
    std::vector<double> terminal_seq;
    for (const auto value : stock.terminal_sequence) terminal_seq.push_back(value < 0 ? missing : static_cast<double>(value));
    const ResponseProfile profile{scales.price, 1., 1., 1., static_cast<double>(day.tick), 0,
                                  nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr};
    std::array<BboSpec, 2> bbo_specs;
    for (std::size_t i = 0; i < bbo_specs.size(); ++i) {
        bbo_specs[i] = {1, static_cast<std::int64_t>(i), static_cast<std::int64_t>(moves.size()), i == 0,
            true, workspace / 16, scales.wall, scales.events, 1., 0., time.data(), seq.data(),
            stock.integer[StockColumns::submit_time].data(), stock.terminal_time.data(), bid.data(), ask.data(),
            delta.data(), strength.data(), submit_seq.data(), terminal_seq.data(),
            stock.floating[StockColumns::submit_price].data(), changed.data(), limit.data(), &profile};
    }
    std::array<BboQuoteAxis, 2> quote_axes;
    std::vector<std::int32_t> quote_positions;
    if (moves.size() > static_cast<std::size_t>(INT32_MAX))
        throw szse_calibration::StructuralWorkspaceExceeded("BBO quotes exceed native ranks");
    quote_positions.reserve(moves.size());
    for (std::size_t i = 0; i < changed.size(); ++i) {
        auto& axis = quote_axes[changed[i]];
        axis.monotone_sequence &= axis.ranks.empty() || seq[axis.ranks.back()] <= seq[i];
        quote_positions.push_back(static_cast<std::int32_t>(axis.ranks.size()));
        axis.timestamps.push_back(time[i]);
        axis.ranks.push_back(i);
    }
    std::int64_t max_quotes = 0;
    for (const auto& axis : quote_axes) {
        std::size_t first = 0;
        for (std::size_t last = 0; last < axis.timestamps.size(); ++last) {
            const auto lower = bbo_sweep::window_start(axis.timestamps[last], bbo_lookback_ns);
            while (axis.timestamps[first] < lower) ++first;
            max_quotes = std::max(max_quotes, static_cast<std::int64_t>(last - first + 1));
        }
    }
    const BboQuoteWindows windows(changed, time, stock.integer[StockColumns::submit_time],
                                  stock.integer[StockColumns::cancel_time], options.wall_limit_ns);
    const auto& submit_times = stock.integer[StockColumns::submit_time];
    const auto& cancel_times = stock.integer[StockColumns::cancel_time];
    const auto& cancel_sequences = stock.integer[StockColumns::cancel_seq];
    const auto range_bytes = (submit_times.size() + cancel_times.size())
        * (sizeof(BboActionRange) + sizeof(std::size_t)) + moves.size() * 8 * sizeof(std::int64_t);
    std::array<std::vector<BboActionRange>, 2> ranges;
    if (max_quotes >= static_cast<std::int64_t>(bbo_sweep::tile_width)
        && range_bytes <= static_cast<std::uint64_t>(workspace / 16)) {
        ranges[0] = bbo_action_ranges(bbo_specs[0], submit_times);
        ranges[1] = bbo_action_ranges(bbo_specs[0], cancel_times);
    }
    const auto earliest_own = earliest_bbo_quotes(bbo_specs[0], stock, options.wall_limit_ns, quote_axes);
    const auto earliest_opposite = earliest_bbo_quotes(bbo_specs[1], stock, options.wall_limit_ns, quote_axes);
    const NumpyLoop exp{algobench::svml::vector_unary<__svml_exp8_ha>, nullptr, nullptr, 0, 0};
    const NumpyLoop expm1{algobench::svml::vector_unary<__svml_expm18_ha>, nullptr, nullptr, 0, 0};
    const BboMath math{&exp, &exp, &expm1};
    using Winners = std::array<OpeningPairWinners, 2>;
    struct BboWorker {
        std::array<std::optional<CalibrationBboSupport>, 2> windowed;
        std::array<std::optional<BboGeometry>, 2> geometry;
        std::array<std::optional<BboState>, 2> scalar;
        bool initialized = false;
        CalibrationBboProfile profile;
    };
    std::array<BboWorker, 16> bbo_workers;
    const auto quote_bytes = static_cast<std::int64_t>(moves.size()) * 4 * static_cast<std::int64_t>(sizeof(double));
    const auto worker_limit = std::clamp<std::int64_t>(
        workspace / (std::int64_t{64} * 1024 * 1024 + 2 * quote_bytes), 1, 16);
    std::array<OpeningPairWinners, 2> winners{};
    with_prepared_candidate_cursor(stock, options, [&](CandidateCursor& outer) {
        const auto sharded = score_cancel_shards(outer.p, idle_slots, worker_limit,
            "calibration_f42_workers", [&](auto begin, auto end, auto workers, std::size_t worker) {
            Winners local{};
            if (begin == end) return local;
            const auto retained_ranges = (ranges[0].capacity() + ranges[1].capacity()) * sizeof(BboActionRange);
            const auto budget = (workspace - static_cast<std::int64_t>(retained_ranges)
                - (workers > 1 ? quote_bytes : 0)) / workers;
            const auto available = budget / 4;
            const bool use_windows = max_quotes <= available / 48;
            auto& state = bbo_workers[worker];
            if (!state.initialized) {
                const auto action_slots = max_quotes >= static_cast<std::int64_t>(bbo_sweep::tile_width)
                    ? OpeningBboWindow::choose_action_cache(max_quotes, 1, 1, available) : 0;
                for (std::size_t i = 0; i < bbo_specs.size(); ++i) {
                    auto spec = bbo_specs[i];
                    spec.cache_budget = use_windows ? available : budget / 16;
                    if (use_windows)
                        state.windowed[i].emplace(spec, quote_axes, quote_positions, windows, ranges,
                            stock.integer[StockColumns::order_id], submit_sequences, action_slots);
                    else {
                        state.geometry[i].emplace(spec, math);
                        state.scalar[i].emplace(spec, *state.geometry[i]);
                        state.scalar[i]->graph.admit = [worker_state = &state, budget](std::int64_t bytes) {
                            std::int64_t used = 0;
                            for (std::size_t j = 0; j < worker_state->scalar.size(); ++j)
                                used += worker_state->scalar[j]->retained() + worker_state->geometry[j]->retained();
                            if (bytes > budget - used)
                                throw szse_calibration::StructuralWorkspaceExceeded(
                                    "BBO calibration support exceeds worker budget");
                        };
                    }
                }
                state.initialized = true;
            }
            with_prepared_candidate_cursor(stock, options, [&](CandidateCursor& cursor) {
                cursor.cancel = begin;
                cursor.stop = end;
                scan_opening_pair_rows(cursor, signatures, local[0].counts,
                    [&](const OpeningScoreCandidate& candidate, const auto& scores, std::size_t i, double, double, double) {
                        const auto chain = score_at_row(scores[0], i);
                        const auto residual = score_at_row(scores[1], i);
                        consume_chain_link(local[0], stock, candidate, chain, true);
                        consume_chain_link(local[1], stock, candidate, residual, true);
                        const auto& response = candidate.response;
                        const auto cancelled = cancel_times[response.cancel];
                        const auto submitted = submit_times[response.replacement];
                        const auto action = std::min(cancelled, submitted);
                        const std::array eligible{earliest_own[response.cancel] <= action,
                                                  earliest_opposite[response.cancel] <= action};
                        if (!eligible[0] && !eligible[1]) return;
                        if (use_windows) {
                            const auto old = stock.integer[StockColumns::cancel_owner][response.cancel];
                            if (!(std::isfinite(residual.score) && residual.score > 0 && limit[old]
                                  && bbo_specs[0].old_price[old] > 0) || submit_times[old] == INT64_MIN) return;
                            const auto amplitude = state.profile.amplitudes(profile, response, residual.score, cursor.p, expm1);
                            if (!(amplitude[0] > 0 || amplitude[1] > 0)) return;
                            const auto sequence = std::min(cancel_sequences[response.cancel],
                                                           submit_sequences[response.replacement]);
                            for (std::size_t factor = 0; factor < eligible.size(); ++factor)
                                if (eligible[factor])
                                    state.windowed[factor]->collect(response, old, action, sequence,
                                        stock.side[old] == 1, cancelled <= submitted, amplitude);
                            return;
                        }
                        CandidateRow row{};
                        row.cancel = response.cancel;
                        row.replacement = response.replacement;
                        row.values[5] = response.delta_time;
                        row.values[9] = response.directed_price;
                        for (std::size_t factor = 0; factor < eligible.size(); ++factor)
                            if (eligible[factor]) state.scalar[factor]->consume(row, residual, cursor.p);
                    }, 0.0);
            });
            return local;
        });
        for (const auto& part : sharded.second) {
            for (std::size_t i = 0; i < winners.size(); ++i) {
                auto& output = winners[i].rows;
                auto first = part[i].rows.begin();
                const auto last = part[i].rows.end();
                if (first != last && !output.empty() && output.back().cancel_sequence == first->cancel_sequence) {
                    auto& previous = output.back();
                    const auto tie = [](const auto& row) {
                        return std::tie(row.delta_seconds, row.new_order_sequence, row.new_order_id);
                    };
                    if (first->scores[3] > previous.scores[3]
                        || (first->scores[3] == previous.scores[3] && tie(*first) < tie(previous)))
                        previous = *first;
                    ++first;
                }
                output.insert(output.end(), first, last);
            }
        }
    });
    for (std::size_t i = 0; i < bbo_specs.size(); ++i) {
        szse_calibration::Values best;
        for (auto& state : bbo_workers) {
            if (!state.initialized) continue;
            if (state.windowed[i]) state.windowed[i]->flush();
            auto& local = state.windowed[i] ? state.windowed[i]->best : state.scalar[i]->best;
            if (best.empty()) best = std::move(local);
            else std::transform(best.begin(), best.end(), local.begin(), best.begin(),
                                [](double a, double b) { return std::max(a, b); });
        }
        for (const auto value : best) if (value > 0) support.push_back(value);
    }
    return winners;
}
}  // namespace
}  // namespace szse344

namespace szse_calibration {
Observations structural_observations(const StockDay& day, const Scales& scales, std::int64_t workspace,
                                      WorkerSlots* idle_slots, const PreparedStock* prepared) {
    Observations result{{"f16.queue_improvement_ratio", {}}, {"f16.price_priority_ticks", {}},
        {"f31.bottleneck_quality", {}}, {"lambda42.best_R", {}}, {"f85.two_sided_best_depth", {}},
        {"lambda_RV.v32", {}}, {"p03.depletion", {}}};
    if (day.events.empty()) return result;
    const auto owned = prepared ? nullptr : prepare_stock(day);
    if (!prepared) prepared = owned.get();
    const auto winners = szse344::structural_pairs(day, scales, *prepared, workspace,
                                                   result.at("lambda42.best_R"), idle_slots);
    for (const auto& row : winners[1].rows) {
        const auto old = row.old_queue_ahead, next = row.new_queue_ahead;
        if (old < 0 || next < 0 || !std::isfinite(row.directed_price_ticks)) continue;
        if (row.directed_price_ticks > 0)
            result.at("f16.price_priority_ticks").push_back(row.directed_price_ticks);
        if (row.directed_price_ticks == 0 && old > next)
            result.at("f16.queue_improvement_ratio").push_back(static_cast<double>(old - next) / old);
    }
    std::vector<PathEdge> paths;
    for (const auto& row : winners[0].rows) paths.push_back({row.old_order_id, row.new_order_id,
        row.scores[3], row.cancel_sequence < row.new_order_sequence});
    result["f31.bottleneck_quality"] = path_support(paths, true);
    collect_book_support(result, day, scales, *prepared->tape, idle_slots);
    return result;
}
}  // namespace szse_calibration
