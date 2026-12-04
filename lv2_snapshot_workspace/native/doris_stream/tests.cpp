#include "internal.hpp"
#include "test_text_rows.hpp"

#include <arrow/io/api.h>
#include <arrow/ipc/api.h>

#include <algorithm>
#include <atomic>
#include <fstream>
#include <iostream>
#include <mutex>
#include <sstream>

namespace ds = sirui::doris_stream;
namespace fs = std::filesystem;

namespace {
void require(bool value, std::string message) {
    if (!value) throw std::runtime_error(std::move(message));
}

template <typename Function>
void expect_failure(Function call, std::string_view expected) {
    try { call(); }
    catch (const std::exception& error) {
        require(std::string_view(error.what()).find(expected) != std::string_view::npos,
            "wrong failure: " + std::string(error.what()));
        return;
    }
    throw std::runtime_error("expected failure: " + std::string(expected));
}

ds::Json json_file(const fs::path& path) {
    std::ifstream input(path);
    return ds::Json::parse(input);
}

std::map<std::string, fs::path> sources(const fs::path& fixtures) {
    return {{"order", fixtures / "order.tsv"}, {"trade", fixtures / "trade.tsv"}, {"cancel", fixtures / "cancel.tsv"}};
}

std::uint64_t read_u64(std::string_view& bytes) {
    require(bytes.size() >= 8, "truncated little-endian length");
    std::uint64_t result = 0;
    for (unsigned index = 0; index < 8; ++index)
        result |= static_cast<std::uint64_t>(static_cast<unsigned char>(bytes[index])) << (index * 8);
    bytes.remove_prefix(8);
    return result;
}

void check_envelope(const ds::Stock& stock, ds::EnvelopeFormat format, std::string_view magic,
                    const std::vector<ds::ChannelRow>& channel = {}) {
    const auto packet = ds::opening_envelope(stock, format, channel, 2);
    std::ostringstream buffer;
    packet.write(buffer);
    const auto data = buffer.str();
    std::string_view bytes(data);
    require(packet.size == bytes.size() && bytes.starts_with(std::string(magic) + stock.code), "stock header differs");
    bytes.remove_prefix(14);
    require(read_u64(bytes) == 1704153600000000000ULL, "wrong day nanoseconds");
    for (const auto* label : {"order", "trade", "cancel"}) {
        const auto count = read_u64(bytes);
        require(count <= bytes.size(), "truncated Arrow IPC");
        auto input = std::make_shared<arrow::io::BufferReader>(arrow::Buffer::FromString(std::string(bytes.substr(0, count))));
        auto reader = ds::detail::value(arrow::ipc::RecordBatchStreamReader::Open(input));
        const auto actual = ds::detail::value(reader->ToTable());
        ds::detail::check(actual->ValidateFull());
        const auto& original = stock.tables.at(label);
        auto expected = ds::detail::default_columns(label);
        expected.erase(std::find(expected.begin(), expected.end(), "received_time"));
        if (magic == "SZPAGES3") {
            expected.erase(std::find(expected.begin(), expected.end(), "code"));
            if (std::string_view(label) != "order") expected.erase(std::find(expected.begin(), expected.end(), "side"));
        }
        require(actual->schema()->Equals(*ds::schema_for(expected)), "opening schema differs");
        require(actual->num_rows() == original.table->num_rows(), "IPC row count differs");
        require(ds::detail::value(input->Tell()) == static_cast<std::int64_t>(count), "IPC trailing bytes");
        for (const auto& name : expected) {
            const auto col = actual->GetColumnByName(name);
            require(col->Equals(original.table->GetColumnByName(name)), "IPC values differ in " + name);
        }
        bytes.remove_prefix(count);
    }
    if (magic == "SHPAGES1" || magic == "SZPAGES2") {
        require(read_u64(bytes) == channel.size(), "channel evidence count differs");
        for (const auto& row : channel)
            for (auto cell : row) require(read_u64(bytes) == static_cast<std::uint64_t>(cell), "channel cell differs");
    }
    require(bytes.empty(), "unexpected trailing opening bytes");
}

void frozen_oracle(const fs::path& fixtures, const std::string& market) {
    const auto config = json_file(fixtures / (market + ".json"));
    const auto oracle = json_file(fixtures / (market + "-oracle.json"));
    const auto plan = ds::Plan::from_json(config.at("plan"));
    const auto pages = plan.starting_pages();
    const auto layout = oracle.at("layout");
    require(pages.size() == layout.size(), "page layout count differs from frozen Python");
    for (std::size_t index = 0; index < pages.size(); ++index) {
        require(ds::Json(pages[index]) == layout[index].at("codes"), "page membership or order differs from frozen Python");
        for (const auto& table : plan.tables) {
            const ds::Query query{plan.date, pages[index], table, plan.upper_bound};
            require(query.sql() == layout[index].at("sql").at(table.name).get<std::string>(),
                "SQL differs from frozen Python");
        }
    }

    const bool infer_string = config.at("pandas_infer_string").get<bool>();
    ds::Codes seen;
    const auto replay = ds::replay_source(sources(fixtures));
    const auto consume = [&](const ds::Stock& stock) {
        seen.push_back(stock.code);
        const auto actual = ds::input_identities(stock, infer_string);
        require(actual == oracle.at("identities").at(stock.code),
            "frozen Python per-column identity differs for " + stock.code + ": " + actual.dump());
        auto digest = ds::identities_sha256(actual);
        if (market == "sse") {
            digest = ds::sse_input_sha256(stock, config.at("sse_phase"), infer_string);
            const auto rows = config.at("channel_rows").at(stock.code).get<std::vector<ds::ChannelRow>>();
            check_envelope(stock, ds::EnvelopeFormat::shpages1, "SHPAGES1", rows);
        } else {
            check_envelope(stock, ds::EnvelopeFormat::szpages1, "SZPAGES1");
            check_envelope(stock, ds::EnvelopeFormat::szpages3, "SZPAGES3");
            if (stock.code == "000001") {
                const auto order = stock.tables.at("order").table;
                const auto seq = std::static_pointer_cast<arrow::Int64Array>(order->GetColumnByName("seq")->chunk(0));
                require(seq->length() == 3 && seq->Value(0) == 2 && seq->Value(1) == 1 && seq->Value(2) == 2,
                    "stable grouping lost row order or duplicates");
                check_envelope(stock, ds::EnvelopeFormat::szpages2, "SZPAGES2",
                    {{201, 2, 1704187801000000000LL, 0, 0}});
            }
        }
        ds::verify_sha256(digest, config.at("expected_input_sha256").at(stock.code).get<std::string>());
    };
    const auto metrics = ds::stream(plan, replay, consume);
    ds::Codes ordered;
    for (const auto& page : pages) ordered.insert(ordered.end(), page.begin(), page.end());
    require(seen == ordered && metrics.completed_pages == pages.size(), "consumer order/coverage differs");
    require(metrics.stocks == plan.codes.size() && metrics.queries == plan.tables.size() * pages.size(),
        "incorrect query or output metrics");
    seen.clear();
    const auto text = ds::stream(plan, [&](const ds::Query& query, const ds::Options& options, ds::Metrics& m) {
        ds::Metrics filtered;
        const auto tsv = replay(query, options, filtered);
        require(tsv.state == ds::ReadState::complete, "frozen text fixture exceeded budget");
        const auto rows = ds::test::text_rows(*tsv.payload, query.table.columns.size());
        return ds::test::text_page(query, options, m, rows);
    }, consume);
    require(seen == ordered && text.queries == metrics.queries && text.retained_rows == metrics.retained_rows,
        "text fast changed frozen order or coverage");
    std::cout << market << ": frozen SQL, partitions, typed IPC and both transports' identity fields agree for "
              << seen.size() << " stocks\n";
}

ds::Json trade_plan() {
    return {{"date", "2024-01-02"}, {"codes", ds::Codes{"000001", "000003"}}, {"tables", {"trade"}},
        {"columns_by_table", {{"trade", {"seq", "channel_no", "code", "qty", "price", "data_time", "side", "bid_id", "ask_id"}}}},
        {"adaptive_page_size", false}, {"code_range_page_size", 2}};
}

void canonical_input_multiset() {
    const auto stock = [](std::initializer_list<std::optional<std::int64_t>> quantities, bool chunked = false) {
        std::vector<std::shared_ptr<arrow::Array>> chunks;
        arrow::Int64Builder builder;
        const auto finish = [&] { chunks.push_back(ds::detail::value(builder.Finish())); };
        for (const auto quantity : quantities) {
            ds::detail::check(quantity ? builder.Append(*quantity) : builder.AppendNull());
            if (chunked) finish();
        }
        if (!chunked) finish();
        ds::StockTable table;
        table.table = arrow::Table::Make(ds::schema_for({"qty"}),
            {std::make_shared<arrow::ChunkedArray>(std::move(chunks))});
        table.promoted_integers.insert("qty");
        return ds::Stock{"2024-01-02", "600001", {{"trade", std::move(table)}}};
    };
    constexpr auto q = std::int64_t{1} << 53;
    const auto forward = stock({q, std::nullopt, q, 17});
    const auto reverse = stock({17, q, std::nullopt, q}, true);
    const auto digest = ds::input_multiset_identities(forward);
    require(digest == ds::input_multiset_identities(reverse), "canonical digest changed with order or chunking");
    require(ds::input_identities(forward) != ds::input_identities(reverse), "ordered diagnostics lost row order");
    require(digest != ds::input_multiset_identities(stock({q, std::nullopt, 17})), "duplicate row was discarded");
    require(digest != ds::input_multiset_identities(stock({q, std::nullopt, q + 1, 17})),
        "raw int64 change lost to pandas float promotion");
    require(digest != ds::input_multiset_identities(stock({q, 0, q, 17})), "missing value was treated as zero");
}

void bounds_and_retries(const fs::path& fixtures) {
    const auto replay = ds::replay_source(sources(fixtures));
    ds::Options options;
    options.max_rows = 2;
    options.backoff = std::chrono::milliseconds(0);
    options.query_workers = 1;
    auto config = trade_plan();
    config["data_time_upper_bound"] = "2024-01-02 09:35:00";
    auto plan = ds::Plan::from_json(config);
    unsigned calls = 0;
    const auto metrics = ds::stream(plan, [&](const ds::Query& query, const ds::Options& opts, ds::Metrics& m) {
        if (++calls <= 2) {
            ++m.queries;
            return ds::ReadResult{ds::ReadState::retryable, {}, "offline transport failure"};
        }
        return replay(query, opts, m);
    }, [](const ds::Stock&) {}, options);
    require(calls == 5 && metrics.retries == 2 && metrics.splits == 1 && metrics.retained_rows == 3
        && metrics.max_completed_query_rows == 2, "retry or range split accounting differs");

    // Also exercise byte overflow independently of the row budget.
    options.max_rows = ds::hard_rows;
    options.max_bytes = metrics.max_completed_query_bytes;
    const auto byte_split = ds::stream(plan, replay, [](const ds::Stock&) {}, options);
    require(byte_split.splits == 1 && byte_split.retained_rows == 3, "byte budget split failed");

    config["codes"] = ds::Codes{"000001"};
    config.erase("data_time_upper_bound");
    config["data_time_intervals_by_table"] = {{"trade", ds::Json::array({
        {{"start_inclusive", "2024-01-02 09:30:00"}, {"end_exclusive", "2024-01-02 09:36:00"}}})}};
    plan = ds::Plan::from_json(config);
    options.max_bytes = ds::hard_bytes;
    options.max_rows = 2;
    const auto split = ds::stream(plan, replay, [](const ds::Stock& stock) {
        const auto seqs = stock.tables.at("trade").table->GetColumnByName("seq");
        require(seqs->length() == 3 && seqs->num_chunks() == 2, "time split lost rows or chunks");
        const auto first = std::static_pointer_cast<arrow::Int64Array>(seqs->chunk(0));
        const auto last = std::static_pointer_cast<arrow::Int64Array>(seqs->chunk(1));
        require(first->Value(0) == 9 && first->Value(1) == 5 && last->Value(0) == 11,
            "time split failed the frozen left-then-right order");
    }, options);
    require(split.splits == 1 && split.queries == 3, "wrong time split ledger counts");

    config.erase("data_time_intervals_by_table");
    plan = ds::Plan::from_json(config);
    expect_failure([&] { ds::stream(plan, replay, [](const ds::Stock&) {}, options); }, "single-stock");
    expect_failure([&] {
        ds::stream(plan, [](const ds::Query&, const ds::Options&, ds::Metrics&) {
            return ds::ReadResult{ds::ReadState::retryable, {}, "failed"};
        }, [](const ds::Stock&) {}, options);
    }, "exhausted retries");
    expect_failure([&] { ds::verify_sha256(ds::sha256("a"), ds::sha256("b")); }, "SHA-256 mismatch");
    std::cout << "row/byte budgets, both bisections, bounded retry and fail-closed SHA passed\n";
}

void l1_layout(const fs::path& fixtures) {
    auto config = json_file(fixtures / "szse.json").at("plan");
    config["range_priority_codes"] = ds::Json::array();
    config["code_range_page_size"] = 64;
    config["l1_trade_counts"] = {{"000001", 390'000}, {"000003", 300'000}, {"000005", 45'000}, {"000009", 0}, {"300001", 0}};
    const auto plan = ds::Plan::from_json(config);
    const auto windows = plan.starting_pages();
    require(windows.size() == 2, "weighted windows crossed a disjoint code block");
    require(plan.table_pages(windows.front(), "order") == std::vector<ds::Codes>{{"000001"}, {"000003", "000005", "000009"}},
        "L1 order page budget failed");
    require(plan.table_pages(windows.front(), "trade") == std::vector<ds::Codes>{windows.front()}
        && plan.table_pages(windows.front(), "cancel") == std::vector<ds::Codes>{windows.front()},
        "L1 table budgets were not independent");
    ds::Codes seen;
    ds::Options options;
    options.query_workers = 3;
    const auto metrics = ds::stream(plan, ds::replay_source(sources(fixtures)), [&](const ds::Stock& stock) {
        seen.push_back(stock.code);
    }, options);
    require(metrics.queries == 7 && seen == plan.codes, "independent tables did not join ordered complete stocks");
    std::cout << "three independent L1-weighted table layouts joined into five ordered stocks\n";
}

void ledger(const fs::path& fixture_root, const fs::path& state_root) {
    const ds::ResourceLedger a(state_root, 4, 1000), b(state_root, 4, 1000);
    require(a.snapshot().at("active_slots") == 0, "test ledger already occupied");
    {
        auto initial = a.try_acquire(3, 600, "old");
        require(initial && !b.try_acquire(2, 0, "busy"), "slot gate failed");
        auto heavy = b.try_child_admission();
        require(heavy && !a.try_child_admission() && !a.try_acquire(1, 0, "blocked"), "child gate failed");
        auto reserve = b.try_acquire(3, 250, "child", true, 300, heavy->token());
        require(reserve && reserve->slots() == 1 && reserve->memory_bytes() == 250, "partial lease differs");
        const auto snapshot = a.snapshot();
        require(snapshot.at("active_slots") == 4 && snapshot.at("reserved_bytes") == 850, "resource accounting differs");
    }
    require(b.snapshot().at("active_slots") == 0 && b.snapshot().at("peak_reserved_bytes") == 850,
        "lease cleanup or peaks failed");
    const ds::ResourceLedger wrong(state_root, 5, 1000);
    expect_failure([&] { wrong.snapshot(); }, "configuration differs");

    const ds::ResourceLedger pipeline(state_root.parent_path() / "stream-ledger", 4, 3ULL << 30);
    const auto plan = ds::Plan::from_json(trade_plan());
    auto source = ds::replay_source(sources(fixture_root));
    ds::Options options;
    expect_failure([&] {
        ds::stream(plan, source, [&](const ds::Stock&) {
            require(pipeline.snapshot().at("active_slots") == 3, "stream did not reserve concurrent slots");
            throw std::runtime_error("consumer stopped");
        }, options, &pipeline);
    }, "consumer stopped");
    require(pipeline.snapshot().at("active_slots") == 0, "stream leaked a failed consumer lease");
    std::cout << "shared CPU/memory ledger, child admission and failure unwind passed\n";
}
}

int main(int argc, char** argv) {
    try {
        require(argc == 3, "expected fixture and test ledger paths");
        require(ds::sha256("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", "SHA-256 self-test");
        frozen_oracle(argv[1], "szse");
        frozen_oracle(argv[1], "sse");
        canonical_input_multiset();
        bounds_and_retries(argv[1]);
        l1_layout(argv[1]);
        ledger(argv[1], argv[2]);
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
