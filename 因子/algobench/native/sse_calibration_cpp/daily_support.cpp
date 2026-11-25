#include "daily_support.hpp"
#include "../object_publication/internal.hpp"

#include <bit>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <numeric>
#include <queue>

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

template<class Visit>
bool visit_prefix(const fs::path& path, std::int64_t count, double divisor, double total, Visit&& visit) {
    std::ifstream input(path, std::ios::binary);
    Reader file(input, 0, count);
    Point point;
    double running = 0.0, compensation = 0.0, previous = 0.0;
    bool ordered = true;
    for (std::int64_t row = 0; file.next(point); ++row) {
        const auto corrected = point.weight / divisor - compensation;
        const auto updated = running + corrected;
        compensation = (updated - running) - corrected;
        running = updated;
        const auto cumulative = row + 1 == count ? total : running;
        ordered &= cumulative >= previous;
        previous = cumulative;
        visit(point, cumulative);
    }
    return ordered;
}

}  // namespace

DailySupports::DailySupports(std::uint64_t disk_limit, std::uint64_t memory_limit)
    : limit_(disk_limit), memory_limit_(memory_limit) {
    const auto scratch = fs::temp_directory_path();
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
    const auto count = static_cast<std::int64_t>(support.values.size());
    ExactSum weights;
    for (const auto weight : support.weights) weights.add(weight);
    const auto bytes = memory_bytes(support);
    if (bytes <= memory_limit_ - memory_used_) {
        memory_used_ += bytes;
        runs_[key].push_back({0, count, support.eligible, weights.total(), std::move(support)});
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
    for (std::int64_t i = 0; i < count; ++i) {
        file.push({support.values[i], support.weights[i]});
    }
    file.flush();
    runs_[key].push_back({disk.bytes, count, support.eligible, weights.total(), {}});
    disk.bytes += count * sizeof(Point);
}

std::size_t DailySupports::dates(const std::string& key) const {
    const auto found = runs_.find(key);
    return found == runs_.end() ? 0 : found->second.size();
}

SupportEstimate DailySupports::estimate(const std::string& key, std::span<const double> probabilities, bool with_quality) {
    for (const auto p : probabilities)
        if (!(p >= 0.0 && p <= 1.0)) throw std::invalid_argument("invalid SSE support probability");
    auto found = runs_.find(key);
    if (found == runs_.end()) throw std::invalid_argument("required SSE support is empty: " + key);
    auto& runs = found->second;
    const auto disk = files_.find(key);
    if (disk == files_.end()) {
        std::vector<const szse_calibration::Support*> inputs;
        for (const auto& run : runs) inputs.push_back(&run.memory);
        const auto merged = szse_calibration::merge_support(inputs);
        for (const auto& run : runs) memory_used_ -= memory_bytes(run.memory);
        runs_.erase(found);
        return {szse_calibration::quantiles(merged, probabilities),
            with_quality ? szse_calibration::quality(merged) : Json{}};
    }
    const auto merged = next_path();
    std::int64_t eligible = 0, count = 0;
    const auto max_bytes = std::accumulate(runs.begin(), runs.end(), std::uint64_t{}, [&](auto total, const auto& run) {
        eligible += run.eligible;
        return total + run.count * sizeof(Point);
    });
    reserve(max_bytes);
    disk->second.file.close();
    if (!disk->second.file) throw std::runtime_error("cannot close SSE temporary support");
    std::ifstream input(disk->second.path, std::ios::binary);
    std::ofstream combined(merged, std::ios::binary);
    Writer output(combined);
    std::priority_queue<Cursor, std::vector<Cursor>, std::greater<Cursor>> cursors;
    std::vector<Reader> readers;
    readers.reserve(runs.size());
    for (std::size_t day = 0; day < runs.size(); ++day) {
        const auto& run = runs[day];
        readers.emplace_back(input, run.offset, run.count, run.memory.values.empty() ? nullptr : &run.memory);
        Cursor cursor{{}, day};
        if (readers.back().next(cursor.point)) cursors.push(cursor);
    }

    ExactSum scratch, merged_total;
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
            scratch.clear();
            for (const auto term : terms) scratch.add(term);
            weight = scratch.total();
        }
        output.push({value, weight});
        merged_total.add(weight);
        ++count;
    }
    output.flush();
    combined.close();
    if (!combined) throw std::runtime_error("cannot close merged SSE support");
    readers.clear();
    input.close();
    release(disk->second.path, disk->second.bytes);
    files_.erase(disk);
    for (const auto& run : runs) memory_used_ -= memory_bytes(run.memory);
    runs_.erase(found);

    const auto divisor = merged_total.total();
    scratch.clear();
    std::optional<objects::detail::StreamHash> digest;
    if (with_quality) {
        digest.emplace();
        digest->add(bytes_of(static_cast<std::uint64_t>(count)));
    }
    {
        std::ifstream values(merged, std::ios::binary);
        Reader file(values, 0, count);
        Point point;
        while (file.next(point)) {
            scratch.add(point.weight / divisor);
            if (digest) digest->add(bytes_of(point.value));
        }
    }
    const auto total = scratch.total();
    SupportEstimate result{Values(probabilities.size(), std::numeric_limits<double>::quiet_NaN()), {}};
    const auto ordered = visit_prefix(merged, count, divisor, total, [&](Point point, double cumulative) {
            for (std::size_t i = 0; i < probabilities.size(); ++i)
                if (std::isnan(result.quantiles[i]) && cumulative >= probabilities[i] * total)
                    result.quantiles[i] = point.value;
            if (digest) digest->add(bytes_of(point.weight));
    });
    if (!ordered) {
        // Match the legacy binary search even if the corrected endpoint or
        // compensated prefix ever decreases due to binary64 rounding.
        const auto index_path = next_path();
        const auto index_bytes = count * sizeof(Point);
        reserve(index_bytes);
        std::ofstream offsets(index_path, std::ios::binary);
        Writer index(offsets);
        visit_prefix(merged, count, divisor, total, [&](Point point, double cumulative) {
            index.push({point.value, cumulative});
        });
        index.flush();
        offsets.close();
        if (!offsets) throw std::runtime_error("cannot close SSE percentile index");
        {
            std::ifstream input(index_path, std::ios::binary);
            const auto read_at = [&](std::int64_t row) {
                Point point;
                input.seekg(row * sizeof(Point));
                if (!input.read(reinterpret_cast<char*>(&point), sizeof(point)))
                    throw std::runtime_error("cannot read SSE percentile index");
                return point;
            };
            for (std::size_t i = 0; i < probabilities.size(); ++i) {
                std::int64_t first = 0, remaining = count;
                while (remaining > 0) {
                    const auto half = remaining / 2;
                    const auto middle = first + half;
                    if (read_at(middle).weight < probabilities[i] * total) {
                        first = middle + 1;
                        remaining -= half + 1;
                    } else remaining = half;
                }
                result.quantiles[i] = read_at(first).value;
            }
        }
        release(index_path, index_bytes);
    }
    if (digest)
        result.quality = {{"eligible_observations", eligible}, {"support_count", count},
            {"merged_support_sha256", digest->finish().sha256}};
    release(merged, max_bytes);
    return result;
}

}  // namespace sse_calibration
