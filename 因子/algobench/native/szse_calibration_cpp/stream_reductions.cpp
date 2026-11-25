#include "stream_reductions.hpp"

// Compile the shared ABI once and reuse its compensated sums and heap order.
#include "../calibration_merge_support.cpp"
#include "../object_publication/internal.hpp"

#include <bit>
#include <fstream>

namespace szse_calibration {
namespace {
struct Entry { double value, weight; };
static_assert(sizeof(Entry) == 2 * sizeof(double) && std::endian::native == std::endian::little);

template<class T>
void write(std::ostream& stream, const T& value) {
    stream.write(reinterpret_cast<const char*>(&value), sizeof(value));
}

template<class T>
T read(std::istream& stream) {
    T value;
    stream.read(reinterpret_cast<char*>(&value), sizeof(value));
    return value;
}

void hash_file(publication::detail::StreamHash& hash, const fs::path& path, std::uint64_t bytes) {
    std::ifstream input(path, std::ios::binary);
    input.exceptions(std::ios::failbit | std::ios::badbit);
    std::array<char, 64 * 1024> buffer;
    while (bytes) {
        const auto count = std::min<std::uint64_t>(buffer.size(), bytes);
        input.read(buffer.data(), count);
        hash.add(std::string_view(buffer.data(), count));
        bytes -= count;
    }
}
}  // namespace

struct DailySupportRuns::Storage {
    struct Run {
        Support memory;
        std::uint64_t offset;
        std::size_t size;
        std::int64_t eligible;
        double total;
        bool spilled;
    };
    std::map<std::string, std::vector<Run>> runs;
    std::unique_ptr<publication::detail::Scratch> scratch;
    std::ofstream spill;
    fs::path spill_path;
    std::uint64_t resident_limit, disk_limit, resident = 0, disk = 0, disk_peak = 0;
    std::uint64_t payload_bytes = 0, next_capacity_check = 0;
    std::size_t files = 0;

    fs::path file() {
        if (!scratch) scratch = std::make_unique<publication::detail::Scratch>(fs::temp_directory_path());
        return scratch->path() / std::to_string(files++);
    }

