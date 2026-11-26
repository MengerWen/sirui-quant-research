#include "daily_support.hpp"
#include "../object_publication/internal.hpp"

#include <bit>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <limits>
#include <queue>
#ifdef __linux__
#include <linux/magic.h>
#include <sys/vfs.h>
#endif

namespace sse_calibration {
namespace {
static_assert(std::endian::native == std::endian::little);

struct Point { double value, weight; };
static_assert(sizeof(Point) == 2 * sizeof(double));

std::uint64_t memory_bytes(const szse_calibration::Support& support) {
    return (support.values.capacity() + support.weights.capacity()) * sizeof(double);
}

// Same error-free expansion and final half-even correction as
// calibration_merge_support_v1 and calibration_support_quantiles_v1.
class ExactSum {
public:
    void clear() { parts_.clear(); }

    void add(double value) {
        std::size_t used = 0;
        for (double part : parts_) {
            if (std::abs(value) < std::abs(part)) std::swap(value, part);
            const auto high = value + part;
            const auto low = part - (high - value);
            if (low != 0.0) parts_[used++] = low;
            value = high;
        }
        parts_.resize(used);
        parts_.push_back(value);
    }

    double total() const {
        if (parts_.empty()) return 0.0;
        auto i = parts_.size() - 1;
        double high = parts_[i];
        while (i > 0) {
            const auto value = high;
            const auto part = parts_[--i];
            high = value + part;
            const auto low = part - (high - value);
            if (low == 0.0) continue;
            if (i > 0 && std::signbit(low) == std::signbit(parts_[i - 1])) {
                const auto twice = low * 2.0;
                const auto rounded = high + twice;
                if (twice == rounded - high) high = rounded;
            }
            break;
        }
        return high;
    }

private:
    Values parts_;
};

class Reader {
public:
    Reader(std::ifstream& file, std::uint64_t offset, std::int64_t points,
           const szse_calibration::Support* memory = nullptr)
        : file_(file), memory_(memory), offset_(offset), remaining_(points) {}

    bool next(Point& point) {
        if (!remaining_) return false;
        if (memory_) {
            point = {memory_->values[at_], memory_->weights[at_]};
            ++at_;
            --remaining_;
            return true;
        }
        if (at_ == end_) {
            at_ = 0;
            end_ = std::min<std::int64_t>(remaining_, buffer_.size());
            file_.seekg(offset_);
            if (!file_.read(reinterpret_cast<char*>(buffer_.data()), end_ * sizeof(Point)))
                throw std::runtime_error("truncated SSE temporary support");
            offset_ += end_ * sizeof(Point);
        }
        point = buffer_[at_++];
        --remaining_;
        return true;
    }

private:
    std::ifstream& file_;
    const szse_calibration::Support* memory_;
    std::uint64_t offset_;
    std::array<Point, 256> buffer_;
    std::int64_t remaining_;
    std::size_t at_ = 0, end_ = 0;
};

class Writer {
public:
    explicit Writer(std::ofstream& file) : file_(file) {}

    void push(Point point) {
        buffer_[used_++] = point;
        if (used_ == buffer_.size()) flush();
    }

