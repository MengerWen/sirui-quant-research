#include "sse_page_envelope.hpp"
#include "sse_native.hpp"

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/ipc/api.h>
#include <json.hpp>

#ifdef _WIN32
#include <windows.h>
#include <bcrypt.h>
#else
#include <openssl/sha.h>
#endif

#include <algorithm>
#include <array>
#include <bit>
#include <charconv>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <stdexcept>

namespace sse340 {
namespace {

using Batch = std::shared_ptr<arrow::RecordBatch>;
constexpr std::string_view scope_sha = "4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666";

template <class T>
T checked(arrow::Result<T> result) {
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return std::move(result).ValueUnsafe();
}

void read(arrow::io::BufferReader& reader, void* output, Integer size) {
    if (checked(reader.Read(size, output)) != size) throw std::invalid_argument("truncated SHPAGES1 header");
}

template <typename Array>
const Array& column(const arrow::RecordBatch& batch, const char* name, bool nullable = false) {
    const auto base = batch.GetColumnByName(name);
    const auto* values = dynamic_cast<const Array*>(base.get());
    if (!values || (!nullable && values->null_count()))
        throw std::invalid_argument(std::string("invalid Arrow column: ") + name);
    return *values;
}

template <class VisitSchema, class VisitBatch>
Integer read_ipc(arrow::io::BufferReader& reader, Integer max_rows, VisitSchema visit_schema,
    VisitBatch visit_batch) {
    Integer size;
    read(reader, &size, sizeof(size));
    if (size <= 0 || size > max_envelope_bytes) throw std::invalid_argument("invalid IPC section length");
    auto buffer = checked(reader.Read(size));
    if (buffer->size() != size) throw std::invalid_argument("truncated Arrow IPC section");
    auto stream = std::make_shared<arrow::io::BufferReader>(std::move(buffer));
    auto options = arrow::ipc::IpcReadOptions::Defaults();
    options.ensure_alignment = arrow::ipc::Alignment::kDataTypeSpecificAlignment;
    options.use_threads = false;
    auto batches = checked(arrow::ipc::RecordBatchStreamReader::Open(stream, options));
    visit_schema(*batches->schema());
    Integer rows = 0;
    while (auto batch = checked(batches->Next())) {
        if (batch->num_rows() > max_rows - rows) throw std::invalid_argument("SHPAGES1 row budget exceeded");
        rows += batch->num_rows();
        const auto valid = batch->ValidateFull();
        if (!valid.ok()) throw std::invalid_argument(valid.ToString());
        visit_batch(*batch);
    }
    if (checked(stream->Tell()) != size) throw std::invalid_argument("trailing bytes in Arrow IPC section");
    return rows;
}

Side decode_side(std::string_view text, Kind kind) {
    if (text == "B" || text == "b") return Side::buy;
    if (text == "S" || text == "s") return Side::sell;
    if (kind == Kind::cancel || (kind == Kind::trade && (text.empty() || text == "N" || text == "n")))
        return Side::unknown;
    throw std::invalid_argument("unrecognized SSE source direction");
}

void check_table(const arrow::Schema& schema, Kind kind) {
    const auto field = [&](const char* name, const std::shared_ptr<arrow::DataType>& type) {
        const auto actual = schema.GetFieldByName(name);
        if (!actual || !type->Equals(actual->type()))
            throw std::invalid_argument(std::string("invalid SSE source schema field: ") + name);
    };
    field("seq", arrow::int64());
    field("channel_no", arrow::int32());
    field("code", arrow::utf8());
    field("qty", arrow::int64());
    field("data_time", arrow::timestamp(arrow::TimeUnit::NANO));
    field("side", arrow::utf8());
    if (kind == Kind::trade) {
        field("bid_id", arrow::int64());
        field("ask_id", arrow::int64());
    } else field("order_id", arrow::int64());
    if (kind != Kind::cancel) field("price", arrow::float64());
    if (kind == Kind::order) field("ord_type", arrow::utf8());
}

void read_events(const arrow::RecordBatch& batch, Kind kind, StockPage& page) {
    const auto& ts = column<arrow::TimestampArray>(batch, "data_time");
    const auto& seq = column<arrow::Int64Array>(batch, "seq", true);
    const auto& channel = column<arrow::Int32Array>(batch, "channel_no", true);
    const auto& code = column<arrow::StringArray>(batch, "code", true);
    const auto& qty = column<arrow::Int64Array>(batch, "qty", true);
    const auto& side = column<arrow::StringArray>(batch, "side", true);
    const auto* price = kind != Kind::cancel ? &column<arrow::DoubleArray>(batch, "price", true) : nullptr;
    const auto* owner = kind != Kind::trade ? &column<arrow::Int64Array>(batch, "order_id", true) : nullptr;
    const auto* bid = kind == Kind::trade ? &column<arrow::Int64Array>(batch, "bid_id", true) : nullptr;
    const auto* ask = kind == Kind::trade ? &column<arrow::Int64Array>(batch, "ask_id", true) : nullptr;
    const auto* types = kind == Kind::order ? &column<arrow::StringArray>(batch, "ord_type", true) : nullptr;
    for (Integer row = 0; row < batch.num_rows(); ++row) {
        const auto time = ts.Value(row);
        if (time < page.window.day || time >= page.window.day + day_ns)
            throw std::invalid_argument("raw page crosses its exchange date");
        if (time >= page.window.end) continue;
        if (seq.IsNull(row) || channel.IsNull(row) || code.IsNull(row) || qty.IsNull(row)
            || (price && price->IsNull(row)) || (owner && owner->IsNull(row))
            || (bid && bid->IsNull(row)) || (ask && ask->IsNull(row)))
            throw std::invalid_argument("null in pre-cutoff source identity or quantity");
        const auto full_code = code.GetView(row);
        if (full_code.substr(0, full_code.find('.')) != page.code)
            throw std::invalid_argument("source row belongs to a different stock");
        const auto ch = channel.Value(row);
        if (ch < 1 || ch > 6 || (page.channel && page.channel != ch))
            throw std::invalid_argument("source stock must belong to one SSE equity channel");
        page.channel = ch;
        const auto p = price ? std::nearbyint(price->Value(row) * 10'000.0) : 0.0;
        if (!std::isfinite(p) || p < 0 || p >= 0x1p63) throw std::invalid_argument("invalid SSE price");
        const auto type = types && !types->IsNull(row) ? types->GetView(row) : std::string_view{};
        if (type.size() > 1) throw std::invalid_argument("invalid native order type");
        page.source.push_back({seq.Value(row), time, qty.Value(row), static_cast<Integer>(p),
            owner ? owner->Value(row) : 0, bid ? bid->Value(row) : 0, ask ? ask->Value(row) : 0,
            kind, decode_side(side.IsNull(row) ? std::string_view{} : side.GetView(row), kind),
            type.empty() ? char{} : type.front()});
    }
}

Integer parse_integer(std::string_view text) {
    Integer value;
    const auto [last, ec] = std::from_chars(text.data(), text.data() + text.size(), value);
    if (ec != std::errc{} || last != text.data() + text.size())
        throw std::invalid_argument("invalid clock metadata integer");
    return value;
}

bool is_digest(std::string_view value) {
    return value.size() == 64 && std::all_of(value.begin(), value.end(), [](char c) {
        return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
    });
}

void read_clock(arrow::io::BufferReader& reader, StockPage& page) {
    std::vector<Integer> observed, births, residuals;
    std::vector<ClockSliceRow> slice;
    bool compact = false;
    const auto schema = arrow::schema({arrow::field("seq", arrow::int64()),
        arrow::field("birth", arrow::boolean()), arrow::field("residual", arrow::boolean())});
    const auto compact_schema = arrow::schema({arrow::field("seq", arrow::int64()),
        arrow::field("birth", arrow::boolean()), arrow::field("residual", arrow::boolean()),
        arrow::field("observed_rank", arrow::int64()), arrow::field("births_through", arrow::int64()),
        arrow::field("residuals_through", arrow::int64())});
    read_ipc(reader, max_clock_rows, [&](const arrow::Schema& actual) {
        compact = compact_schema->Equals(actual, false);
        if ((!compact && !schema->Equals(actual, false)) || !actual.metadata())
            throw std::invalid_argument("invalid EQUITY_CLOCK IPC schema");
        const auto meta = [&](const char* key) { return checked(actual.metadata()->Get(key)); };
        const auto channel = parse_integer(meta("channel_no"));
        page.clock_source_sha = meta("source_sha256");
        if (meta("clock") != equity_clock || parse_integer(meta("day_ns")) != page.window.day
            || parse_integer(meta("cutoff_ns")) != page.window.end || channel < 1 || channel > 6
            || (page.channel && channel != page.channel) || !is_digest(page.clock_source_sha))
            throw std::invalid_argument("EQUITY_CLOCK does not match stock/date/cutoff/source");
        page.channel = channel;
        const auto phase = meta("phase");
        if (phase != "missing" && phase != "continuous" && phase != "excluded")
            throw std::invalid_argument("unrecognized SSE phase admission");
        page.phase_present = phase != "missing";
        page.phase_excluded = phase == "excluded";
    }, [&](const arrow::RecordBatch& batch) {
        const auto& seq = column<arrow::Int64Array>(batch, "seq");
        const auto& birth = column<arrow::BooleanArray>(batch, "birth");
        const auto& residual = column<arrow::BooleanArray>(batch, "residual");
        if (compact) {
            if (batch.num_rows() > static_cast<Integer>(page.source.size() - slice.size()))
                throw std::invalid_argument("compact EQUITY_CLOCK row count exceeds its stock source");
            const auto& rank = column<arrow::Int64Array>(batch, "observed_rank");
            const auto& birth_prefix = column<arrow::Int64Array>(batch, "births_through");
            const auto& residual_prefix = column<arrow::Int64Array>(batch, "residuals_through");
            for (Integer i = 0; i < batch.num_rows(); ++i) {
                slice.push_back({seq.Value(i), rank.Value(i), birth_prefix.Value(i), residual_prefix.Value(i),
                    birth.Value(i), residual.Value(i)});
            }
            return;
        }
        for (Integer i = 0; i < batch.num_rows(); ++i) {
            const auto value = seq.Value(i);
            observed.push_back(value);
            if (birth.Value(i)) births.push_back(value);
            if (residual.Value(i)) residuals.push_back(value);
        }
    });
    page.clock = compact ? align_clock_slice(page.source, slice) : align_clock(page.source, observed, births, residuals);
}

std::string sha256(std::string_view bytes) {
    std::array<unsigned char, 32> digest{};
#ifdef _WIN32
    if (BCryptHash(BCRYPT_SHA256_ALG_HANDLE, nullptr, 0,
        reinterpret_cast<PUCHAR>(const_cast<char*>(bytes.data())), static_cast<ULONG>(bytes.size()),
        digest.data(), static_cast<ULONG>(digest.size())) != 0)
        throw std::runtime_error("SHA-256 calculation failed");
#else
    if (!SHA256(reinterpret_cast<const unsigned char*>(bytes.data()), bytes.size(), digest.data()))
        throw std::runtime_error("SHA-256 calculation failed");
#endif
    constexpr std::string_view digits = "0123456789abcdef";
    std::string value;
    for (auto byte : digest) {
        value += digits[byte >> 4];
        value += digits[byte & 15];
    }
    return value;
}

}  // namespace

StockPage decode_page(std::shared_ptr<arrow::Buffer> buffer, bool contract, Integer expected_rows) {
    static_assert(std::endian::native == std::endian::little);
    const auto size = buffer->size();
    arrow::io::BufferReader reader(std::move(buffer));
    std::array<char, 8> magic{};
    std::array<char, 6> code{};
    Integer day;
    read(reader, magic.data(), magic.size());
    read(reader, code.data(), code.size());
    read(reader, &day, sizeof(day));
    const std::string stock(code.data(), code.size());
    if (std::string_view(magic.data(), magic.size()) != envelope_magic || !equity_code(stock))
        throw std::invalid_argument("invalid SHPAGES1 magic or equity symbol");
    StockPage page{stock, Window(day), 0, {}, {}, {}};
    Integer remaining = expected_rows < 0 ? max_stock_rows : expected_rows;
    for (auto kind : {Kind::order, Kind::trade, Kind::cancel}) {
        remaining -= read_ipc(reader, remaining,
            [&](const arrow::Schema& schema) { check_table(schema, kind); },
            [&](const arrow::RecordBatch& batch) { read_events(batch, kind, page); });
    }
    if (expected_rows >= 0 && remaining != 0) throw std::invalid_argument("SHPAGES1 raw row claim differs");
    sort_source(page.source, page.channel, page.window);
    if (checked(reader.Tell()) == size && contract)
        page.clock = single_stock_clock(page.source, page.window);
    else read_clock(reader, page);
    if (checked(reader.Tell()) != size) throw std::invalid_argument("trailing input after SHPAGES1");
    return page;
}

std::string read_frozen_runtime(const char* path, std::string* verified_bytes, std::string_view expected_sha256) {
    if (!path || !*path) throw std::invalid_argument("opening-auxiliary requires the frozen runtime JSON");
    std::ifstream in(std::filesystem::path(std::u8string_view(reinterpret_cast<const char8_t*>(path))),
        std::ios::binary | std::ios::ate);
    const auto size = in.tellg();
    if (size <= 0 || size > 64 * 1024 * 1024) throw std::invalid_argument("invalid runtime file extent");
    in.seekg(0);
    std::string bytes(static_cast<std::size_t>(size), '\0');
    if (!in.read(bytes.data(), size) || in.peek() != std::char_traits<char>::eof())
        throw std::runtime_error("runtime file changed during read");
    const auto digest = sha256(bytes);
    const bool calibrated = !expected_sha256.empty();
    if (digest != (calibrated ? expected_sha256 : frozen_runtime_sha256))
        throw std::invalid_argument("frozen SSE runtime SHA-256 differs");
    const auto json = nlohmann::json::parse(bytes);
    const auto& dates = json.at("structural_calibration").at("dates");
    const auto timing_only = json.at("timing_only").get<bool>();
    if (json.at("schema_version").get<std::string_view>() != "sse-public340-runtime-v1"
        || json.at("scope_sha256").get<std::string_view>() != scope_sha || !dates.is_array() || dates.empty()
        || (!calibrated && (timing_only || dates.size() != 601)))
        throw std::invalid_argument("frozen SSE runtime schema differs");
    if (verified_bytes) *verified_bytes = std::move(bytes);
    return digest;
}

}  // namespace sse340
