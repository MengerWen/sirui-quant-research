#include "page_core.hpp"
#include "sse_page_envelope.hpp"
#include "stage2_native_probes.hpp"

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

#include <array>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string_view>
#include <vector>
#ifdef SSE340_STAGE2C
#include <arrow/buffer.h>
#endif

int main(int argc, char** argv) {
#ifdef SSE340_STAGE2C
    if (argc >= 2 && std::string_view(argv[1]) == "opening-stock-stream")
        return sse340::run_opening_stock_stream(argc, argv);
#endif
    if (argc == 2 && std::string_view(argv[1]) == "--version") {
        std::cout << "sse340_page_probe SHPAGES1 ABI 1\n";
        return 0;
    }
    if (argc == 3 && std::string_view(argv[2]) == "--dry-run"
        && (argv[1] == sse340::native_probe_mode || argv[1] == sse340::native_probe_fixture_mode)) {
        std::cout << sse340::native_probe_version
                  << " local SHPAGES1 stdin -> Arrow IPC stdout; one stock and 09:35 cutoff; "
                     "optional previous close in 0.01 yuan ticks\n";
        return 0;
    }
    try {
#ifdef SSE340_STAGE2C
        const auto authorized_sha = sse340::calibrated_runtime_sha(argc, argv);
        if (!authorized_sha.empty() && argc != 3)
            throw std::invalid_argument("calibrated runtime authorization requires mode and path");
#endif
        if (argc < 2 || argc > 3) throw std::invalid_argument(
            "usage: sse340_page_probe opening-auxiliary[-public-qv]|opening-audit RUNTIME.json "
            "or contract[-audit|-public-qv]|contract-stage2a[-audit]|contract-stage2b[-audit]"
#ifdef SSE340_STAGE2C
            "|contract-stage2c[-audit]|contract-stage2c-audit-parallel"
            " or opening-full[-audit|-audit-parallel|-public-qv] RUNTIME.json"
#endif
            " or opening-native-probes-v1|contract-native-probes-v1 [PREVIOUS_CLOSE_TICKS|--dry-run]"
        );
#ifdef _WIN32
        if (_setmode(_fileno(stdin), _O_BINARY) == -1 || _setmode(_fileno(stdout), _O_BINARY) == -1)
            throw std::runtime_error("unable to set binary stream mode");
#endif
        std::ios::sync_with_stdio(false);
        std::vector<char> buffer;
        std::array<char, 65536> chunk;
        while (std::cin.read(chunk.data(), chunk.size()) || std::cin.gcount()) {
            const auto read = std::cin.gcount();
            if (read > sse340::max_envelope_bytes - static_cast<std::int64_t>(buffer.size()))
                throw std::invalid_argument("input exceeds the SHPAGES1 byte limit");
            buffer.insert(buffer.end(), chunk.data(), chunk.data() + read);
        }
        if (!std::cin.eof()) throw std::runtime_error("failed to read SHPAGES1 stdin");
#ifdef SSE340_STAGE2C
        if (!authorized_sha.empty()) {
            const auto packet = sse340::opening_authorized_page(buffer.data(), buffer.size(), argv[1], argv[2], authorized_sha);
            if (!std::cout.write(reinterpret_cast<const char*>(packet->data()), packet->size()) || !std::cout.flush())
                throw std::runtime_error("failed to write Arrow stdout");
            return 0;
        }
#endif
        const void* result = nullptr;
        std::int64_t bytes = 0;
        void* lease = nullptr;
        if (sse340_page_run(buffer.data(), buffer.size(), argv[1], argc == 3 ? argv[2] : nullptr,
            &result, &bytes, &lease))
            throw std::runtime_error(sse340_page_last_error());
        const std::unique_ptr<void, decltype(&sse340_page_release)> owner(lease, sse340_page_release);
        if (!std::cout.write(static_cast<const char*>(result), bytes) || !std::cout.flush())
            throw std::runtime_error("failed to write Arrow stdout");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "sse340_page_probe: " << error.what() << '\n';
        return 1;
    }
}
