#pragma once

#include <cstdint>

extern "C" {
// Input is borrowed for this call. Successful output is owned until the lease is released.
int szse344_page_run(const void* input, std::int64_t input_bytes, const char* mode,
                     int count, const char* const* config, const void** output,
                     std::int64_t* output_bytes, void** lease) noexcept;
void szse344_page_release(void* lease) noexcept;
const char* szse344_page_last_error() noexcept;
}

int szse344_page_run_cli(int argc, char** argv);
