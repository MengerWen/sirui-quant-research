// Reuse Stage 4B's replay, bitwise auditors, loaded baseline and ABBA runner.
#define main stage4b_extreme_cli
#include "../stage4b_extreme_check.cpp"
#undef main

#include "../opening_attribution.hpp"
#include "../page_core.hpp"
#include "../../../native/kernels/bbo_sweep/bbo_sweep.hpp"

namespace {

using BboEvidence = std::tuple<std::size_t, std::size_t, std::size_t, std::size_t, double>;
using OrderScore = std::tuple<Integer, std::size_t, double, bool>;

struct BboFixture {
    SyntheticStock data;
    std::vector<OpeningBboMove> moves;

    BboFixture(Integer sell_cancels, Integer sell_replacements, Integer sell_quotes, Integer shift)
        : data(sell_cancels + sell_replacements + 30) {
        for (std::size_t side = 0; side < 2; ++side) {
            const auto buy = side == 0;
            const auto direction = buy ? Side::buy : Side::sell;
            const auto cancels = buy ? 10 : sell_cancels;
            const auto replacements = buy ? 20 : sell_replacements;
            const auto quotes = buy ? 31 : sell_quotes;
            for (Integer i = 0; i < cancels; ++i) {
                const auto price = buy ? 99'900 : i % 17 == 0 ? 100'100 : 102'100;
                const auto old = data.add(direction, i * 1000, i + 1, price, 110);
                const bool early = i < cancels / 2;
                data.cancel(old, (early ? 6000 : 15'000) + i,
                    second / 2 + (i - cancels / 2) * 30'000 + shift, 100, 110);
            }
            for (Integer i = 0; i < replacements; ++i) {
                const auto slot = data.add(direction, second / 2 + i * 100 + shift, i + 10'000,
                    buy ? 100'000 + i % 2 * 100 : 102'000 - i % 2 * 100, 100);
                data.stock.replacement_axes[side].push_back(slot);
            }
            for (Integer i = 0; i < quotes; ++i)
                moves.push_back({data.stock.window.start + second / 4 + 100'000 * i + shift, 3000 + i,
                    100'000 + 200 * (i % 8 == 0), 102'000, i % 2 == 0 ? 100 : -100, buy, 0.0});
        }
    }
};

void bbo_suite(Bbo old, bool heavy, bool oversized_block = false) {
    const OpeningPairOptions pair{0.2, 20'480.0, 1.0, 2.0, 2.0};
    const std::array options{OpeningBboOptions{pair, 2.0, 1.0, 0.0001}, OpeningBboOptions{pair, 2.0, 1.0, 0.0002}};
    std::vector<std::unique_ptr<BboFixture>> stocks;
    if (oversized_block) stocks.push_back(std::make_unique<BboFixture>(2304, 1808, 29, 0));
    else if (heavy) stocks.push_back(std::make_unique<BboFixture>(2336, 1104, 416, 0));
    else for (Integer i = 0; i < 48; ++i)
        stocks.push_back(std::make_unique<BboFixture>(48 + i % 11, 64 + i, 32 + i % 7, i * 317));
    struct Result {
        OpeningBboMatches matches;
        std::vector<BboEvidence> evidence;
        std::vector<OrderScore> scores;
        OpeningBboDiagnostics diagnostics;
        OpeningBboReplacementStats stats;
    };
    const auto run = [&](const BboFixture& stock, Bbo engine, int threads, bool audit, StreamTimings* timing) {
        Result result;
        const auto retain = [&](std::size_t factor, const OpeningBboMatch& match) {
            result.evidence.emplace_back(factor, match.move, match.retreat, match.replacement, match.score);
        };
        const auto score = [&](Integer id, std::size_t factor, double value, bool known) {
            result.scores.emplace_back(id, factor, value, known);
        };
        OpeningWorkerSlots slots(threads - 1);
        auto* permits = threads > 1 ? &slots : nullptr;
        const auto budget = heavy ? tight_budget : 128 * 1024 * 1024;
        const auto sink = audit ? OpeningOrderScoreSink(score) : OpeningOrderScoreSink{};
        const auto edges = audit ? OpeningBboEvidenceSink(retain) : OpeningBboEvidenceSink{};
        if (audit && engine != old) result.matches = opening_bbo_matches(stock.data.stock, stock.moves, options, budget,
            permits, sink, edges, timing, &result.diagnostics, &result.stats);
        else result.matches = engine(stock.data.stock, stock.moves, options, budget, permits, sink, edges, timing);
        verify_slots(slots, threads - 1);
        return result;
    };
    for (int threads : {1, 4, 8, 16}) {
        if (oversized_block && threads != 1) continue;
        if (!heavy && threads != 1 && threads != 16) continue;
        Audit audit;
        std::size_t edges = 0;
        Integer positions = 0, covered = 0, dominated = 0;
        OpeningBboReplacementStats stats;
        for (const auto& stock : stocks) {
            const auto expected = run(*stock, old, threads, true, nullptr);
            const auto actual = run(*stock, static_cast<Bbo>(opening_bbo_matches), threads, true, nullptr);
            audit.compare(fields(expected.matches.factors), fields(actual.matches.factors));
            audit.compare(expected.matches.retained_edges, actual.matches.retained_edges);
            for (std::size_t f = 0; f < 2; ++f)
                compare_records(audit, expected.matches.selected[f], actual.matches.selected[f]);
            audit.compare(expected.evidence, actual.evidence);
            audit.compare(expected.scores, actual.scores);
            edges += actual.evidence.size();
            positions += actual.diagnostics.quote_positions;
            covered += actual.diagnostics.covered_positions;
            dominated += actual.diagnostics.dominated_products;
            stats.total_blocks += actual.stats.total_blocks;
            stats.eligible_blocks += actual.stats.eligible_blocks;
            stats.replacement_blocks += actual.stats.replacement_blocks;
            stats.largest_replacement_block_pairs = std::max(stats.largest_replacement_block_pairs,
                actual.stats.largest_replacement_block_pairs);
        }
        if (heavy && !oversized_block) check(edges > 262'144, "tilted BBO fixture must exercise the parallel CSR threshold");
        check(stats.replacement_blocks == stats.eligible_blocks && (stats.eligible_blocks > 0) == heavy,
            "BBO selected the legacy scan for an eligible block or the replacement scan for an ordinary stock");
        if (oversized_block) check(stats.largest_replacement_block_pairs > 4'000'000,
            "oversized fixture must hit the replacement path above four million pairs in one block");
        const auto shape = oversized_block ? "oversized_block_bbo" : heavy ? "tilted_bbo" : "ordinary_bbo";
        const auto name = std::string(shape) + "_" + std::to_string(threads);
        audit.report(name.c_str(), threads);
        std::cout << name << " retained_edges=" << edges << " stocks=" << stocks.size()
            << " quote_positions=" << positions << " strict_covered_positions=" << covered << " dominated_products=" << dominated
            << " replacement_blocks=" << stats.replacement_blocks << '/' << stats.eligible_blocks
            << " eligible out of " << stats.total_blocks << " total, largest_block_pairs=" << stats.largest_replacement_block_pairs
            << std::endl;
        std::array<double, 2> solve{};
        benchmark(name.c_str(), [&](bool revised) {
            const Bbo engine = revised ? static_cast<Bbo>(opening_bbo_matches) : old;
            double scan = 0;
            for (const auto& stock : stocks) {
                StreamTimings time{};
                run(*stock, engine, threads, false, &time);
                scan += time[f42_own_sell_scan_ns] / 1e9;
                solve[revised] += time[f42_own_sell_scan_ns + 1] / 2e9;
            }
            return scan;
        });
        std::cout << name << " sell_own_csr_and_assignment_s=" << solve[0] << '/' << solve[1] << std::endl;
    }
}

void csr_suite() {
    namespace sweep = algobench::bbo_sweep;
    constexpr std::int32_t rows = 8191, cols = 4093, width = 1469, sources = cols * width;
    const auto endpoints = [](std::int32_t source) {
        const auto column = (source / width * 373) % cols;
        return sweep::Endpoint{(source % width + column * 7) % rows, column};
    };
    const auto score = [](std::int32_t source) { return static_cast<double>(source % 127 + 1) / 128; };
    const auto legacy = sweep::component_csr_v1(rows, cols, sources, 0.0, endpoints, score);
    for (int threads : {1, 4, 8, 16}) {
        const auto run = [&](bool revised) {
            return sweep::component_csr_parallel_v1(rows, cols, sources, 0.0, endpoints, score, revised ? threads : 1);
        };
        const auto actual = run(true);
        Audit audit;
        audit.compare(legacy.offsets, actual.offsets);
        audit.compare(legacy.whole_dense, actual.whole_dense);
        audit.compare(legacy.components.size(), actual.components.size());
        for (std::size_t i = 0; i < actual.components.size(); ++i) {
            audit.compare(legacy.components[i].left, actual.components[i].left);
            audit.compare(legacy.components[i].right_count, actual.components[i].right_count);
        }
        for (std::int32_t i = 0; i < sources; ++i) {
            const auto& a = legacy.edges[i];
            const auto& b = actual.edges[i];
            audit.compare(std::tie(a.right, a.source, a.score), std::tie(b.right, b.source, b.score));
        }
        const auto name = "csr_" + std::to_string(threads);
        audit.report(name.c_str(), threads);
        benchmark(name.c_str(), [&](bool revised) {
            check(run(revised).offsets.back() == sources, "CSR benchmark edge count differs");
            return 0.0;
        });
    }
}

void check_signed_zero(const OpeningRepostOptions& options) {
    SyntheticStock data(4);
    for (const auto side : {Side::buy, Side::sell}) {
        const bool buy = side == Side::buy;
        const auto price = buy ? 99'900 : 102'100;
        const auto old = data.add(side, 1000, buy ? 1 : 2, price, 110);
        data.cancel(old, buy ? 3 : 4, 2000, 110, 110);
        data.stock.replacement_axes[!buy].push_back(data.add(side, 3000, buy ? 5 : 6, price, 110));
    }
    const auto baseline = match_opening_candidates(data.stock, options.pair);
    const auto fused = score_opening_reposts_and_pairs(data.stock, options, {}, nullptr, tight_budget);
    Audit audit;
    compare_records(audit, baseline, fused.chain);
    check(fused.chain.size() == 2, "signed-zero fixture requires both directions");
    audit.compare(fused.chain[0].candidate.directed, +0.0);
    audit.compare(fused.chain[1].candidate.directed, -0.0);
    audit.report("signed_zero_pair_winners", 1);
}

void full_suite(decltype(&opening_scored_orders) old, decltype(&opening_attribution) old_attribution,
    const char* runtime) {
    constexpr Integer first_day = 172'160'640 * 10'000'000'000LL;
    const auto frozen = OpeningRuntime(runtime).resolve("600704", opening_date(first_day));
    check_signed_zero(frozen.repost);
    // Revisit the first stock-day after changing both the date and decay parameters.
    for (int sample : {0, 1, 2}) {
        const bool alternate = sample == 1;
        const Window window(first_day + (alternate ? day_ns : 0));
        const auto replay = full_replay(window, false);
        const auto date = opening_date(window.day);
        const auto code = alternate ? "600520" : "600704";
        auto p = frozen;
        p.f40.wall_ns = second;
        p.f40.maximum_event_gap = 30'000;
        p.f40.maximum_price_gap = 0.0;
        p.f40.event_scale = 1e15;
        if (alternate) {
            p.templates.wall_scale *= 2;
            p.bbo[0].pair.wall_scale *= 2;
        }
        const auto invoke = [&](auto score, int threads) {
            OpeningWorkerSlots slots(threads - 1);
            auto result = score(replay, window, p, {tight_budget, &slots});
            verify_slots(slots, threads - 1);
            return result;
        };
        const auto expected = invoke(old, 1);
        const auto reference = old_attribution(expected, date, code, p);
        for (int threads : {1, 16}) {
            const auto actual = invoke(opening_scored_orders, threads);
            Audit audit;
            compare_full(audit, expected, actual);
            check(actual.orders.size() >= 5000 && !actual.template_winners.empty(), "full scorer coverage differs");
            const auto attribution = opening_attribution(actual, date, code, p);
            check(reference.verification_json == attribution.verification_json
                && reference.content_sha256 == attribution.content_sha256, "combined audit SHA-256 differs");
            for (std::size_t i = 0; i < attribution.tables.size(); ++i) {
                const auto& a = reference.tables[i];
                const auto& b = attribution.tables[i];
                check(a.name == b.name && a.logical_fingerprint == b.logical_fingerprint,
                    "per-table audit SHA-256 differs");
                std::cout << date << ' ' << code << ' ' << a.name << " sha256=" << a.logical_fingerprint << '\n';
            }
            audit.report("full_scoring", threads);
            std::array<std::size_t, 2> zero{};
            const auto count_zero = [&](double value) { if (value == 0.0) ++zero[std::signbit(value)]; };
            for (const auto value : actual.values) count_zero(value);
            for (const auto& order : actual.orders) for (const auto value : order.values) count_zero(value);
            std::cout << date << ' ' << code << " orders=" << actual.orders.size()
                << " positive_zero=" << zero[0] << " negative_zero=" << zero[1] << '\n';
        }
        if (!sample) {
            benchmark("full_scoring", [&](bool revised) {
                invoke(revised ? opening_scored_orders : old, 16);
                return 0.0;
            });
            const auto stock = prepare_opening_candidate_stock(replay, window);
            const OpeningMatchOptions residual{OpeningPairSequence::both, OpeningPairQuantity::residual, false, false, true};
            const auto pairs = score_opening_reposts_and_pairs(stock, p.repost, {}, nullptr, tight_budget);
            Audit pair_audit;
            compare_records(pair_audit, match_opening_candidates(stock, p.repost.pair), pairs.chain);
            compare_records(pair_audit, match_opening_candidates(stock, p.repost.pair, residual), pairs.templates);
            pair_audit.report("repost_pair_winners", 1);
            benchmark("repost_and_pair_winners", [&](bool revised) {
                OpeningWorkerSlots slots(15);
                if (revised) {
                    const auto pairs = score_opening_reposts_and_pairs(stock, p.repost, {}, &slots, tight_budget);
                    check(!pairs.chain.empty() && !pairs.templates.empty(), "empty fused pair winners");
                } else {
                    opening_repost_factors(stock, p.repost, {}, {}, &slots, tight_budget);
                    check(!match_opening_candidates(stock, p.repost.pair).empty()
                        && !match_opening_candidates(stock, p.repost.pair, residual).empty(), "empty independent pair winners");
                }
                verify_slots(slots, 15);
                return 0.0;
            });
        }
    }
}

void page_suite(const Baseline& base, const char* runtime, std::string_view fixture_dir) {
    const auto old_run = base.lookup<decltype(&sse340_page_run)>("sse340_page_run");
    const auto old_release = base.lookup<decltype(&sse340_page_release)>("sse340_page_release");
    const auto old_error = base.lookup<decltype(&sse340_page_last_error)>("sse340_page_last_error");
    const auto run = [&](std::span<const char> input, const char* mode, bool revised) {
        const void* output = nullptr;
        std::int64_t size = 0;
        void* lease = nullptr;
        const auto status = (revised ? sse340_page_run : old_run)(input.data(), input.size(), mode, runtime,
            &output, &size, &lease);
        const std::unique_ptr<void, decltype(&sse340_page_release)> guard(lease, revised ? sse340_page_release : old_release);
        if (status != 0) throw std::runtime_error((revised ? sse340_page_last_error : old_error)());
        check(output && size > 0, "missing full page audit stream");
        return std::vector(static_cast<const char*>(output), static_cast<const char*>(output) + size);
    };
    std::vector<std::vector<char>> pages;
    for (const auto code : {"600000", "600520", "600580", "600702", "600703", "600704", "600706", "600839", "601069", "601318"}) {
        std::ifstream input(std::string(fixture_dir) + '/' + code + ".shpages", std::ios::binary);
        check(static_cast<bool>(input), "cannot open a Stage 2d stock page fixture");
        pages.emplace_back(std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>());
    }
    for (const auto* mode : {"opening-full-audit", "opening-full-audit-parallel"}) {
        std::size_t bytes = 0;
        for (const auto& page : pages) {
            const auto old = run(page, mode, false);
            const auto revised = run(page, mode, true);
            check(old == revised, "full factor and audit IPC streams differ");
            bytes += old.size();
        }
        std::cout << mode << " stocks=" << pages.size() << " factors_per_stock=340 equal_ipc_bytes=" << bytes
            << " 0-ULP" << std::endl;
    }
    benchmark("full_page_audit", [&](bool revised) {
        for (const auto& page : pages) run(page, "opening-full-audit-parallel", revised);
        return 0.0;
    });
}

}  // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 4 || argc == 5, "usage: sse_s4ab_check BASELINE_SO RUNTIME_JSON bbo|ordinary|csr|full|all [STAGE2D_FIXTURES]");
        const Baseline base(argv[1]);
        const std::string_view suite(argv[3]);
        const auto old_bbo = base.lookup<Bbo>("_ZN6sse34019opening_bbo_matchesERKNS_21OpeningCandidateStockESt4spanIKNS_14OpeningBboMoveELm18446744073709551615EERKSt5arrayINS_17OpeningBboOptionsELm2EElPSt18counting_semaphoreILl16EERKSt8functionIFvlmdbEERKSF_IFvmRKNS_15OpeningBboMatchEEEPS7_ImLm30EE");
        if (suite == "bbo" || suite == "all") {
            bbo_suite(old_bbo, true, true);
            bbo_suite(old_bbo, true);
        }
        if (suite == "ordinary" || suite == "all") bbo_suite(old_bbo, false);
        if (suite == "csr" || suite == "all") csr_suite();
        if (suite == "full" || suite == "all") {
            check(argc == 5, "full audit requires the Stage 2d fixture directory");
            full_suite(
                base.lookup<decltype(&opening_scored_orders)>("_ZN6sse34021opening_scored_ordersERKNS_13OpeningReplayERKNS_6WindowERKNS_22OpeningScoreParametersERKNS_21OpeningScoreResourcesE"),
                base.lookup<decltype(&opening_attribution)>("_ZN6sse34019opening_attributionERKNS_18OpeningScoredStockESt17basic_string_viewIcSt11char_traitsIcEES6_RKNS_22OpeningScoreParametersE"),
                argv[2]);
            page_suite(base, argv[2], argv[4]);
        }
        check(suite == "bbo" || suite == "ordinary" || suite == "csr" || suite == "full" || suite == "all", "unknown suite");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
