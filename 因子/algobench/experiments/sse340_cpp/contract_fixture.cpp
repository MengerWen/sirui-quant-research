#include "sse_clock_map.hpp"
#include "stage2_native_probes.hpp"

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/ipc/api.h>

#include <algorithm>
#include <array>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>

namespace {
using namespace sse340;
constexpr Integer midnight = 172'160'640 * 10'000'000'000LL;  // 2024-07-22, exchange-local nanoseconds.
constexpr Integer open = midnight + 34'200 * second;
constexpr Integer ms = second / 1'000;

void checked(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

template <class T>
T checked(arrow::Result<T> result) {
    checked(result.status());
    return std::move(result).ValueUnsafe();
}

std::vector<Event> fixture(int variant) {
    std::vector<Event> result;
    const auto add = [&](Integer t, Side side, Integer owner, Integer qty, Integer price) {
        result.push_back({0, open + t * ms, qty, price, owner, 0, 0, Kind::order, side});
    };
    const auto deal = [&](Integer t, Side side, Integer bid, Integer ask, Integer qty, Integer price) {
        result.push_back({0, open + t * ms, qty, price, 0, bid, ask, Kind::trade, side});
    };
    const auto cancel = [&](Integer t, Side side, Integer owner, Integer qty) {
        result.push_back({0, open + t * ms, qty, 0, owner, 0, 0, Kind::cancel, side});
    };
    constexpr auto b = Side::buy, s = Side::sell;
    add(-2'000, b, 1, 400, 99'000);
    add(-1'500, s, 2, 100, 101'000);
    add(-1'400, s, 3, 100, 102'000);
    add(0, b, 10, 200, 98'000);
    add(0, s, 11, 200, 103'000);
    add(10, b, 12, 200, 98'000);
    add(20, s, 13, 200, 103'000);
    deal(500, b, 20, 2, 100, 101'000);
    if (variant != 4) {
        add(variant == 1 ? 510 : 500, b, 20, 50, 100'000);
        cancel(590, b, 20, 50);
    }
    deal(1'000, s, 1, 21, 400, 99'000);
    add(1'000, s, 21, 50, 102'000);
    cancel(1'210, b, 10, 20);
    cancel(1'410, s, 11, 20);
    cancel(1'780, b, 10, 30);
    cancel(1'960, s, 11, 30);
    cancel(2'260, b, 12, 20);
    cancel(2'390, s, 13, 20);
    cancel(2'810, s, 21, 50);
    add(65'000, s, 31, 50, 101'000);
    deal(65'000, b, 32, 31, 50, 101'000);
    add(65'000, b, 32, 100, 100'000);
    add(123'000, s, 41, 70, 101'000);
    deal(123'000, b, 42, 41, 70, 101'000);
    add(123'000, b, 42, 100, 100'000);
    if (variant == 2) cancel(300'000, Side::unknown, 777, -1);
    if (variant == 3) {
        result.erase(std::remove_if(result.begin(), result.end(), [](const Event& e) {
            return e.kind == Kind::cancel && e.side == Side::sell;
        }), result.end());
    }
    if (variant == 6 || variant == 7) {
        // Keep the wall grid observable while alternating quote and displayed depth.
        for (Integer t = 3; t < 300; ++t) {
            const auto id = 1'000 + t;
            add(t * 1'000 - 100, b, id, 50 + (t % 7) * 5, 100'200 + (t % 3) * 100);
            cancel(t * 1'000 + 400, b, id, 50 + (t % 7) * 5);
        }
        const auto aggressive = [&](Integer t, Integer id, Side side) {
            const bool buy = side == b;
            add(t - 10, buy ? s : b, id, 100, buy ? 100'900 : 100'500);
            deal(t, side, buy ? id + 1 : id, buy ? id : id + 1, 100, buy ? 100'900 : 100'500);
        };
        for (Integer i = 0; i < 12; ++i) {
            aggressive(10'550 + i * 2'000, 2'000 + 2 * i, i < 7 ? b : s);
        }
        aggressive(294'900, 2'100, b);
        aggressive(variant == 6 ? 296'889 : 296'890, 2'102, b);
        add(299'500, s, 2'104, 120, 101'200);
        cancel(299'900, s, 2'104, 60);
        cancel(300'000, s, 2'104, 60);
    }
    if (variant == 8) {
        // A stable quote around short bid/ask pulses, trades, and observed replacements.
        add(130'000, b, 4'000, 900, 100'500);
        add(130'010, s, 4'001, 900, 100'900);
        for (Integer wave = 0; wave < 14; ++wave) {
            const auto time = 132'000 + wave * 4'000;
            const auto id = 5'000 + 100 * wave;
            const auto side = wave % 2 ? s : b;
            const auto old_price = side == b ? 100'400 : 101'000;
            const auto revised = old_price + (side == b ? 100 : -100) * (wave % 3 - 1);
            const auto amount = 100 + 37 * wave;
            add(time, side, id, amount, old_price);
            for (Integer j = 0; j < 36; ++j) {
                const auto seq_id = id + 1 + 2 * j;
                const auto ts = time + 10 + 50 * j;
                const bool buy = (j < 9 || (j >= 21 && j < 29)) != (wave % 2 != 0);
                const auto quote_side = buy ? b : s;
                const auto quote = buy ? 100'600 : 100'800;
                const auto quantity = 10 + (j * 7) % 63;
                add(ts, quote_side, seq_id, quantity, quote);
                if ((j + wave) % 3)
                    deal(ts + 10, buy ? s : b, buy ? seq_id : seq_id + 1,
                        buy ? seq_id + 1 : seq_id, quantity, quote);
                else
                    cancel(ts + 10, quote_side, seq_id, quantity);
            }
            if (wave % 4 == 0) add(time + 1'820, side, id + 80, amount, revised);
            cancel(time + 1'850, side, id, amount);
            if (wave % 4 != 0) add(time + 1'890, side, id + 80, amount, revised);
            cancel(time + 2'100, side, id + 80, amount);
        }
        // Three successive comparable sizes form an unbranched cancel-first path.
        add(190'000, b, 7'001, 713, 100'200);
        cancel(190'100, b, 7'001, 713);
        add(190'110, b, 7'002, 714, 100'300);
        cancel(190'200, b, 7'002, 714);
        add(190'210, b, 7'003, 715, 100'400);
        cancel(190'300, b, 7'003, 715);
        add(190'310, b, 7'004, 716, 100'500);
        deal(190'510, s, 4'000, 7'005, 900, 100'500);
        deal(190'520, s, 7'004, 7'006, 716, 100'500);
        // Identical time and size exercise the mapped sequence tie-break in zero-price-move scorers.
        add(195'000, s, 7'010, 4'000, 101'500);
        cancel(195'100, s, 7'010, 4'000);
        add(195'110, s, 7'011, 4'000, 101'500);
        add(195'110, s, 7'012, 4'000, 101'500);
        // Same quote, less FIFO ahead after the blocking order cancels.
        add(200'000, b, 7'020, 1'200, 100'200);
        add(200'010, b, 7'021, 130, 100'200);
        cancel(200'100, b, 7'021, 130);
        cancel(200'100, b, 7'020, 1'200);
        add(200'110, b, 7'022, 130, 100'200);
        cancel(200'120, b, 7'022, 130);
        // A cheaper buy replacement ultimately trades, completing the saving run.
        add(206'000, b, 7'030, 333, 100'600);
        cancel(206'100, b, 7'030, 333);
        add(206'110, b, 7'031, 333, 100'500);
        deal(206'120, s, 7'031, 7'032, 333, 100'500);
        // The two replacements share one action and shock with equal binary64 quality.
        add(211'000, b, 8'042, 417, 100'300);
        add(211'010, b, 8'041, 417, 100'300);
        add(212'100, s, 8'043, 43, 100'800);
        cancel(212'120, b, 8'042, 417);
        add(212'370, b, 8'044, 417, 100'400);
        cancel(212'620, b, 8'041, 417);
        cancel(212'700, s, 8'043, 43);
        // More than 128 earlier shocks exercise the indexed two-trigger exclusion path.
        add(219'950, b, 9'000, 450, 100'400);
        for (Integer j = 0; j < 80; ++j) {
            const auto ts = 220'000 + j * 20;
            const auto id = 9'100 + j;
            const auto qty = 27 + j % 23;
            add(ts, b, id, qty, 100'600);
            cancel(ts + 10, b, id, qty);
        }
        cancel(221'610, b, 9'000, 450);
        add(221'620, b, 9'001, 450, 100'500);
    }
    if (variant == 9) {
        add(227'000, b, 10'000, 50'000, 100'000);
        add(227'001, s, 10'001, 50'000, 102'000);
        for (Integer wave = 0; wave < 2; ++wave) {
            const auto t = 230'000 + wave * 5'000;
            const auto base = 11'000 + wave * 1'000;
            add(t, b, base, 500, 99'900);
            add(t, s, base + 1, 500, 102'100);
            for (Integer pulse = 0; pulse < 42; ++pulse) {
                const auto id = base + 10 + 4 * pulse;
                const auto at = t + 10 + 11 * pulse;
                add(at, b, id, 120, 100'100);
                add(at + 1, s, id + 1, 120, 101'900);
                deal(at + 2, s, id, id + 2, 120, 100'100);
                deal(at + 3, b, id + 3, id + 1, 120, 101'900);
            }
            // Multiplicity on each quote axis gives each thread its own replacement slots.
            for (Integer k = 0; k < 144; ++k) {
                add(t + 480 + k, b, base + 200 + k, 500, 100'000);
                add(t + 480 + k, s, base + 400 + k, 500, 102'000);
            }
            cancel(t + 570, b, base, 500);
            cancel(t + 570, s, base + 1, 500);
            // Stay behind the touch so these orders only supply F40 replacement edges.
            for (Integer k = 0; k < 64; ++k) {
                add(t + 700 + k, b, base + 600 + k, 120, 100'000);
                add(t + 700 + k, s, base + 700 + k, 120, 102'000);
            }
        }
    }
    std::stable_sort(result.begin(), result.end(), [](const auto& a, const auto& b) { return a.ts < b.ts; });
    for (std::size_t i = 0; i < result.size(); ++i) result[i].seq = 10 + 3 * i;
    if (variant == 5) result.push_back(result[4]);
    std::reverse(result.begin(), result.end());
    return result;
}

std::shared_ptr<arrow::Buffer> raw_ipc(Kind kind, std::string_view code, int channel, std::span<const Event> events) {
    std::vector<const Event*> rows;
    for (const auto& event : events) if (event.kind == kind) rows.push_back(&event);
    std::vector<std::shared_ptr<arrow::Field>> fields;
    std::vector<std::shared_ptr<arrow::Array>> columns;
    const auto column = [&](const char* name, auto& builder, auto value) {
        for (const auto* event : rows) checked(builder.Append(value(*event)));
        auto array = checked(builder.Finish());
        fields.push_back(arrow::field(name, array->type()));
        columns.push_back(std::move(array));
    };
    const auto integer = [&](const char* name, auto member) {
        arrow::Int64Builder builder;
        column(name, builder, [member](const auto& row) { return row.*member; });
    };
    integer("seq", &Event::seq);
    arrow::Int32Builder channels;
    column("channel_no", channels, [&](const auto&) { return channel; });
    arrow::StringBuilder codes;
    column("code", codes, [&](const auto&) { return code; });
    integer("qty", &Event::qty);
    arrow::TimestampBuilder times(arrow::timestamp(arrow::TimeUnit::NANO), arrow::default_memory_pool());
    column("data_time", times, [](const auto& row) { return row.ts; });
    arrow::StringBuilder sides;
    column("side", sides, [](const auto& row) { return row.side == Side::buy ? "B" : row.side == Side::sell ? "S" : ""; });
    if (kind != Kind::cancel) {
        arrow::DoubleBuilder prices;
        column("price", prices, [](const auto& row) { return static_cast<double>(row.price) / 10'000.0; });
    }
    if (kind == Kind::trade) {
        integer("bid_id", &Event::bid);
        integer("ask_id", &Event::ask);
    } else integer("order_id", &Event::order);
    if (kind == Kind::order) {
        arrow::StringBuilder types;
        column("ord_type", types, [](const auto&) { return "L"; });
    }
    auto sink = checked(arrow::io::BufferOutputStream::Create());
    const auto schema = arrow::schema(fields);
    auto writer = checked(arrow::ipc::MakeStreamWriter(sink, schema));
    checked(writer->WriteRecordBatch(*arrow::RecordBatch::Make(schema, rows.size(), columns)));
    checked(writer->Close());
    return checked(sink->Finish());
}

#ifdef SSE340_STAGE2D_FIXTURE
std::vector<Event> native_star_fixture(Integer day) {
    const Window w(day);
    const auto t = w.start + second;
    constexpr auto buy = Side::buy, sell = Side::sell;
    return {
        {1, w.start - 2 * second, 400, 99'000, 30, 0, 0, Kind::order, buy},
        {2, w.start - second, 1'000, 100'000, 31, 0, 0, Kind::order, sell},
        {3, t, 100, 0, 31, 0, 0, Kind::cancel, sell},
        {4, t + ms, 900, 100'000, 0, 32, 31, Kind::trade, buy},
        {5, t + ms, 500, 102'000, 32, 0, 0, Kind::order, buy},
        {6, t + second, 400, 103'000, 33, 0, 0, Kind::order, sell},
        {7, w.end - ms, 200, 103'000, 0, 34, 33, Kind::trade, buy},
    };
}

std::shared_ptr<arrow::Buffer> clock_ipc(std::vector<Event> events, int channel, std::string_view phase,
                                      Integer day) {
    const Window window(day);
    std::erase_if(events, [&](const auto& event) { return event.ts >= window.end; });
    sort_source(events, channel, window);
    const auto clock = single_stock_clock(events, window);
    auto metadata = arrow::key_value_metadata(
        {"clock", "day_ns", "cutoff_ns", "channel_no", "source_sha256", "phase"},
        {std::string(equity_clock), std::to_string(window.day), std::to_string(window.end), std::to_string(channel),
            std::string(64, '0'), std::string(phase)});
    const auto schema = arrow::schema({arrow::field("seq", arrow::int64()),
        arrow::field("birth", arrow::boolean()), arrow::field("residual", arrow::boolean())}, metadata);
    arrow::Int64Builder seq;
    arrow::BooleanBuilder births, residuals;
    for (const auto& row : clock) {
        checked(seq.Append(row.native));
        checked(births.Append(row.birth));
        checked(residuals.Append(row.residual));
    }
    auto sink = checked(arrow::io::BufferOutputStream::Create());
    auto writer = checked(arrow::ipc::MakeStreamWriter(sink, schema));
    checked(writer->WriteRecordBatch(*arrow::RecordBatch::Make(schema, clock.size(),
        {checked(seq.Finish()), checked(births.Finish()), checked(residuals.Finish())})));
    checked(writer->Close());
    return checked(sink->Finish());
}
#endif

}  // namespace

int main(int argc, char** argv) {
    try {
        const std::string_view extension = argc == 3 ? argv[2] : "";
        const bool native =
#ifdef SSE340_STAGE2D_FIXTURE
            extension == "--stage2-native-probes";
#else
            false;
#endif
        const bool full = native ||
#ifdef SSE340_STAGE2D_FIXTURE
            extension == "--stage2d" || extension == "--stage2d-excluded";
#else
            false;
#endif
        if (argc < 2 || argc > 3 || (argc == 3 && extension != "--stage2a" && extension != "--stage2b"
                && extension != "--stage2c" && !full))
            throw std::invalid_argument("usage: sse340_contract_fixture existing-output-directory "
                "[--stage2a|--stage2b|--stage2c|--stage2d|--stage2-native-probes]");
        const auto dir = std::filesystem::path(std::u8string_view(reinterpret_cast<const char8_t*>(argv[1])));
        constexpr std::array codes{"600000", "601318", "601069", "600580", "600520", "600839", "600701", "600702", "600703", "600704"};
        const std::size_t count = extension == "--stage2d-excluded" ? 1
            : native ? 8 : full || extension == "--stage2c" ? 10 : extension == "--stage2b" ? 9 : extension == "--stage2a" ? 8 : 6;
        for (std::size_t i = 0; i < count; ++i) {
            const bool star = native && i >= 6;
            const std::string code = star ? (i == 6 ? "688001" : "688002")
                : full && i == 6 ? "600706" : codes[i];
            const auto day = star ? cage_version_cutover - (i == 6 ? 3 * day_ns : 0) : midnight;
            const auto path = dir / (code + ".shpages");
            if (std::filesystem::exists(path)) throw std::invalid_argument("fixture output already exists");
            std::ofstream out(path, std::ios::binary);
#ifdef SSE340_STAGE2D_FIXTURE
            const auto events = star ? native_star_fixture(day) : fixture(i);
#else
            const auto events = fixture(i);
#endif
            out.write("SHPAGES1", 8).write(code.data(), 6);
            out.write(reinterpret_cast<const char*>(&day), sizeof(day));
            for (auto kind : {Kind::order, Kind::trade, Kind::cancel}) {
                const auto table = raw_ipc(kind, code, static_cast<int>(i % 6 + 1), events);
                const auto bytes = table->size();
                out.write(reinterpret_cast<const char*>(&bytes), sizeof(bytes));
                out.write(reinterpret_cast<const char*>(table->data()), bytes);
            }
#ifdef SSE340_STAGE2D_FIXTURE
            if (full) {
                const auto clock = clock_ipc(events, static_cast<int>(i % 6 + 1),
                    native ? "continuous" : extension == "--stage2d-excluded" ? "excluded" : "missing", day);
                const auto bytes = clock->size();
                out.write(reinterpret_cast<const char*>(&bytes), sizeof(bytes));
                out.write(reinterpret_cast<const char*>(clock->data()), bytes);
            }
#endif
            if (!out.flush()) throw std::runtime_error("could not write contract fixture");
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
