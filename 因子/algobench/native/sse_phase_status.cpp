#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>

#if defined(_WIN32)
#define PHASE_API extern "C" __declspec(dllexport)
#else
#define PHASE_API extern "C" __attribute__((visibility("default")))
#endif
#define PHASE_HASH_VALUE(value) #value
#define PHASE_HASH(value) PHASE_HASH_VALUE(value)

namespace {
constexpr std::size_t code_width = 6;
constexpr int invalid_code = -1;

int stock_number(const char* value) {
    int result = 0;
    for (std::size_t i = 0; i < code_width; ++i) {
        if (value[i] < '0' || value[i] > '9') return invalid_code;
        result = 10 * result + (value[i] - '0');
    }
    return result;
}

class PhaseStatuses {
public:
    PhaseStatuses(std::size_t stock_count, const char* stocks, std::uint8_t* status) : status_(status) {
        stock_index_.reserve(stock_count);
        for (std::size_t index = 0; index < stock_count; ++index) {
            const auto stock = stock_number(stocks + index * code_width);
            if (stock == invalid_code || !stock_index_.emplace(stock, index).second)
                throw std::invalid_argument("stock codes must be unique six-digit values");
        }
        std::fill_n(status_, stock_count, 0);
    }

    void observe(const char* code, double clock, bool excluded) {
        if (!(clock >= 93'000'000 && clock < 93'500'000)) return;
        const auto stock = stock_index_.find(stock_number(code));
        if (stock != stock_index_.end()) status_[stock->second] |= excluded ? 3 : 1;
    }

private:
    std::unordered_map<int, std::size_t> stock_index_;
    std::uint8_t* status_;
};
}  // namespace

PHASE_API const char* sse_phase_status_source() noexcept { return PHASE_HASH(SSE_PHASE_STATUS_HASH); }

PHASE_API int sse_phase_statuses(std::size_t rows, const char* codes, const double* clock,
                                const std::uint8_t* excluded, std::size_t stock_count,
                                const char* stocks, std::uint8_t* output) noexcept {
    try {
        if ((rows && (!codes || !clock || !excluded)) || !stocks || !output
                || std::max(rows, stock_count) > std::numeric_limits<std::size_t>::max() / code_width) return -1;
        PhaseStatuses statuses(stock_count, stocks, output);
        for (std::size_t row = 0; row < rows; ++row)
            statuses.observe(codes + row * code_width, clock[row], excluded[row] != 0);
        return 0;
    } catch (...) {
        return -1;
    }
}

#ifdef SSE_PHASE_STATUS_CLI
int main(int argc, char** argv) {
    try {
        if (argc < 2) throw std::invalid_argument("usage: sse_phase_status STOCK [STOCK ...]; stdin: CODE MDTIME EXCLUDED");
        std::string codes;
        for (int i = 1; i < argc; ++i) {
            const std::string code(argv[i]);
            if (code.size() != code_width) throw std::invalid_argument("stock codes must have six digits");
            codes += code;
        }
        std::vector<std::uint8_t> status(static_cast<std::size_t>(argc - 1));
        PhaseStatuses states(status.size(), codes.data(), status.data());
        std::string line;
        while (std::getline(std::cin, line)) {
            std::istringstream row(line);
            std::string code, extra;
            double clock = 0;
            int excluded = 0;
            if (!(row >> code >> clock >> excluded) || code.size() < code_width || (row >> extra)
                    || excluded < 0 || excluded > 1) throw std::invalid_argument("invalid SSE phase row");
            states.observe(code.data(), clock, excluded != 0);
        }
        for (int i = 1; i < argc; ++i) {
            const auto flag = status[static_cast<std::size_t>(i - 1)];
            std::cout << argv[i] << '\t' << bool(flag & 1) << '\t' << bool(flag & 2) << '\n';
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
#endif
