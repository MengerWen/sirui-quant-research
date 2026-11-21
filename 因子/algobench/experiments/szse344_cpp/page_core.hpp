#pragma once

#include <cstdint>
#include <semaphore>

extern "C" {
// Input is borrowed for this call. Successful output is owned until the lease is released.
int szse344_page_run(const void* input, std::int64_t input_bytes, const char* mode,
                     int count, const char* const* config, const void** output,
                     std::int64_t* output_bytes, void** lease) noexcept;
void szse344_page_release(void* lease) noexcept;
const char* szse344_page_last_error() noexcept;
int szse344_page_numeric_hash(const void* values, std::int64_t count, int width, std::uint64_t* hashes) noexcept;
}

int szse344_page_run_with_slots(const void* input, std::int64_t input_bytes, const char* mode,
    int count, const char* const* config, const void** output, std::int64_t* output_bytes, void** lease,
    std::counting_semaphore<16>* idle_slots, bool early_bbo) noexcept;

int szse344_page_run_cli(int argc, char** argv);
