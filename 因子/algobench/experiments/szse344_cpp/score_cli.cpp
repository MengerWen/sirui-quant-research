#include "score_probe.hpp"
#include <array>
#include <bit>
#include <iostream>
#include <stdexcept>
#include <string_view>
#include <vector>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

namespace {
template <class T>
void read(T* buffer, std::streamsize size) {
    if (!std::cin.read(reinterpret_cast<char*>(buffer), size * sizeof(T))) {
        throw std::runtime_error("truncated score probe input");
    }
}

template <class T>
void read(std::vector<T>& buffer) {
    read(buffer.data(), buffer.size());
}

template <class T>
void write(const std::vector<T>& buffer) {
    std::cout.write(reinterpret_cast<const char*>(buffer.data()), buffer.size() * sizeof(T));
}

void run() {
    using namespace szse344;
    static_assert(std::endian::native == std::endian::little);
    std::array<char, 8> magic;
    read(magic.data(), magic.size());
    if (std::string_view(magic.data(), magic.size()) != "SZSCORE2") {
        throw std::runtime_error("unknown score probe protocol");
    }
    std::array<std::int64_t, 3> shape;
    read(shape.data(), shape.size());
    const auto [rows, anchors, backend] = shape;
    if (rows <= 0 || rows > max_probe_rows || anchors <= 0 || anchors > rows) {
        throw std::runtime_error("score probe shape exceeds its bounds");
    }

    std::array<std::uint8_t, signature_bytes> signature;
    std::vector<double> input(rows * score_input_columns);
    std::vector<std::int8_t> lanes(rows), modes(rows);
    std::vector<std::int64_t> anchor(rows), sequence(rows), ids(rows);
    read(signature.data(), signature.size());
    read(input);
    read(lanes);
    read(modes);
    read(anchor);
    read(sequence);
    read(ids);
    if (std::cin.peek() != std::char_traits<char>::eof()) {
        throw std::runtime_error("unexpected trailing input");
    }

    std::vector<double> output(rows * score_output_columns);
    std::vector<std::int64_t> winners(anchors);
    if (szse344_score_probe(rows, anchors, backend, signature.data(), input.data(), lanes.data(),
                            modes.data(), anchor.data(), sequence.data(), ids.data(),
                            output.data(), winners.data())) {
        throw std::runtime_error("score probe computation failed");
    }
    write(output);
    write(winners);
    if (!std::cout.flush()) {
        throw std::runtime_error("score probe output failed");
    }
}
}

int main() {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    try {
        run();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
