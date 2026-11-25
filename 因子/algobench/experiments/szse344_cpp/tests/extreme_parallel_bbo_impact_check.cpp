#include "extreme_parallel_bbo_impact_check.hpp"

#include <algorithm>
#include <array>
#include <dlfcn.h>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string_view>

namespace {
class Runner {
public:
    explicit Runner(const char* path) : library_(dlopen(path, RTLD_NOW | RTLD_LOCAL)) {
        if (!library_) throw std::runtime_error(dlerror());
        run = reinterpret_cast<RunExtremeOpening>(dlsym(library_, "run_extreme_opening"));
        if (!run) throw std::runtime_error(dlerror());
    }
    ~Runner() { dlclose(library_); }
    Runner(const Runner&) = delete;
    Runner& operator=(const Runner&) = delete;
    RunExtremeOpening run;

private:
    void* library_;
};

void report(std::string_view name, int shape, int slots, const ExtremeOpeningRun& result) {
    std::cout << std::fixed << std::setprecision(6) << name << " shape=" << shape << " slots=" << slots
        << " bbo_wall=" << result.bbo.wall_seconds << " bbo_cpu=" << result.bbo.cpu_seconds
        << " full_wall=" << result.full.wall_seconds << " full_cpu=" << result.full.cpu_seconds
        << " bbo_ordering_seconds=" << result.bbo_ordering_ns / 1e9 << " rss_kib=" << result.max_rss_kib
        << " events=" << result.events << " windows=" << result.windows << " orders=" << result.orders
        << " enumerated=" << result.enumerated << " scored=" << result.scored << " bbo_edges=" << result.bbo_edges
        << " bbo_matches=" << result.bbo_matches << " f40=" << result.f40_matches
        << " templates=" << result.template_assignments << std::endl;
}

void verify(const Runner& old, const Runner& current, int shape) {
    ExtremeOpeningRun reference, candidate;
    old.run(shape, 16, true, reference);
    report("verify_old", shape, 16, reference);
    current.run(shape, 16, true, candidate);
    report("verify_new", shape, 16, candidate);
    const auto [left, right] = std::mismatch(reference.fields.begin(), reference.fields.end(),
        candidate.fields.begin(), candidate.fields.end());
    if (left != reference.fields.end() || right != candidate.fields.end() || reference.sections != candidate.sections
            || reference.floats != candidate.floats) {
        const auto offset = static_cast<std::size_t>(left - reference.fields.begin());
        auto section = std::upper_bound(reference.sections.begin(), reference.sections.end(), offset,
            [](auto position, const auto& item) { return position < item.second; });
        if (section != reference.sections.begin()) --section;
        std::cerr << "mismatch in " << section->first << " at local field " << offset - section->second
            << " absolute=" << offset << " old_size=" << reference.fields.size()
            << " new_size=" << candidate.fields.size() << " old=" << std::hex
            << (left == reference.fields.end() ? 0 : *left)
            << " new=" << (right == candidate.fields.end() ? 0 : *right) << '\n';
        throw std::logic_error("opening fields differ");
    }
    if (!candidate.impact_winners || !candidate.chain_winners) throw std::logic_error("missing winner coverage");
    std::cout << "0 ULP shape=" << shape << " fields=" << candidate.fields.size() << " floats=" << candidate.floats
        << " impact_winners=" << candidate.impact_winners << " chain_winners=" << candidate.chain_winners << std::endl;
}

void alternate(const Runner& old, const Runner& current, int shape, int slots) {
    std::array<ExtremeOpeningRun, 4> runs;
    const std::array names{"old", "new", "new", "old"};
    const std::array functions{old.run, current.run, current.run, old.run};
    for (std::size_t i = 0; i < runs.size(); ++i) {
        functions[i](shape, slots, false, runs[i]);
        report(names[i], shape, slots, runs[i]);
    }
    const auto reduction = [&](auto stage, auto measurement) {
        const auto before = (runs[0].*stage).*measurement + (runs[3].*stage).*measurement;
        const auto after = (runs[1].*stage).*measurement + (runs[2].*stage).*measurement;
        return 100.0 * (1.0 - after / before);
    };
    constexpr auto wall = &ExtremeOpeningRun::Timing::wall_seconds;
    constexpr auto cpu = &ExtremeOpeningRun::Timing::cpu_seconds;
    std::cout << "reduction_percent shape=" << shape << " slots=" << slots
        << " bbo_wall=" << reduction(&ExtremeOpeningRun::bbo, wall)
        << " bbo_cpu=" << reduction(&ExtremeOpeningRun::bbo, cpu)
        << " full_wall=" << reduction(&ExtremeOpeningRun::full, wall)
        << " full_cpu=" << reduction(&ExtremeOpeningRun::full, cpu) << std::endl;
}
}  // namespace

int main(int argc, char** argv) try {
    if (argc != 6) throw std::invalid_argument("usage: check OLD.so NEW.so verify|bench|old|new SHAPE SLOTS");
    const Runner old(argv[1]), current(argv[2]);
    const std::string_view mode(argv[3]);
    const auto shape = std::stoi(argv[4]), slots = std::stoi(argv[5]);
    if (shape < 0 || shape > 2 || slots < 0 || slots > 16) throw std::invalid_argument("invalid shape or slot count");
    if (mode == "verify") {
        verify(old, current, shape);
    } else if (mode == "bench") {
        alternate(old, current, shape, slots);
    } else if (mode == "old" || mode == "new") {
        ExtremeOpeningRun run;
        (mode == "old" ? old.run : current.run)(shape, slots, false, run);
        report(mode, shape, slots, run);
    } else {
        throw std::invalid_argument("invalid run mode");
    }
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
