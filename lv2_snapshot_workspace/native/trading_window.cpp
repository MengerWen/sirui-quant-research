#include "trading_window_core.hpp"

#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>

#if defined(_WIN32)
#define WINDOW_API extern "C" __declspec(dllexport)
#else
#define WINDOW_API extern "C" __attribute__((visibility("default")))
#endif
#define WINDOW_STRING_INNER(value) #value
#define WINDOW_STRING(value) WINDOW_STRING_INNER(value)

using Json = nlohmann::json;

WINDOW_API const char* sirui_trading_window_source() noexcept {
    return WINDOW_STRING(TRADING_WINDOW_HASH);
}

WINDOW_API void* sirui_trading_calendar_create(const char* data, std::size_t size) noexcept {
    try {
        auto years = Json::parse(data, data + size).at("years");
        if (!years.is_object()) return nullptr;
        return new Json(std::move(years));
    } catch (...) {
        return nullptr;
    }
}

WINDOW_API void sirui_trading_calendar_destroy(void* calendar) noexcept {
    delete static_cast<Json*>(calendar);
}

WINDOW_API int sirui_trading_window_eval(const void* calendar, std::int64_t micros, double budget,
                                       std::int64_t start_seconds, std::int64_t end_seconds,
                                       double* wait_seconds) noexcept {
    try {
        if (calendar == nullptr || wait_seconds == nullptr) return -1;
        const auto value = trading_window::evaluate(*static_cast<const Json*>(calendar),
            trading_window::BeijingTime(std::chrono::microseconds(micros)), budget,
            std::chrono::seconds(start_seconds), std::chrono::seconds(end_seconds));
        *wait_seconds = value.wait_seconds;
        return static_cast<int>(value.day);
    } catch (...) {
        return -1;
    }
}

#ifdef TRADING_WINDOW_CLI
int main(int argc, char** argv) {
    try {
        if (argc != 4) throw std::invalid_argument(
            "usage: trading_window CALENDAR BEIJING_WALL_EPOCH_MICROSECONDS QUERY_BUDGET_SECONDS");
        const std::string path(argv[1]);
        std::ifstream calendar{std::filesystem::path(std::u8string(path.begin(), path.end()))};
        const auto years = Json::parse(calendar).at("years");
        if (!years.is_object()) throw std::invalid_argument("calendar years must be an object");
        std::size_t position = 0;
        const auto micros = std::stoll(argv[2], &position);
        if (argv[2][position] != '\0') throw std::invalid_argument("invalid Beijing timestamp");
        const auto budget = std::stod(argv[3], &position);
        if (argv[3][position] != '\0') throw std::invalid_argument("invalid query budget");
        const auto value = trading_window::evaluate(years,
            trading_window::BeijingTime(std::chrono::microseconds(micros)), budget);
        std::cout << Json{{"status", static_cast<int>(value.day)}, {"wait_seconds", value.wait_seconds}}.dump() << '\n';
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
#endif
