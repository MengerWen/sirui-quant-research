#include "internal.hpp"

#include <openssl/evp.h>
#include <openssl/rand.h>
#include <zlib.h>
#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <fstream>
#include <limits>
#include <sstream>
#include <system_error>
#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace sirui::publication {
namespace {
std::string hex(const unsigned char* raw, std::size_t size) {
    constexpr char digits[] = "0123456789abcdef";
    std::string out;
    out.reserve(size * 2);
    for (std::size_t i = 0; i < size; ++i) {
        out += digits[raw[i] >> 4];
        out += digits[raw[i] & 15];
    }
    return out;
}

void sync_path(const fs::path& path, bool directory) {
#ifdef _WIN32
    if (directory) return; // MoveFileExW uses write-through for publication.
    const auto handle = CreateFileW(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ, nullptr,
                                    OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (handle == INVALID_HANDLE_VALUE) throw std::runtime_error("cannot open publication staging for flush");
    const bool ok = FlushFileBuffers(handle) != 0;
    CloseHandle(handle);
#else
    const int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC | (directory ? O_DIRECTORY : 0));
    if (fd < 0) throw std::runtime_error("cannot open publication staging for fsync");
    const bool ok = ::fsync(fd) == 0;
    ::close(fd);
#endif
    if (!ok) throw std::runtime_error("publication fsync failed");
}

void ensure_directories(const fs::path& path) {
    if (fs::is_directory(path)) return;
    ensure_directories(path.parent_path());
    if (fs::create_directory(path)) sync_path(path.parent_path(), true);
}

void install_file(const fs::path& from, const fs::path& to, WriteMode mode) {
#ifdef _WIN32
    DWORD flags = MOVEFILE_WRITE_THROUGH;
    if (mode == WriteMode::replace) flags |= MOVEFILE_REPLACE_EXISTING;
    if (!MoveFileExW(from.c_str(), to.c_str(), flags)) {
        const auto error = GetLastError();
        if (mode == WriteMode::create_only && (error == ERROR_ALREADY_EXISTS || error == ERROR_FILE_EXISTS))
            throw Conflict("publication target already exists");
        throw std::system_error(static_cast<int>(error), std::system_category(), "atomic publication failed");
    }
#else
    if (mode == WriteMode::create_only) {
        if (::link(from.c_str(), to.c_str()) != 0) {
            if (errno == EEXIST) throw Conflict("publication target already exists");
            throw std::system_error(errno, std::generic_category(), "atomic create failed");
        }
    } else {
        fs::rename(from, to);
    }
#endif
    sync_path(to.parent_path(), true);
}

std::ifstream open_source(const fs::path& path) {
    if (!fs::is_regular_file(path)) throw std::runtime_error("publication requires a regular source file");
    std::ifstream stream(path, std::ios::binary);
    if (!stream) throw std::runtime_error("cannot read publication source");
    return stream;
}

Digest read_full(ObjectStore& store, std::string_view key, const ObjectInfo& observed, const Sink& sink) {
    detail::StreamHash hash;
    std::uint64_t bytes = 0;
    store.get(key, observed, [&](std::string_view part) {
        if (part.size() > observed.bytes - bytes) throw std::runtime_error("GET exceeds HEAD byte count");
        bytes += part.size();
        hash.add(part);
        if (sink) sink(part);
    });
    if (bytes != observed.bytes) throw std::runtime_error("GET byte count differs from HEAD");
    return hash.finish();
}

ObjectInfo required_head(ObjectStore& store, std::string_view key) {
    const auto observed = store.head(key);
    if (!observed) throw std::runtime_error("published object is missing: " + std::string(key));
    return *observed;
}

Digest put_verified(ObjectStore& store, std::string_view key, std::istream& input,
                    const Digest& expected, WriteMode mode) {
    detail::validate_key(key);
    try {
        store.put(key, input, expected, mode);
    } catch (const Conflict&) {
        if (mode != WriteMode::create_only) throw;
        // Identical writes and retries after a lost response can share this key.
        return verify(store, key, expected.sha256, expected.bytes);
    }
    return verify(store, key, expected.sha256, expected.bytes);
}

class FileStore final : public ObjectStore {
public:
    explicit FileStore(const fs::path& root) : root_(fs::weakly_canonical(fs::absolute(root))) {}
    std::optional<ObjectInfo> head(std::string_view key) override {
        const auto path = locate(key);
        const auto status = fs::status(path);
        if (!fs::exists(status)) return std::nullopt;
        if (!fs::is_regular_file(status)) throw std::runtime_error("file store object is not a regular file");
        return ObjectInfo{fs::file_size(path), {}};
    }
    void get(std::string_view key, const ObjectInfo&, const Sink& sink) override {
        auto input = open_source(locate(key));
        detail::copy_stream(input, sink);
    }
    bool supports_range_reads() const override { return true; }
    void get_range(std::string_view key, const ObjectInfo& observed, std::uint64_t offset,
                   std::uint64_t bytes, const Sink& sink) override {
        detail::require(bytes > 0 && offset <= observed.bytes && bytes <= observed.bytes - offset &&
                        offset <= static_cast<std::uint64_t>(std::numeric_limits<std::streamoff>::max()),
                        "invalid file object range");
        auto input = open_source(locate(key));
        input.seekg(static_cast<std::streamoff>(offset));
        if (!input) throw std::runtime_error("cannot seek file object range");
        detail::copy_stream(input, sink, bytes);
    }
    void put(std::string_view key, std::istream& input, const Digest& expected, WriteMode mode) override {
        const auto path = locate(key);
        if (mode == WriteMode::create_only && fs::exists(path)) throw Conflict("file store object already exists");
        detail::atomic_file(path, mode, [&](std::ostream& output) {
            detail::StreamHash hash;
            detail::copy_stream(input, [&](std::string_view block) {
                output.write(block.data(), static_cast<std::streamsize>(block.size()));
                hash.add(block);
            });
            if (!(hash.finish() == expected)) throw std::runtime_error("file store source changed during publication");
        });
    }
    bool is_source(std::string_view key, const fs::path& source) const override {
        const auto target = locate(key);
        return fs::weakly_canonical(source) == target ||
               (fs::exists(target) && fs::equivalent(source, target));
    }
private:
    fs::path locate(std::string_view key) const {
        detail::validate_key(key);
        const auto relative = detail::path_from_utf8(key);
        detail::require(!relative.has_root_path(), "object key escapes file store root");
#ifdef _WIN32
        detail::require(key.find(':') == key.npos, "file store key cannot name a Windows data stream");
#endif
        auto target = root_ / relative;
        if (fs::weakly_canonical(target) != target)
            throw std::invalid_argument("file store object path traverses a symbolic link");
        return target;
    }
    fs::path root_;
};
}  // namespace

