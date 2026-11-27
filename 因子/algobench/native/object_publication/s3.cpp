#include "internal.hpp"

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <curl/curl.h>
#include <libxml/parser.h>
#include <openssl/hmac.h>
#include <algorithm>
#include <array>
#include <charconv>
#include <ctime>
#include <exception>
#include <map>
#include <mutex>
#include <sstream>

namespace sirui::publication {
namespace {
constexpr std::uint64_t mib = 1024 * 1024;
constexpr std::uint64_t gib = 1024 * mib;
constexpr auto empty_hash = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";

std::string encode_uri(std::string_view raw, bool preserve_slashes = false) {
    constexpr char hex[] = "0123456789ABCDEF";
    std::string result;
    for (unsigned char ch : raw) {
        if ((ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9') ||
            ch == '-' || ch == '_' || ch == '.' || ch == '~' || (preserve_slashes && ch == '/')) {
            result += static_cast<char>(ch);
        } else {
            result += '%';
            result += hex[ch >> 4];
            result += hex[ch & 15];
        }
    }
    return result;
}

std::string trim(std::string_view value) {
    const auto begin = value.find_first_not_of(" \t\r\n");
    if (begin == value.npos) return {};
    return std::string(value.substr(begin, value.find_last_not_of(" \t\r\n") - begin + 1));
}

std::string utc_amz_date() {
    const std::time_t now = std::time(nullptr);
    std::tm utc{};
#ifdef _WIN32
    if (gmtime_s(&utc, &now) != 0) throw std::runtime_error("cannot format UTC timestamp for S3 SigV4");
#else
    if (!gmtime_r(&now, &utc)) throw std::runtime_error("cannot format UTC timestamp for S3 SigV4");
#endif
    char buf[32]{};
    if (std::strftime(buf, sizeof(buf), "%Y%m%dT%H%M%SZ", &utc) != 16)
        throw std::runtime_error("cannot format UTC timestamp for S3 SigV4");
    return std::string(buf, 16);
}

std::string hmac_sha256(std::string_view key, std::string_view data) {
    std::array<unsigned char, EVP_MAX_MD_SIZE> digest{};
    unsigned int size = 0;
    if (!HMAC(EVP_sha256(), key.data(), static_cast<int>(key.size()),
              reinterpret_cast<const unsigned char*>(data.data()), data.size(), digest.data(), &size))
        throw std::runtime_error("S3 SigV4 HMAC-SHA256 failed");
    return {reinterpret_cast<const char*>(digest.data()), size};
}

std::string hex_lower(std::string_view bytes) {
    constexpr char digits[] = "0123456789abcdef";
    std::string out;
    out.reserve(bytes.size() * 2);
    for (unsigned char byte : bytes) {
        out += digits[byte >> 4];
        out += digits[byte & 15];
    }
    return out;
}

std::string canonical_query_string(std::string_view query) {
    if (query.empty()) return {};
    std::vector<std::pair<std::string, std::string>> pairs;
    std::size_t pos = 0;
    while (pos <= query.size()) {
        const auto amp = query.find('&', pos);
        const auto part = amp == query.npos ? query.substr(pos) : query.substr(pos, amp - pos);
        if (!part.empty()) {
            const auto eq = part.find('=');
            if (eq == part.npos) pairs.emplace_back(std::string(part), "");
            else pairs.emplace_back(std::string(part.substr(0, eq)), std::string(part.substr(eq + 1)));
        }
        if (amp == query.npos) break;
        pos = amp + 1;
    }
    std::sort(pairs.begin(), pairs.end());
    std::string result;
    for (std::size_t i = 0; i < pairs.size(); ++i) {
        if (i > 0) result += '&';
        result += pairs[i].first;
        result += '=';
        result += pairs[i].second;
    }
    return result;
}

bool safe_header(std::string_view value) {
    return !value.empty() && std::none_of(value.begin(), value.end(), [](unsigned char ch) {
        return ch < 32 || ch == 127;
    });
}

class CurlRuntime {
public:
    CurlRuntime() {
        if (curl_global_init(CURL_GLOBAL_DEFAULT) != CURLE_OK) throw std::runtime_error("libcurl initialization failed");
    }
    ~CurlRuntime() { curl_global_cleanup(); }
};

class Headers {
public:
    ~Headers() { curl_slist_free_all(head); }
    void add(const std::string& value) {
        auto* next = curl_slist_append(head, value.c_str());
        if (!next) throw std::bad_alloc();
        head = next;
    }
    curl_slist* head = nullptr;
};

class EasyHandles {
public:
    using Handle = std::unique_ptr<CURL, decltype(&curl_easy_cleanup)>;
    static constexpr std::size_t cached_connections = 4;

    class Lease {
    public:
        explicit Lease(EasyHandles& owner) : owner_(owner), handle_(owner.checkout()) {}
        ~Lease() { owner_.cache(std::move(handle_)); }
        CURL* get() const { return handle_.get(); }
    private:
        EasyHandles& owner_;
        Handle handle_;
    };
private:
    Handle checkout() {
        std::lock_guard<std::mutex> lock(mutex_);
        for (auto& slot : ready_) {
            if (!slot) continue;
            auto handle = std::move(*slot);
            slot.reset();
            return handle;
        }
        Handle fresh(curl_easy_init(), curl_easy_cleanup);
        if (!fresh) throw std::runtime_error("cannot allocate libcurl handle");
        return fresh;
    }
    void cache(Handle handle) {
        curl_easy_reset(handle.get());
        std::lock_guard<std::mutex> lock(mutex_);
        for (auto& slot : ready_) {
            if (slot) continue;
            slot.emplace(std::move(handle));
            return;
        }
    }
    std::mutex mutex_;
    std::array<std::optional<Handle>, cached_connections> ready_{};
};

struct Response {
    long status = 0;
    std::map<std::string, std::string> headers;
    std::string body;

    std::string_view header(const char* name) const {
        const auto found = headers.find(name);
        return found == headers.end() ? std::string_view{} : found->second;
    }
};

struct Exchange {
    Response response;
    const Sink& sink;
    std::istream* upload;
    std::uint64_t remaining;
    std::exception_ptr error;
};

size_t receive_header(char* data, size_t size, size_t count, void* opaque) noexcept {
    auto& request = *static_cast<Exchange*>(opaque);
    try {
        const std::string_view line(data, size * count);
        if (line.rfind("HTTP/", 0) == 0) {
            request.response.headers.clear();
            const auto separator = line.find(' ');
            if (separator == line.npos || separator + 4 > line.size()) throw std::runtime_error("malformed HTTP status");
            const auto start = line.data() + separator + 1;
            const auto parsed = std::from_chars(start, start + 3, request.response.status);
            if (parsed.ptr != start + 3 || parsed.ec != std::errc{}) throw std::runtime_error("malformed HTTP status");
        } else if (const auto colon = line.find(':'); colon != line.npos) {
            std::string field(line.substr(0, colon));
            for (char& ch : field) if (ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch + 'a' - 'A');
            const auto value = trim(line.substr(colon + 1));
            if (field == "content-length" || field == "content-range" || field == "etag") {
                const auto [item, inserted] = request.response.headers.emplace(field, value);
                if (!inserted && item->second != value) throw std::runtime_error("conflicting S3 response headers");
            }
        }
        return line.size();
    } catch (...) {
        request.error = std::current_exception();
        return 0;
    }
}

size_t receive_body(char* data, size_t size, size_t count, void* opaque) noexcept {
    auto& request = *static_cast<Exchange*>(opaque);
    try {
        const auto length = size * count;
        if (request.sink && (request.response.status == 200 || request.response.status == 206)) {
            request.sink(std::string_view(data, length));
        } else {
            if (length > 2 * mib - request.response.body.size())
                throw std::runtime_error("S3 control response exceeds its byte limit");
            request.response.body.append(data, length);
        }
        return length;
    } catch (...) {
        request.error = std::current_exception();
        return 0;
    }
}

size_t send_body(char* data, size_t size, size_t count, void* opaque) noexcept {
    auto& request = *static_cast<Exchange*>(opaque);
    try {
        const auto length = static_cast<size_t>(std::min<std::uint64_t>(request.remaining, size * count));
        if (!length) return 0;
        request.upload->read(data, static_cast<std::streamsize>(length));
        if (static_cast<size_t>(request.upload->gcount()) != length)
            throw std::runtime_error("S3 upload source ended prematurely");
        request.remaining -= length;
        return length;
    } catch (...) {
        request.error = std::current_exception();
        return CURL_READFUNC_ABORT;
    }
}

std::uint64_t response_size(const Response& response) {
    const auto header = response.header("content-length");
    if (header.empty()) throw std::runtime_error("S3 HEAD lacks Content-Length");
    std::uint64_t size = 0;
    const auto end = header.data() + header.size();
    const auto parsed = std::from_chars(header.data(), end, size);
    if (parsed.ptr != end || parsed.ec != std::errc{})
        throw std::runtime_error("S3 HEAD Content-Length is invalid");
    return size;
}

using XmlDoc = std::unique_ptr<xmlDoc, decltype(&xmlFreeDoc)>;
XmlDoc parse_xml(const std::string& xml, const char* expected_root) {
    XmlDoc result(xmlReadMemory(xml.data(), static_cast<int>(xml.size()), "s3-response.xml", nullptr,
                               XML_PARSE_NONET | XML_PARSE_NOERROR | XML_PARSE_NOWARNING), xmlFreeDoc);
    if (!result || result->intSubset || result->extSubset) throw std::runtime_error("invalid S3 multipart response XML");
    auto* root = xmlDocGetRootElement(result.get());
    if (!root || !xmlStrEqual(root->name, BAD_CAST expected_root))
        throw std::runtime_error("S3 multipart response did not confirm success");
    return result;
}
std::string upload_id(const std::string& xml) {
    const auto document = parse_xml(xml, "InitiateMultipartUploadResult");
    for (auto* child = xmlDocGetRootElement(document.get())->children; child; child = child->next) {
        if (child->type != XML_ELEMENT_NODE || !xmlStrEqual(child->name, BAD_CAST "UploadId")) continue;
        std::unique_ptr<xmlChar, decltype(xmlFree)> value(xmlNodeGetContent(child), xmlFree);
        if (value && *value) return reinterpret_cast<const char*>(value.get());
    }
    throw std::runtime_error("S3 multipart response lacks UploadId");
}

// S3 returns quoted ETags. Escape them before placing them in completion XML.
std::string escape_xml(std::string_view value) {
    std::string result;
    for (char ch : value) {
        switch (ch) {
        case '&': result += "&amp;"; break;
        case '<': result += "&lt;"; break;
        case '>': result += "&gt;"; break;
        default: result += ch; break;
        }
    }
    return result;
}

void want(const Response& response, long status, const char* operation, bool conditional = false) {
    if (response.status == status) return;
    if (conditional && (response.status == 412 || response.status == 409))
        throw Conflict(std::string("S3 ") + operation + " conditional write conflict");
    throw std::runtime_error(std::string("S3 ") + operation + " failed (HTTP " +
                             std::to_string(response.status) + ")");
}

class S3Store final : public ObjectStore {
public:
    explicit S3Store(S3Options options) : options_(std::move(options)) {
        static CurlRuntime runtime;
        const auto end = options_.endpoint.find("://");
        detail::require(end != std::string::npos && (options_.endpoint.substr(0, end) == "http" ||
                        options_.endpoint.substr(0, end) == "https"), "S3 endpoint requires HTTP(S)");
        while (!options_.endpoint.empty() && options_.endpoint.back() == '/') options_.endpoint.pop_back();
        const auto host = std::string_view(options_.endpoint).substr(end + 3);
        detail::require(safe_header(host) && host.find_first_of("/ \\@?#%") == host.npos,
                        "S3 endpoint requires a host and optional port");
        detail::require(!options_.bucket.empty() && options_.bucket.find_first_not_of(
                            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._") == std::string::npos,
                        "invalid S3 bucket");
        detail::require(!options_.region.empty() && options_.region.find_first_not_of(
                            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-") == std::string::npos &&
                        safe_header(options_.access_key) && safe_header(options_.secret_key) &&
                        (options_.session_token.empty() || safe_header(options_.session_token)),
                        "invalid S3 SigV4 configuration");
        detail::require(options_.single_put_max_bytes <= 5 * gib && options_.part_bytes >= 5 * mib &&
                        options_.part_bytes <= 5 * gib && options_.connect_timeout_seconds > 0 &&
                        options_.stall_timeout_seconds > 0, "S3 transfer limits are outside the supported range");
    }
    std::optional<ObjectInfo> head(std::string_view key) override {
        auto response = request("HEAD", key);
        if (response.status == 404) return std::nullopt;
        want(response, 200, "HEAD");
        detail::require(safe_header(response.header("etag")), "S3 HEAD lacks a usable ETag");
        return ObjectInfo{response_size(response), std::string(response.header("etag"))};
    }
    void get(std::string_view key, const ObjectInfo& observed, const Sink& sink) override {
        const auto response = request("GET", key, {}, nullptr, {empty_hash, 0},
                                      {"If-Match: " + observed.etag}, sink);
        want(response, 200, "GET");
        if (response.header("etag") != observed.etag)
            throw std::runtime_error("S3 GET ETag differs from HEAD");
    }
    bool supports_range_reads() const override { return true; }
    void get_range(std::string_view key, const ObjectInfo& observed, std::uint64_t offset,
                   std::uint64_t bytes, const Sink& sink) override {
        detail::require(bytes > 0 && offset <= observed.bytes && bytes <= observed.bytes - offset,
                        "invalid S3 object range");
        const auto interval = std::to_string(offset) + "-" + std::to_string(offset + bytes - 1);
        const auto response = request("GET", key, {}, nullptr, {empty_hash, 0},
                                      {"If-Match: " + observed.etag, "Range: bytes=" + interval}, sink);
        want(response, 206, "range GET");
        if (response.header("etag") != observed.etag || response_size(response) != bytes ||
            response.header("content-range") != "bytes " + interval + "/" + std::to_string(observed.bytes))
            throw std::runtime_error("S3 range GET identity or span differs from request");
    }
    void put(std::string_view key, std::istream& input, const Digest& digest, WriteMode mode) override {
        const bool conditional = mode == WriteMode::create_only;
        const auto headers = conditional ? std::vector<std::string>{"If-None-Match: *"} : std::vector<std::string>{};
        if (digest.bytes == 0 || digest.bytes <= options_.single_put_max_bytes) {
            want(request("PUT", key, {}, &input, digest, headers), 200, "PUT", conditional);
            return;
        }
        if ((digest.bytes - 1) / options_.part_bytes >= 10000 || digest.bytes > 5 * 1024 * gib)
            throw std::invalid_argument("S3 object exceeds multipart size or part count limit");
        if (conditional && head(key)) throw Conflict("S3 multipart target already exists");
        multipart(key, input, digest, headers, conditional);
    }
private:
    void multipart(std::string_view key, std::istream& input, const Digest& expected,
                   std::vector<std::string> headers, bool conditional) {
        auto begun = request("POST", key, "uploads=");
        want(begun, 200, "initiate multipart");
        const auto token = "uploadId=" + encode_uri(upload_id(begun.body));
        try {
            detail::StreamHash content;
            auto size = expected.bytes;
            std::string completed = "<CompleteMultipartUpload>";
            for (unsigned int number = 1; size > 0; ++number) {
                const auto bytes = std::min(size, options_.part_bytes);
                const auto start = input.tellg();
                auto part = detail::hash_stream(input, bytes, [&](std::string_view block) { content.add(block); });
                input.clear();
                input.seekg(start);
                if (!input) throw std::runtime_error("cannot rewind multipart source");
                auto response = request("PUT", key, "partNumber=" + std::to_string(number) + "&" + token, &input, part);
                want(response, 200, "upload part");
                const auto etag = response.header("etag");
                if (!safe_header(etag)) throw std::runtime_error("S3 upload part lacks ETag");
                completed += "<Part><PartNumber>" + std::to_string(number) + "</PartNumber><ETag>" +
                             escape_xml(etag) + "</ETag></Part>";
                size -= bytes;
            }
            if (!(content.finish() == expected) || input.peek() != std::char_traits<char>::eof())
                throw std::runtime_error("multipart source changed before completion");
            completed += "</CompleteMultipartUpload>";
            std::istringstream payload(completed);
            headers.emplace_back("Content-Type: application/xml");
            const auto response = request("POST", key, token, &payload, hash_bytes(completed), headers);
            want(response, 200, "complete multipart", conditional);
            parse_xml(response.body, "CompleteMultipartUploadResult");
        } catch (...) {
            try { static_cast<void>(request("DELETE", key, token)); } catch (...) {}
            throw;
        }
    }

    Response request(const char* method, std::string_view key, std::string_view query = {},
                     std::istream* input = nullptr, const Digest& digest = {empty_hash, 0},
                     const std::vector<std::string>& extra_headers = {}, const Sink& sink = {}) {
        detail::validate_key(key);
        const auto canonical_uri = "/" + options_.bucket + "/" + encode_uri(key, true);
        const auto canonical_query = canonical_query_string(query);
        const auto url = options_.endpoint + canonical_uri +
                         (canonical_query.empty() ? "" : "?" + canonical_query);
        const auto host_sep = options_.endpoint.find("://");
        const auto host = options_.endpoint.substr(host_sep + 3);
        const auto stamp = utc_amz_date();
        const auto date = stamp.substr(0, 8);
        const auto scope = date + "/" + options_.region + "/s3/aws4_request";

        std::map<std::string, std::string> signed_headers;
        signed_headers.emplace("host", host);
        signed_headers.emplace("x-amz-content-sha256", digest.sha256);
        signed_headers.emplace("x-amz-date", stamp);
        if (!options_.session_token.empty()) signed_headers.emplace("x-amz-security-token", options_.session_token);

        Headers headers;
        for (const auto& line : extra_headers) {
            headers.add(line);
            const auto colon = line.find(':');
            if (colon != std::string::npos) {
                std::string name = trim(std::string_view(line).substr(0, colon));
                for (char& ch : name) if (ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch + 'a' - 'A');
                const auto value = trim(std::string_view(line).substr(colon + 1));
                if (!name.empty() && !value.empty()) signed_headers[name] = value;
            }
        }
        headers.add("Host: " + host);
        headers.add("x-amz-date: " + stamp);
        headers.add("x-amz-content-sha256: " + digest.sha256);
        if (!options_.session_token.empty()) headers.add("x-amz-security-token: " + options_.session_token);

        std::string canonical_headers_str, signed_names;
        for (const auto& [name, value] : signed_headers) {
            canonical_headers_str += name + ":" + value + "\n";
            if (!signed_names.empty()) signed_names += ';';
            signed_names += name;
        }
        const auto canonical_req = std::string(method) + "\n" + canonical_uri + "\n" + canonical_query + "\n" +
                                   canonical_headers_str + "\n" + signed_names + "\n" + digest.sha256;
        const auto string_to_sign = "AWS4-HMAC-SHA256\n" + stamp + "\n" + scope + "\n" +
                                    hash_bytes(canonical_req).sha256;
        const auto k_date = hmac_sha256("AWS4" + options_.secret_key, date);
        const auto k_region = hmac_sha256(k_date, options_.region);
        const auto k_service = hmac_sha256(k_region, "s3");
        const auto k_signing = hmac_sha256(k_service, "aws4_request");
        const auto signature = hex_lower(hmac_sha256(k_signing, string_to_sign));
        headers.add("Authorization: AWS4-HMAC-SHA256 Credential=" + options_.access_key + "/" + scope +
                    ", SignedHeaders=" + signed_names + ", Signature=" + signature);

        const EasyHandles::Lease handle(handles_);
        const auto set = [&](CURLoption option, auto value) {
            if (curl_easy_setopt(handle.get(), option, value) != CURLE_OK)
                throw std::runtime_error("cannot set S3 transport option");
        };

        Exchange exchange{{}, sink, input, digest.bytes, {}};
        char curl_error[CURL_ERROR_SIZE]{};
        set(CURLOPT_URL, url.c_str());
        set(CURLOPT_ERRORBUFFER, curl_error);
        set(CURLOPT_PATH_AS_IS, 1L);
        set(CURLOPT_NOSIGNAL, 1L);
        set(CURLOPT_FOLLOWLOCATION, 0L);
        set(CURLOPT_CONNECTTIMEOUT, options_.connect_timeout_seconds);
        set(CURLOPT_LOW_SPEED_LIMIT, 1L);
        set(CURLOPT_LOW_SPEED_TIME, options_.stall_timeout_seconds);
        set(CURLOPT_HTTP_VERSION, static_cast<long>(CURL_HTTP_VERSION_1_1));
        if (!options_.ca_bundle.empty()) set(CURLOPT_CAINFO, detail::path_utf8(options_.ca_bundle).c_str());
        if (std::string_view(method) == "HEAD") {
            set(CURLOPT_NOBODY, 1L);
        } else if (input || std::string_view(method) == "POST") {
            headers.add("Expect:");
            set(CURLOPT_UPLOAD, 1L);
            set(CURLOPT_INFILESIZE_LARGE, static_cast<curl_off_t>(digest.bytes));
            set(CURLOPT_READFUNCTION, send_body);
            set(CURLOPT_READDATA, &exchange);
        }
        set(CURLOPT_CUSTOMREQUEST, method);
        set(CURLOPT_HTTPHEADER, headers.head);
        set(CURLOPT_WRITEFUNCTION, receive_body);
        set(CURLOPT_WRITEDATA, &exchange);
        set(CURLOPT_HEADERFUNCTION, receive_header);
        set(CURLOPT_HEADERDATA, &exchange);
        const auto result = curl_easy_perform(handle.get());
        if (exchange.error) std::rethrow_exception(exchange.error);
        if (result != CURLE_OK) {
            const std::string detail = curl_error[0] != '\0' ? std::string(curl_error)
                                                             : std::string(curl_easy_strerror(result));
            throw std::runtime_error(std::string("S3 ") + method + " transport failed: " + detail);
        }
        if (exchange.response.status >= 200 && exchange.response.status < 300 && exchange.remaining != 0)
            throw std::runtime_error("S3 did not consume the complete request body");
        return std::move(exchange.response);
    }

    S3Options options_;
    EasyHandles handles_;
};
}  // namespace

std::unique_ptr<ObjectStore> s3_store(S3Options options) {
    return std::make_unique<S3Store>(std::move(options));
}
}  // namespace sirui::publication
