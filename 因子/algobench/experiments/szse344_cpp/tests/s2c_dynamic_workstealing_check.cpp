#include "s2c_dynamic_workstealing_check.hpp"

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
        skewed_bbo = load<RunS2cSkewedBbo>("run_s2c_skewed_bbo");
        heavy_full = load<RunS2cHeavyFull>("run_s2c_heavy_full");
        elastic_repost = load<RunS2cElasticRepost>("run_s2c_elastic_repost");
        heavy_f40 = load<RunS2cHeavyF40>("run_s2c_heavy_f40");
    }
    ~Runner() { dlclose(library_); }
    Runner(const Runner&) = delete;
    Runner& operator=(const Runner&) = delete;

    RunS2cSkewedBbo skewed_bbo;
    RunS2cHeavyFull heavy_full;
    RunS2cElasticRepost elastic_repost;
    RunS2cHeavyF40 heavy_f40;

private:
    template<class Fn>
    Fn load(const char* name) {
        auto fn = reinterpret_cast<Fn>(dlsym(library_, name));
        if (!fn) throw std::runtime_error(dlerror());
        return fn;
    }
    void* library_;
};

void compare_exact(std::string_view label, const S2cRunResult& ref, const S2cRunResult& cand) {
    const auto [left, right] = std::mismatch(ref.fields.begin(), ref.fields.end(),
        cand.fields.begin(), cand.fields.end());
    if (left != ref.fields.end() || right != cand.fields.end()
            || ref.sections != cand.sections || ref.floats != cand.floats) {
        const auto offset = static_cast<std::size_t>(left - ref.fields.begin());
        auto section = std::upper_bound(ref.sections.begin(), ref.sections.end(), offset,
            [](auto pos, const auto& item) { return pos < item.second; });
        if (section != ref.sections.begin()) --section;
        std::cerr << label << " MISMATCH in " << (section != ref.sections.end() ? section->first : "?")
            << " local=" << (section != ref.sections.end() ? offset - section->second : offset)
            << " ref_size=" << ref.fields.size() << " cand_size=" << cand.fields.size()
            << " ref=" << std::hex << (left == ref.fields.end() ? 0 : *left)
            << " cand=" << (right == cand.fields.end() ? 0 : *right) << std::dec << '\n';
        throw std::logic_error("0-ULP verification failed for " + std::string(label));
    }
    std::cout << "0-ULP PASS [" << label << "] fields=" << cand.fields.size()
        << " floats=" << cand.floats << std::endl;
}