    void flush() {
        if (!file_.write(reinterpret_cast<const char*>(buffer_.data()), used_ * sizeof(Point)))
            throw std::runtime_error("cannot write SSE temporary support");
        used_ = 0;
    }

private:
    std::ofstream& file_;
    std::array<Point, 256> buffer_;
    std::size_t used_ = 0;
};

template<class T>
std::string_view bytes_of(const T& value) {
    return {reinterpret_cast<const char*>(&value), sizeof(value)};
}

struct Cursor {
    Point point;
    std::size_t day;
    bool operator>(const Cursor& other) const {
        return point.value != other.point.value ? point.value > other.point.value : day > other.day;
    }
};

}  // namespace

DailySupports::DailySupports(std::uint64_t disk_limit, std::uint64_t memory_limit,
        [[maybe_unused]] std::uint64_t tmpfs_limit)
    : limit_(disk_limit), memory_limit_(memory_limit) {
    const auto scratch = fs::temp_directory_path();
#ifdef __linux__
    struct statfs filesystem{};
    if (::statfs(scratch.c_str(), &filesystem) != 0)
        throw std::runtime_error("cannot inspect SSE temporary support filesystem");
    if (filesystem.f_type == TMPFS_MAGIC || filesystem.f_type == RAMFS_MAGIC)
        limit_ = std::min(limit_, tmpfs_limit);
#endif
    limit_ = std::min(limit_, fs::space(scratch).available);
    auto pattern = (scratch / "sse-calibration-support-XXXXXX").string();
    if (!::mkdtemp(pattern.data())) throw std::runtime_error("cannot create SSE support scratch directory");
    root_ = std::move(pattern);
}

DailySupports::~DailySupports() {
    files_.clear();
    std::error_code error;
    fs::remove_all(root_, error);
    if (error) std::clog << "SSE support scratch cleanup failed: " << root_ << ": " << error.message() << '\n';
}

fs::path DailySupports::next_path() { return root_ / std::to_string(sequence_++); }

void DailySupports::reserve(std::uint64_t bytes) {
    if (bytes > limit_ - used_)
        throw std::length_error("SSE temporary support exceeds disk budget");
    used_ += bytes;
    peak_ = std::max(peak_, used_);
}

void DailySupports::release(const fs::path& path, std::uint64_t bytes) {
    if (!fs::remove(path)) throw std::runtime_error("cannot remove completed SSE temporary support");
    used_ -= bytes;
}

void DailySupports::add(const std::string& key, szse_calibration::Support support) {
    if (support.values.size() != support.weights.size()) throw std::invalid_argument("invalid SSE support axes");
    if (support.values.empty()) return;
    const std::lock_guard lock(mutex_);
    const auto count = static_cast<std::int64_t>(support.values.size());
    const auto bytes = memory_bytes(support);
    if (bytes <= memory_limit_ - memory_used_) {
        memory_used_ += bytes;
        memory_peak_ = std::max(memory_peak_, memory_used_);
        runs_[key].push_back({0, count, support.eligible, 0.0, std::move(support)});
        return;
    }
    reserve(count * sizeof(Point));
    auto& disk = files_[key];
    if (!disk.file.is_open()) {
        disk.path = next_path();
        disk.file.open(disk.path, std::ios::binary);
        if (!disk.file) throw std::runtime_error("cannot create SSE temporary support");
    }
    Writer file(disk.file);
    ExactSum weights;
    for (std::int64_t i = 0; i < count; ++i) {
        const auto weight = support.weights[i];
        file.push({support.values[i], weight});
        weights.add(weight);
    }
    file.flush();
    runs_[key].push_back({disk.bytes, count, support.eligible, weights.total(), {}});
    disk.bytes += count * sizeof(Point);
}

std::size_t DailySupports::dates(const std::string& key) const {
    const std::lock_guard lock(mutex_);
    const auto found = runs_.find(key);
    return found == runs_.end() ? 0 : found->second.size();
}

SupportEstimate DailySupports::estimate(const std::string& key, std::span<const double> probabilities, bool with_quality) {
    for (const auto p : probabilities)
        if (!(p >= 0.0 && p <= 1.0)) throw std::invalid_argument("invalid SSE support probability");
    std::unique_lock lock(mutex_);
    auto found = runs_.find(key);
    if (found == runs_.end()) throw std::invalid_argument("required SSE support is empty: " + key);
    auto& runs = found->second;
    const auto disk = files_.find(key);
    if (disk == files_.end()) {
        // One estimator owns this key. Resident keys share no run data.
        for (const auto& run : runs) memory_used_ -= memory_bytes(run.memory);
        auto resident = std::move(runs);
        runs_.erase(found);
        lock.unlock();
        if (resident.size() == 1) {
            // 单日支持已经有序且去重。保留公共归并的精确分母及逐点除法，
            // 原位归一化，省去堆遍历和两份数组。
            auto& run = resident.front().memory;
            ExactSum total;
            double smallest_weight = std::numeric_limits<double>::infinity();
            for (std::size_t i = 0; i < run.values.size(); ++i) {
                const auto value = run.values[i], weight = run.weights[i];
                if (!std::isfinite(value) || !std::isfinite(weight) || weight <= 0
                        || (i && value <= run.values[i - 1]))
                    throw std::runtime_error("cannot merge weighted calibration supports");
                total.add(weight);
                smallest_weight = std::min(smallest_weight, weight);
            }
            const auto denominator = total.total();
            if (!std::isfinite(denominator) || !(smallest_weight / denominator > 0))
                throw std::runtime_error("cannot merge weighted calibration supports");
            auto merged = std::move(run);
            for (auto& weight : merged.weights) weight /= denominator;
            return {szse_calibration::quantiles(merged, probabilities),
                with_quality ? szse_calibration::quality(merged) : Json{}};
        }
        std::vector<const szse_calibration::Support*> inputs;
        for (const auto& run : resident) inputs.push_back(&run.memory);
        const auto merged = szse_calibration::merge_support(inputs);
        return {szse_calibration::quantiles(merged, probabilities),
            with_quality ? szse_calibration::quality(merged) : Json{}};
    }
    disk->second.file.close();
    if (!disk->second.file) throw std::runtime_error("cannot close SSE temporary support");
    std::ifstream input(disk->second.path, std::ios::binary);
    if (!input) throw std::runtime_error("cannot open SSE temporary support");
    std::int64_t eligible = 0;
    ExactSum run_weights;
    for (auto& run : runs) {
        eligible += run.eligible;
        if (run.memory.values.empty()) continue;
        // The resident merge calculates its own denominators. Only compute
        // them here when an actual spill selects the streamed merge.
        run_weights.clear();
        for (const auto weight : run.memory.weights) run_weights.add(weight);
        run.weight = run_weights.total();
    }
    const auto merge = [&](const auto& consume) {
        std::priority_queue<Cursor, std::vector<Cursor>, std::greater<Cursor>> cursors;
        std::vector<Reader> readers;
        readers.reserve(runs.size());
        for (std::size_t day = 0; day < runs.size(); ++day) {
            const auto& run = runs[day];
            readers.emplace_back(input, run.offset, run.count, run.memory.values.empty() ? nullptr : &run.memory);
            Cursor cursor{{}, day};
            if (readers.back().next(cursor.point)) cursors.push(cursor);
        }
        ExactSum tied;
        Values terms;
        terms.reserve(runs.size());
        while (!cursors.empty()) {
            const auto value = cursors.top().point.value;
            terms.clear();
            do {
                auto cursor = cursors.top();
                cursors.pop();
                terms.push_back(cursor.point.weight / (runs[cursor.day].weight * static_cast<double>(runs.size())));
                if (readers[cursor.day].next(cursor.point)) cursors.push(cursor);
            } while (!cursors.empty() && cursors.top().point.value == value);
            double weight = terms.front();
            if (terms.size() == 2) weight += terms[1];
            else if (terms.size() > 2) {
                std::ranges::sort(terms);
                tied.clear();
                for (const auto term : terms) tied.add(term);
                weight = tied.total();
            }
            consume(Point{value, weight});
        }
    };

    // Read the original sorted runs for each pass. The digest still covers
    // the count, all merged values, then all merged weights in that order.
    std::uint64_t count = 0;
    ExactSum sum;
    merge([&](Point point) {
        ++count;
        sum.add(point.weight);
    });
    const auto divisor = sum.total();
    std::optional<objects::detail::StreamHash> digest;
    if (with_quality) {
        digest.emplace();
        digest->add(bytes_of(count));
    }
    std::array<double, 1024> digest_values;
    std::size_t buffered = 0;
    const auto flush_digest = [&] {
        if (buffered) {
            digest->add({reinterpret_cast<const char*>(digest_values.data()), buffered * sizeof(double)});
            buffered = 0;
        }
    };
    const auto hash = [&](double value) {
        if (!digest) return;
        digest_values[buffered++] = value;
        if (buffered == digest_values.size()) flush_digest();
    };
    sum.clear();
    merge([&](Point point) {
        sum.add(point.weight / divisor);
        hash(point.value);
    });
    flush_digest();
    const auto total = sum.total();
    const auto visit_prefix = [&](const auto& visit) {
        double running = 0.0, compensation = 0.0, previous = 0.0;
        bool ordered = true;
        std::uint64_t row = 0;
        merge([&](Point point) {
            const auto corrected = point.weight / divisor - compensation;
            const auto updated = running + corrected;
            compensation = (updated - running) - corrected;
            running = updated;
            const auto cumulative = row + 1 == count ? total : running;
            ordered &= cumulative >= previous;
            previous = cumulative;
            visit(row++, point, cumulative);
        });
        return ordered;
    };
    SupportEstimate result{Values(probabilities.size(), std::numeric_limits<double>::quiet_NaN()), {}};
    const auto ordered = visit_prefix([&](auto, Point point, double cumulative) {
        for (std::size_t i = 0; i < probabilities.size(); ++i)
            if (std::isnan(result.quantiles[i]) && cumulative >= probabilities[i] * total)
                result.quantiles[i] = point.value;
        hash(point.weight);
    });
    flush_digest();
    if (!ordered) {
        // Replay the legacy binary searches together. A rounded prefix that
        // descends cannot be reduced by taking its first crossing.
        std::vector<std::uint64_t> first(probabilities.size()), remaining(probabilities.size(), count);
        while (std::ranges::any_of(remaining, [](auto size) { return size != 0; })) {
            visit_prefix([&](auto row, Point, double cumulative) {
                for (std::size_t i = 0; i < probabilities.size(); ++i) {
                    const auto half = remaining[i] / 2;
                    if (!remaining[i] || row != first[i] + half) continue;
                    if (cumulative < probabilities[i] * total) {
                        first[i] = row + 1;
                        remaining[i] -= half + 1;
                    } else remaining[i] = half;
                }
            });
        }
        std::ranges::fill(result.quantiles, std::numeric_limits<double>::quiet_NaN());
        std::uint64_t row = 0;
        merge([&](Point point) {
            for (std::size_t i = 0; i < first.size(); ++i)
                if (row == first[i]) result.quantiles[i] = point.value;
            ++row;
        });
    }
    if (digest)
        result.quality = {{"eligible_observations", eligible}, {"support_count", count},
            {"merged_support_sha256", digest->finish().sha256}};
    input.close();
    release(disk->second.path, disk->second.bytes);
    files_.erase(disk);
    for (const auto& run : runs) memory_used_ -= memory_bytes(run.memory);
    runs_.erase(found);

    return result;
}

}  // namespace sse_calibration
