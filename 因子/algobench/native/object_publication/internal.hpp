#pragma once

#include "publication.hpp"
#include <json.hpp>
#include <openssl/evp.h>
#include <vector>

namespace sirui::publication::detail {
using Json = nlohmann::json;
constexpr std::uint64_t control_limit = 16ull * 1024 * 1024;
void require(bool condition, const char* message);
bool is_sha256(std::string_view digest);
void validate_key(std::string_view key);
fs::path path_from_utf8(std::string_view utf8);
std::string path_utf8(const fs::path& path);
class StreamHash {
public:
    StreamHash();
    void add(std::string_view block);
    Digest finish();
private:
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> context_;
    std::uint64_t bytes_ = 0;
};

Digest hash_stream(std::istream& input, std::optional<std::uint64_t> exact = std::nullopt,
                   const Sink& inspect = {});
void copy_stream(std::istream& input, const Sink& sink, std::optional<std::uint64_t> exact = std::nullopt);
std::optional<ReadObject> read_control(ObjectStore& store, std::string_view key);
std::string canonical_json(const Json& document);
std::string pretty_json(const nlohmann::ordered_json& document);
Digest validate_source_panel(const fs::path& path, std::string_view day, std::uint64_t rows,
                             const std::vector<std::string>& columns, std::string_view stock_key,
                             std::uint64_t byte_limit);

class Scratch {
public:
    explicit Scratch(const fs::path& parent);
    Scratch(const Scratch&) = delete;
    Scratch& operator=(const Scratch&) = delete;
    ~Scratch();
    const fs::path& path() const { return path_; }
private:
    fs::path path_;
};

void atomic_file(const fs::path& target, WriteMode mode,
                 const std::function<void(std::ostream&)>& write);
int run_program(const fs::path& binary, const fs::path& input, const fs::path& output,
                const std::vector<std::string>& arguments = {});
}  // namespace sirui::publication::detail