void verify_all(const Runner& old_lib, const Runner& new_lib) {
    // 1. Heavily skewed BBO stress test: tight budget (2.05 GiB) with >100M Sell windows that trips
    //    old 9bbaf5f7a's `graph_budget / 12` retry, while S2c's shared atomic budget completes with zero retries.
    //    Verify 1 (nullptr) vs 1 (slots=0) vs 4 (slots=3) vs 8 (slots=7) vs 16 (slots=15) threads.
    constexpr std::int64_t tight_budget = 2'201'170'739LL;  // 2.05 GiB (> 2 GiB threshold)
    S2cRunResult bbo_old_ref, bbo_new_st;
    old_lib.skewed_bbo(-1, tight_budget, true, bbo_old_ref);
    new_lib.skewed_bbo(-1, tight_budget, true, bbo_new_st);
    compare_exact("skewed_bbo_old_vs_new_1T_null", bbo_old_ref, bbo_new_st);
    for (int permits : {0, 3, 7, 15}) {
        S2cRunResult r;
        new_lib.skewed_bbo(permits, tight_budget, true, r);
        compare_exact("skewed_bbo_new_" + std::to_string(permits + 1) + "T", bbo_old_ref, r);
    }

    // 2. Heavy F40 (>= 4M candidate pairs): old vs new 1T vs new 8T
    S2cRunResult f40_old, f40_new_1t, f40_new_8t;
    old_lib.heavy_f40(7, true, f40_old);
    new_lib.heavy_f40(-1, true, f40_new_1t);
    new_lib.heavy_f40(7, true, f40_new_8t);
    compare_exact("heavy_f40_old_vs_new_1T", f40_old, f40_new_1t);
    compare_exact("heavy_f40_old_vs_new_8T", f40_old, f40_new_8t);
    std::cout << "heavy_f40 candidates=" << f40_new_8t.f40_candidates
        << " positive=" << f40_new_8t.f40_positive_edges
        << " matches=" << f40_new_8t.f40_matches << std::endl;

    // 3. Full opening_scored_orders (parallel_iceberg=true, early_bbo=true, fused repost+impact,
    //    parallel F40 candidates, unified dynamic BBO): old vs new 1T vs new 16T
    S2cRunResult full_old, full_new_1t, full_new_16t;
    old_lib.heavy_full(15, true, full_old);
    new_lib.heavy_full(-1, true, full_new_1t);
    new_lib.heavy_full(15, true, full_new_16t);
    compare_exact("heavy_full_old_vs_new_1T", full_old, full_new_1t);
    compare_exact("heavy_full_old_vs_new_16T", full_old, full_new_16t);
    std::cout << "heavy_full orders=" << full_new_16t.orders
        << " f40_candidates=" << full_new_16t.f40_candidates
        << " bbo_edges=" << full_new_16t.bbo_edges
        << " bbo_matches=" << full_new_16t.bbo_matches
        << " templates=" << full_new_16t.template_assignments << std::endl;

    // 4. Dynamic score_cancel_shards mid-flight elastic scale-up (2 initial + 6 added mid-flight)
    S2cRunResult elastic_ref, elastic_dyn;
    new_lib.elastic_repost(-1, 0, true, elastic_ref);
    new_lib.elastic_repost(2, 6, true, elastic_dyn);
    compare_exact("elastic_repost_1T_vs_2plus6T", elastic_ref, elastic_dyn);
    std::cout << "elastic_repost peak_borrowed=" << elastic_dyn.elastic_peak_borrowed
        << " impact_winners=" << elastic_dyn.impact_winners
        << " chain_winners=" << elastic_dyn.chain_winners << std::endl;
    if (elastic_dyn.elastic_peak_borrowed <= 2) {
        throw std::logic_error("elastic scale-up did not borrow beyond initial 2 permits");
    }
}

