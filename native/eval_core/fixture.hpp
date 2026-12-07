#pragma once
#include "eval.hpp"
namespace eval_core {
Input fixture(bool edge_cases=false);
Json fixture_manifest(const std::filesystem::path&,const std::string& sha,bool edge_cases=false);
}
