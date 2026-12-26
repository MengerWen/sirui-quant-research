#pragma once
#include <iomanip>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string_view>

// OpenSSL 3 public ABI on the compute host, which ships only the runtime.
extern "C" {
struct evp_md_ctx_st;
struct evp_md_st;
struct engine_st;
evp_md_ctx_st* EVP_MD_CTX_new();
void EVP_MD_CTX_free(evp_md_ctx_st*);
const evp_md_st* EVP_sha256();
int EVP_DigestInit_ex(evp_md_ctx_st*,const evp_md_st*,engine_st*);
int EVP_DigestUpdate(evp_md_ctx_st*,const void*,std::size_t);
int EVP_DigestFinal_ex(evp_md_ctx_st*,unsigned char*,unsigned*);
}

namespace execution {
struct Digest {
    std::unique_ptr<evp_md_ctx_st,decltype(&EVP_MD_CTX_free)> ctx{EVP_MD_CTX_new(),EVP_MD_CTX_free};
    Digest() {
        if (!ctx || EVP_DigestInit_ex(ctx.get(),EVP_sha256(),nullptr)!=1)
            throw std::runtime_error("digest init");
    }
    void update(std::string_view data) const {
        if (EVP_DigestUpdate(ctx.get(),data.data(),data.size())!=1)
            throw std::runtime_error("digest update");
    }
    std::string digest() const {
        unsigned char data[32];
        unsigned length{};
        if (EVP_DigestFinal_ex(ctx.get(),data,&length)!=1 || length!=32)
            throw std::runtime_error("digest final");
        std::ostringstream out;
        for (auto x : data) out << std::hex << std::setw(2) << std::setfill('0') << unsigned(x);
        return out.str();
    }
};
}
