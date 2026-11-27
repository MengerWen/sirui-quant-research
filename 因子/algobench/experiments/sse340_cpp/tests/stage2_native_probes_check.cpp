#include "../page_core.hpp"
#include "../stage2_native_probes.hpp"

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/ipc/api.h>

#include <cmath>
#include <filesystem>
#include <fstream>
#include <future>
#include <iostream>
#include <iterator>
#include <stdexcept>
#include <string>

namespace {
using namespace sse340;
void expect(bool pass, const char* message) {
    if (!pass) throw std::runtime_error(message);
}

void cancel_contract() {
    const Window w(0);
    const auto t = w.start + second;
    for (const bool mirror : {false, true}) {
        const auto cancel = mirror ? Side::buy : Side::sell;
        const auto trade = mirror ? Side::sell : Side::buy;
        const auto price = [=](Integer p) { return mirror ? 250 - p : p; };
        CancelFollow follow(w);
        follow.cancel(t, 1, 1, cancel, price(101), 50, 100);
        follow.trade(t + second / 2, 1, 2, trade, price(102));
        follow.trade(t + second, 1, 3, trade, price(100));
        follow.cancel(t + 8 * second, 1, 4, cancel, price(104), 100, 100);
        follow.trade(t + 9 * second, 1, 5, trade, price(103));
        follow.cancel(t + 16 * second, 1, 6, cancel, price(104), 100, 100);
        follow.cancel(w.end - second, 1, 7, cancel, price(101), 25, 100);
        follow.trade(w.end - second / 2, 1, 8, trade, price(102));
        follow.finish();
        for (const auto& x : follow.statistics()[probe_side(cancel)]) {
            expect(x.mature == 3 && x.matched == 2 && x.crossed == 1 && x.censored == 1,
                "first trade, expiry, inclusive horizon, or cutoff failed");
            expect(x.weight == 2.5 && x.crossed_weight == .5 && x.censored_weight == .25,
                "incorrect cancellation weights");
            expect(x.independent_weight == .5 * (2.0 / 3.0), "independent phase price distribution differs");
        }
    }
    CancelFollow ties(w);
    ties.trade(t, 2, 1, Side::buy, 103);
    ties.cancel(t, 1, 1, Side::sell, 101, 1, 1);
    ties.cancel(t + second, 1, 2, Side::sell, 101, 1, 1);
    ties.trade(t + second, 1, 3, Side::buy, 101);  // Equality is a match, not a crossing.
    ties.cancel(t + second, 1, 4, Side::sell, 101, 1, 1);
    ties.trade(t + 2 * second, 2, 2, Side::buy, 104);
    ties.trade(t + 2 * second, 1, 5, Side::buy, 99);
    ties.finish();
    for (const auto& x : ties.statistics()[1])
        expect(x.ambiguous == 2 && x.mature == 1 && x.matched == 1 && x.crossed == 0,
            "same-clock cross-channel exclusion or same-channel sequence failed");

    const auto placebo = [&](bool reverse, bool flip_trade_side) {
        CancelFollow follow(w);
        const auto trade = flip_trade_side ? Side::sell : Side::buy;
        if (reverse) {
            follow.trade(t, 1, 1, trade, 103);
            follow.cancel(t + second / 2, 1, 2, Side::sell, 101, 1, 2);
        } else {
            follow.cancel(t, 1, 1, Side::sell, 101, 1, 2);
            follow.trade(t + second / 2, 1, 2, trade, 103);
        }
        follow.finish();
        return follow.statistics()[1][0];
    };
    expect(placebo(false, false).crossed == 1 && placebo(true, false).matched == 0
        && placebo(false, true).matched == 0, "time reversal or sign placebo failed");

    CancelFollow zero(w);
    zero.cancel(t, 1, 1, Side::sell, 101, 7, 10);
    zero.cancel(t, 1, 2, Side::sell, 101, 7, 0);
    zero.trade(w.end, 1, 3, Side::buy, 103);
    zero.finish();
    const auto& x = zero.statistics()[1][0];
    expect(x.mature == 1 && x.matched == 0 && x.independent_weight == 0
        && std::isnan(probe_ratio(0, 0)), "zero-trade or unobserved contract failed");
}

void cage_contract() {
    const auto old_rule = cage_rule(cage_version_cutover - day_ns);
    const auto new_rule = cage_rule(cage_version_cutover);
    expect(old_rule == CageRule::rules_2023 && new_rule == CageRule::rules_2026_07_06, "wrong effective date");
    for (const auto rule : {old_rule, new_rule}) {
        const auto bound = [&](CageBoard board, Side side, Integer bid, Integer ask, Integer trade, Integer close) {
            return cage_bound(rule, board, side, bid * 100, ask * 100, trade * 100, close * 100);
        };
        const auto buy = bound(CageBoard::star, Side::buy, 124, 125, 800, 900);
        const auto sell = bound(CageBoard::star, Side::sell, 125, 126, 800, 900);
        expect(buy.ticks == 128 && sell.ticks == 123 && buy.source == CageSource::opposite
            && sell.source == CageSource::opposite, "SSE half-up cage rounding failed");
        const auto own = bound(CageBoard::main, Side::buy, 125, 0, 800, 900);
        const auto last = bound(CageBoard::main, Side::sell, 0, 0, 125, 900);
        const auto prev = bound(CageBoard::main, Side::sell, 0, 0, 0, 500);
        expect(own.ticks == 135 && own.source == CageSource::own && own.term == CageTerm::ten_ticks
            && last.ticks == 115 && last.source == CageSource::trade && last.term == CageTerm::ten_ticks
            && prev.ticks == 490 && prev.source == CageSource::previous_close && prev.term == CageTerm::tie,
            "SSE main-board 10-tick comparison or price-source sequence failed");
        expect(bound(CageBoard::star, Side::sell, 1, 0, 0, 0).term == CageTerm::minimum_tick
            && bound(CageBoard::star, Side::sell, 1, 0, 0, 0).ticks == 1
            && bound(CageBoard::main, Side::buy, 0, 0, 0, 1000).term == CageTerm::percent
            && bound(CageBoard::main, Side::buy, 0, 0, 0, 499).term == CageTerm::ten_ticks
            && bound(CageBoard::main, Side::buy, 0, 0, 0, 501).term == CageTerm::percent
            && bound(CageBoard::star, Side::buy, 0, 0, 0, 0).source == CageSource::missing,
            "cage tick floor, effective term, or missing price failed");
    }
    const Window w(cage_version_cutover);
    NativeProbeResult result(w, "688001", 1, 1000);
    result.continuous_phase_proven = true;
    const Integer book[]{99'000, 400, 0, 0, 100'000, 100, 0, 0};
    auto add = Event{2, w.start, 200, 102'000, 4, 0, 0, Kind::order, Side::buy, 'L'};
    auto entry = Event{1, w.start, 100, 100'000, 0, 4, 3, Kind::trade, Side::buy};
    result.observe_add(add, entry, entry.price, book, 0);  // Migrated/uncertain boundary.
    add.ts += second;
    entry.ts += second;
    result.observe_add(add, entry, entry.price, book, 0);
    add.price -= 300;
    result.observe_add(add, entry, entry.price, book, 0);
    add.price = entry.price;
    result.observe_add(add, entry, entry.price, book, 0);  // Displayed price could be a conversion.
    add.price = 102'000;
    ++add.ts;
    result.observe_add(add, entry, entry.price, book, 0);  // Origin time cannot be certified.
    const auto& x = result.cage[0];
    expect(x.observed_adds == 4 && x.unknown_limits_with_base == 2 && x.total.eligible == 2
        && x.total.near[2] == 1 && x.total.neighbor[2] == 1, "cage origin, cluster, or neighbor band failed");
}

std::string read(const std::filesystem::path& path) {
    std::ifstream source(path, std::ios::binary);
    if (!source) throw std::runtime_error("fixture file missing");
    return {std::istreambuf_iterator<char>(source), {}};
}

std::string probe(const std::string& input) {
    const void* output = nullptr;
    Integer bytes = 0;
    void* lease = nullptr;
    if (sse340_page_run(input.data(), input.size(), native_probe_mode.data(), "1000", &output, &bytes, &lease))
        throw std::runtime_error(sse340_page_last_error());
    std::unique_ptr<void, decltype(&sse340_page_release)> owner(lease, sse340_page_release);
    return {static_cast<const char*>(output), static_cast<std::size_t>(bytes)};
}

auto batch(std::string_view ipc) {
    auto input = std::make_shared<arrow::io::BufferReader>(arrow::Buffer::Wrap(ipc.data(), ipc.size()));
    auto reader = arrow::ipc::RecordBatchStreamReader::Open(input).ValueOrDie();
    return reader->Next().ValueOrDie();
}

auto integer(const std::shared_ptr<arrow::RecordBatch>& data, const char* field, Integer i) {
    return static_cast<const arrow::Int64Array&>(*data->GetColumnByName(field)).Value(i);
}

auto section(std::string_view packet, std::string_view name) {
    const auto pack = batch(packet);
    const auto& sections = static_cast<const arrow::StringArray&>(*pack->column(0));
    const auto& values = static_cast<const arrow::LargeBinaryArray&>(*pack->column(1));
    for (Integer j = 0; j < pack->num_rows(); ++j)
        if (sections.GetView(j) == name) return batch(values.GetView(j));
    throw std::runtime_error("missing probe section");
}

void fixture_contract(const std::filesystem::path& root) {
    constexpr std::array codes{"600000", "601318", "601069", "600580", "600520", "600839", "688001", "688002"};
    std::array<std::string, codes.size()> inputs;
    std::array<std::string, codes.size()> serial;
    std::array<std::future<std::string>, codes.size()> parallel;
    for (std::size_t i = 0; i < codes.size(); ++i) {
        const auto code = std::string(codes[i]);
        inputs[i] = read(root / (code + ".shpages"));
        serial[i] = probe(inputs[i]);
        expect(serial[i] == read(root / (code + ".native.arrow")), "CLI and C ABI packets differ");
    }
    for (std::size_t i = 0; i < codes.size(); ++i)
        parallel[i] = std::async(std::launch::async, [&inputs, i] { return probe(inputs[i]); });
    for (std::size_t i = 0; i < codes.size(); ++i)
        expect(serial[i] == parallel[i].get(), "serial and concurrent stock packets differ bitwise");

    for (std::size_t i : {0U, 4U}) {
        expect(batch(serial[i])->num_rows() == 6, "incomplete versioned probe output");
        const auto atoms = section(serial[i], "stage2_p3a_atoms_v1");
        const auto stock = section(serial[i], "stage2_p3a_stock_v1");
        const auto cancel = section(serial[i], "stage2_cancel_follow_v1");
        const auto cage = section(serial[i], "stage2_cage_coverage_v1");
        expect(atoms->num_rows() >= 4 && stock->num_rows() == 4 && cancel->num_rows() == 6
            && cage->num_rows() == 2, "unexpected stock output shape");
        expect(integer(atoms, "order_id", 0) == 20 && integer(atoms, "visible_quantity", 0) == 100
            && integer(atoms, "depth_l1", 0) == 100 && integer(atoms, "depth_l2", 0) == 100
            && integer(atoms, "has_visible_add", 0) == (i == 0)
            && integer(stock, "orders", 0) == (i == 4)
            && integer(stock, "orders", 2) >= 3, "shared ledger atoms or P3-A pools differ");
        expect(integer(cage, "observed_adds", 0) > 0 && integer(cancel, "mature_count", 0) > 0,
            "raw A/D/T integration did not reach the two new probes");
    }
    for (std::size_t i : {6U, 7U}) {
        const auto meta = section(serial[i], "stage2_native_meta_v1");
        const auto& rule = static_cast<const arrow::StringArray&>(*meta->GetColumnByName("rule"));
        expect(rule.GetView(0) == (i == 6 ? "2023" : "2026-07-06"), "wrong rule in STAR packet");
        const auto cage = section(serial[i], "stage2_cage_stock_v1");
        const auto p3 = section(serial[i], "stage2_p3a_stock_v1");
        expect(integer(cage, "eligible", 0) == 1 && integer(cage, "near", 0) == 1
            && integer(cage, "near", 3) == 1 && integer(cage, "eligible", 6) == 0,
            "STAR residual limit or term failed at the same real message clock");
        expect(integer(p3, "orders", 0) == 1 && integer(p3, "unclosed", 0) == 1,
            "right-edge T must not gain observed episode closure");
    }
}

}  // namespace

int main(int argc, char** argv) {
    try {
        cancel_contract();
        cage_contract();
        if (argc == 2) fixture_contract(argv[1]);
        std::cout << "Stage 2 native probe contracts passed\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
