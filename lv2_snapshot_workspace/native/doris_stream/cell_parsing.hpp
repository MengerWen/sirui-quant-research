#pragma once

#include <charconv>
#include <stdexcept>
#include <string_view>

namespace sirui::doris_stream::detail {

inline constexpr std::size_t max_fields = 10, max_cell_bytes = 64;

template <typename T> T number(std::string_view text) {
    T result{};
    const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), result);
    if (error != std::errc() || end != text.data() + text.size())
        throw std::runtime_error("invalid or unrepresentable Doris numeric value");
    return result;
}

inline bool text_nan(std::string_view text) {
    if (text.starts_with('-') || text.starts_with('+')) text.remove_prefix(1);
    return text.size() >= 3 && (text[0] == 'n' || text[0] == 'N') &&
        (text[1] == 'a' || text[1] == 'A') && (text[2] == 'n' || text[2] == 'N');
}

inline int code_number(std::string_view text) {
    if (text.empty() || text.size() > 6) return -1;
    int value = 0;
    for (const auto c : text) {
        if (c < '0' || c > '9') return -1;
        value = value * 10 + (c - '0');
    }
    return value;
}
}
