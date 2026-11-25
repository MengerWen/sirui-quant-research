#include "stream_reductions.hpp"

// Compile the shared ABI once and reuse its compensated sums and heap order.
#include "../calibration_merge_support.cpp"
#include "../object_publication/internal.hpp"

#include <bit>
#include <fstream>
#ifdef __linux__
#include <linux/magic.h>
#include <sys/vfs.h>
#endif

namespace szse_calibration {
namespace {
struct Entry { double value, weight; };
static_assert(sizeof(Entry) == 2 * sizeof(double) && std::endian::native == std::endian::little);

}  // namespace

std::uint64_t temporary_support_limit(std::uint64_t spill_bytes, [[maybe_unused]] std::uint64_t memory_backed_bytes) {
#ifdef __linux__
    if (spill_bytes == 0) return 0;
    struct statfs filesystem{};
    if (statfs(fs::temp_directory_path().c_str(), &filesystem) != 0)
        throw std::runtime_error("cannot inspect filesystem for exact calibration support");
    // tmpfs/ramfs 的暂存仍占作业内存，只能用支持量预算中的另一份八分之一。
    if (filesystem.f_type == TMPFS_MAGIC || filesystem.f_type == RAMFS_MAGIC)
        return std::min(spill_bytes, memory_backed_bytes);
#endif
    return spill_bytes;
}

struct DailySupportRuns::Storage {
    struct Run {
        Support memory;
        std::uint64_t offset;
        std::size_t size;
        std::int64_t eligible;
        double total;
        bool spilled;
    };
    SupportBudget& budget;
    std::map<std::string, std::vector<Run>> runs;
    std::unique_ptr<publication::detail::Scratch> scratch;
    std::ofstream spill;
    fs::path spill_path;
    std::uint64_t resident = 0, disk = 0;

    explicit Storage(SupportBudget& budget) : budget(budget) {}
    ~Storage() {
        budget.resident_ -= resident;
        budget.disk_ -= disk;
    }

