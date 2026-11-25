#pragma once

#include "../../opening_cpp/opening_matching_resources.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <future>
#include <limits>
#include <memory>
#include <span>
#include <stdexcept>
#include <vector>

extern "C" {
int pair_sparse_assignment_borrowed64_32(std::int64_t rows, std::int64_t columns,
    std::int64_t edges, const std::int64_t* offsets, const std::int32_t* indices,
    const double* weights, std::int64_t* selected, std::int64_t origin, double penalty) noexcept;
int pair_f40_assignment_certified_reverse64_32(std::int64_t rows, std::int64_t columns,
    std::int64_t edges, const std::int64_t* offsets, const std::int32_t* indices,
    const double* weights, std::int64_t* selected, std::int64_t origin, double penalty,
    int* certified) noexcept;
int pair_f40_assignment_certified_priced64_32(std::int64_t rows, std::int64_t columns,
    std::int64_t edges, const std::int64_t* offsets, const std::int32_t* indices,
    const double* weights, std::int64_t* selected, std::int64_t origin, double penalty,
    int* certified, int workers) noexcept;
}

namespace f40_assignment {

using Position = std::int32_t;
using Offset = std::int64_t;
inline constexpr int maximum_workers = 16;
inline constexpr Offset reverse_threshold = 1'000'000;
inline constexpr Offset priced_threshold = 32'000'000;
inline constexpr Offset parallel_priced_threshold = 8'000'000;

struct CsrView {
    std::span<const Offset> offsets;
    std::span<const Position> columns;
    std::span<const double> weights;
};

enum class SolveMethod { forward, reverse, priced };

inline SolveMethod solve_v1(CsrView graph, std::int64_t real_columns, double penalty,
    std::span<std::int64_t> selected, int workers = 1, std::int64_t origin = 0) {
    if (real_columns <= 0 || selected.size() > static_cast<std::uint64_t>(INT64_MAX-real_columns)
            || workers < 1 || workers > maximum_workers || graph.offsets.size() != selected.size()+1
            || graph.columns.size() != graph.weights.size() || graph.columns.size() > INT64_MAX) {
        throw std::invalid_argument("invalid F40 CSR axes or worker count");
    }
    if (selected.empty()) {
        if (graph.offsets.front() || !graph.columns.empty()) throw std::invalid_argument("invalid empty F40 CSR");
        return SolveMethod::forward;
    }
    const auto rows = static_cast<std::int64_t>(selected.size());
    const auto columns = real_columns + rows;
    const auto edges = static_cast<Offset>(graph.columns.size());
    // The native borrowed interface needs non-null pointers even for all-dummy rows.
    const Position empty_column = 0;
    const double empty_weight = 0;
    const auto* indices = edges ? graph.columns.data() : &empty_column;
    const auto* weights = edges ? graph.weights.data() : &empty_weight;
    const auto* offsets = graph.offsets.data();
    int certified = 0, status;
    if (edges >= priced_threshold || (workers > 1 && edges >= parallel_priced_threshold)) {
        status = pair_f40_assignment_certified_priced64_32(rows, columns, edges, offsets, indices,
            weights, selected.data(), origin, penalty, &certified, workers);
    } else if (edges >= reverse_threshold) {
        status = pair_f40_assignment_certified_reverse64_32(rows, columns, edges, offsets, indices,
            weights, selected.data(), origin, penalty, &certified);
    } else {
        status = pair_sparse_assignment_borrowed64_32(rows, columns, edges, offsets, indices,
            weights, selected.data(), origin, penalty);
    }
    if (status) throw std::runtime_error("native F40 CSR assignment failed");
    // Both certified ABIs already run forward exact assignment when no proof
    // exists. Running a second fallback here would repeat the full solve.
    if (certified == 2) return SolveMethod::priced;
    if (certified == 1) return SolveMethod::reverse;
    return SolveMethod::forward;
}

class Csr {
public:
    CsrView view() const {
        const auto count = static_cast<std::size_t>(offsets.back());
        return {offsets, {columns.get(), count}, {weights.get(), count}};
    }

