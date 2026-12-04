#pragma once

#include "execution.hpp"

namespace n04 {
constexpr double capital = 100'000'000.;
constexpr double participation = .10;

Json replay(const Json& manifest, const fs::path& source, const fs::path& output);
Json simulate(const Json& manifest, const fs::path& source, const Json& config, const fs::path& output);
Json verify_v2(const fs::path& directory, const Json& receipt);
namespace v2 {
Json audit_output(const fs::path& directory, const Json& receipt);
}
}
