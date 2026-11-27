#include "wire.hpp"

#include <algorithm>
#include <bit>
#include <chrono>
#include <cmath>
#include <fstream>
#include <iostream>
#include <set>
#include <stdexcept>

extern "C" std::int64_t calibration_merge_support_v1(std::int64_t, const std::int64_t*,
    const double* const*, const double* const*, double*, double*, std::int64_t) noexcept;

namespace {
using namespace sirui::pit;
const std::string sha(64, 'a');

void check(bool condition, std::string_view message) {
    if (!condition) throw std::runtime_error(std::string(message));
}

template<class Function>
void rejects(Function run, std::string_view message) {
    try { run(); }
    catch (const std::invalid_argument&) { return; }
    throw std::runtime_error(std::string(message));
}

void bits(double observed, double expected) {
    check(std::bit_cast<std::uint64_t>(observed) == std::bit_cast<std::uint64_t>(expected), "binary64 mismatch");
}

void close(double actual, double expected) {
    check(std::abs(actual - expected) <= 2e-13 * std::max(1., std::abs(expected)), "weight or moment differs");
}

Series series(std::string name, Market market = Market::sse) {
    return {market, std::move(name), "fixture-stage", sha, "fixture-observations", "09:30:00", "fixture-pool",
        {.5, 1., 4., 16., 64.}, true};
}

DayIdentity identity(Day day, Timestamp available, std::uint64_t revision = 1) {
    return {day, available, revision, sha, sha, sha};
}

Timestamp at(Day day, std::string_view clock = "T09:30:00+08:00") {
    return parse_timestamp(format_day(day) + std::string(clock));
}

const auto d0 = parse_day("2024-01-02");
const std::vector<Day> days{d0, d0 + 1, d0 + 2, d0 + 3, d0 + 6, d0 + 7, d0 + 8};

DailySummary single(const Series& s, Day day, double value, Timestamp available, std::uint64_t revision = 1) {
    const std::array stocks{StockRun{s.market == Market::sse ? "600001" : "000001", {{value, 1., 1}}}};
    return summarize(s, identity(day, available, revision), stocks);
}

void catalogue_test() {
    for (const auto market : {Market::sse, Market::szse}) {
        std::set<std::string> ids;
        std::size_t kernels = 0, stratified = 0, discrete = 0;
        for (const auto& rule : catalogue(market)) {
            check(ids.insert(rule.name).second, "duplicate parameter");
            kernels += rule.estimator == Estimator::kernel_median;
            stratified += rule.name.starts_with("f85_depth_scale/");
            discrete += rule.estimator == Estimator::exact_quantile;
        }
        check(kernels == 6 && discrete == 7 && stratified == 6 && ids.size() == (market == Market::sse ? 26 : 25),
            "incomplete parameter catalogue");
        check(ids.contains("lambda42_act") == (market == Market::sse), "wrong active response market");
    }
    check(classify_board(" 600001.xshg ") == Bucket::sse_main_60, "SSE main suffix");
    check(classify_board("688001.SH") == Bucket::sse_star_688, "SSE STAR suffix");
    check(classify_board("000001.XSHE") == Bucket::szse_main_00, "SZSE main suffix");
    check(classify_board("301001.sZ") == Bucket::szse_chinext_30, "ChiNext suffix");
    for (const auto* code : {"60000", "6000000", "60０001", "689001", "688001.SZ", "000001.SH", "300001.",
                             "600001. sh", "600001.SH.extra", "600001SH", "  "})
        check(!classify_board(code), "invalid or unbucketed code got a board");
}

void summary_test() {
    const auto s = series("lambda42");
    std::vector<StockRun> stocks{{"600001", {{.25, 1., 2}, {4., 3., 6}}},
        {"688001.XSHG", {{1., 1., 3}, {128., 1., 3}}}, {"689001.SH", {{2., 1., 1}}, 0, 4},
        {"600002", {}, 2, 1}};
    const auto day = summarize(s, identity(d0, at(d0)), stocks);
    verify(day);
    check(day.data[0].coverage == Coverage{4, 3, 15, 2, 5} && day.unbucketed == Coverage{1, 1, 1, 0, 4},
        "all-market accounting");
    check(day.data[1].coverage == Coverage{2, 1, 8, 2, 1} && day.data[2].coverage == Coverage{1, 1, 6},
        "board accounting");
    const auto& bins = day.data[0].histogram;
    check(bins[0].count == 2 && bins[2].count == 4 && bins[3].count == 6 && bins.back().count == 3,
        "left-closed fixed bins including overflow");
    close(bins[3].weight, .25);
    close(bins[3].weighted_sum, 1.);
    close(bins[3].weighted_square_sum, 4.);
    std::ranges::reverse(stocks);
    check(summarize(s, day.identity, stocks).sha256 == day.sha256, "input stock ordering changes identity");
    for (const auto* invalid : {"600001.SH", "600010.SZ", "000001", "30001", "600001.S"}) {
        stocks.push_back({invalid, {{1., 1., 1}}});
        rejects([&] { summarize(s, day.identity, stocks); }, "bad stock was accepted");
        stocks.pop_back();
    }
    auto corrupted = day;
    ++corrupted.data[0].histogram[0].count;
    rejects([&] { verify(corrupted); }, "corrupt coverage was accepted");
    auto other = s;
    other.observation_contract = "another-observation-contract";
    Reducer reducer(other, days);
    rejects([&] { reducer.offer(day); }, "cross-contract merge was accepted");
    other = s;
    other.upstream_sha256[0] = 'b';
    Reducer other_params(other, days);
    rejects([&] { other_params.offer(day); }, "cross-upstream merge was accepted");
}

void exact_test() {
    const std::array<Point, 3> a{{{1., 2.}, {2., 3.}, {5., 7.}}};
    const std::array<Point, 2> b{{{1., 11.}, {4., 19.}}};
    const std::array<std::span<const Point>, 2> runs{a, b};
    const auto merged = merge_equal_runs(runs);
    const std::array av{1., 2., 5.}, aw{2., 3., 7.};
    const std::array bv{1., 4.}, bw{11., 19.};
    const std::array values{av.data(), bv.data()}, weights{aw.data(), bw.data()};
    const std::array<std::int64_t, 2> lengths{3, 2};
    std::array<double, 5> v, w;
    const auto n = calibration_merge_support_v1(2, lengths.data(), values.data(), weights.data(), v.data(), w.data(), 5);
    check(n == 4 && merged.size() == 4, "support size");
    for (std::size_t i = 0; i < merged.size(); ++i) {
        bits(merged[i].value, v[i]);
        bits(merged[i].weight, w[i]);
    }

    for (const auto market : {Market::sse, Market::szse}) {
        for (const auto& m : catalogue(market)) {
            const auto s = series(m.name, market);
            Reducer exact(s, days, {0, true, 32}), compact(s, days);
            for (std::size_t i = 0; i < 4; ++i) {
                const auto day = single(s, days[i], 1. + i, at(days[i]));
                exact.offer(day);
                compact.offer(day);
                exact.advance(at(days[i + 1]));
                compact.advance(at(days[i + 1]));
                const double actual = *exact.result().data[0].parameter;
                const double reduced = *compact.result().data[0].parameter;
                const double expected = m.estimator == Estimator::kernel_median ?
                    1. + static_cast<double>(i) / 2. : std::ceil(m.probability * (i + 1));
                bits(*exact.result().data[0].statistic, expected);
                bits(actual, m.transform == Transform::divide_by_ln2 ? expected / ln2 : expected);
                if (m.estimator != Estimator::log_quantile) bits(actual, reduced);
                else check(std::abs(reduced / actual - 1.) <= sketch_alpha, "continuous rank approximation");
            }
        }
    }
    bits(parameter_value(metric(Market::sse, "search_wall_seconds"), 3.0000000001), 3.000000001);
    bits(parameter_value(metric(Market::szse, "price_upper_ticks"), 22.01), 23.);
}

void sketch_test() {
    for (int i = -1200; i <= 1200; ++i) {
        const double value = std::exp(static_cast<double>(i) / 4.);
        const auto decoded = sketch_value(sketch_index(value));
        check(std::abs(decoded / value - 1.) <= sketch_alpha, "logarithmic representative exceeds alpha");
    }
    const auto strict = series("tau_hc");
    auto compact = strict;
    compact.retain_exact = false;
    Reducer approx(compact, days, {10, false, 2});
    Reducer exact(strict, days, {10, true, 2});
    for (std::size_t i = 0; i < 4; ++i) {
        const double value = 3.1 * i + 2.2;
        approx.offer(single(compact, days[i], value, at(days[i])));
        exact.offer(single(strict, days[i], value, at(days[i])));
    }
    approx.advance(at(days[4]));
    exact.advance(at(days[4]));
    const auto expected = *exact.result().data[0].parameter;
    check(std::abs(*approx.result().data[0].parameter / expected - 1.) <= sketch_alpha, "compact-only EWMA rank");
    rejects([&] { Reducer invalid(compact, days, {0, true, 2}); }, "missing exact support accepted");
}

void clock_test() {
    const auto t = at(d0);
    check(t == parse_timestamp("2024-01-02T01:30:00Z"), "UTC normalization");
    check(shanghai_day(parse_timestamp("2024-01-01T16:00:00Z")) == d0, "Shanghai midnight");
    check(parse_timestamp("2024-01-02T09:30:00.000000001+08:00") == t + 1, "nanosecond parsing");
    for (const auto* invalid : {"2024-02-30T01:30:00Z", "2024-01-02T09:30:00", "2024-01-02T24:00:00Z",
                                "2024-01-02T01:30:00.1234567890Z", "2024-01-02T01:30:00-00:00"})
        rejects([&] { parse_timestamp(invalid); }, "bad exchange clock accepted");

    const auto s = series("c_queue", Market::szse);
    const auto cutoff = at(days[3]);
    const auto old = single(s, days[0], 2., at(days[0]));
    const auto missing_then_late = single(s, days[1], 8., cutoff);
    const auto same_day = single(s, days[3], 32., cutoff - 1);
    for (const int h : {0, 5, 10, 20, 40, 60, 120}) {
        Reducer reducer(s, days, {h, false, 2});
        reducer.offer(same_day);
        reducer.offer(missing_then_late);
        reducer.offer(old);
        reducer.offer(old);
        reducer.advance(at(days[0]));
        check(reducer.result().eligible_days == 0 && !reducer.result().data[0].parameter, "lookahead on first day");
        reducer.advance(at(days[1]));
        check(reducer.result().eligible_days == 1, "next session didn't see prior support");
        reducer.advance(cutoff);
        check(reducer.result().eligible_days == 1, "equal clock or same day visible");
        reducer.advance(cutoff + 1);
        auto out = reducer.result();
        check(out.eligible_days == 2 && out.data[0].coverage.events == 2, "late support missing");
        const auto weight = [&](int age) { return h ? std::exp2(-static_cast<double>(age) / h) : 1.; };
        close(out.data[0].effective_days, weight(2) + weight(1));
        close(out.data[0].histogram[2].weighted_square_sum, 4 * weight(2));
        close(out.data[0].histogram[3].weighted_sum, 8 * weight(1));
        reducer.advance(at(days[4]));
        close(reducer.result().data[0].effective_days, weight(3) + weight(2) + 1.);
        check(reducer.work().day_additions == 3, "normal progression applied a summary twice");
    }
}

void revisions_test() {
    const auto s = series("lambda_RV");
    const auto base = single(s, days[0], 1., at(days[0]));
    const auto second = single(s, days[1], 3., at(days[1]));
    const auto third = single(s, days[2], 5., at(days[2]));
    const auto amended = single(s, days[1], 7., at(days[4]), 2);
    const auto amended_again = single(s, days[1], 9., at(days[5]), 3);
    for (const int h : {0, 5, 120}) {
        Reducer reducer(s, days, {h, false, 1});
        const auto clock = at(days[4]);
        for (const auto& day : {amended, base, third, second}) reducer.offer(day);
        reducer.advance(at(days[1]));
        reducer.advance(at(days[2]));
        reducer.advance(at(days[3]));
        reducer.advance(clock);
        close(reducer.result().data[0].histogram[2].weighted_sum,
            std::exp2(h ? -3. / h : 0.) + 3 * std::exp2(h ? -2. / h : 0.));
        reducer.advance(clock + 1);
        check(reducer.work().revisions == 1 && reducer.work().replayed_days == 2, "revision failed to reuse checkpoint");
        reducer.offer(amended_again);
        reducer.advance(at(days[6]));

        Reducer fresh(s, days, {h, false, 1});
        for (const auto& day : {base, amended_again, third}) fresh.offer(day);
        for (const auto t : {at(days[1]), at(days[2]), at(days[3]), clock, clock + 1, at(days[6])}) fresh.advance(t);
        check(write_result(reducer.result()) == write_result(fresh.result()), "revision replay differs from original as-of inputs");
        rejects([&] { reducer.offer(single(s, days[1], 2., at(days[5]), 3)); }, "conflicting revision accepted");
        rejects([&] { reducer.offer(single(s, days[3], 2., at(days[4]))); }, "retroactive first offer accepted");
        rejects([&] { reducer.advance(clock); }, "reverse decision accepted");
    }
}

void wire_test() {
    const auto original = single(series("lambda40"), d0, 1.23456789, at(d0) + 7);
    auto json = write_day(original);
    const auto roundtrip = read_day(Json::parse(json.dump()));
    check(original.sha256 == roundtrip.sha256 && json == write_day(roundtrip), "wire round trip");
    json["identity"]["revision"] = 2;
    rejects([&] { read_day(json); }, "tampered identity accepted");
    json = write_day(original);
    json["buckets"]["all_market"]["histogram"][0][0] = -1;
    rejects([&] { read_day(json); }, "negative event count accepted");
    json = write_day(original);
    json["extra"] = "unknown";
    rejects([&] { read_day(json); }, "unknown wire field accepted");
}

void checkpoint_test() {
    for (const auto& s : {series("theta_qty"), series("c_queue"), series("theta40_L")}) {
        const auto first = single(s, days[0], 1.1, at(days[0]));
        const auto second = single(s, days[1], 5., at(days[1]));
        const auto pending = single(s, days[3], 20., at(days[3]));
        const auto amended = single(s, days[0], 2.3, at(days[4]), 2);
        for (const int h : {0, 120}) {
            Reducer original(s, days, {h, false, 1});
            for (const auto& day : {first, second, pending, amended}) original.offer(day);
            original.advance(at(days[1]));
            original.advance(at(days[3]));
            const auto checkpoint = original.checkpoint();

            Reducer missing(s, days, {h, false, 1});
            missing.offer(first);
            rejects([&] { missing.restore(checkpoint); }, "incomplete journal restored a checkpoint");
            Reducer resumed(s, days, {h, false, 1});
            for (const auto& day : {pending, amended, second, first}) resumed.offer(day);
            auto bad = Json::parse(checkpoint);
            bad["decisions"][0] = at(days[2]);
            rejects([&] { resumed.restore(bad.dump()); }, "tampered checkpoint was accepted");
            resumed.restore(checkpoint);
            check(write_result(original.result()) == write_result(resumed.result()), "restored state differs");
            check(resumed.work().day_additions == 0, "restore recalculated history");
            for (const auto decision : {at(days[4]), at(days[4]) + 1, at(days[5])}) {
                original.advance(decision);
                resumed.advance(decision);
                check(write_result(original.result()) == write_result(resumed.result()),
                    "resumed state diverged after late correction");
            }
        }
    }
}

using Clock = std::chrono::steady_clock;
double milliseconds(Clock::duration elapsed) {
    return std::chrono::duration<double, std::milli>(elapsed).count();
}

void benchmark(const std::filesystem::path& dir) {
    Json report = {{"scope", "synthetic stock supports on the published Phase 1 session calendar"}, {"windows", Json::object()}};
    for (const auto market : {Market::sse, Market::szse}) {
        const auto* id = market == Market::sse ? "SSE" : "SZSE";
        std::ifstream input(dir / (market == Market::sse ? "pit_runtime_params_683d_sse.json" : "pit_runtime_params_683d_szse.json"));
        const auto dates = Json::parse(input).at("dates").get<std::vector<std::string>>();
        check(dates.size() == 683 && dates.back() == "2026-10-30", "invalid benchmark calendar");
        std::vector<Day> calendar;
        for (const auto& d : dates) calendar.push_back(parse_day(d));
        for (const auto h : {0, 120}) {
            double ingest_ms = 0, reduce_ms = 0;
            std::uint64_t additions = 0;
            for (const auto& m : catalogue(market)) {
                auto s = series(m.name, market);
                if (m.estimator == Estimator::log_quantile) s.retain_exact = false;
                Reducer reducer(s, calendar, {h, false, 32});
                for (std::size_t i = 0; i < calendar.size(); ++i) {
                    const auto time = at(calendar[i]);
                    const auto begin = Clock::now();
                    const double base = 1. + static_cast<double>((i * 17) % 73) / 11.;
                    const auto rows = [base, &m](const char* code, double factor) {
                        std::vector<Observation> points{{base * factor, 1., 2}};
                        if (m.estimator != Estimator::kernel_median) {
                            for (int j = 1; j < 8; ++j) points.push_back({base * factor + .3 * j, 1., 2});
                        }
                        return StockRun{code, std::move(points)};
                    };
                    const auto a = rows(market == Market::sse ? "600001" : "000001", 1.);
                    const auto b = rows(market == Market::sse ? "688001" : "300001", 1.1);
                    reducer.offer(summarize(s, identity(calendar[i], time), std::array{a, b}));
                    const auto ingested = Clock::now();
                    reducer.advance(time);
                    const auto result = reducer.result();
                    check(result.eligible_days == i && result.data[0].parameter.has_value() == (i != 0), "benchmark causal coverage");
                    ingest_ms += milliseconds(ingested - begin);
                    reduce_ms += milliseconds(Clock::now() - ingested);
                }
                check(reducer.work().day_additions == 682 && reducer.work().replayed_days == 0, "benchmark work count");
                additions += reducer.work().day_additions;
            }
            report["windows"][id][std::to_string(h)] = {{"summary_and_offer_ms", ingest_ms},
                {"advance_and_estimate_ms", reduce_ms}, {"day_additions", additions}};
        }
    }
    std::cout << report.dump() << '\n';
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string_view(argv[1]) == "benchmark") {
            benchmark(argv[2]);
            return 0;
        }
        const std::string_view arg = argc == 2 ? argv[1] : "";
        if (arg == "catalogue") catalogue_test();
        else if (arg == "summary") summary_test();
        else if (arg == "exact") exact_test();
        else if (arg == "sketch") sketch_test();
        else if (arg == "clock") clock_test();
        else if (arg == "revisions") revisions_test();
        else if (arg == "wire") wire_test();
        else if (arg == "checkpoint") checkpoint_test();
        else throw std::invalid_argument("unknown test");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
