#include "fixture.hpp"
#include "probes.hpp"

#include <algorithm>
#include <bit>
#include <cstdlib>
#include <exception>
#include <iostream>
#include <stdexcept>
#include <string_view>
#include <thread>
#include <vector>

namespace ms = algobench::v2_microstructure;
namespace {

using ms::fixture::book;
using ms::morning_open;
using ms::Kind;
using ms::Side;

void require(bool pass, std::string_view note) {
    if (!pass) throw std::runtime_error(std::string(note));
}

struct Capture final : ms::Sink {
    std::vector<ms::Bucket> buckets;
    std::vector<ms::HalfRecovery> halves;
    std::vector<ms::Exit> exits;
    std::vector<char> order;
    void on_bucket(const ms::Bucket& row) override { buckets.push_back(row); order.push_back('B'); }
    void on_half_recovery(const ms::HalfRecovery& row) override { halves.push_back(row); order.push_back('H'); }
    void on_exit(const ms::Exit& row) override { exits.push_back(row); order.push_back('E'); }

    const ms::Bucket& bucket(ms::Integer seq, ms::Millis horizon) const {
        const auto it = std::ranges::find_if(buckets, [&](const auto& item) {
            return item.shock.sequence == seq && item.horizon_ms == horizon;
        });
        if (it == buckets.end()) throw std::runtime_error("missing bucket");
        return *it;
    }

