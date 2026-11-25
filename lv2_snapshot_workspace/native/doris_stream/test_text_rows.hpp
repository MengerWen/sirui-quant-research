#pragma once

#include "text_page.hpp"
#include "cell_parsing.hpp"

namespace sirui::doris_stream::test {
struct TextRow {
    std::array<const char*, detail::max_fields> fields;
    std::array<unsigned long, detail::max_fields> lengths;
};

inline std::vector<TextRow> text_rows(const arrow::Buffer& data, std::size_t columns) {
    std::vector<TextRow> result;
    auto remaining = std::string_view(reinterpret_cast<const char*>(data.data()), data.size());
    while (!remaining.empty()) {
        TextRow row{};
        for (std::size_t column = 0; column < columns; ++column) {
            const auto end = remaining.find(column + 1 == columns ? '\n' : '\t');
            if (end == remaining.npos) throw std::runtime_error("incomplete text fixture row");
            const auto field = remaining.substr(0, end);
            // Exercise both the protocol NULL pointer and legacy marker.
            row.fields[column] = field == R"(\N)" && (result.size() + column) % 2 == 0
                ? nullptr : field.data();
            row.lengths[column] = static_cast<unsigned long>(end);
            remaining.remove_prefix(end + 1);
        }
        result.push_back(row);
    }
    return result;
}

inline ReadResult text_page(const Query& query, const Options& options, Metrics& metrics,
                            std::span<const TextRow> rows) {
    std::array<detail::TextField, detail::max_fields> types{};
    detail::TextPage page(query, options, std::span(types.data(), query.table.columns.size()));
    for (const auto& row : rows)
        if (!page.append(row.fields.data(), row.lengths.data())) break;
    return page.finish(metrics);
}
}
