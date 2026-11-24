#pragma once

#include <charconv>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace research {
namespace fs = std::filesystem;

inline std::string utf8(const fs::path& path) {
    const auto bytes = path.u8string();
    return {bytes.begin(), bytes.end()};
}

inline fs::path path(std::string_view name) {
    std::u8string bytes(name.begin(), name.end());
    return fs::path(bytes);
}

inline std::string_view trim(std::string_view value) {
    const auto start = value.find_first_not_of(" \t\r\n");
    if (start == value.npos) return {};
    return value.substr(start, value.find_last_not_of(" \t\r\n") - start + 1);
}

template<class T>
T number(std::string_view value) {
    T result{};
    const auto [end, error] = std::from_chars(value.data(), value.data() + value.size(), result);
    if (error != std::errc{} || end != value.data() + value.size())
        throw std::invalid_argument("invalid number: " + std::string(value));
    return result;
}

inline std::chrono::sys_days trading_day(std::string_view text) {
    using namespace std::chrono;
    if (text.size() != 10 || text[4] != '-' || text[7] != '-')
        throw std::invalid_argument("expected date YYYY-MM-DD: " + std::string(text));
    const auto date = year(number<int>(text.substr(0, 4))) /
        number<unsigned>(text.substr(5, 2)) / number<unsigned>(text.substr(8, 2));
    if (!date.ok() || int(date.year()) < 1)
        throw std::invalid_argument("invalid date: " + std::string(text));
    return sys_days(date);
}

inline std::string stock_code(std::string_view code) {
    if (code.empty() || code.size() > 6 || code.find_first_not_of("0123456789") != code.npos)
        throw std::invalid_argument("expected a security code of up to six ASCII digits");
    return std::string(6 - code.size(), '0') + std::string(code);
}

inline std::vector<std::string> split_dates(std::string_view argument) {
    std::vector<std::string> dates;
    std::set<std::string> seen;
    while (!argument.empty()) {
        const auto delimiter = argument.find(',');
        const std::string date(trim(argument.substr(0, delimiter)));
        if (!date.empty()) {
            trading_day(date);
            if (seen.insert(date).second) dates.push_back(date);
        }
        if (delimiter == argument.npos) break;
        argument.remove_prefix(delimiter + 1);
    }
    return dates;
}

inline fs::path default_output(std::string_view package) {
    if (const auto* root = std::getenv("SIRUI_OUTPUT_ROOT"); root && *root)
        return path(root) / package;
    if (const auto* repo = std::getenv("SIRUI_REPO_ROOT"); repo && *repo)
        return path(repo) / "outputs" / package;
    const fs::path source_root = path(SIRUI_RESEARCH_SOURCE_ROOT);
    return source_root / "outputs" / package;
}

inline void write_text(const fs::path& target, std::string_view contents) {
    const auto parent = target.has_parent_path() ? target.parent_path() : fs::current_path();
    fs::create_directories(parent);
    const auto token = std::chrono::steady_clock::now().time_since_epoch().count();
    const auto staging = parent / (".c3-text-" + std::to_string(token));
    if (!fs::create_directory(staging)) throw std::runtime_error("cannot reserve text staging");
    const auto file = staging / "data";
    try {
        std::ofstream output(file, std::ios::binary);
        output << contents;
        output.close();
        if (!output) throw std::runtime_error("cannot write " + utf8(target));
        std::ifstream input(file, std::ios::binary);
        const std::string readback{std::istreambuf_iterator<char>(input), {}};
        if (!input || readback != contents) throw std::runtime_error("text readback differs: " + utf8(target));
        input.close();
        fs::rename(file, target);
    } catch (...) {
        std::error_code ignored;
        fs::remove(file, ignored);
        fs::remove(staging, ignored);
        throw;
    }
    fs::remove(staging);
}

class Options {
public:
    Options(const std::vector<std::string>& args, std::size_t start,
            const std::set<std::string>& valued, const std::set<std::string>& flags = {}) {
        for (std::size_t i = start; i < args.size(); ++i) {
            const auto equal = args[i].find('=');
            const auto name = args[i].substr(0, equal);
            std::string value;
            if (valued.contains(name)) {
                if (equal != std::string::npos) value = args[i].substr(equal + 1);
                else if (i + 1 < args.size() && !args[i + 1].starts_with("--")) value = args[++i];
                if (value.empty()) throw std::invalid_argument("missing value for " + name);
            } else if (!flags.contains(name) || equal != std::string::npos) {
                throw std::invalid_argument("unknown option: " + name);
            }
            if (!values_.emplace(name, std::move(value)).second)
                throw std::invalid_argument("repeated option: " + name);
        }
    }

    bool has(const std::string& name) const { return values_.contains(name); }

    std::string get(const std::string& name, std::string fallback) const {
        const auto it = values_.find(name);
        return it == values_.end() ? std::move(fallback) : it->second;
    }

    const std::string& require(const std::string& name) const {
        const auto it = values_.find(name);
        if (it == values_.end()) throw std::invalid_argument("required option: " + name);
        return it->second;
    }

private:
    std::map<std::string, std::string> values_;
};
} // namespace research
