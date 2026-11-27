#pragma once

#include <cstdint>
#include <memory>
#include <string>

namespace test {

class MockS3 {
public:
    MockS3();
    ~MockS3();
    MockS3(const MockS3&) = delete;
    MockS3& operator=(const MockS3&) = delete;

    std::string endpoint() const;
    void fail_put_once(std::string target);
    void corrupt_get_once(std::string target);
    void fail_multipart_complete_once();
    unsigned int multipart_parts() const;
    unsigned int aborts() const;
    unsigned int signed_requests() const;
    unsigned int auth_failures() const;
    unsigned int range_requests() const;
    std::uint64_t uploaded_object_bytes() const;
    std::uint64_t range_read_bytes() const;

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

inline constexpr auto access_key = "AKIDA2MOCK";
inline constexpr auto secret_key = "a2-local-mock-secret-unused-elsewhere";
inline constexpr auto session_token = "a2-test/token+";

}  // namespace test
