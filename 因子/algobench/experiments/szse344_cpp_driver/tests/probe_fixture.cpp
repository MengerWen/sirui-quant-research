#include "driver.hpp"
#include "page_core.hpp"
#include "page_stock_stream.hpp"

#include <arrow/io/api.h>
#include <cstdlib>
#include <cstring>
#include <fstream>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

namespace {
thread_local std::string failure;

void check_request(std::string_view input, const char* mode, int count, const char* const* args, std::string& code) {
    using namespace b2;
    require(std::string_view(mode) == "opening-four-sources", "fixture received wrong mode");
    require(input.size() >= 22 && count == 47, "fixture received incorrect envelope or option count");
    const auto format = input.substr(0, 8);
    require(format == "SZPAGES1" || format == "SZPAGES2" || format == "SZPAGES3", "invalid fixture envelope magic");
    code = input.substr(8, 6);
    input.remove_prefix(14);
    const auto take_number = [&] {
        std::uint64_t word = 0;
        require(input.size() >= sizeof(word), "truncated fixture envelope number");
        std::memcpy(&word, input.data(), sizeof(word));
        input.remove_prefix(sizeof(word));
        return word;
    };
    require(take_number() == 1704153600000000000ULL, "fixture received wrong date");
    const auto dir = fs::path(std::getenv("B2_FIXTURE_PACKET_ROOT"));
    const auto options = read_json(dir / "options.json");
    require(options.at("stocks").contains(code), "fixture received an unknown stock");
    const auto expected = options.at("stocks").at(code).get<std::vector<std::string>>();
    for (int i = 0; i < count; ++i) require(args[i] == expected[i], "fixture option drift");
    const std::map<std::string, std::array<std::int64_t, 3>> expected_rows{
        {"000001", {7, 1, 4}}, {"000003", {4, 0, 2}}, {"300001", {0, 0, 0}}};
    const std::array expected_columns{9, 9, 7};
    for (std::size_t i = 0; i < 3; ++i) {
        const auto size = take_number();
        require(size > 0 && size <= input.size(), "fixture received truncated IPC table");
        const auto stream = std::make_shared<arrow::io::BufferReader>(arrow::Buffer::Wrap(input.data(), size));
        const auto reader = checked(arrow::ipc::RecordBatchStreamReader::Open(stream));
        const auto table = checked(reader->ToTable());
        require(table->num_rows() == expected_rows.at(code)[i] &&
            table->num_columns() == expected_columns[i] - (format == "SZPAGES3" ? (i ? 2 : 1) : 0),
            "fixture received a changed table extent");
        checked(table->ValidateFull());
        input.remove_prefix(size);
    }
    if (format == "SZPAGES2") {
        require(code == "000001" && take_number() == 1, "fixture lost the signed channel block");
        for (const auto word : std::array<std::uint64_t, 5>{201, 1, 1704187799000000000ULL, 0, 0})
            require(take_number() == word, "fixture channel row drift");
    }
    require(input.empty(), "fixture received trailing envelope bytes");
}
}  // namespace

// Link the original Track S stream scheduler and framing. This substitutes
// only its Linux scoring entry on platforms where that core is unavailable.
int szse344_page_run_with_slots(const void* input, std::int64_t length, const char* mode, int count,
    const char* const* args, const void** output, std::int64_t* output_bytes, void** lease,
    std::counting_semaphore<16>*, bool) noexcept {
    try {
        std::string code;
        b2::require(std::getenv("B2_FIXTURE_PACKET_ROOT") != nullptr, "fixture root is missing");
        check_request({static_cast<const char*>(input), static_cast<std::size_t>(length)}, mode, count, args, code);
        const auto path = b2::fs::path(std::getenv("B2_FIXTURE_PACKET_ROOT")) / (code + ".arrow");
        b2::require(b2::fs::is_regular_file(path) && b2::fs::file_size(path) <= b2::max_reply, "fixture packet missing");
        std::ifstream file(path, std::ios::binary);
        auto result = std::make_unique<std::string>(std::istreambuf_iterator<char>(file), std::istreambuf_iterator<char>());
        *output = result->data();
        *output_bytes = static_cast<std::int64_t>(result->size());
        *lease = result.release();
        return 0;
    } catch (const std::exception& error) {
        failure = error.what();
        return 1;
    }
}

const char* szse344_page_last_error() noexcept { return failure.c_str(); }
void szse344_page_release(void* owner) noexcept { delete static_cast<std::string*>(owner); }

int main(int argc, char** argv) {
#ifdef _WIN32
    if (_setmode(_fileno(stdin), _O_BINARY) == -1 || _setmode(_fileno(stdout), _O_BINARY) == -1) return 2;
#endif
    return run_opening_stock_stream(argc, argv);
}