    // A strictly better real edge in every row is a unique optimum when the
    // winning columns are distinct. Compare rounded objectives to include
    // ties introduced by subtracting the penalty and the private dummy cost.
    bool select_unique_row_maxima(std::int64_t real_columns, double penalty,
        std::span<std::int64_t> selected) const {
        if (maxima_.empty() || maxima_.size() != selected.size() || real_columns <= 0 || !std::isfinite(penalty)) {
            return false;
        }
        std::vector<bool> used(real_columns);
        for (const auto& maximum : maxima_) {
            const auto [weight, runner_up, column] = maximum;
            if (column < 0 || column >= real_columns || used[column]
                    || !(weight-penalty > std::max(runner_up-penalty, std::numeric_limits<double>::denorm_min()))) {
                return false;
            }
            used[column] = true;
        }
        for (std::size_t row = 0; row < selected.size(); ++row) selected[row] = maxima_[row].column;
        return true;
    }

private:
    std::vector<Offset> offsets;
    std::unique_ptr<Position[]> columns;
    std::unique_ptr<double[]> weights;

    struct RowMaximum {
        double weight = -std::numeric_limits<double>::infinity();
        double runner_up = weight;
        Position column = -1;

        void observe(double value, Position rank) {
            if (value > weight) {
                runner_up = weight;
                weight = value;
                column = rank;
            } else if (value > runner_up) {
                runner_up = value;
            }
        }
    };

    std::vector<RowMaximum> maxima_;
    friend class CsrBuilderV1;
    friend class ChunkedCsrBuilderV2;
};

// Each nonempty source row arrives once, with finite weights and strictly
// increasing column ranks. Both rank axes are prevalidated by the caller.
// Rows can arrive in any order. Pages only hold the two edge columns, and a
// single scatter writes each requested row directly into its final CSR range.
class CsrBuilderV1 {
    static constexpr Offset page_size = 4096;
    struct Page {
        Position columns[page_size];
        double weights[page_size];
    };
    struct Row {
        Offset begin = 0;
        Offset count = 0;
    };

public:
    CsrBuilderV1(Position rows, Offset edge_limit) : rows_(rows), edge_limit_(edge_limit) {}

    void append(Position row, Position column, double weight) {
        auto& range = rows_[row];
        if (row != last_row_) {
            if (range.count) throw std::logic_error("F40 CSR source row repeated");
            range.begin = size_;
            last_row_ = row;
            last_column_ = -1;
        }
        if (column <= last_column_) throw std::logic_error("F40 CSR source columns are not strictly increasing");
        if (size_ == edge_limit_) throw std::runtime_error("F40 graph exceeds the recorded edge budget");
        const auto position = size_ % page_size;
        if (!position) pages_.push_back(std::make_unique_for_overwrite<Page>());
        auto& page = *pages_.back();
        page.columns[position] = column;
        page.weights[position] = weight;
        ++size_;
        ++range.count;
        last_column_ = column;
    }

    Offset degree(Position row) const { return rows_[row].count; }
    Offset size() const { return size_; }

