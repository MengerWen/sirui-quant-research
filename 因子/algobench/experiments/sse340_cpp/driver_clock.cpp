#include "stage4a_clock.hpp"
#include "sse_page_envelope.hpp"

#include <archive.h>
#include <archive_entry.h>

#include <algorithm>
#include <bit>
#include <charconv>
#include <chrono>
#include <cstring>
#include <regex>
#include <limits>

namespace sse340::driver {
namespace {

constexpr std::size_t max_clock_file = 256 * mib;
static_assert(std::endian::native == std::endian::little);

std::uint64_t little_integer(std::string_view bytes) {
    std::uint64_t value = 0;
    std::memcpy(&value, bytes.data(), bytes.size());
    return value;
}

struct Array {
    std::string format;
    std::size_t width;
    std::string_view data;
};

Array numpy_array(const std::string& bytes) {
    require(bytes.size() >= 10 && bytes.starts_with("\x93NUMPY"), "invalid NPY channel member");
    const auto version = bytes[6];
    require(version == 1 || version == 2 || version == 3, "unsupported channel NPY version");
    const std::size_t length_bytes = version == 1 ? 2 : 4;
    const std::size_t prefix = 8 + length_bytes;
    require(bytes.size() >= prefix, "truncated channel NPY preamble");
    const auto header_size = little_integer(std::string_view(bytes).substr(8, length_bytes));
    require(header_size <= 8192 && header_size <= bytes.size() - prefix, "invalid channel NPY header extent");
    static const std::regex header(
        R"(^\{'descr': '([<|][iu][1248])', 'fortran_order': False, 'shape': \(([0-9]+),\), \} *\n$)");
    const auto description = bytes.substr(prefix, header_size);
    std::smatch fields;
    require(std::regex_match(description, fields, header), "invalid channel NPY array contract");
    const auto count = std::stoull(fields[2].str());
    const auto format = fields[1].str();
    const std::size_t width = format.back() - '0';
    const auto data = std::string_view(bytes).substr(prefix + header_size);
    require(count <= max_clock_rows && data.size() == count * width, "channel NPY row budget or size differs");
    return {format, width, data};
}

class ClockArchive {
public:
    explicit ClockArchive(std::string_view bytes) : reader_(archive_read_new(), archive_read_free) {
        require(reader_ && archive_read_support_format_zip(reader_.get()) == ARCHIVE_OK &&
            archive_read_open_memory(reader_.get(), bytes.data(), bytes.size()) == ARCHIVE_OK,
            "cannot open signed channel NPZ");
    }

