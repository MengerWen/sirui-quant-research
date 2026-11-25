#pragma once

#include "doris_stream.hpp"
#include "panel.hpp"

#include <arrow/ipc/api.h>
#include <array>
#include <span>
#include <thread>

namespace b2 {
namespace ds = sirui::doris_stream;
namespace pub = sirui::publication;
namespace fs = std::filesystem;
using Json = ds::Json;
using Columns = std::map<std::string, std::vector<std::string>, std::less<>>;
using Header = std::array<std::uint64_t, 4>;
inline constexpr std::uint64_t mib = 1ULL << 20;
inline constexpr std::uint64_t gib = 1ULL << 30;
inline constexpr std::uint64_t max_reply = 16 * mib;

inline void require(bool good, const std::string& reason) {
    if (!good) throw std::invalid_argument(reason);
}

inline void checked(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

template<class T>
T checked(arrow::Result<T> result) {
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return std::move(result).ValueUnsafe();
}

inline std::string path_text(const fs::path& path) {
    const auto u8 = path.u8string();
    return {u8.begin(), u8.end()};
}

inline fs::path utf8_path(std::string_view path) {
    return fs::u8path(path);
}

Json read_json(const fs::path& path, std::uint64_t limit = 64 * mib);
fs::path resolve(const fs::path& root, const Json& object, const char* key);
fs::path signed_file(const fs::path& root, const Json& binding);
Json signed_json(const fs::path& root, const Json& binding);
std::string digest_of(const Json& value);
Json prepare_options(const fs::path& config);
Json prepare_reference(const fs::path& config);
std::shared_ptr<arrow::RecordBatch> read_packet(std::string_view bytes);
Json decode_stock(std::string_view bytes, const std::string& day, const std::string& code,
                  const Columns& columns, bool infer_string);
Json comparable_stock(const Json& stock);
Json production_audit(const std::string& day, const ds::Codes& codes,
                      const std::map<std::string, Json>& stocks);
void write_parquet(const fs::path& path, const std::vector<std::string>& names,
                   const std::vector<Json>& rows, bool panel = false);

// Owns only the directly launched probe. The caller drains stdout on a second
// thread while submitting requests on stdin. Stderr stays in the guard log.
class Probe {
public:
    Probe(const fs::path& executable, const std::vector<std::string>& args);
    ~Probe();
    Probe(const Probe&) = delete;
    Probe& operator=(const Probe&) = delete;
    void send(const Header& header, const std::string& options, const ds::Envelope& envelope);
    bool receive(Header& header, std::string& bytes);
    void close_input();
    void stop() noexcept;
    int wait();

private:
    struct Process;
    std::unique_ptr<Process> process_;
};
}  // namespace b2
