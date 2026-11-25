#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <utility>
#include <vector>

struct ReplayCheck {
    std::vector<std::uint64_t> fields;
    std::vector<std::pair<std::string, std::size_t>> sections;
    std::size_t floats = 0;
    std::size_t events = 0, orders = 0, scored = 0, chains = 0, aggressive = 0, f40 = 0, bbo = 0, templates = 0;
    double inner_ms = 0.0, full_ms = 0.0;
};

extern "C" void run_old(int groups, int seed, bool check, bool parallel, ReplayCheck& result);
extern "C" void run_new(int groups, int seed, bool check, bool parallel, ReplayCheck& result);