    Csr compact(std::span<const Position> rows, std::span<const Position> column_map, int workers = 1) const {
        Csr result;
        result.offsets.resize(rows.size()+1);
        for (std::size_t row = 0; row < rows.size(); ++row) {
            result.offsets[row+1] = result.offsets[row] + degree(rows[row]);
        }
        const auto count = result.offsets.back();
        result.columns = std::make_unique_for_overwrite<Position[]>(count);
        result.weights = std::make_unique_for_overwrite<double[]>(count);
        const bool summarize = workers > 1 && count >= reverse_threshold && count < parallel_priced_threshold;
        if (summarize) result.maxima_.resize(rows.size());
        const auto fill = [&]<bool Summarize>(std::size_t begin, std::size_t end) {
            for (auto row = begin; row < end; ++row) {
                const auto [first, length] = rows_[rows[row]];
                auto output = result.offsets[row];
                for (auto source = first; source < first+length;) {
                    const auto& page = *pages_[source / page_size];
                    const auto index = source % page_size;
                    const auto take = std::min(page_size-index, first+length-source);
                    for (Offset k = 0; k < take; ++k) {
                        const auto column = column_map[page.columns[index+k]];
                        result.columns[output+k] = column;
                        if constexpr (Summarize) result.maxima_[row].observe(page.weights[index+k], column);
                    }
                    std::copy_n(page.weights+index, take, result.weights.get()+output);
                    source += take;
                    output += take;
                }
            }
        };
        const auto fill_rows = [&](std::size_t begin, std::size_t end) {
            if (summarize) fill.operator()<true>(begin, end);
            else fill.operator()<false>(begin, end);
        };
        if (workers <= 1 || rows.size() < 2) {
            fill_rows(0, rows.size());
        } else {
            std::vector<std::future<void>> jobs;
            std::size_t first = 0;
            for (int worker = 1; worker < workers; ++worker) {
                const auto target = count / workers * worker;
                const auto last = static_cast<std::size_t>(std::lower_bound(result.offsets.begin() + first,
                    result.offsets.end()-1, target) - result.offsets.begin());
                if (first != last) jobs.push_back(std::async(std::launch::async, fill_rows, first, last));
                first = last;
            }
            fill_rows(first, rows.size());
            for (auto& job : jobs) job.get();
        }
        return result;
    }

private:
    std::vector<Row> rows_;
    std::vector<std::unique_ptr<Page>> pages_;
    Offset size_ = 0, edge_limit_;
    Position last_row_ = -1, last_column_ = -1;
};

// 扫描块独占完整且不重复的行，行内列按原始秩递增。调用方负责边数准入。
class ChunkedCsrBuilderV2 {
    static constexpr Offset page_size = 16'384;
    struct Page {
        Position columns[page_size];
        double weights[page_size];
    };
    struct Row {
        Position source;
        Offset count;
    };
    struct Chunk {
        Offset count = 0;
        std::vector<Row> rows;
        std::vector<std::unique_ptr<Page>> pages;
    };

public:
    struct ComponentRows {
        std::span<const Position> rows;
        bool summarize;
    };

    ChunkedCsrBuilderV2(Position rows, std::size_t chunks) : chunks_(chunks), degrees_(rows) {}

    void append(std::size_t chunk_index, Position row, Position column, double weight) {
        auto& chunk = chunks_[chunk_index];
        if (chunk.rows.empty() || chunk.rows.back().source != row) chunk.rows.push_back({row, 0});
        const auto position = chunk.count % page_size;
        if (!position) chunk.pages.push_back(std::make_unique_for_overwrite<Page>());
        auto& page = *chunk.pages.back();
        page.columns[position] = column;
        page.weights[position] = weight;
        ++chunk.count;
        ++chunk.rows.back().count;
    }

    Offset index_rows() {
        Offset count = 0;
        for (const auto& chunk : chunks_) {
            count += chunk.count;
            for (const auto& row : chunk.rows) {
                if (degrees_[row.source]) throw std::logic_error("F40 CSR source row repeated");
                degrees_[row.source] = row.count;
            }
        }
        return count;
    }

    Offset degree(Position row) const { return degrees_[row]; }