void bench_all(const Runner& old_lib, const Runner& new_lib) {
    std::cout << std::fixed << std::setprecision(4);
    auto avg = [](double a, double b) { return 0.5 * (a + b); };

    // A. Skewed BBO microbenchmark at 16 threads (15 idle_slots), 2.05 GiB tight budget (trips old graph_budget/12 retry!)
    constexpr std::int64_t tight_budget = 2'201'170'739LL;
    std::array<S2cRunResult, 4> bbo_runs;
    old_lib.skewed_bbo(15, tight_budget, false, bbo_runs[0]);
    new_lib.skewed_bbo(15, tight_budget, false, bbo_runs[1]);
    new_lib.skewed_bbo(15, tight_budget, false, bbo_runs[2]);
    old_lib.skewed_bbo(15, tight_budget, false, bbo_runs[3]);
    const double bbo_old_w = avg(bbo_runs[0].bbo.wall_seconds, bbo_runs[3].bbo.wall_seconds);
    const double bbo_new_w = avg(bbo_runs[1].bbo.wall_seconds, bbo_runs[2].bbo.wall_seconds);
    const double bbo_old_c = avg(bbo_runs[0].bbo.cpu_seconds, bbo_runs[3].bbo.cpu_seconds);
    const double bbo_new_c = avg(bbo_runs[1].bbo.cpu_seconds, bbo_runs[2].bbo.cpu_seconds);
    std::cout << "BENCH skewed_bbo_16T_tight(2.2GiB) old_wall=" << bbo_old_w << "s new_wall=" << bbo_new_w
        << "s speedup=" << (bbo_old_w / bbo_new_w) << "x old_cpu=" << bbo_old_c << "s new_cpu=" << bbo_new_c
        << "s edges=" << bbo_runs[1].bbo_edges << " scored=" << bbo_runs[1].bbo_scored << std::endl;

    // A2. Skewed BBO at 4 GiB (plenty of budget) 16T vs 1T
    S2cRunResult bbo_1t, bbo_16t;
    new_lib.skewed_bbo(-1, 4LL << 30, false, bbo_1t);
    new_lib.skewed_bbo(15, 4LL << 30, false, bbo_16t);
    std::cout << "BENCH skewed_bbo_4GiB_scaling 1T_wall=" << bbo_1t.bbo.wall_seconds
        << "s 16T_wall=" << bbo_16t.bbo.wall_seconds
        << "s speedup=" << (bbo_1t.bbo.wall_seconds / bbo_16t.bbo.wall_seconds)
        << "x 1T_cpu=" << bbo_1t.bbo.cpu_seconds << "s 16T_cpu=" << bbo_16t.bbo.cpu_seconds << "s" << std::endl;

    // B. Heavy F40 microbenchmark (old vs new 8T)
    std::array<S2cRunResult, 4> f40_runs;
    old_lib.heavy_f40(7, false, f40_runs[0]);
    new_lib.heavy_f40(7, false, f40_runs[1]);
    new_lib.heavy_f40(7, false, f40_runs[2]);
    old_lib.heavy_f40(7, false, f40_runs[3]);
    const double f40_old_cand = avg(f40_runs[0].f40_candidate_ns, f40_runs[3].f40_candidate_ns) / 1e9;
    const double f40_new_cand = avg(f40_runs[1].f40_candidate_ns, f40_runs[2].f40_candidate_ns) / 1e9;
    const double f40_old_w = avg(f40_runs[0].f40_candidate.wall_seconds, f40_runs[3].f40_candidate.wall_seconds);
    const double f40_new_w = avg(f40_runs[1].f40_candidate.wall_seconds, f40_runs[2].f40_candidate.wall_seconds);
    const double f40_old_c = avg(f40_runs[0].f40_candidate.cpu_seconds, f40_runs[3].f40_candidate.cpu_seconds);
    const double f40_new_c = avg(f40_runs[1].f40_candidate.cpu_seconds, f40_runs[2].f40_candidate.cpu_seconds);
    std::cout << "BENCH heavy_f40_8T cand_old=" << f40_old_cand << "s cand_new=" << f40_new_cand
        << "s cand_speedup=" << (f40_old_cand / f40_new_cand) << "x total_old=" << f40_old_w
        << "s total_new=" << f40_new_w << "s old_cpu=" << f40_old_c << "s new_cpu=" << f40_new_c
        << "s candidates=" << f40_runs[1].f40_candidates << " positive=" << f40_runs[1].f40_positive_edges << std::endl;

    // C. Full opening_scored_orders (16T = 15 idle_slots) old vs new
    std::array<S2cRunResult, 4> full_runs;
    old_lib.heavy_full(15, false, full_runs[0]);
    new_lib.heavy_full(15, false, full_runs[1]);
    new_lib.heavy_full(15, false, full_runs[2]);
    old_lib.heavy_full(15, false, full_runs[3]);
    const double full_old_w = avg(full_runs[0].full.wall_seconds, full_runs[3].full.wall_seconds);
    const double full_new_w = avg(full_runs[1].full.wall_seconds, full_runs[2].full.wall_seconds);
    const double full_old_c = avg(full_runs[0].full.cpu_seconds, full_runs[3].full.cpu_seconds);
    const double full_new_c = avg(full_runs[1].full.cpu_seconds, full_runs[2].full.cpu_seconds);
    std::cout << "BENCH heavy_full_16T old_wall=" << full_old_w << "s new_wall=" << full_new_w
        << "s speedup=" << (full_old_w / full_new_w) << "x old_cpu=" << full_old_c
        << "s new_cpu=" << full_new_c << "s rss_kib=" << full_runs[1].max_rss_kib << std::endl;
}
}  // namespace

int main(int argc, char** argv) try {
    if (argc != 4) throw std::invalid_argument("usage: s2c_check OLD.so NEW.so verify|bench|all");
    const Runner old_lib(argv[1]), new_lib(argv[2]);
    const std::string_view mode(argv[3]);
    if (mode == "verify" || mode == "all") verify_all(old_lib, new_lib);
    if (mode == "bench" || mode == "all") bench_all(old_lib, new_lib);
    if (mode != "verify" && mode != "bench" && mode != "all") throw std::invalid_argument("invalid mode");
    return 0;
} catch (const std::exception& error) {
    std::cerr << "ERROR: " << error.what() << '\n';
    return 1;
}
