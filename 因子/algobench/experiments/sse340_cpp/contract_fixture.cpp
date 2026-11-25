#include "sse_clock_map.hpp"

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
    if (variant >= 6) {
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

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc < 2 || argc > 3 || (argc == 3 && std::string_view(argv[2]) != "--stage2a"))
            throw std::invalid_argument("usage: sse340_contract_fixture existing-output-directory [--stage2a]");
        const auto dir = std::filesystem::u8path(argv[1]);
        constexpr std::array codes{"600000", "601318", "601069", "600580", "600520", "600839", "600701", "600702"};
        const auto count = argc == 3 ? codes.size() : codes.size() - 2;
        for (std::size_t i = 0; i < count; ++i) {
            const std::string code = codes[i];
            const auto path = dir / (code + ".shpages");
            if (std::filesystem::exists(path)) throw std::invalid_argument("fixture output already exists");
            std::ofstream out(path, std::ios::binary);
            const auto events = fixture(i);
            out.write("SHPAGES1", 8).write(code.data(), 6);
            out.write(reinterpret_cast<const char*>(&midnight), sizeof(midnight));
            for (auto kind : {Kind::order, Kind::trade, Kind::cancel}) {
                const auto table = raw_ipc(kind, code, static_cast<int>(i % 6 + 1), events);
                const auto bytes = table->size();
                out.write(reinterpret_cast<const char*>(&bytes), sizeof(bytes));
                out.write(reinterpret_cast<const char*>(table->data()), bytes);
            }
            if (!out.flush()) throw std::runtime_error("could not write contract fixture");
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
