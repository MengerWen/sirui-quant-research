#include "single_pass_replay_check.hpp"

#include <algorithm>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string_view>

namespace {
using Runner = decltype(&run_new);

double median(std::vector<double> values) {
    std::sort(values.begin(), values.end());
    return (values[(values.size() - 1) / 2] + values[values.size() / 2]) / 2;
}

void check(int groups, int seed, bool parallel) {
    ReplayCheck old, next;
    run_old(groups, seed, true, parallel, old);
    run_new(groups, seed, true, parallel, next);
    const auto mismatch = std::mismatch(old.fields.begin(), old.fields.end(), next.fields.begin(), next.fields.end());
    if (mismatch.first != old.fields.end() || mismatch.second != next.fields.end() ||
            old.sections != next.sections || old.floats != next.floats) {
        const auto offset = static_cast<std::size_t>(mismatch.first - old.fields.begin());
        auto section = std::string_view("unknown");
        for (const auto& [name, position] : old.sections) {
            if (position > offset) break;
            section = name;
        }
        std::cerr << "mismatch " << section << " at field " << offset << " seed " << seed
            << ", sizes " << old.fields.size() << '/' << next.fields.size();
        if (mismatch.first != old.fields.end() && mismatch.second != next.fields.end()) {
            std::cerr << ", bits " << std::hex << *mismatch.first << '/' << *mismatch.second << std::dec;
        }
        std::cerr << '\n';
        throw std::runtime_error("bitwise comparison failed");
    }
    if (groups && (next.chains == 0 || next.aggressive == 0 || next.f40 == 0 || next.bbo == 0 || next.templates == 0)) {
        throw std::runtime_error("fixture did not exercise all required scoring paths");
    }
    std::cout << "exact seed=" << seed << " parallel=" << parallel << " events=" << next.events
        << " orders=" << next.orders << " scored=" << next.scored << " paths=" << next.chains
        << " aggressive=" << next.aggressive << " f40=" << next.f40 << " bbo=" << next.bbo
        << " template_assignments=" << next.templates << " fields=" << next.fields.size()
        << " floats=" << next.floats << std::endl;
}

void benchmark(int groups, int seed, int repetitions) {
    std::vector<double> old_inner, new_inner, old_full, new_full;
    const auto one = [&](Runner run, auto& inner, auto& full) {
        ReplayCheck result;
        run(groups, seed, false, false, result);
        inner.push_back(result.inner_ms);
        full.push_back(result.full_ms);
    };
    for (int i = 0; i < repetitions; ++i) {
        one(run_old, old_inner, old_full);
        one(run_new, new_inner, new_full);
        one(run_new, new_inner, new_full);
        one(run_old, old_inner, old_full);
        std::cout << "abba groups=" << groups << " round=" << i + 1 << " inner_ms=";
        for (auto value : {old_inner[2*i], new_inner[2*i], new_inner[2*i+1], old_inner[2*i+1]}) {
            std::cout << ' ' << value;
        }
        std::cout << " full_ms=";
        for (auto value : {old_full[2*i], new_full[2*i], new_full[2*i+1], old_full[2*i+1]}) {
            std::cout << ' ' << value;
        }
        std::cout << std::endl;
    }
    const auto inner_old = median(old_inner), inner_new = median(new_inner);
    const auto full_old = median(old_full), full_new = median(new_full);
    std::cout << "median groups=" << groups << " n=" << old_inner.size() << " inner_ms=" << inner_old
        << " -> " << inner_new << " reduction=" << 100 * (1 - inner_new / inner_old) << "%"
        << " full_ms=" << full_old << " -> " << full_new << " reduction="
        << 100 * (1 - full_new / full_old) << "%" << std::endl;
}
}  // namespace

int main(int argc, char** argv) {
    try {
        const auto repetitions = argc > 1 ? std::stoi(argv[1]) : 5;
        std::cout << std::fixed << std::setprecision(3);
        check(0, 1, false);
        check(32, 2, false);
        check(256, 3, false);
        check(512, 4, true);
        check(1600, 6, false);
        if (repetitions > 0) {
            benchmark(256, 3, repetitions);
            benchmark(1600, 6, repetitions);
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
