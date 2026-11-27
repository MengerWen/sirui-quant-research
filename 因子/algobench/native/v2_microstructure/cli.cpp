#include "fixture.hpp"
#include "probes.hpp"

#include <charconv>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <locale>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>

namespace ms = algobench::v2_microstructure;
namespace {

using std::string_view;

ms::Integer integer(string_view text) {
    ms::Integer result{};
    const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), result);
    if (error != std::errc{} || end != text.data() + text.size()) {
        throw std::invalid_argument("invalid integer");
    }
    return result;
}

ms::Ladder ladder(string_view token) {
    ms::Ladder result{};
    if (token == "-") return result;
    for (auto& level : result) {
        const auto comma = token.find(',');
        const auto pair = token.substr(0, comma);
        const auto colon = pair.find(':');
        if (colon == string_view::npos) throw std::invalid_argument("expected price:quantity");
        level = {integer(pair.substr(0, colon)), integer(pair.substr(colon + 1))};
        if (level.price <= 0 || level.quantity <= 0) throw std::invalid_argument("empty levels use '-'");
        if (comma == string_view::npos) return result;
        token.remove_prefix(comma + 1);
    }
    throw std::invalid_argument("too many price ranks");
}

ms::Kind kind(string_view value) {
    if (value == "Q") return ms::Kind::quote;
    if (value == "A") return ms::Kind::add;
    if (value == "D") return ms::Kind::cancel;
    if (value == "T") return ms::Kind::trade;
    throw std::invalid_argument("unknown event type");
}

string_view censor(ms::Censor value) {
    switch (value) {
    case ms::Censor::none: return "none";
    case ms::Censor::horizon: return "horizon";
    case ms::Censor::cutoff: return "cutoff";
    }
    throw std::logic_error("unknown censor reason");
}

template<class T>
void nullable(std::ostream& out, const std::optional<T>& value) {
    if (value) out << *value;
    else out << "null";
}

void write_levels(std::ostream& out, const ms::Ladder& levels) {
    out << '[';
    for (std::size_t rank = 0; rank < levels.size() && levels[rank].price; ++rank) {
        if (rank) out << ',';
        out << '[' << levels[rank].price << ',' << levels[rank].quantity << ']';
    }
    out << ']';
}

class JsonSink final : public ms::Sink {
public:
    JsonSink(std::ostream& out, string_view market, bool summary_only)
        : out_(out), market_(market), summary_only_(summary_only) {}

    void on_bucket(const ms::Bucket& row) override {
        ++bucket_count_;
        if (summary_only_) return;
        header("bucket");
        shock(row.shock);
        out_ << ",\"horizon_ms\":" << row.horizon_ms << ",\"censor\":\"" << censor(row.censor) << '"';
        if (row.recovery) {
            const auto& x = *row.recovery;
            out_ << ",\"recovery\":{\"alive\":" << x.alive << ",\"filled\":" << x.filled
                 << ",\"r\":" << x.ratio << ",\"r_alive\":" << x.ratio_alive << ",\"r_filled\":" << x.ratio_filled
                 << ",\"best_entries\":" << x.best_entries << ",\"best_exits\":" << x.best_exits
                 << ",\"best_returns\":" << x.best_returns << ",\"had_add\":" << x.had_add
                 << ",\"at_best\":" << x.at_best << ",\"quote_only_return\":" << x.quote_only_return << '}';
        } else {
            out_ << ",\"recovery\":null";
        }
        out_ << "}\n";
    }

    void on_half_recovery(const ms::HalfRecovery& row) override {
        ++cohort_count_;
        if (summary_only_) return;
        header("half_recovery");
        shock(row.shock);
        out_ << ",\"observed_ms\":" << row.observed_ms << ",\"censor\":\"" << censor(row.censor)
             << "\",\"t50_ms\":";
        nullable(out_, row.t50_ms);
        out_ << "}\n";
    }

    void on_exit(const ms::Exit& row) override {
        ++exit_count_;
        if (summary_only_) return;
        header("exit");
        out_ << ",\"width_ms\":" << row.width_ms << ",\"end_trading_ms\":" << row.end_trading_ms;
        exit_side("buy", row.by_aggressor[0]);
        exit_side("sell", row.by_aggressor[1]);
        out_ << "}\n";
    }

    void summary(std::size_t events, const ms::Stats& stats) {
        header("summary");
        out_ << ",\"events\":" << events << ",\"buckets\":" << bucket_count_ << ",\"cohorts\":" << cohort_count_
             << ",\"exits\":" << exit_count_ << ",\"peak_cohorts\":" << stats.peak_cohorts
             << ",\"peak_orders\":" << stats.peak_orders << ",\"peak_allocations\":" << stats.peak_allocations << "}\n";
    }

private:
    void header(string_view type) {
        out_ << "{\"type\":\"" << type << "\",\"market\":\"" << market_ << '"';
    }

    void shock(const ms::Shock& x) {
        out_ << ",\"wall_ms\":" << x.wall_ms << ",\"trading_ms\":" << x.trading_ms << ",\"seq\":" << x.sequence
             << ",\"maker_id\":" << x.maker_id << ",\"resting_side\":\"" << (x.resting_side == ms::Side::bid ? 'B' : 'S')
             << "\",\"price\":" << x.price << ",\"q_loss\":" << x.loss << ",\"depth_before\":" << x.depth_before
             << ",\"pre_bids\":";
        write_levels(out_, x.before.levels[0]);
        out_ << ",\"pre_asks\":";
        write_levels(out_, x.before.levels[1]);
    }