    void admit(std::uint64_t bytes) {
        if (bytes > disk_limit - disk)
            throw std::length_error("exact calibration support exceeds temporary storage budget");
        if (disk + bytes > next_capacity_check) {
            const auto available = fs::space(scratch->path()).available;
            if (bytes > available) throw std::length_error("insufficient temporary storage for exact calibration support");
            next_capacity_check = disk + std::min<std::uint64_t>(available, std::max<std::uint64_t>(bytes, 64ULL << 20));
        }
        disk += bytes;
        disk_peak = std::max(disk_peak, disk);
    }
};

DailySupportRuns::DailySupportRuns(std::uint64_t resident_bytes, std::uint64_t spill_bytes)
    : storage_(std::make_unique<Storage>()) {
    // Reserve room for both merge output columns, cumulative weights and the digest input.
    storage_->resident_limit = resident_bytes / 4;
    storage_->disk_limit = spill_bytes;
}

DailySupportRuns::~DailySupportRuns() = default;

void DailySupportRuns::append(const std::string& id, Support run) {
    if (run.values.empty()) return;
    const auto size = run.values.size();
    const auto eligible = run.eligible;
    const auto bytes = size * sizeof(Entry);
    auto& storage = *storage_;
    if (bytes <= storage.resident_limit - storage.resident) {
        auto compact = Support{Values(run.values.begin(), run.values.end()),
                               Values(run.weights.begin(), run.weights.end()), eligible};
        storage.runs[id].push_back({std::move(compact), 0, size, eligible, 0., false});
        storage.resident += bytes;
        return;
    }
    if (!storage.spill.is_open()) {
        storage.spill_path = storage.file();
        storage.spill.open(storage.spill_path, std::ios::binary);
        storage.spill.exceptions(std::ios::badbit | std::ios::failbit);
    }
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
    storage.runs[id].push_back({{}, storage.payload_bytes, size, eligible, total.total(), true});
    storage.payload_bytes += bytes;
}

std::size_t DailySupportRuns::eligible_dates(const std::string& id) const {
    const auto found = storage_->runs.find(id);
    return found == storage_->runs.end() ? 0 : found->second.size();
}

Json DailySupportRuns::metrics() const {
    return {{"daily_support_resident_bytes", storage_->resident}, {"daily_support_spill_peak_bytes", storage_->disk_peak}};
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
    std::priority_queue<Cursor, std::vector<Cursor>, Greater> queue;
    std::vector<double> denominators(runs.size()), weights(runs.size());
    std::int64_t eligible = 0;
    std::uint64_t upper_size = 0;
    ExactSum sum;
    for (std::size_t r = 0; r < runs.size(); ++r) {
        const auto& run = runs[r];
        if (run.eligible > INT64_MAX - eligible || run.size > UINT64_MAX / sizeof(Entry) - upper_size)
            throw std::length_error("invalid exact support size");
        eligible += run.eligible;
        upper_size += run.size;
        auto denominator = run.total;
        if (!run.spilled) {
            sum.clear();
            for (double weight : run.memory.weights) sum.add(weight);
            denominator = sum.total();
        }
        denominators[r] = denominator * static_cast<double>(runs.size());
        const auto first = position(r, 0);
        weights[r] = first.weight;
        queue.push({first.value, static_cast<std::int64_t>(r), 0});
    }
    const auto values_path = storage.file(), weights_path = storage.file();
    const auto reservation = upper_size * sizeof(Entry);
    storage.admit(reservation);
    std::ofstream values(values_path, std::ios::binary), output(weights_path, std::ios::binary);
    values.exceptions(std::ios::badbit | std::ios::failbit);
    output.exceptions(std::ios::badbit | std::ios::failbit);
    std::vector<double> equal;
    std::uint64_t count = 0;
    ExactSum total;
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
            sum.clear();
            for (const auto term : equal) sum.add(term);
            weight = sum.total();
        }
        if (!std::isfinite(weight) || weight <= 0) throw std::runtime_error("cannot merge weighted calibration supports");
        write(values, value);
        write(output, weight);
        total.add(weight);
        ++count;
    }
    values.close();
    output.close();
    const auto divisor = total.total();
    std::ifstream weight_input(weights_path, std::ios::binary), value_input(values_path, std::ios::binary);
    weight_input.exceptions(std::ios::badbit | std::ios::failbit);
    value_input.exceptions(std::ios::badbit | std::ios::failbit);
    sum.clear();
    for (std::uint64_t i = 0; i < count; ++i) sum.add(read<double>(weight_input) / divisor);
    const auto endpoint = sum.total();
    weight_input.seekg(0);
    Values result(probabilities.size());
    std::vector<bool> found_quantile(probabilities.size());
    double running = 0., compensation = 0.;
    for (std::uint64_t i = 0; i < count; ++i) {
        const auto value = read<double>(value_input);
        const auto corrected = read<double>(weight_input) / divisor - compensation;
        const auto updated = running + corrected;
        compensation = (updated - running) - corrected;
        running = updated;
        const auto cumulative = i + 1 == count ? endpoint : running;
        for (std::size_t p = 0; p < probabilities.size(); ++p)
            if (!found_quantile[p] && cumulative >= probabilities[p] * endpoint) {
                result[p] = value;
                found_quantile[p] = true;
            }
    }
    if (!std::all_of(found_quantile.begin(), found_quantile.end(), [](bool found) { return found; }))
        throw std::runtime_error("cannot reduce weighted calibration quantiles");
    publication::detail::StreamHash digest;
    digest.add(std::string_view(reinterpret_cast<const char*>(&count), sizeof(count)));
    hash_file(digest, values_path, count * sizeof(double));
    hash_file(digest, weights_path, count * sizeof(double));
    const auto sha256 = digest.finish().sha256;
    value_input.close();
    weight_input.close();
    fs::remove(values_path);
    fs::remove(weights_path);
    storage.disk -= reservation;
    return {std::move(result), {{"eligible_observations", eligible}, {"support_count", count},
                               {"merged_support_sha256", sha256}}};
}

Supports merge_stock_runs(const std::vector<Supports>& stocks) {
    std::map<std::string, std::vector<const Support*>> lanes;
    for (const auto& stock : stocks)
        for (const auto& [id, run] : stock) lanes[id].push_back(&run);
    Supports merged;
    for (const auto& [id, runs] : lanes) merged.emplace(id, merge_support(runs));
    return merged;
}

struct StructuralReduction::State {
    DailySupportRuns runs;
    DepthReduction depth;
    State(std::uint64_t memory, std::uint64_t disk) : runs(memory, disk) {}
};

StructuralReduction::StructuralReduction(std::uint64_t resident_bytes, std::uint64_t spill_bytes)
    : state_(std::make_unique<State>(resident_bytes, spill_bytes)) {}

StructuralReduction::~StructuralReduction() = default;

void StructuralReduction::append(const std::string& date, const std::vector<Supports>& stocks,
                                 const std::vector<Json>& metadata) {
    const auto save = [&](const std::string& id, Support run) { state_->runs.append(id, std::move(run)); };
    for (auto& [id, run] : merge_stock_runs(stocks)) save(id, std::move(run));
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
