#pragma once

#include <cstdint>
#include <filesystem>
#include <functional>
#include <istream>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>

namespace sirui::publication {

namespace fs = std::filesystem;

struct Digest {
    std::string sha256;
    std::uint64_t bytes;
};
bool operator==(const Digest& a, const Digest& b);

struct ObjectInfo {
    std::uint64_t bytes;
    std::string etag;
};

enum class WriteMode { replace, create_only };
class Conflict : public std::runtime_error {
    using std::runtime_error::runtime_error;
};

using Sink = std::function<void(std::string_view)>;

// Each independent read starts with HEAD. The transport pins its GET to that
// representation where the backend supplies an ETag.
class ObjectStore {
public:
    virtual ~ObjectStore() = default;
    virtual std::optional<ObjectInfo> head(std::string_view key) = 0;
    virtual void get(std::string_view key, const ObjectInfo& observed, const Sink& sink) = 0;
    virtual void put(std::string_view key, std::istream& content, const Digest& expected, WriteMode mode) = 0;
    virtual bool is_source(std::string_view, const fs::path&) const { return false; }
    virtual bool supports_range_reads() const { return false; }
    virtual void get_range(std::string_view, const ObjectInfo&, std::uint64_t, std::uint64_t, const Sink&) {
        throw std::logic_error("object store does not support range reads");
    }
};

struct S3Options {
    std::string endpoint;
    std::string bucket;
    std::string region = "us-east-1";
    std::string access_key;
    std::string secret_key;
    std::string session_token;
    fs::path ca_bundle;
    std::uint64_t single_put_max_bytes = 512ull * 1024 * 1024;
    std::uint64_t part_bytes = 16ull * 1024 * 1024;
    long connect_timeout_seconds = 15;
    long stall_timeout_seconds = 60;
};

std::unique_ptr<ObjectStore> s3_store(S3Options options);
std::unique_ptr<ObjectStore> file_store(const fs::path& durable_root);

Digest hash_bytes(std::string_view bytes);
Digest hash_file(const fs::path& file);
Digest verify(ObjectStore& store, std::string_view key, std::string_view sha256,
              std::optional<std::uint64_t> bytes = std::nullopt);
Digest publish_file(ObjectStore& store, std::string_view key, const fs::path& closed_source,
                    WriteMode mode = WriteMode::create_only,
                    std::optional<Digest> expected = std::nullopt);
Digest publish_bytes(ObjectStore& store, std::string_view key, std::string_view bytes,
                     WriteMode mode = WriteMode::create_only);
Digest stage_verified(ObjectStore& store, std::string_view key, const fs::path& new_target,
                      std::string_view sha256, std::optional<std::uint64_t> bytes,
                      std::uint64_t maximum_bytes);
struct ReadObject {
    std::string bytes;
    Digest digest;
};
std::optional<ReadObject> read_object(ObjectStore& store, std::string_view key,
                                      std::uint64_t maximum_bytes);
void durable_bytes(const fs::path& target, std::string_view content);

}  // namespace sirui::publication