    const ms::Exit& exit(ms::Millis width, ms::Millis end) const {
        const auto it = std::ranges::find_if(exits, [&](const auto& item) {
            return item.width_ms == width && item.end_trading_ms == end;
        });
        if (it == exits.end()) throw std::runtime_error("missing exit row");
        return *it;
    }
};

void symmetry() {
    Capture ask, bid;
    const auto original = ms::fixture::demo_frames();
    auto mirrored = original;
    for (auto& frame : mirrored) frame = ms::fixture::mirror(frame);
    const auto before = ms::fixture::demo_book();
    const auto ask_stats = ms::replay(original, ask, morning_open, before, morning_open + 60'000);
    const auto bid_stats = ms::replay(mirrored, bid, morning_open, ms::fixture::mirror(before), morning_open + 60'000);
    require(ask.order == bid.order && ask_stats == bid_stats, "mirror callback order and state");
    const auto mirror_shock = [](ms::Shock& shock) {
        shock.resting_side = shock.resting_side == Side::ask ? Side::bid : Side::ask;
        shock.price = 200 - shock.price;
        shock.before = ms::fixture::mirror(shock.before);
    };
    for (auto& row : ask.buckets) mirror_shock(row.shock);
    for (auto& row : ask.halves) mirror_shock(row.shock);
    for (auto& row : ask.exits) std::swap(row.by_aggressor[0], row.by_aggressor[1]);
    require(ask.buckets == bid.buckets && ask.halves == bid.halves && ask.exits == bid.exits, "exact side mirror");

    const auto& x = bid.exit(30'000, 60'000).by_aggressor[1];
    require(x.impact_change_mid2 == -4 && x.depth_change == 0.4 && x.interaction == 1.6, "exit calculation");
    require(x.previous_move_mid2 == 2 && x.retained_move_mid2 == 2 && x.retention == 1.0 && x.control == false,
            "impact retention and exit signal");
    require(bid.exit(30'000, 60'000).by_aggressor[0].control == true, "paired control");
    require(bid.bucket(1, 1'000).recovery->alive == 60 && bid.bucket(1, 3'000).recovery->filled == 60,
            "real new orders survive then execute");
    require(bid.halves.front().t50_ms == 500 && bid.halves[1].censor == ms::Censor::horizon, "t50 outcomes");
    require(bid.bucket(1, 1'000).shock.before.levels[0][1] == ms::Level{97, 100}, "fixed-rank prestate");
}

void fifo() {
    Capture capture;
    const auto top = [](ms::Integer quantity) { return book(99, 200, 101, quantity); };
    ms::Probe probe(capture, morning_open, top(100));
    probe.push({morning_open + 10, 1, Kind::trade, Side::ask, 10, 101, 20, 100}, top(80));
    probe.push({morning_open + 20, 2, Kind::trade, Side::ask, 10, 101, 30, 80}, top(50));
    probe.push({morning_open + 30, 3, Kind::add, Side::ask, 20, 101, 60}, top(110));
    probe.push({morning_open + 40, 4, Kind::cancel, Side::ask, 20, 101, 25}, top(85));
    probe.push({morning_open + 50, 5, Kind::trade, Side::ask, 20, 101, 25, 85}, top(60));
    probe.push({morning_open + 60, 6, Kind::add, Side::ask, 21, 101, 10}, top(70));
    probe.finish(morning_open + 11'000);
    const auto& first = *capture.bucket(1, 1'000).recovery;
    const auto& second = *capture.bucket(2, 1'000).recovery;
    const auto& third = *capture.bucket(5, 1'000).recovery;
    require(first.alive == 0 && first.filled == 20 && first.ratio == 1.0, "old cohort owns fill head");
    require(second.alive == 20 && second.filled == 5 && second.ratio == 25.0 / 30, "tail cancellation and next add");
    require(third.alive == 0 && third.filled == 0, "no double credit to the new shock");

    Capture expired;
    ms::Probe surviving(expired, morning_open, top(100));
    surviving.push({morning_open + 1, 1, Kind::trade, Side::ask, 10, 101, 10, 100}, top(90));
    surviving.push({morning_open + 8'000, 2, Kind::trade, Side::ask, 10, 101, 20, 90}, top(70));
    surviving.push({morning_open + 9'000, 3, Kind::add, Side::ask, 20, 101, 30}, top(100));
    surviving.push({morning_open + 10'100, 4, Kind::trade, Side::ask, 20, 101, 15, 100}, top(85));
    surviving.finish(morning_open + 19'000);
    const auto& younger = *expired.bucket(2, 3'000).recovery;
    require(younger.alive == 15 && younger.filled == 5, "expired head shares cannot become younger fills");

    Capture reopened;
    ms::Probe retry(reopened, morning_open, top(100));
    retry.push({morning_open, 1, Kind::trade, Side::ask, 10, 101, 10, 100}, top(90));
    retry.push({morning_open, 2, Kind::trade, Side::ask, 10, 101, 10, 90}, top(80));
    retry.push({morning_open, 3, Kind::add, Side::ask, 20, 101, 10}, top(90));
    retry.push({morning_open, 4, Kind::cancel, Side::ask, 20, 101, 10}, top(80));
    retry.push({morning_open, 5, Kind::add, Side::ask, 21, 101, 5}, top(85));
    retry.finish(morning_open + 10'000);
    require(reopened.bucket(1, 1'000).recovery->alive == 5 && reopened.bucket(2, 1'000).recovery->alive == 0,
            "cancellation reopens the original FIFO position");
    require(reopened.halves[0].t50_ms == 0 && reopened.halves[1].censor == ms::Censor::horizon,
            "same-clock first passage respects sequence");

    Capture benign;
    ms::Probe control(benign, morning_open, top(100));
    control.push({morning_open + 31'000, 1, Kind::trade, Side::ask, 10, 101, 10, 100}, top(90));
    control.push({morning_open + 32'000, 2, Kind::add, Side::ask, 20, 101, 10}, top(100));
    control.push({morning_open + 33'000, 3, Kind::trade, Side::ask, 20, 101, 10, 100}, top(90));
    control.finish(morning_open + 60'000);
    const auto& x = benign.exit(30'000, 60'000).by_aggressor[0];
    require(x.impact_change_mid2 == 0 && x.control == true && x.interaction == 0.0 && x.refill_filled == 10,
            "non-exit control can have verified refill fills");
}

void quotes() {
    Capture capture;
    auto initial = book(99, 80, 103, 100);
    ms::Probe probe(capture, morning_open, initial);
    auto depleted = book(99, 80, 103, 90);
    auto away = book(99, 80, 101, 25);
    away.levels[1][1] = {103, 90};
    probe.push({morning_open, 1, Kind::trade, Side::ask, 11, 103, 10, 100}, depleted);
    probe.push({morning_open + 100, 2, Kind::quote}, away);
    probe.push({morning_open + 200, 3, Kind::quote}, depleted);
    probe.push({morning_open + 1'010, 4, Kind::quote}, away);
    away.levels[1][1].quantity += 6;
    probe.push({morning_open + 1'500, 5, Kind::add, Side::ask, 22, 103, 6}, away);
    probe.finish(morning_open + 10'000);
    const auto& first = *capture.bucket(1, 1'000).recovery;
    const auto& second = *capture.bucket(1, 3'000).recovery;
    require(first.quote_only_return && first.at_best && first.best_entries == 1 && first.best_exits == 1 && first.ratio == 0,
            "revisited old quote is not an add");
    require(second.had_add && !second.quote_only_return && !second.at_best && second.alive == 6,
            "true off-best add still credits the original price");
}

void cutoff() {
    Capture capture;
    const auto initial = book(99, 100, 101, 20);
    ms::Probe probe(capture, morning_open, initial);
    probe.push({morning_open, 1, Kind::trade, Side::ask, 10, 101, 5, 20}, book(99, 100, 101, 15));
    probe.push({morning_open + 1'000, 2, Kind::add, Side::ask, 11, 101, 2}, book(99, 100, 101, 17));
    probe.finish(morning_open + 3'000);
    require(capture.bucket(1, 1'000).recovery->alive == 0, "events exactly at bucket end excluded");
    require(capture.bucket(1, 3'000).recovery->alive == 2, "bucket end equal to cutoff is observed");
    require(capture.bucket(1, 5'000).censor == ms::Censor::cutoff && !capture.bucket(1, 5'000).recovery,
            "unobserved bucket is right-censored");
    require(capture.halves[0].censor == ms::Censor::cutoff && capture.halves[0].observed_ms == 3'000
                && !capture.halves[0].t50_ms,
            "cutoff result and odd loss threshold");
    require(capture.exits.empty(), "incomplete exit windows suppressed");
}

void zero() {
    Capture capture;
    const auto initial = book(99, 100, 0, 0);
    ms::replay({}, capture, morning_open, initial, morning_open + 600'000);
    const auto& row = capture.exit(300'000, 600'000);
    require(capture.buckets.empty() && capture.halves.empty(), "zero trades produce no shock");
    require(row.by_aggressor[0].impact_change_mid2 == 0 && !row.by_aggressor[0].depth_change
                && !row.by_aggressor[0].interaction && !row.by_aggressor[0].control,
            "known zero flow and invalid denominator are distinct");
    require(row.by_aggressor[1].impact_change_mid2 == 0 && row.by_aggressor[1].depth_change == 0.0
                && row.by_aggressor[1].control == true && !row.by_aggressor[1].retention,
            "zero flow on a positive depth denominator is a control");

    Capture gaps;
    auto one_side = initial;
    ms::Probe probe(gaps, morning_open + 1, one_side);
    probe.push({morning_open + 31'000, 1, Kind::trade, Side::bid, 10, 99, 10, 100}, book(99, 90, 0, 0));
    probe.finish(morning_open + 91'000);
    require(gaps.exits.size() == 1 && gaps.exits[0].end_trading_ms == 90'000, "partial starting bucket ignored");
    require(!gaps.exits[0].by_aggressor[1].impact_change_mid2 && gaps.exits[0].by_aggressor[1].depth_change == 0.0,
            "trade with missing midpoint is marked invalid");
}

void lunch() {
    Capture capture;
    const auto top = [](ms::Integer quantity) { return book(99, 200, 101, quantity); };
    constexpr auto afternoon = ms::afternoon_open;
    ms::Probe probe(capture, ms::morning_close - 60'000, top(100));
    probe.push({ms::morning_close - 100, 1, Kind::trade, Side::ask, 10, 101, 20, 100}, top(80));
    probe.push({afternoon, 2, Kind::add, Side::ask, 20, 101, 15}, top(95));
    probe.finish(afternoon + 30'000);
    const auto morning_end = ms::morning_close - morning_open;
    require(capture.bucket(1, 1'000).recovery->alive == 15 && capture.halves[0].t50_ms == 100,
            "recovery time pauses at lunch");
    require(capture.exit(30'000, morning_end).by_aggressor[0].depth == 80
                && capture.exit(30'000, morning_end + 30'000).by_aggressor[0].depth == 95,
            "exact session boundary cannot use afternoon depth");
    Capture stopped;
    ms::Probe morning(stopped, ms::morning_close - 1'000, top(100));
    morning.push({ms::morning_close - 500, 1, Kind::trade, Side::ask, 10, 101, 20, 100}, top(80));
    morning.finish(afternoon - 1);
    require(stopped.halves[0].observed_ms == 500 && stopped.halves[0].censor == ms::Censor::cutoff, "lunch watermark pauses");
}

void future() {
    auto frames = ms::fixture::demo_frames();
    const auto before = ms::fixture::demo_book();
    Capture a, b, prefix;
    ms::replay(frames, a, morning_open, before, morning_open + 61'000);
    frames.back().event.quantity = 5;
    frames.back().after.levels[1][0].quantity = 145;
    ms::replay(frames, b, morning_open, before, morning_open + 61'000);
    ms::replay(std::span(frames).first(4), prefix, morning_open, before, morning_open + 30'001);
    require(a.bucket(1, 10'000) == b.bucket(1, 10'000) && a.bucket(1, 10'000) == prefix.bucket(1, 10'000),
            "closed bucket is fixed under suffix edits");
    require(a.halves[0] == b.halves[0] && a.halves[0] == prefix.halves[0], "closed t50 is fixed");
    require(a.exit(30'000, 60'000) != b.exit(30'000, 60'000), "future mutation exercises later state");
    Capture first, later;
    ms::Probe short_run(first, morning_open, before), long_run(later, morning_open, before);
    for (const auto& frame : frames) {
        short_run.push(frame.event, frame.after);
        long_run.push(frame.event, frame.after);
    }
    short_run.finish(morning_open + 60'000);
    long_run.push({morning_open + 60'000, 6, Kind::quote}, book(80, 100, 120, 200));
    long_run.finish(morning_open + 90'000);
    require(first.exit(30'000, 60'000) == later.exit(30'000, 60'000), "closed exit cannot depend on equal-boundary event");
}

bool bit_equal(double a, double b) {
    return std::bit_cast<std::uint64_t>(a) == std::bit_cast<std::uint64_t>(b);
}

bool bit_equal(std::optional<double> a, std::optional<double> b) {
    return a.has_value() == b.has_value() && (!a || bit_equal(*a, *b));
}

void parallel() {
    constexpr std::size_t stocks = 48;
    std::array<Capture, stocks> serial, threaded;
    const auto before = ms::fixture::demo_book();
    const auto simulate = [&](std::size_t stock, Capture& output, bool streaming) {
        auto frames = ms::fixture::demo_frames();
        const auto quantity = static_cast<ms::Integer>(stock);
        frames[3].event.quantity += quantity;
        frames[3].after.levels[1][0].quantity += quantity;
        frames[4].event.depth_before += quantity;
        frames[4].after.levels[1][0].quantity += quantity;
        if (!streaming) {
            ms::replay(frames, output, morning_open, before, morning_open + 66'000);
            return;
        }
        ms::Probe probe(output, morning_open, before);
        for (const auto& frame : frames) probe.push(frame.event, frame.after);
        probe.finish(morning_open + 66'000);
    };
    for (std::size_t i = 0; i < stocks; ++i) simulate(i, serial[i], false);
    std::array<std::jthread, 4> threads;
    for (std::size_t worker = 0; worker < threads.size(); ++worker) {
        threads[worker] = std::jthread([&, worker] {
            for (auto i = worker; i < stocks; i += threads.size()) simulate(i, threaded[i], true);
        });
    }
    for (auto& worker : threads) worker.join();
    for (std::size_t i = 0; i < stocks; ++i) {
        const auto& a = serial[i];
        const auto& b = threaded[i];
        require(a.order == b.order && a.buckets == b.buckets && a.halves == b.halves && a.exits == b.exits,
                "stock-level ordered batch equals four-thread pushes");
        for (std::size_t j = 0; j < a.buckets.size(); ++j) {
            if (!a.buckets[j].recovery) continue;
            const auto& x = *a.buckets[j].recovery;
            const auto& y = *b.buckets[j].recovery;
            require(bit_equal(x.ratio, y.ratio) && bit_equal(x.ratio_alive, y.ratio_alive)
                        && bit_equal(x.ratio_filled, y.ratio_filled), "recovery doubles bitwise");
        }
        for (std::size_t j = 0; j < a.exits.size(); ++j) {
            for (std::size_t side = 0; side < 2; ++side) {
                const auto& x = a.exits[j].by_aggressor[side];
                const auto& y = b.exits[j].by_aggressor[side];
                require(bit_equal(x.depth_change, y.depth_change) && bit_equal(x.interaction, y.interaction)
                            && bit_equal(x.retention, y.retention), "exit doubles bitwise");
            }
        }
    }
}

void invalid() {
    Capture capture;
    const auto initial = book(99, 10, 101, 10);
    ms::Probe probe(capture, morning_open, initial);
    probe.push({morning_open, 1, Kind::quote}, initial);
    const auto rejects = [](auto&& operation) {
        try { operation(); }
        catch (const std::invalid_argument&) { return true; }
        return false;
    };
    require(rejects([&] { probe.push({morning_open, 1, Kind::quote}, initial); }), "duplicate ordering key");
    require(rejects([&] { probe.push({ms::morning_close, 2, Kind::quote}, initial); }), "lunch event");
    require(rejects([&] { probe.push({morning_open, 2, Kind::trade, Side::ask, 1, 101, 2, 5}, initial); }),
            "false prestate depth");
    require(rejects([&] { probe.finish(morning_open); }), "cutoff excludes same-time events");
    probe.finish(morning_open + 1);
}

}  // namespace

int main(int argc, char** argv) {
    const std::array<std::pair<std::string_view, void(*)()>, 9> scenarios{{
        {"symmetry", symmetry}, {"fifo", fifo}, {"quotes", quotes},
        {"cutoff", cutoff}, {"zero", zero}, {"lunch", lunch}, {"future", future}, {"parallel", parallel}, {"invalid", invalid},
    }};
    try {
        for (const auto& [name, check] : scenarios) {
            if (argc == 2 && name == argv[1]) {
                check();
                return EXIT_SUCCESS;
            }
        }
        throw std::invalid_argument("select one contract test");
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return EXIT_FAILURE;
    }
}
