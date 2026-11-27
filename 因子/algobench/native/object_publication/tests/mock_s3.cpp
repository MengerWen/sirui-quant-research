#include "mock_s3.hpp"
#include "publication.hpp"

#ifdef _WIN32
#define NOMINMAX
#include <winsock2.h>
#include <ws2tcpip.h>
#else
#include <arpa/inet.h>
#include <sys/socket.h>
#include <unistd.h>
#endif
#include <openssl/hmac.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <map>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <thread>
#include <vector>

namespace test {
namespace {
#ifdef _WIN32
using Socket = SOCKET;
constexpr Socket invalid = INVALID_SOCKET;
void close_socket(Socket socket) { closesocket(socket); }
#else
using Socket = int;
constexpr Socket invalid = -1;
void close_socket(Socket socket) { close(socket); }
#endif

struct Connection {
    Socket socket;
    ~Connection() { if (socket != invalid) close_socket(socket); }
};

struct Request {
    std::string method, target, body;
    std::map<std::string, std::string> headers;
};

std::string lower(std::string value) {
    for (auto& ch : value) if (ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch + 'a' - 'A');
    return value;
}

bool receive(Socket socket, std::string& data) {
    std::array<char, 16384> buffer{};
    const auto count = recv(socket, buffer.data(), static_cast<int>(buffer.size()), 0);
    if (count <= 0) return false;
    data.append(buffer.data(), static_cast<std::size_t>(count));
    return true;
}

Request read_request(Socket socket) {
    std::string bytes;
    std::size_t boundary = bytes.npos;
    while ((boundary = bytes.find("\r\n\r\n")) == bytes.npos) {
        if (!receive(socket, bytes) || bytes.size() > 65'536) throw std::runtime_error("invalid HTTP mock request");
    }
    Request result;
    std::istringstream header(bytes.substr(0, boundary));
    std::string line, version;
    std::getline(header, line);
    std::istringstream request_line(line);
    if (!(request_line >> result.method >> result.target >> version) || version != "HTTP/1.1")
        throw std::runtime_error("invalid HTTP mock request line");
    while (std::getline(header, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        const auto colon = line.find(':');
        if (colon == line.npos) throw std::runtime_error("invalid HTTP mock header");
        const auto first = line.find_first_not_of(" \t", colon + 1);
        result.headers[lower(line.substr(0, colon))] = first == line.npos ? "" : line.substr(first);
    }
    auto length = result.headers.find("content-length");
    const auto size = length == result.headers.end() ? 0 : std::stoull(length->second);
    if (size > 16 * 1024 * 1024) throw std::runtime_error("mock payload exceeds test budget");
    result.body = bytes.substr(boundary + 4);
    while (result.body.size() < size) {
        if (!receive(socket, result.body)) throw std::runtime_error("incomplete HTTP mock payload");
    }
    if (size != result.body.size()) throw std::runtime_error("HTTP mock body length differs");
    return result;
}

void send_all(Socket socket, std::string_view bytes) {
    while (!bytes.empty()) {
#ifdef MSG_NOSIGNAL
        constexpr auto flags = MSG_NOSIGNAL;
#else
        constexpr auto flags = 0;
#endif
        const auto count = send(socket, bytes.data(), static_cast<int>(std::min<std::size_t>(bytes.size(), 65536)), flags);
        if (count <= 0) return;
        bytes.remove_prefix(static_cast<std::size_t>(count));
    }
}

void reply(Socket socket, int status, std::string_view body = {}, std::string_view etag = {},
           std::optional<std::size_t> head_size = {}, std::string_view content_range = {}) {
    std::string headers = "HTTP/1.1 " + std::to_string(status) + " Mock\r\nConnection: close\r\nContent-Length: " +
                          std::to_string(head_size.value_or(body.size())) + "\r\n";
    if (!etag.empty()) headers += "ETag: " + std::string(etag) + "\r\n";
    if (!content_range.empty()) headers += "Content-Range: " + std::string(content_range) + "\r\n";
    headers += "\r\n";
    send_all(socket, headers);
    send_all(socket, body);
}

std::string sha(std::string_view value) {
    return sirui::publication::hash_bytes(value).sha256;
}

std::string mac(std::string_view key, std::string_view data) {
    std::array<unsigned char, EVP_MAX_MD_SIZE> digest{};
    unsigned int size = 0;
    if (!HMAC(EVP_sha256(), key.data(), static_cast<int>(key.size()), reinterpret_cast<const unsigned char*>(data.data()),
              data.size(), digest.data(), &size)) throw std::runtime_error("mock HMAC failed");
    return {reinterpret_cast<const char*>(digest.data()), size};
}

std::string hex(std::string_view bytes) {
    constexpr auto digits = "0123456789abcdef";
    std::string out;
    for (unsigned char byte : bytes) {
        out += digits[byte / 16];
        out += digits[byte % 16];
    }
    return out;
}

bool signed_request(const Request& request) {
    const auto& fields = request.headers;
    const auto& auth = fields.at("authorization");
    const auto& stamp = fields.at("x-amz-date");
    if (stamp.size() != 16 || fields.at("x-amz-security-token") != session_token ||
        sha(request.body) != fields.at("x-amz-content-sha256")) return false;

    const auto date = stamp.substr(0, 8);
    const auto scope = date + "/us-east-1/s3/aws4_request";
    const auto credential = std::string("AWS4-HMAC-SHA256 Credential=") + access_key + "/" + scope + ", SignedHeaders=";
    if (auth.rfind(credential, 0) != 0) return false;
    const auto delimiter = auth.find(", Signature=", credential.size());
    if (delimiter == auth.npos) return false;
    const auto signed_names = auth.substr(credential.size(), delimiter - credential.size());
    std::istringstream names(signed_names);
    std::string field, canonical_headers;
    std::vector<std::string> signed_fields;
    while (std::getline(names, field, ';')) {
        canonical_headers += field + ":" + fields.at(field) + "\n";
        signed_fields.push_back(field);
    }
    if (!std::is_sorted(signed_fields.begin(), signed_fields.end())) return false;
    for (const auto* required : {"host", "x-amz-date", "x-amz-security-token", "x-amz-content-sha256"}) {
        if (!std::binary_search(signed_fields.begin(), signed_fields.end(), required)) return false;
    }
    for (const auto* header : {"if-none-match", "if-match", "range"}) {
        if (fields.count(header) && !std::binary_search(signed_fields.begin(), signed_fields.end(), header))
            return false;
    }
    const auto split = request.target.find('?');
    auto uri = request.target.substr(0, split);
    auto query = split == uri.npos ? "" : request.target.substr(split + 1);
    const auto canonical = request.method + "\n" + uri + "\n" + query + "\n" + canonical_headers + "\n" +
                           signed_names + "\n" + fields.at("x-amz-content-sha256");
    const auto message = "AWS4-HMAC-SHA256\n" + stamp + "\n" + scope + "\n" + sha(canonical);
    const auto key = mac(mac(mac(mac(std::string("AWS4") + secret_key, date), "us-east-1"), "s3"), "aws4_request");
    return auth.substr(delimiter + std::string_view(", Signature=").size()) == hex(mac(key, message));
}
}  // namespace

struct MockS3::Impl {
    Socket listener = invalid;
    unsigned short port = 0;
    std::thread server;
    std::atomic<bool> running{true};
    std::atomic<unsigned int> authentications{0}, bad_auth{0}, parts_uploaded{0}, upload_aborts{0};
    std::atomic<unsigned int> ranges{0};
    std::atomic<std::uint64_t> uploaded_bytes{0}, range_bytes{0};
    std::mutex control;
    std::string fail_put, corrupt_get;
    bool fail_complete = false;
    std::map<std::string, std::string> objects;
    struct Session { std::string target; std::map<unsigned int, std::string> parts; };
    std::map<std::string, Session> uploads;
    unsigned int next_upload = 1;

    Impl() {
#ifdef _WIN32
        WSADATA data{};
        if (WSAStartup(MAKEWORD(2, 2), &data)) throw std::runtime_error("mock WSAStartup failed");
#endif
        try {
            listener = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
            sockaddr_in local{};
            local.sin_family = AF_INET;
            local.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
#ifdef _WIN32
            int size = sizeof(local);
#else
            socklen_t size = sizeof(local);
#endif
            if (listener == invalid || bind(listener, reinterpret_cast<sockaddr*>(&local), sizeof(local)) != 0 ||
                listen(listener, 16) != 0 || getsockname(listener, reinterpret_cast<sockaddr*>(&local), &size) != 0)
                throw std::runtime_error("cannot listen on mock S3 loopback");
            port = ntohs(local.sin_port);
            server = std::thread([this] { run(); });
        } catch (...) {
            if (listener != invalid) close_socket(listener);
#ifdef _WIN32
            WSACleanup();
#endif
            throw;
        }
    }
    ~Impl() {
        running = false;
        Connection wake{socket(AF_INET, SOCK_STREAM, IPPROTO_TCP)};
        sockaddr_in address{};
        address.sin_family = AF_INET;
        address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        address.sin_port = htons(port);
        if (wake.socket != invalid) connect(wake.socket, reinterpret_cast<sockaddr*>(&address), sizeof(address));
        server.join();
        close_socket(listener);
#ifdef _WIN32
        WSACleanup();
#endif
    }
    void run() {
        while (running) {
            Connection client{accept(listener, nullptr, nullptr)};
            if (client.socket == invalid || !running) break;
            try {
                auto request = read_request(client.socket);
                bool signed_ok = false;
                try { signed_ok = signed_request(request); } catch (const std::exception&) {}
                if (!signed_ok) {
                    ++bad_auth;
                    reply(client.socket, 403);
                    continue;
                }
                ++authentications;
                route(client.socket, std::move(request));
            } catch (const std::exception&) {
                reply(client.socket, 400);
            }
        }
    }
    void route(Socket client, Request request) {
        const auto sep = request.target.find('?');
        const auto target = request.target.substr(0, sep);
        const auto query = sep == request.target.npos ? "" : request.target.substr(sep + 1);
        const auto tag = [](std::string_view value) { return "\"" + sha(value).substr(0, 32) + "\""; };
        const auto existing = objects.find(target);
        if (query.empty() && (request.method == "HEAD" || request.method == "GET")) {
            if (existing == objects.end()) return reply(client, 404);
            const auto etag = tag(existing->second);
            if (request.method == "HEAD") return reply(client, 200, {}, etag, existing->second.size());
            if (request.headers.at("if-match") != etag) return reply(client, 412);
            const auto& object = existing->second;
            const auto range = request.headers.find("range");
            if (range != request.headers.end()) {
                const auto& header = range->second;
                const auto dash = header.find('-', 6);
                if (header.rfind("bytes=", 0) != 0 || dash == header.npos) return reply(client, 416);
                const auto begin = std::stoull(header.substr(6, dash - 6));
                const auto end = std::stoull(header.substr(dash + 1));
                if (begin > end || end >= object.size()) return reply(client, 416);
                const auto bytes = end - begin + 1;
                const auto content_range = "bytes " + std::to_string(begin) + "-" + std::to_string(end) +
                                           "/" + std::to_string(object.size());
                ++ranges;
                range_bytes += bytes;
                std::lock_guard<std::mutex> lock(control);
                const auto selected = std::string_view(object).substr(begin, bytes);
                if (corrupt_get == target) {
                    corrupt_get.clear();
                    auto wrong = std::string(selected);
                    wrong[0] ^= 1;
                    return reply(client, 206, wrong, etag, {}, content_range);
                }
                return reply(client, 206, selected, etag, {}, content_range);
            }
            std::lock_guard<std::mutex> lock(control);
            if (corrupt_get == target && !existing->second.empty()) {
                corrupt_get.clear();
                auto wrong = existing->second;
                wrong[0] ^= 1;
                return reply(client, 200, wrong, etag);
            }
            return reply(client, 200, existing->second, etag);
        }
        if (query.empty() && request.method == "PUT") {
            std::lock_guard<std::mutex> lock(control);
            if (fail_put == target) {
                fail_put.clear();
                return reply(client, 503);
            }
            if (existing != objects.end() && request.headers.count("if-none-match")) return reply(client, 412);
            const auto etag = tag(request.body);
            uploaded_bytes += request.body.size();
            objects[target] = std::move(request.body);
            return reply(client, 200, {}, etag);
        }
        if (query == "uploads=" && request.method == "POST") {
            const auto id = "mock-" + std::to_string(next_upload++);
            uploads[id + "%2B%2F%26%3D"].target = target;
            return reply(client, 200, "<InitiateMultipartUploadResult><UploadId>" + id +
                         "+/&amp;=</UploadId></InitiateMultipartUploadResult>");
        }
        const auto token = query.find("uploadId=");
        if (token == query.npos) return reply(client, 400);
        const auto id = query.substr(token + 9);
        const auto upload = uploads.find(id);
        if (upload == uploads.end() || upload->second.target != target) return reply(client, 404);
        if (request.method == "DELETE") {
            uploads.erase(upload);
            ++upload_aborts;
            return reply(client, 204);
        }
        if (request.method == "PUT" && query.rfind("partNumber=", 0) == 0) {
            const auto number = static_cast<unsigned int>(std::stoul(query.substr(11)));
            const auto etag = tag(request.body);
            upload->second.parts[number] = std::move(request.body);
            ++parts_uploaded;
            return reply(client, 200, {}, etag);
        }
        if (request.method == "POST") {
            std::lock_guard<std::mutex> lock(control);
            if (fail_complete) {
                fail_complete = false;
                return reply(client, 200, "<Error><Code>InternalError</Code></Error>");
            }
            if (existing != objects.end() && request.headers.count("if-none-match")) return reply(client, 412);
            std::string assembled;
            std::size_t cursor = 0;
            for (const auto& [number, part] : upload->second.parts) {
                const auto entry = "<Part><PartNumber>" + std::to_string(number) + "</PartNumber><ETag>" + tag(part) + "</ETag></Part>";
                cursor = request.body.find(entry, cursor);
                if (cursor == request.body.npos) return reply(client, 400);
                cursor += entry.size();
                assembled += part;
            }
            const auto etag = tag(assembled);
            uploaded_bytes += assembled.size();
            objects[target] = std::move(assembled);
            uploads.erase(upload);
            return reply(client, 200, "<CompleteMultipartUploadResult><ETag>" + etag + "</ETag></CompleteMultipartUploadResult>");
        }
        reply(client, 400);
    }
};

MockS3::MockS3() : impl_(std::make_unique<Impl>()) {}
MockS3::~MockS3() = default;
std::string MockS3::endpoint() const { return "http://127.0.0.1:" + std::to_string(impl_->port); }
void MockS3::fail_put_once(std::string target) {
    std::lock_guard<std::mutex> lock(impl_->control);
    impl_->fail_put = std::move(target);
}
void MockS3::corrupt_get_once(std::string target) {
    std::lock_guard<std::mutex> lock(impl_->control);
    impl_->corrupt_get = std::move(target);
}
void MockS3::fail_multipart_complete_once() {
    std::lock_guard<std::mutex> lock(impl_->control);
    impl_->fail_complete = true;
}
unsigned int MockS3::multipart_parts() const { return impl_->parts_uploaded; }
unsigned int MockS3::aborts() const { return impl_->upload_aborts; }
unsigned int MockS3::signed_requests() const { return impl_->authentications; }
unsigned int MockS3::auth_failures() const { return impl_->bad_auth; }
unsigned int MockS3::range_requests() const { return impl_->ranges; }
std::uint64_t MockS3::uploaded_object_bytes() const { return impl_->uploaded_bytes; }
std::uint64_t MockS3::range_read_bytes() const { return impl_->range_bytes; }
}  // namespace test
