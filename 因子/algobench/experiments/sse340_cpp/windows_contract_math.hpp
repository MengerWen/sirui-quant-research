#pragma once

// MSVC contract runners require AVX-512 to exercise the shared reducer's vector ABI.
// No production runtime is accepted on this math backend.
bool sse340_contract_cpu();
#define __builtin_cpu_supports(feature) sse340_contract_cpu()
