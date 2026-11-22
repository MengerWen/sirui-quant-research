#include "../../../third_party/nlohmann-json/json.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <numeric>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#ifdef _WIN32
#define NOMINMAX
#include <fcntl.h>
#include <io.h>
#include <windows.h>
#else
#include <unistd.h>
#endif

using Json = nlohmann::json;
namespace fs = std::filesystem;

namespace {
constexpr std::array fields{"stock_count", "l1_events", "orders", "trades", "raw_bytes"};

// Python uses the shortest round-tripping significand and fixed form for exponents -4..15.
std::string decimal(double value) {
    if (!std::isfinite(value)) throw std::invalid_argument("non-finite JSON number");
    char buffer[64];
    auto result = std::to_chars(buffer, buffer + sizeof buffer, value, std::chars_format::scientific);
    if (result.ec != std::errc{}) throw std::runtime_error("float formatting failed");
    std::string text(buffer, result.ptr);
    auto split = text.find('e');
    int exponent = std::stoi(text.substr(split + 1));
    if (exponent < -4 || exponent >= 16) return text;
    std::string sign = std::signbit(value) ? "-" : "";
    std::string digits = text.substr(sign.size(), split - sign.size());
    if (digits.size() > 1) digits.erase(1, 1);
    int point = exponent + 1;
    if (point <= 0) return sign + "0." + std::string(-point, '0') + digits;
    if (static_cast<size_t>(point) >= digits.size())
        return sign + digits + std::string(point - digits.size(), '0') + ".0";
    return sign + digits.substr(0, point) + "." + digits.substr(point);
}

void write_json(std::ostream& out, const Json& value) {
    if (value.is_number_float()) out << decimal(value.get<double>());
    else if (value.is_array() || value.is_object()) {
        bool object = value.is_object(), first = true;
        out << (object ? '{' : '[');
        for (auto it = value.begin(); it != value.end(); ++it) {
            if (!first) out << ',';
            first = false;
            if (object) out << Json(it.key()).dump() << ':';
            write_json(out, *it);
        }
        out << (object ? '}' : ']');
    } else out << value.dump();
}

double metric(const Json& value) {
    double number;
    if (value.is_number()) number = value.get<double>();
    else if (value.is_boolean()) number = value.get<bool>() ? 1.0 : 0.0;
    else if (value.is_string()) {
        const auto& text = value.get_ref<const std::string&>();
        std::string cleaned;
        for (size_t i = 0; i < text.size(); ++i) {
            if (text[i] == '_' && i && i + 1 < text.size() &&
                text[i-1] >= '0' && text[i-1] <= '9' && text[i+1] >= '0' && text[i+1] <= '9') continue;
            cleaned.push_back(text[i]);
        }
        char* end = nullptr;
        number = std::strtod(cleaned.c_str(), &end);
        if (end == cleaned.c_str() || cleaned.find_first_of("xX") != std::string::npos ||
            cleaned.find_first_not_of(" \t\r\n\v\f", end - cleaned.c_str()) != std::string::npos)
            throw std::invalid_argument("non-numeric load metric");
    } else throw std::invalid_argument("missing load metric");
    if (!std::isfinite(number) || number < 0.0)
        throw std::invalid_argument("load metric must be finite and nonnegative");
    return number;
}

Json select_day(const Json& rows) {
    if (!rows.is_array() || rows.empty()) throw std::invalid_argument("expected nonempty dates list");
    std::set<std::string> dates;
    std::vector<Json> ranked;
    std::vector<std::array<double, fields.size()>> matrix(rows.size());
    std::vector<double> sums(rows.size());
    for (size_t i = 0; i < rows.size(); ++i) {
        const auto& row = rows.at(i);
        std::string day = row.at("date").get<std::string>();
        if (day.empty() || !dates.insert(day).second || row.at("metadata_complete") != true)
            throw std::invalid_argument("incomplete or duplicate benchmark date: " + day);
        Json metadata = Json::object();
        for (size_t j = 0; j < fields.size(); ++j) {
            metadata[fields[j]] = row.at(fields[j]);
            matrix[i][j] = metric(row.at(fields[j]));
        }
        ranked.push_back({{"date",day},{"metadata",std::move(metadata)},{"field_ranks",Json::object()}});
    }
    std::vector<size_t> order(rows.size());
    std::iota(order.begin(), order.end(), 0);
    for (size_t j = 0; j < fields.size(); ++j) {
        std::sort(order.begin(), order.end(), [&](size_t a, size_t b){return matrix[a][j] < matrix[b][j];});
        for (size_t first = 0; first < order.size();) {
            size_t end = first + 1;
            while (end < order.size() && matrix[order[end]][j] == matrix[order[first]][j]) ++end;
            double rank = ((static_cast<double>(first) + 1.0 + static_cast<double>(end)) / 2.0) / rows.size();
            for (size_t k = first; k < end; ++k) {
                ranked[order[k]]["field_ranks"][fields[j]] = rank;
                sums[order[k]] += rank;
            }
            first = end;
        }
    }
    constexpr double target = 0.75;
    size_t selected = 0;
    double best = std::numeric_limits<double>::infinity();
    for (size_t i = 0; i < ranked.size(); ++i) {
        double composite = sums[i] / fields.size();
        double distance = std::abs(composite - target);
        ranked[i]["composite_rank"] = composite;
        ranked[i]["absolute_distance_to_target"] = distance;
        if (distance < best || (distance == best && ranked[i]["date"] < ranked[selected]["date"])) {
            selected = i;
            best = distance;
        }
    }
    Json result = {{"schema_version","open5m-calibration-benchmark-day-selection-v1"},
        {"selection_method","closest_to_p75_average_true_rank_v1"},{"target_percentile",target},
        {"tie_break","earlier_date"},{"metadata_fields",fields},{"eligible_date_count",rows.size()},
        {"selected_date",ranked[selected]["date"]},{"selected_composite_rank",ranked[selected]["composite_rank"]}};
    std::sort(ranked.begin(), ranked.end(), [](const Json& a,const Json& b){return a.at("date") < b.at("date");});
    result["ranked_dates"] = std::move(ranked);
    return result;
}

void publish(const fs::path& output, const std::string& bytes) {
    fs::path directory = fs::absolute(output).parent_path();
    fs::create_directories(directory);
#ifdef _WIN32
    wchar_t temporary[MAX_PATH];
    if (!GetTempFileNameW(directory.c_str(), L"p75", 0, temporary)) throw std::runtime_error("cannot create temporary file");
    fs::path pending(temporary);
    FILE* file = _wfopen(pending.c_str(), L"wb");
#else
    std::string name = (directory / ".p75-XXXXXX").string();
    int fd = mkstemp(name.data());
    if (fd < 0) throw std::runtime_error("cannot create temporary file");
    fs::path pending(name);
    FILE* file = fdopen(fd, "wb");
    if (!file) close(fd);
#endif
    try {
        if (!file) throw std::runtime_error("cannot open temporary output");
        bool ok = std::fwrite(bytes.data(), 1, bytes.size(), file) == bytes.size() && std::fflush(file) == 0;
#ifdef _WIN32
        ok = ok && _commit(_fileno(file)) == 0;
#else
        ok = ok && fsync(fileno(file)) == 0;
#endif
        if (std::fclose(file) != 0 || !ok) throw std::runtime_error("cannot flush output");
#ifdef _WIN32
        if (!MoveFileExW(pending.c_str(),output.c_str(),MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
            throw std::runtime_error("cannot publish output");
#else
        fs::rename(pending,output);
#endif
    } catch (...) {
        std::error_code ignored;
        fs::remove(pending, ignored);
        throw;
    }
}
}

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
#else
int main(int argc, char** argv) {
#endif
    try {
        fs::path metadata, output;
        for (int i = 1; i < argc; ++i) {
            fs::path flag(argv[i]);
            if (i + 1 >= argc || (flag != "--metadata" && flag != "--output"))
                throw std::invalid_argument("usage: select_open5m_calibration_benchmark_day --metadata FILE --output FILE");
            (flag == "--metadata" ? metadata : output) = argv[++i];
        }
        if (metadata.empty() || output.empty()) throw std::invalid_argument("--metadata and --output are required");
        std::ifstream input(metadata, std::ios::binary);
        if (!input) throw std::runtime_error("cannot open metadata");
        Json source = Json::parse(input);
        Json result = select_day(source.is_object() ? source.at("dates") : source);
        std::ostringstream bytes;
        write_json(bytes, result);
        publish(output, bytes.str() + "\n");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