    void exit_side(string_view name, const ms::ExitSide& x) {
        out_ << ",\"" << name << "\":{\"prev_trade_qty\":" << x.previous_trade_quantity << ",\"trade_qty\":" << x.trade_quantity
             << ",\"refill_filled\":" << x.refill_filled << ",\"prev_depth\":" << x.previous_depth << ",\"depth\":" << x.depth
             << ",\"a_mid2\":";
        nullable(out_, x.impact_change_mid2);
        out_ << ",\"b\":";
        nullable(out_, x.depth_change);
        out_ << ",\"interaction\":";
        nullable(out_, x.interaction);
        out_ << ",\"prev_move_mid2\":";
        nullable(out_, x.previous_move_mid2);
        out_ << ",\"retained_move_mid2\":";
        nullable(out_, x.retained_move_mid2);
        out_ << ",\"retention\":";
        nullable(out_, x.retention);
        out_ << ",\"control\":";
        nullable(out_, x.control);
        out_ << '}';
    }

    std::ostream& out_;
    string_view market_;
    bool summary_only_;
    std::size_t bucket_count_{}, cohort_count_{}, exit_count_{};
};

void replay_tape(std::istream& in, JsonSink& sink) {
    std::unique_ptr<ms::Probe> probe;
    std::optional<ms::Millis> cutoff;
    std::size_t count = 0, line_no = 0;
    std::string line;
    while (std::getline(in, line)) {
        ++line_no;
        std::istringstream fields(line);
        std::string tag, extra;
        if (!(fields >> tag) || tag.starts_with('#')) continue;
        try {
            if (cutoff) throw std::invalid_argument("data after STOP");
            if (!probe) {
                std::string time, bids, asks;
                if (tag != "START" || !(fields >> time >> bids >> asks) || fields >> extra) {
                    throw std::invalid_argument("expected START wall_ms bids asks");
                }
                probe = std::make_unique<ms::Probe>(sink, integer(time), ms::Book{{ladder(bids), ladder(asks)}});
            } else if (tag == "STOP") {
                std::string time;
                if (!(fields >> time) || fields >> extra) throw std::invalid_argument("expected STOP wall_ms");
                cutoff = integer(time);
            } else {
                std::array<std::string, 9> x;
                for (auto& field : x) {
                    if (!(fields >> field)) throw std::invalid_argument("expected nine event fields after kind");
                }
                if (fields >> extra) throw std::invalid_argument("unexpected event field");
                const auto type = kind(tag);
                const auto quote = type == ms::Kind::quote;
                if (quote ? x[2] != "-" : (x[2] != "B" && x[2] != "S")) throw std::invalid_argument("invalid side");
                const ms::Event event{integer(x[0]), integer(x[1]), type, x[2] == "S" ? ms::Side::ask : ms::Side::bid,
                                      integer(x[3]), integer(x[4]), integer(x[5]), integer(x[6])};
                probe->push(event, {{ladder(x[7]), ladder(x[8])}});
                ++count;
            }
        } catch (const std::exception& error) {
            throw std::invalid_argument("line " + std::to_string(line_no) + ": " + error.what());
        }
    }
    if (!in.eof()) throw std::runtime_error("could not read event tape");
    if (!cutoff) throw std::invalid_argument("missing STOP watermark");
    probe->finish(*cutoff);
    sink.summary(count, probe->stats());
}

void demo(string_view market, JsonSink& sink) {
    auto before = ms::fixture::demo_book();
    auto frames = ms::fixture::demo_frames();
    if (market == "szse") {
        before = ms::fixture::mirror(before);
        for (auto& frame : frames) frame = ms::fixture::mirror(frame);
    }
    sink.summary(frames.size(), ms::replay(frames, sink, ms::morning_open, before, ms::morning_open + 60'000));
}

}  // namespace

int main(int argc, char** argv) {
    constexpr string_view usage = "usage: stage2c_probe --demo MARKET | --replay MARKET FILE_OR_DASH [--summary-only]";
    std::ios::sync_with_stdio(false);
    std::cout.imbue(std::locale::classic());
    std::cout << std::boolalpha << std::setprecision(17);
    if (argc >= 3) {
        const string_view mode = argv[1], market = argv[2];
        try {
            if (market != "sse" && market != "szse") throw std::invalid_argument("market must be sse or szse");
            const auto summary_only = argc == 5 && string_view(argv[4]) == "--summary-only";
            JsonSink sink(std::cout, market, summary_only);
            if (mode == "--demo" && argc == 3) {
                demo(market, sink);
            } else if (mode == "--replay" && (argc == 4 || summary_only)) {
                if (string_view(argv[3]) == "-") replay_tape(std::cin, sink);
                else {
                    std::ifstream in(argv[3]);
                    if (!in) throw std::runtime_error("could not open event tape");
                    replay_tape(in, sink);
                }
            } else {
                throw std::invalid_argument(std::string(usage));
            }
            std::cout.flush();
            return std::cout ? 0 : 1;
        } catch (const std::exception& error) {
            std::cerr << "stage2c_probe: " << error.what() << '\n';
            return 1;
        }
    }
    std::cerr << usage << '\n';
    return 2;
}