    void admit(std::uint64_t bytes) {
        const auto remaining = budget.disk_limit_ - budget.disk_;
        if (bytes > remaining)
            throw std::length_error("exact calibration support exceeds temporary storage budget (required=" +
                std::to_string(bytes) + ", remaining=" + std::to_string(remaining) + ")");
        if (!scratch) {
            scratch = std::make_unique<publication::detail::Scratch>(fs::temp_directory_path());
            spill_path = scratch->path() / "daily-support.bin";
            spill.open(spill_path, std::ios::binary);
            spill.exceptions(std::ios::badbit | std::ios::failbit);
        }
        if (bytes > fs::space(scratch->path()).available)
            throw std::length_error("insufficient temporary storage for exact calibration support");
        disk += bytes;
        budget.disk_ += bytes;
    }
};

DailySupportRuns::DailySupportRuns(SupportBudget& budget) : storage_(std::make_unique<Storage>(budget)) {}

DailySupportRuns::~DailySupportRuns() = default;

void DailySupportRuns::append(const std::string& id, Support run) {
    if (run.values.empty()) return;
    const auto size = run.values.size();
    const auto eligible = run.eligible;
    const auto bytes = size * sizeof(Entry);
    auto& storage = *storage_;
    if (bytes <= storage.budget.resident_limit_ - storage.budget.resident_) {
        auto compact = Support{Values(run.values.begin(), run.values.end()),
                               Values(run.weights.begin(), run.weights.end()), eligible};
        storage.runs[id].push_back({std::move(compact), 0, size, eligible, 0., false});
        storage.resident += bytes;
        storage.budget.resident_ += bytes;
        return;
    }
    const auto offset = storage.disk;
    storage.admit(bytes);
    ExactSum total;
    std::array<Entry, 512> buffer;
    for (std::size_t i = 0; i < size; i += buffer.size()) {
        const auto count = std::min(size - i, buffer.size());
        for (std::size_t j = 0; j < count; ++j) {
            buffer[j] = {run.values[i + j], run.weights[i + j]};
            total.add(buffer[j].weight);
        }
        storage.spill.write(reinterpret_cast<const char*>(buffer.data()), count * sizeof(Entry));
    }
    storage.runs[id].push_back({{}, offset, size, eligible, total.total(), true});
}

std::size_t DailySupportRuns::eligible_dates(const std::string& id) const {
    const auto found = storage_->runs.find(id);
    return found == storage_->runs.end() ? 0 : found->second.size();
}

Json DailySupportRuns::metrics() const {
    return {{"daily_support_resident_bytes", storage_->resident}, {"daily_support_spill_peak_bytes", storage_->disk}};
}

SupportEstimate DailySupportRuns::finish(const std::string& id, std::span<const double> probabilities) {
    auto& storage = *storage_;
    const auto found = storage.runs.find(id);
    if (found == storage.runs.end()) throw std::invalid_argument("required calibration support is empty: " + id);
    const auto& runs = found->second;
    if (std::none_of(runs.begin(), runs.end(), [](const auto& run) { return run.spilled; })) {
        std::vector<const Support*> selected;
        for (const auto& run : runs) selected.push_back(&run.memory);
        const auto merged = merge_support(selected);
        return {quantiles(merged, probabilities), quality(merged)};
    }

    storage.spill.flush();
    std::ifstream spill(storage.spill_path, std::ios::binary);
    spill.exceptions(std::ios::failbit | std::ios::badbit);
    struct ReadBlock {
        std::array<Entry, 512> entries;
        std::size_t start = 0, size = 0;
    };
    std::vector<ReadBlock> inputs(runs.size());
    const auto position = [&](std::size_t r, std::size_t i) {
        const auto& run = runs[r];
        if (!run.spilled) return Entry{run.memory.values[i], run.memory.weights[i]};
        auto& block = inputs[r];
        if (i == block.start + block.size) {
            block.start = i;
            block.size = std::min(run.size - i, block.entries.size());
            spill.seekg(static_cast<std::streamoff>(run.offset + i * sizeof(Entry)));
            spill.read(reinterpret_cast<char*>(block.entries.data()), block.size * sizeof(Entry));
        }
        return block.entries[i - block.start];
    };
    std::vector<double> denominators(runs.size());
    std::int64_t eligible = 0;
    ExactSum sum;
    for (std::size_t r = 0; r < runs.size(); ++r) {
        const auto& run = runs[r];
        if (run.eligible > INT64_MAX - eligible)
            throw std::length_error("invalid exact support size");
        eligible += run.eligible;
        auto denominator = run.total;
        if (!run.spilled) {
            sum.clear();
            for (double weight : run.memory.weights) sum.add(weight);
            denominator = sum.total();
        }
        denominators[r] = denominator * static_cast<double>(runs.size());
    }
    const auto merge = [&](const auto& consume) {
        std::priority_queue<Cursor, std::vector<Cursor>, Greater> queue;
        std::vector<double> weights(runs.size()), equal;
        ExactSum tied;
        for (std::size_t r = 0; r < runs.size(); ++r) {
            inputs[r].start = inputs[r].size = 0;
            const auto first = position(r, 0);
            weights[r] = first.weight;
            queue.push({first.value, static_cast<std::int64_t>(r), 0});
        }
        while (!queue.empty()) {
            const auto value = queue.top().value;
            equal.clear();
            do {
                auto current = queue.top();
                queue.pop();
                const auto run = current.run;
                equal.push_back(weights[run] / denominators[run]);
                if (++current.offset < static_cast<std::int64_t>(runs[run].size)) {
                    const auto next = position(run, current.offset);
                    current.value = next.value;
                    weights[run] = next.weight;
                    queue.push(current);
                }
            } while (!queue.empty() && queue.top().value == value);
            auto weight = equal.front();
            if (equal.size() == 2) weight += equal[1];
            else if (equal.size() > 2) {
                std::sort(equal.begin(), equal.end());
                tied.clear();
                for (const auto term : equal) tied.add(term);
                weight = tied.total();
            }
            if (!std::isfinite(weight) || weight <= 0)
                throw std::runtime_error("cannot merge weighted calibration supports");
            consume(value, weight);
        }
    };

    // 摘要按计数、取值列、权重列排列。重放归并保留该格式和精确端点，
    // 同时避免为归并输出再占用一份暂存空间。
    std::uint64_t count = 0;
    sum.clear();
    merge([&](double, double weight) {
        sum.add(weight);
        ++count;
    });
    const auto divisor = sum.total();
    publication::detail::StreamHash digest;
    digest.add(std::string_view(reinterpret_cast<const char*>(&count), sizeof(count)));
    std::array<double, 1024> digest_buffer;
    std::size_t buffered = 0;
    const auto flush_digest = [&] {
        digest.add(std::string_view(reinterpret_cast<const char*>(digest_buffer.data()), buffered * sizeof(double)));
        buffered = 0;
    };
    const auto hash_value = [&](double value) {
        digest_buffer[buffered++] = value;
        if (buffered == digest_buffer.size()) flush_digest();
    };
    sum.clear();
    merge([&](double value, double weight) {
        hash_value(value);
        sum.add(weight / divisor);
    });
    flush_digest();
    const auto endpoint = sum.total();
    Values result(probabilities.size());
    std::vector<bool> found_quantile(probabilities.size());
    double running = 0., compensation = 0.;
    std::uint64_t position_index = 0;
    merge([&](double value, double weight) {
        hash_value(weight);
        const auto corrected = weight / divisor - compensation;
        const auto updated = running + corrected;
        compensation = (updated - running) - corrected;
        running = updated;
        const auto cumulative = ++position_index == count ? endpoint : running;
        for (std::size_t p = 0; p < probabilities.size(); ++p)
            if (!found_quantile[p] && cumulative >= probabilities[p] * endpoint) {
                result[p] = value;
                found_quantile[p] = true;
            }
    });
    flush_digest();
    if (!std::all_of(found_quantile.begin(), found_quantile.end(), [](bool found) { return found; }))
        throw std::runtime_error("cannot reduce weighted calibration quantiles");
    const auto sha256 = digest.finish().sha256;
    return {std::move(result), {{"eligible_observations", eligible}, {"support_count", count},
                               {"merged_support_sha256", sha256}}};
}

void merge_stock_runs(const std::vector<Supports>& stocks,
                      const std::function<void(const std::string&, Support)>& save) {
    std::map<std::string, std::vector<const Support*>> lanes;
    for (const auto& stock : stocks)
        for (const auto& [id, run] : stock) lanes[id].push_back(&run);
    for (const auto& [id, runs] : lanes) save(id, merge_support(runs));
}

struct StructuralReduction::State {
    DailySupportRuns runs;
    DepthReduction depth;
    explicit State(SupportBudget& budget) : runs(budget) {}
};

StructuralReduction::StructuralReduction(SupportBudget& budget)
    : state_(std::make_unique<State>(budget)) {}

StructuralReduction::~StructuralReduction() = default;

void StructuralReduction::append(const std::string& date, const std::vector<Supports>& stocks,
                                 const std::vector<Json>& metadata) {
    const auto save = [&](const std::string& id, Support run) { state_->runs.append(id, std::move(run)); };
    merge_stock_runs(stocks, save);
    state_->depth.append(date, stocks, metadata, save);
}

Json StructuralReduction::finish() {
    const SupportEstimator estimate = [&](const auto& id, auto probabilities) {
        return state_->runs.finish(id, probabilities);
    };
    return structural_groups_from(estimate, [&](Json quality) {
        return state_->depth.finish(std::move(quality), estimate, [&](const auto& id) {
            return state_->runs.eligible_dates(id);
        });
    });
}

Json StructuralReduction::metrics() const {
    return state_->runs.metrics();
}

}  // namespace szse_calibration