namespace detail {
StreamHash::StreamHash() : context_(EVP_MD_CTX_new(), EVP_MD_CTX_free) {
    if (!context_ || EVP_DigestInit_ex(context_.get(), EVP_sha256(), nullptr) != 1)
        throw std::runtime_error("cannot initialize SHA-256");
}
void StreamHash::add(std::string_view block) {
    if (EVP_DigestUpdate(context_.get(), block.data(), block.size()) != 1)
        throw std::runtime_error("cannot update SHA-256");
    bytes_ += block.size();
}
Digest StreamHash::finish() {
    std::array<unsigned char, 32> raw{};
    unsigned int length = 0;
    if (EVP_DigestFinal_ex(context_.get(), raw.data(), &length) != 1 || length != raw.size())
        throw std::runtime_error("cannot finalize SHA-256");
    return {hex(raw.data(), raw.size()), bytes_};
}

void require(bool condition, const char* message) {
    if (!condition) throw std::invalid_argument(message);
}
bool is_sha256(std::string_view digest) {
    return digest.size() == 64 && digest.find_first_not_of("0123456789abcdef") == std::string_view::npos;
}
void validate_key(std::string_view key) {
    require(!key.empty() && key.size() <= 1024, "invalid object key length");
    for (std::size_t start = 0; start <= key.size();) {
        const auto end = key.find('/', start);
        const auto part = key.substr(start, end - start);
        require(!part.empty() && part != "." && part != ".." && part.find('\\') == part.npos &&
                std::none_of(part.begin(), part.end(), [](unsigned char c) { return c < 32 || c == 127; }),
                "unsafe object key component");
        if (end == key.npos) break;
        start = end + 1;
    }
}
fs::path path_from_utf8(std::string_view utf8) {
    return fs::u8path(utf8.begin(), utf8.end());
}
std::string path_utf8(const fs::path& path) {
    const auto utf8 = path.generic_u8string();
    return {utf8.begin(), utf8.end()};
}
void copy_stream(std::istream& input, const Sink& sink, std::optional<std::uint64_t> exact) {
    std::array<char, 128 * 1024> block{};
    std::uint64_t count = 0;
    while (!exact || count < *exact) {
        auto next = block.size();
        if (exact) next = static_cast<std::size_t>(std::min<std::uint64_t>(next, *exact - count));
        input.read(block.data(), static_cast<std::streamsize>(next));
        auto size = static_cast<std::size_t>(input.gcount());
        if (size) sink(std::string_view(block.data(), size));
        count += size;
        if (!input) break;
    }
    if (input.bad() || (!input.eof() && input.fail()) || (exact && count != *exact))
        throw std::runtime_error("incomplete publication stream");
}
Digest hash_stream(std::istream& input, std::optional<std::uint64_t> exact, const Sink& inspect) {
    StreamHash hash;
    copy_stream(input, [&](std::string_view block) {
        hash.add(block);
        if (inspect) inspect(block);
    }, exact);
    return hash.finish();
}

Scratch::Scratch(const fs::path& parent) {
    ensure_directories(parent);
    for (int tries = 0; tries < 4; ++tries) {
        std::array<unsigned char, 12> nonce{};
        if (RAND_bytes(nonce.data(), static_cast<int>(nonce.size())) != 1)
            throw std::runtime_error("cannot create unique publication staging path");
        auto candidate = parent / (".sirui-publication-" + hex(nonce.data(), nonce.size()));
#ifndef _WIN32
        if (::mkdir(candidate.c_str(), 0700) == 0) {
#else
        if (fs::create_directory(candidate)) {
#endif
            path_ = std::move(candidate);
            return;
        }
#ifndef _WIN32
        if (errno != EEXIST)
            throw std::system_error(errno, std::generic_category(), "cannot create publication staging");
#endif
    }
    throw std::runtime_error("cannot reserve publication staging directory");
}
Scratch::~Scratch() {
    std::error_code error;
    fs::remove_all(path_, error);
}

void atomic_file(const fs::path& target, WriteMode mode, const std::function<void(std::ostream&)>& write) {
    const auto path = fs::absolute(target);
    Scratch scratch(path.parent_path());
    const auto staged = scratch.path() / "payload";
    {
        std::ofstream output(staged, std::ios::binary);
        output.exceptions(std::ios::badbit | std::ios::failbit);
        write(output);
        output.close();
    }
    sync_path(staged, false);
    install_file(staged, path, mode);
}

std::optional<ReadObject> read_control(ObjectStore& store, std::string_view key) {
    auto object = read_object(store, key, control_limit);
    if (!object || key.size() < 3 || key.substr(key.size() - 3) != ".gz") return object;
    z_stream decoder{};
    if (inflateInit2(&decoder, 16 + MAX_WBITS) != Z_OK) throw std::runtime_error("cannot initialize gzip reader");
    struct EndInflate {
        z_stream& decoder;
        ~EndInflate() { inflateEnd(&decoder); }
    } cleanup{decoder};
    decoder.next_in = reinterpret_cast<Bytef*>(object->bytes.data());
    decoder.avail_in = static_cast<uInt>(object->bytes.size());
    std::string plain;
    std::array<unsigned char, 32 * 1024> block{};
    while (true) {
        decoder.next_out = block.data();
        decoder.avail_out = static_cast<uInt>(block.size());
        const auto result = inflate(&decoder, Z_NO_FLUSH);
        plain.append(reinterpret_cast<const char*>(block.data()), block.size() - decoder.avail_out);
        if (plain.size() > control_limit) throw std::runtime_error("decoded gzip control record exceeds its byte limit");
        if (result == Z_STREAM_END && decoder.avail_in == 0) break;
        if (result == Z_STREAM_END) {
            if (inflateReset(&decoder) != Z_OK) throw std::runtime_error("invalid gzip control record");
        } else if (result != Z_OK) {
            throw std::runtime_error("invalid gzip control record");
        }
    }
    object->bytes = std::move(plain);
    return object;
}

namespace {
std::string python_float(double value) {
    require(std::isfinite(value), "non-finite floats cannot be written to a receipt");
    std::array<char, 64> buffer{};
    const auto converted = std::to_chars(buffer.data(), buffer.data() + buffer.size(), value, std::chars_format::scientific);
    if (converted.ec != std::errc{}) throw std::runtime_error("cannot serialize receipt number");
    const std::string text(buffer.data(), converted.ptr);
    const auto e = text.find('e');
    const int exponent = std::stoi(text.substr(e + 1));
    if (exponent < -4 || exponent >= 16) return text;
    const bool negative = value < 0 || std::signbit(value);
    auto mantissa = text.substr(negative ? 1 : 0, e - (negative ? 1 : 0));
    const auto dot = mantissa.find('.');
    if (dot != mantissa.npos) mantissa.erase(dot, 1);
    std::string fixed = negative ? "-" : "";
    if (exponent < 0) return fixed + "0." + std::string(static_cast<std::size_t>(-exponent - 1), '0') + mantissa;
    const auto integral = static_cast<std::size_t>(exponent + 1);
    if (mantissa.size() <= integral)
        return fixed + mantissa + std::string(integral - mantissa.size(), '0') + ".0";
    return fixed + mantissa.substr(0, integral) + "." + mantissa.substr(integral);
}
template<class J>
void encode(std::string& out, const J& value, bool pretty, std::size_t depth = 0) {
    if (value.is_object() || value.is_array()) {
        const bool object = value.is_object();
        out += object ? '{' : '[';
        bool first = true;
        for (auto item = value.begin(); item != value.end(); ++item) {
            if (!first) out += ',';
            first = false;
            if (pretty) {
                out += '\n';
                out.append((depth + 1) * 2, ' ');
            }
            if (object) {
                out += J(item.key()).dump();
                out += pretty ? ": " : ":";
            }
            encode(out, item.value(), pretty, depth + 1);
        }
        if (pretty && !first) {
            out += '\n';
            out.append(depth * 2, ' ');
        }
        out += object ? '}' : ']';
    } else if (value.is_number_float()) {
        out += python_float(value.template get<double>());
    } else {
        require(!value.is_discarded() && !value.is_binary(), "unsupported receipt JSON value");
        out += value.dump();
    }
}
}  // namespace
std::string canonical_json(const Json& document) {
    std::string result;
    encode(result, document, false);
    return result;
}
std::string pretty_json(const nlohmann::ordered_json& document) {
    std::string result;
    encode(result, document, true);
    return result;
}
}  // namespace detail

bool operator==(const Digest& a, const Digest& b) {
    return a.bytes == b.bytes && a.sha256 == b.sha256;
}
std::unique_ptr<ObjectStore> file_store(const fs::path& root) {
    return std::make_unique<FileStore>(root);
}
Digest hash_bytes(std::string_view bytes) {
    detail::StreamHash hash;
    hash.add(bytes);
    return hash.finish();
}
Digest hash_file(const fs::path& file) {
    auto input = open_source(file);
    return detail::hash_stream(input);
}
Digest verify(ObjectStore& store, std::string_view key, std::string_view sha256,
              std::optional<std::uint64_t> bytes) {
    detail::validate_key(key);
    detail::require(detail::is_sha256(sha256), "invalid expected SHA-256");
    const auto observed = required_head(store, key);
    if (bytes && observed.bytes != *bytes) throw std::runtime_error("HEAD byte count differs: " + std::string(key));
    auto result = read_full(store, key, observed, {});
    if (result.sha256 != sha256) throw std::runtime_error("GET SHA-256 differs: " + std::string(key));
    return result;
}
Digest publish_file(ObjectStore& store, std::string_view key, const fs::path& source,
                    WriteMode mode, std::optional<Digest> expected) {
    detail::require(!store.is_source(key, source), "publication source and target must differ");
    auto input = open_source(source);
    const auto actual = detail::hash_stream(input);
    if (expected && !(actual == *expected)) throw std::runtime_error("publication source SHA-256 or byte count differs");
    input.clear();
    input.seekg(0);
    if (!input) throw std::runtime_error("cannot rewind publication source");
    return put_verified(store, key, input, actual, mode);
}
Digest publish_bytes(ObjectStore& store, std::string_view key, std::string_view bytes, WriteMode mode) {
    std::istringstream content{std::string(bytes)};
    return put_verified(store, key, content, hash_bytes(bytes), mode);
}
Digest stage_verified(ObjectStore& store, std::string_view key, const fs::path& target, std::string_view sha256,
                      std::optional<std::uint64_t> bytes, std::uint64_t maximum_bytes) {
    detail::validate_key(key);
    detail::require(detail::is_sha256(sha256) && maximum_bytes > 0, "invalid staging SHA-256 or bound");
    const auto observed = required_head(store, key);
    if (observed.bytes > maximum_bytes || (bytes && observed.bytes != *bytes))
        throw std::runtime_error("HEAD byte count outside staging contract: " + std::string(key));
    Digest result;
    detail::atomic_file(target, WriteMode::create_only, [&](std::ostream& output) {
        result = read_full(store, key, observed, [&](std::string_view part) {
            output.write(part.data(), static_cast<std::streamsize>(part.size()));
        });
        if (result.sha256 != sha256) throw std::runtime_error("GET SHA-256 differs: " + std::string(key));
    });
    return result;
}
std::optional<ReadObject> read_object(ObjectStore& store, std::string_view key, std::uint64_t maximum_bytes) {
    detail::validate_key(key);
    const auto observed = store.head(key);
    if (!observed) return std::nullopt;
    if (observed->bytes > maximum_bytes) throw std::runtime_error("object exceeds read byte limit");
    ReadObject result;
    result.bytes.reserve(static_cast<std::size_t>(observed->bytes));
    result.digest = read_full(store, key, *observed, [&](std::string_view part) { result.bytes.append(part); });
    return result;
}
void durable_bytes(const fs::path& target, std::string_view content) {
    detail::atomic_file(target, WriteMode::replace, [&](std::ostream& output) {
        output.write(content.data(), static_cast<std::streamsize>(content.size()));
    });
    auto input = open_source(target);
    std::string actual;
    detail::copy_stream(input, [&](std::string_view part) {
        if (part.size() > content.size() - actual.size()) throw std::runtime_error("durable byte readback differs");
        actual.append(part);
    });
    if (actual != content) throw std::runtime_error("durable byte readback differs");
}
}  // namespace sirui::publication