    std::vector<Csr> compact(std::span<const ComponentRows> components, std::span<const Position> column_map,
                            opening_cpp::OpeningWorkerSlots* idle_slots) {
        struct Destination {
            std::size_t graph, row;
        };
        std::vector<Destination> destinations(degrees_.size());
        std::vector<Csr> graphs(components.size());
        for (std::size_t index = 0; index < components.size(); ++index) {
            const auto [rows, summarize] = components[index];
            auto& graph = graphs[index];
            graph.offsets.resize(rows.size()+1);
            for (std::size_t row = 0; row < rows.size(); ++row) {
                destinations[rows[row]] = {index, row};
                graph.offsets[row+1] = graph.offsets[row] + degree(rows[row]);
            }
            const auto count = graph.offsets.back();
            graph.columns = std::make_unique_for_overwrite<Position[]>(count);
            graph.weights = std::make_unique_for_overwrite<double[]>(count);
            if (summarize) graph.maxima_.resize(rows.size());
        }

        struct Task {
            std::size_t chunk, first, last;
            Offset begin, end;
        };
        constexpr Offset task_edges = 8 * page_size;
        std::vector<Task> tasks;
        Offset total_edges = 0;
        for (std::size_t index = 0; index < chunks_.size(); ++index) {
            const auto& chunk = chunks_[index];
            total_edges += chunk.count;
            Offset edge = 0;
            std::size_t first = 0;
            while (first < chunk.rows.size()) {
                auto last = first;
                const auto begin = edge;
                do {
                    edge += chunk.rows[last++].count;
                } while (last < chunk.rows.size() && edge - begin < task_edges);
                tasks.push_back({index, first, last, begin, edge});
                first = last;
            }
        }
        std::sort(tasks.begin(), tasks.end(), [](const Task& a, const Task& b) {
            return a.end - a.begin > b.end - b.begin;
        });
        const auto limit = total_edges >= reverse_threshold && !tasks.empty()
            ? static_cast<int>(std::min<std::size_t>(tasks.size(), maximum_workers))-1 : 0;
        opening_cpp::OpeningWorkerLease workers(idle_slots, limit);
        opening_cpp::score_opening_blocks(tasks.size(), workers, workers.count(), [&](int, std::size_t index) {
            const auto& task = tasks[index];
            auto& chunk = chunks_[task.chunk];
            auto source = task.begin;
            for (auto row = task.first; row < task.last; ++row) {
                const auto [source_row, count] = chunk.rows[row];
                const auto [graph_index, destination_row] = destinations[source_row];
                auto& graph = graphs[graph_index];
                auto output = graph.offsets[destination_row];
                const auto end = source + count;
                Position previous = -1;
                bool unordered = false;
                for (; source < end;) {
                    const auto page_index = source / page_size;
                    const auto position = source % page_size;
                    const auto take = std::min(page_size-position, end-source);
                    const auto& page = *chunk.pages[page_index];
                    if (!graph.maxima_.empty()) {
                        auto& maximum = graph.maxima_[destination_row];
                        for (Offset i = 0; i < take; ++i) {
                            const auto column = column_map[page.columns[position+i]];
                            const auto weight = page.weights[position+i];
                            unordered |= column <= previous;
                            previous = column;
                            graph.columns[output+i] = column;
                            graph.weights[output+i] = weight;
                            maximum.observe(weight, column);
                        }
                    } else {
                        for (Offset i = 0; i < take; ++i) {
                            const auto column = column_map[page.columns[position+i]];
                            unordered |= column <= previous;
                            previous = column;
                            graph.columns[output+i] = column;
                        }
                        std::copy_n(page.weights+position, take, graph.weights.get()+output);
                    }
                    source += take;
                    output += take;
                    // 只有完全由本任务消费的页可以提前释放。跨任务的边界页在归并后释放。
                    if (page_index * page_size >= task.begin
                            && (position + take == page_size || source == chunk.count)) {
                        chunk.pages[page_index].reset();
                    }
                }
                if (unordered) throw std::logic_error("F40 CSR source columns are not strictly increasing");
            }
        });
        chunks_.clear();
        return graphs;
    }

private:
    std::vector<Chunk> chunks_;
    std::vector<Offset> degrees_;
};

}  // namespace f40_assignment
