#include "s4d_run.hpp"

#include <algorithm>
#include <cstdlib>
#include <dlfcn.h>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sched.h>
#include <set>
#include <stdexcept>
#include <string_view>

namespace {
class Library {
public:
    Library(const char* path, int shape) : handle(dlopen(path, RTLD_NOW | RTLD_LOCAL)) {
        if (!handle) throw std::runtime_error(dlerror());
        run = reinterpret_cast<S4dRunFunction>(dlsym(handle, shape == 4 ? "run_s4d_graph" : "run_s4d"));
        if (!run) throw std::runtime_error(dlerror());
    }
    ~Library() { dlclose(handle); }
    Library(const Library&) = delete;
    Library& operator=(const Library&) = delete;
    S4dRunFunction run;

private:
    void* handle;
};

void report(char arm, const S4dRun& r) {
    constexpr double sec = 1e-9;
    std::cout << std::fixed << std::setprecision(6) << arm << " wall=" << r.wall << " cpu=" << r.cpu
        << " rss_KiB=" << r.rss << " ordering=" << sec * r.ordering << " bbo=" << sec * r.bbo_ns
        << " templates=" << sec * r.template_ns << " repost=" << sec * r.repost_ns << " reduce=" << r.reduction
        << " chain=" << sec * r.chain_ns << " f40=" << sec * r.f40_ns << " orders=" << r.orders
        << " edges=" << r.bbo_edges << " event_assignments=" << r.templates << " evidence=" << r.evidence
        << " fused=" << r.fused << " ambiguous=" << r.ambiguous << " close=" << r.close_scores
        << " boundary=" << r.quantity_boundary << " compared=" << r.fields.size() << std::endl;
}

void set_cpu_budget(int workers) {
    cpu_set_t available, selected;
    if (sched_getaffinity(0, sizeof(available), &available)) throw std::runtime_error("sched_getaffinity");
    std::set<std::pair<int, int>> physical;
    std::vector<int> primary, siblings;
    for (int cpu = 0; cpu < CPU_SETSIZE; ++cpu) {
        if (!CPU_ISSET(cpu, &available)) continue;
        const auto path = "/sys/devices/system/cpu/cpu" + std::to_string(cpu) + "/topology/";
        int socket, core;
        if (!(std::ifstream(path + "physical_package_id") >> socket) || !(std::ifstream(path + "core_id") >> core)
                || physical.emplace(socket, core).second) {
            primary.push_back(cpu);
        } else {
            siblings.push_back(cpu);
        }
    }
    const auto physical_count = primary.size();
    primary.insert(primary.end(), siblings.begin(), siblings.end());
    if (primary.size() < static_cast<std::size_t>(workers)) throw std::runtime_error("insufficient available CPUs");
    CPU_ZERO(&selected);
    for (int i = 0; i < workers; ++i) CPU_SET(primary[i], &selected);
    if (sched_setaffinity(0, sizeof(selected), &selected)) throw std::runtime_error("sched_setaffinity");
    std::cout << "affinity physical_first=" << std::min<std::size_t>(physical_count, workers) << std::endl;
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc < 6) throw std::runtime_error("usage: s4d_check BASE.so TEST.so verify|abba SHAPE WORKERS [REPEATS]");
        const int shape = std::atoi(argv[4]), workers = std::atoi(argv[5]);
        if (shape < 0 || shape > 5 || workers < 1 || workers > 16) throw std::runtime_error("invalid shape or workers");
        set_cpu_budget(workers);
        const Library a(argv[1], shape), b(argv[2], shape);
        const std::string_view mode(argv[3]);
        std::cout << "mode=" << mode << " shape=" << shape << " workers=" << workers << std::endl;
        if (mode == "verify" || mode == "verify-serial") {
            S4dRun old, current;
            a.run(shape, mode == "verify-serial" ? 1 : workers, true, old);
            b.run(shape, workers, true, current);
            report('A', old);
            report('B', current);
            const auto mismatch = std::mismatch(old.fields.begin(), old.fields.end(), current.fields.begin(), current.fields.end());
            if (mismatch.first != old.fields.end() || mismatch.second != current.fields.end()) {
                throw std::runtime_error("bit comparison failed at field " + std::to_string(mismatch.first - old.fields.begin()));
            }
            if (shape == 3 && (!current.close_scores || current.quantity_boundary < 2 || !current.evidence)) {
                throw std::runtime_error("the near-tie and quantity-boundary fallbacks or template evidence were absent");
            }
            std::cout << "0-ULP and permits verified" << std::endl;
        } else if (mode == "abba") {
            const int repeats = argc > 6 ? std::atoi(argv[6]) : 1;
            if (repeats < 1) throw std::runtime_error("invalid repetition count");
            for (int repeat = 0; repeat < repeats; ++repeat) {
                for (const auto arm : std::string_view("ABBA")) {
                    S4dRun result;
                    (arm == 'A' ? a : b).run(shape, workers, false, result);
                    report(arm, result);
                }
            }
        } else {
            throw std::runtime_error("invalid mode");
        }
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
