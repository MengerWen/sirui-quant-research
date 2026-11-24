#pragma once

#include "parquet.hpp"

namespace n04 {
constexpr double capital = 100'000'000.;
constexpr double buy_fee = .9e-4;
constexpr double sell_fee = 5.9e-4;
constexpr double stamp_duty = 5.e-4;
constexpr Row second = 1'000'000'000;
constexpr double participation = .10;

Json replay(const Json& manifest, const fs::path& source, const fs::path& output);
}