    std::map<std::string, std::string> read(bool deltas) const {
        auto* reader = reader_.get();
        std::set<std::string> expected{"observed.npy", "births.npy", "residuals.npy"};
        if (deltas) expected.insert({"observed_initial.npy", "births_initial.npy", "residuals_initial.npy"});
        std::map<std::string, std::string> arrays;
        for (archive_entry* entry = nullptr;;) {
            const auto status = archive_read_next_header(reader, &entry);
            if (status == ARCHIVE_EOF) break;
            require(status == ARCHIVE_OK, "invalid channel NPZ member");
            const auto* name = archive_entry_pathname(entry);
            const auto size = archive_entry_size(entry);
            require(name && expected.erase(name) == 1 && size >= 0 && size <= max_clock_rows * 8 + 8192,
                "unknown, duplicated or oversized channel NPZ member");
            auto& bytes = arrays[name];
            bytes.resize(size);
            std::size_t used = 0;
            while (used < bytes.size()) {
                const auto count = archive_read_data(reader, bytes.data() + used, bytes.size() - used);
                if (count <= 0) throw std::runtime_error("truncated channel NPZ member");
                used += count;
            }
            char tail;
            require(archive_read_data(reader, &tail, 1) == 0, "channel NPZ data or CRC differs");
        }
        require(expected.empty(), "channel NPZ is missing an array");
        return arrays;
    }

private:
    std::unique_ptr<archive, decltype(&archive_read_free)> reader_;
};

std::vector<Integer> restore(const std::map<std::string, std::string>& arrays,
    const std::string& name, bool deltas, const Json& identity) {
    const auto values = numpy_array(arrays.at(name + ".npy"));
    std::vector<Integer> result;
    if (!deltas) {
        require(values.format == "<i8", "expected little-endian int64 channel axis");
        result.resize(values.data.size() / sizeof(Integer));
        if (!result.empty()) std::memcpy(result.data(), values.data.data(), values.data.size());
    } else {
        const auto initial = numpy_array(arrays.at(name + "_initial.npy"));
        require(initial.format == "<i8" && initial.data.size() <= sizeof(Integer) &&
            (values.format == "|u1" || (values.format.starts_with("<u") && values.width > 1)) &&
            (!initial.data.empty() || values.data.empty()), "invalid channel delta array");
        if (!initial.data.empty()) {
            const auto first = little_integer(initial.data);
            require(first > 0 && first <= std::numeric_limits<Integer>::max(), "invalid first channel position");
            result.reserve(1 + values.data.size() / values.width);
            result.push_back(first);
        }
        for (std::size_t i = 0; i < values.data.size(); i += values.width) {
            const auto delta = little_integer(values.data.substr(i, values.width));
            require(delta && delta <= static_cast<std::uint64_t>(std::numeric_limits<Integer>::max() - result.back()),
                "invalid positive channel delta");
            result.push_back(result.back() + delta);
        }
    }
    const auto bytes = result.empty() ? std::string_view{} : std::string_view(
        reinterpret_cast<const char*>(result.data()), result.size() * sizeof(Integer));
    ds::verify_sha256(ds::sha256(bytes), identity.at("arrays").at(name).get<std::string>());
    return result;
}

}  // namespace

ChannelClock decode_clock(std::string_view payload, Json identity, const std::string& day) {
    const auto source_sha = identity.at("content_sha256").get<std::string>();
    const auto payload_sha = identity.at("payload_sha256").get<std::string>();
    const auto encoding = identity.value("array_encoding", std::string{});
    const auto number = identity.at("channel_no").get<Integer>();
    require(identity.at("clock").get<std::string>() == equity_clock &&
        identity.at("day").get<std::string>() == day && number >= 1 && number <= 6 &&
        identity.at("kappa_enabled") == false &&
        identity.at("completeness").at("cutoff_exclusive").get<std::string>() == day + " 09:35:00" &&
        (encoding.empty() || encoding == "positive_deltas_v1"), "channel clock date, cutoff or schema differs");
    identity.erase("content_sha256");
    identity.erase("payload_sha256");
    identity.erase("array_encoding");
    ds::verify_sha256(digest(identity), source_sha);
    ds::verify_sha256(ds::sha256(payload), payload_sha);
    const auto arrays = ClockArchive(payload).read(!encoding.empty());
    ChannelClock clock{number, source_sha, restore(arrays, "observed", !encoding.empty(), identity),
        restore(arrays, "births", !encoding.empty(), identity), restore(arrays, "residuals", !encoding.empty(), identity)};
    require(!clock.observed.empty(), "channel clock has no observed axis");
    (void)align_clock({}, clock.observed, clock.births, clock.residuals);
    return clock;
}

namespace {

ChannelClock read_channel(const fs::path& directory, const Json& binding, const std::string& day) {
    return decode_clock(read_bytes(resolve(directory, binding, "path"), max_clock_file),
        signed_json(directory, binding.at("manifest")), day);
}

std::string npy_header(std::string_view format, std::size_t count) {
    auto header = "{'descr': '" + std::string(format) + "', 'fortran_order': False, 'shape': (" +
        std::to_string(count) + ",), }";
    header.append(63 - (10 + header.size()) % 64, ' ').push_back('\n');
    const auto size = static_cast<std::uint16_t>(header.size());
    std::string output("\x93NUMPY\x01\x00", 8);
    output.append(reinterpret_cast<const char*>(&size), sizeof(size));
    return output + header;
}

void write_array(archive* writer, const std::string& name, const std::string& header, std::string_view data) {
    const std::unique_ptr<archive_entry, decltype(&archive_entry_free)> entry(archive_entry_new(), archive_entry_free);
    require(entry != nullptr, "cannot allocate channel NPZ entry");
    archive_entry_set_pathname(entry.get(), (name + ".npy").c_str());
    archive_entry_set_filetype(entry.get(), AE_IFREG);
    archive_entry_set_perm(entry.get(), 0600);
    archive_entry_set_size(entry.get(), header.size() + data.size());
    require(archive_write_header(writer, entry.get()) == ARCHIVE_OK &&
        archive_write_data(writer, header.data(), header.size()) == static_cast<la_ssize_t>(header.size()) &&
        (data.empty() || archive_write_data(writer, data.data(), data.size()) == static_cast<la_ssize_t>(data.size())) &&
        archive_write_finish_entry(writer) == ARCHIVE_OK, "cannot write online channel NPZ entry");
}

void write_deltas(archive* writer, const std::string& name, const std::vector<Integer>& axis) {
    std::uint64_t largest = 0;
    for (std::size_t i = 1; i < axis.size(); ++i)
        largest = std::max(largest, static_cast<std::uint64_t>(axis[i] - axis[i - 1]));
    const std::size_t width = largest <= UINT8_MAX ? 1 : largest <= UINT16_MAX ? 2 : largest <= UINT32_MAX ? 4 : 8;
    const auto initial = std::min<std::size_t>(1, axis.size());
    std::string deltas((axis.size() - initial) * width, '\0');
    for (std::size_t i = 1; i < axis.size(); ++i) {
        const auto gap = static_cast<std::uint64_t>(axis[i] - axis[i - 1]);
        std::memcpy(deltas.data() + (i - 1) * width, &gap, width);
    }
    write_array(writer, name, npy_header(width == 1 ? "|u1" : "<u" + std::to_string(width), axis.size() - initial), deltas);
    write_array(writer, name + "_initial", npy_header("<i8", initial),
        initial ? std::string_view(reinterpret_cast<const char*>(axis.data()), sizeof(Integer)) : std::string_view{});
}

std::vector<Integer> stock_sequences(const ds::Stock& stock, const Window& window, Integer channel) {
    std::vector<Integer> sequences;
    for (const auto& [name, slot] : stock.tables) {
        (void)name;
        const auto& table = slot.table;
        const auto ts = table->GetColumnByName("data_time");
        const auto seq = table->GetColumnByName("seq");
        const auto channels = table->GetColumnByName("channel_no");
        require(ts && ts->type()->id() == arrow::Type::TIMESTAMP && !ts->null_count() &&
            seq && seq->type()->id() == arrow::Type::INT64 &&
            channels && channels->type()->id() == arrow::Type::INT32, "missing A1 channel slice columns");
        // Query grouping may return different chunk boundaries in different projected columns.
        arrow::TableBatchReader batches(*table);
        while (const auto batch = checked(batches.Next())) {
            const auto& time = static_cast<const arrow::TimestampArray&>(*batch->GetColumnByName("data_time"));
            const auto& native = static_cast<const arrow::Int64Array&>(*batch->GetColumnByName("seq"));
            const auto& groups = static_cast<const arrow::Int32Array&>(*batch->GetColumnByName("channel_no"));
            for (Integer row = 0; row < batch->num_rows(); ++row) {
                const auto timestamp = time.Value(row);
                require(timestamp >= window.day && timestamp < window.day + day_ns, "raw clock rows cross their date");
                if (timestamp >= window.end) continue;
                if (native.IsNull(row) || groups.IsNull(row) || groups.Value(row) != channel || native.Value(row) <= 0)
                    throw std::invalid_argument("stock rows do not match signed channel " + stock.code);
                sequences.push_back(native.Value(row));
            }
        }
    }
    std::sort(sequences.begin(), sequences.end());
    sequences.erase(std::unique(sequences.begin(), sequences.end()), sequences.end());
    return sequences;
}

template<class Before>
const Integer* advance_clock(const Integer* first, const Integer* last, Integer value, Before before) {
    // Most rows of a heavy stock are a few positions apart. For a sparse
    // stock, bracket the gap before searching rather than scanning the channel.
    if (first == last || !before(*first, value)) return first;
    const auto remaining = static_cast<std::size_t>(last - first);
    std::size_t left = 1, right = 1;
    while (right < remaining && before(first[right], value)) {
        left = right + 1;
        right += std::min(right, remaining - right);
    }
    return std::partition_point(first + left, first + right,
        [&](Integer at) { return before(at, value); });
}

std::shared_ptr<arrow::Buffer> slice_clock(const std::string& code, const Window& window,
    const ChannelClock& clock, const std::string& phase, std::int64_t batch_rows, std::span<const Integer> sequences) {
    auto schema = arrow::schema({arrow::field("seq", arrow::int64()), arrow::field("birth", arrow::boolean()),
        arrow::field("residual", arrow::boolean()), arrow::field("observed_rank", arrow::int64()),
        arrow::field("births_through", arrow::int64()), arrow::field("residuals_through", arrow::int64())},
        arrow::key_value_metadata({"clock", "channel_no", "day_ns", "cutoff_ns", "source_sha256", "phase"},
            {std::string(equity_clock), std::to_string(clock.number), std::to_string(window.day),
             std::to_string(window.end), clock.source_sha, phase}));
    const auto file = checked(arrow::io::BufferOutputStream::Create());
    auto options = arrow::ipc::IpcWriteOptions::Defaults();
    options.use_threads = false;
    auto writer = checked(arrow::ipc::MakeStreamWriter(file, schema, options));
    const std::span<const Integer> observed_axis = clock.observed, birth_axis = clock.births, residual_axis = clock.residuals;
    auto obs = observed_axis.data(), birth = birth_axis.data(), residual = residual_axis.data();
    const auto obs_end = obs + observed_axis.size(), birth_end = birth + birth_axis.size(),
        residual_end = residual + residual_axis.size();
    for (std::size_t start = 0; start < sequences.size(); start += batch_rows) {
        arrow::Int64Builder seq, rank, births, residuals;
        arrow::BooleanBuilder is_birth, is_residual;
        const auto size = std::min<std::size_t>(batch_rows, sequences.size() - start);
        for (auto* builder : std::array<arrow::ArrayBuilder*, 6>{&seq, &rank, &births, &residuals, &is_birth, &is_residual})
            check(builder->Reserve(size));
        for (std::size_t i = start; i < start + size; ++i) {
            const auto native = sequences[i];
            obs = advance_clock(obs, obs_end, native, std::less<>{});
            if (obs == obs_end || *obs != native)
                throw std::invalid_argument("stock sequence absent from signed equity clock: " + code);
            birth = advance_clock(birth, birth_end, native, std::less_equal<>{});
            residual = advance_clock(residual, residual_end, native, std::less_equal<>{});
            seq.UnsafeAppend(native);
            is_birth.UnsafeAppend(birth != birth_axis.data() && birth[-1] == native);
            is_residual.UnsafeAppend(residual != residual_axis.data() && residual[-1] == native);
            rank.UnsafeAppend(obs - observed_axis.data() + 1);
            births.UnsafeAppend(birth - birth_axis.data());
            residuals.UnsafeAppend(residual - residual_axis.data());
        }
        auto batch = arrow::RecordBatch::Make(schema, size, {checked(seq.Finish()), checked(is_birth.Finish()),
            checked(is_residual.Finish()), checked(rank.Finish()), checked(births.Finish()), checked(residuals.Finish())});
        check(writer->WriteRecordBatch(*batch));
    }
    check(writer->Close());
    return checked(file->Finish());
}

}  // namespace

std::string clock_filename(const std::string& day, Integer channel) {
    return "equity-" + day + "-channel-" + std::to_string(channel) + ".npz";
}

std::string encode_clock(const ChannelClock& clock) {
    std::string payload;
    const std::unique_ptr<archive, decltype(&archive_write_free)> writer(archive_write_new(), archive_write_free);
    const auto write = [](archive*, void* client, const void* data, std::size_t size) -> la_ssize_t {
        try {
            auto& output = *static_cast<std::string*>(client);
            if (size > max_clock_file - output.size()) return -1;
            output.append(static_cast<const char*>(data), size);
            return size;
        } catch (const std::exception&) {
            return -1;
        }
    };
    require(writer && archive_write_set_format_zip(writer.get()) == ARCHIVE_OK &&
        archive_write_set_format_option(writer.get(), "zip", "compression-level", "1") == ARCHIVE_OK &&
        archive_write_set_bytes_per_block(writer.get(), 0) == ARCHIVE_OK &&
        archive_write_open(writer.get(), &payload, nullptr, write, nullptr) == ARCHIVE_OK,
        "cannot start positive_deltas_v1 channel NPZ");
    write_deltas(writer.get(), "births", clock.births);
    write_deltas(writer.get(), "residuals", clock.residuals);
    write_deltas(writer.get(), "observed", clock.observed);
    require(archive_write_close(writer.get()) == ARCHIVE_OK, "cannot finish positive_deltas_v1 channel NPZ");
    return payload;
}

ChannelClocks read_clocks(const fs::path& directory, const Json& clocks, const std::string& day) {
    require(clocks.is_array() && !clocks.empty() && clocks.size() <= 6, "expected one to six signed equity channels");
    ChannelClocks result;
    for (const auto& binding : clocks) {
        auto clock = read_channel(directory, binding, day);
        require(result.emplace(clock.number, std::move(clock)).second, "duplicate signed equity channel");
    }
    return result;
}

Integer midnight(const std::string& day) {
    using namespace std::chrono;
    require(day.size() == 10 && day[4] == '-' && day[7] == '-', "expected ISO exchange date");
    const auto part = [&](int start, int end) {
        int value = 0;
        const auto [next, error] = std::from_chars(day.data() + start, day.data() + end, value);
        require(error == std::errc{} && next == day.data() + end, "invalid ISO exchange date");
        return value;
    };
    const year_month_day date{year(part(0, 4)), month(part(5, 7)), std::chrono::day(part(8, 10))};
    require(date.ok() && int(date.year()) >= 1970 && int(date.year()) <= 2261, "invalid exchange date");
    return sys_days(date).time_since_epoch().count() * day_ns;
}

ds::Envelope encode_stock_tables(const ds::Stock& stock, std::int64_t batch_rows) {
    auto envelope = ds::opening_envelope(stock, ds::EnvelopeFormat::shpages1, {}, batch_rows);
    // A1 writes an empty legacy channel vector. Keep its three IPC tables and
    // replace that vector with the scorer's signed EQUITY_CLOCK IPC section.
    require(envelope.segments.size() == 8 && envelope.segments.back()->size() == 8 &&
        little_integer(envelope.segments.back()->ToString()) == 0, "unexpected A1 Shanghai envelope");
    envelope.segments.pop_back();
    envelope.size -= 8;
    return envelope;
}

void append_clock_slice(ds::Envelope& envelope, const std::string& code, const Window& window,
    const ChannelClock& clock, const std::string& phase, std::int64_t batch_rows, std::span<const Integer> sequences) {
    auto slice = slice_clock(code, window, clock, phase, batch_rows, sequences);
    const Integer size = slice->size();
    require(envelope.size + sizeof(size) + size <= max_envelope_bytes, "signed stock packet exceeds SHPAGES1 byte limit");
    envelope.segments.push_back(arrow::Buffer::FromString(std::string(reinterpret_cast<const char*>(&size), sizeof(size))));
    envelope.segments.push_back(std::move(slice));
    envelope.size += sizeof(size) + size;
}

ds::Envelope encode_stock(const ds::Stock& stock, const Window& window, const ChannelClock& clock,
    const std::string& phase, std::int64_t batch_rows) {
    auto pages = encode_stock_tables(stock, batch_rows);
    append_clock_slice(pages, stock.code, window, clock, phase, batch_rows, stock_sequences(stock, window, clock.number));
    return pages;
}

}  // namespace sse340::driver
