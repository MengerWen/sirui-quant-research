#include "panel.hpp"
#include "internal.hpp"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <set>
#include <system_error>
#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#else
#include <fcntl.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
extern char** environ;
#endif

namespace sirui::publication {
namespace detail {
int run_program(const fs::path& program, const fs::path& input, const fs::path& output,
                const std::vector<std::string>& arguments) {
    const auto binary = fs::absolute(program);
#ifdef _WIN32
    struct Handle {
        HANDLE value;
        ~Handle() { if (value != INVALID_HANDLE_VALUE && value != nullptr) CloseHandle(value); }
    };
    SECURITY_ATTRIBUTES security{sizeof(SECURITY_ATTRIBUTES), nullptr, TRUE};
    Handle in{CreateFileW(input.c_str(), GENERIC_READ, FILE_SHARE_READ, &security,
                         OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr)};
    Handle out{CreateFileW(output.c_str(), GENERIC_WRITE, 0, &security,
                          CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr)};
    Handle err{CreateFileW((output.wstring() + L".stderr").c_str(), GENERIC_WRITE, FILE_SHARE_READ,
                          &security, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr)};
    if (in.value == INVALID_HANDLE_VALUE || out.value == INVALID_HANDLE_VALUE || err.value == INVALID_HANDLE_VALUE)
        throw std::runtime_error("cannot open native subprocess streams");
    STARTUPINFOEXW startup{};
    startup.StartupInfo.cb = sizeof(startup);
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = in.value;
    startup.StartupInfo.hStdOutput = out.value;
    startup.StartupInfo.hStdError = err.value;
    HANDLE inherited[] = {in.value, out.value, err.value};
    SIZE_T attribute_bytes = 0;
    InitializeProcThreadAttributeList(nullptr, 1, 0, &attribute_bytes);
    std::vector<unsigned char> memory(attribute_bytes);
    startup.lpAttributeList = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(memory.data());
    if (!InitializeProcThreadAttributeList(startup.lpAttributeList, 1, 0, &attribute_bytes))
        throw std::runtime_error("cannot initialize native subprocess handle list");
    struct Attributes {
        LPPROC_THREAD_ATTRIBUTE_LIST value;
        ~Attributes() { DeleteProcThreadAttributeList(value); }
    } attributes{startup.lpAttributeList};
    if (!UpdateProcThreadAttribute(startup.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                   inherited, sizeof(inherited), nullptr, nullptr))
        throw std::runtime_error("cannot set native subprocess handle list");
    const auto quote = [](const std::wstring& value) {
        std::wstring result = L"\"";
        std::size_t slashes = 0;
        for (const auto ch : value) {
            if (ch == L'\\') {
                ++slashes;
            } else {
                result.append(slashes * (ch == L'"' ? 2 : 1) + (ch == L'"' ? 1 : 0), L'\\');
                result += ch;
                slashes = 0;
            }
        }
        result.append(slashes * 2, L'\\');
        return result + L'"';
    };
    auto command = quote(binary.wstring());
    for (const auto& arg : arguments) command += L" " + quote(path_from_utf8(arg).wstring());
    PROCESS_INFORMATION process{};
    if (!CreateProcessW(binary.c_str(), command.data(), nullptr, nullptr, TRUE,
                         EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW, nullptr, nullptr, &startup.StartupInfo, &process))
        throw std::system_error(static_cast<int>(GetLastError()), std::system_category(), "cannot start native subprocess");
    Handle running{process.hProcess};
    Handle thread{process.hThread};
    if (WaitForSingleObject(running.value, INFINITE) != WAIT_OBJECT_0)
        throw std::runtime_error("cannot wait for native subprocess");
    DWORD code = 0;
    if (!GetExitCodeProcess(running.value, &code)) throw std::runtime_error("cannot get native subprocess exit status");
    return static_cast<int>(code);
#else
    posix_spawn_file_actions_t actions{};
    auto checked = [](int code) {
        if (code) throw std::system_error(code, std::generic_category(), "cannot run native subprocess");
    };
    checked(posix_spawn_file_actions_init(&actions));
    struct Actions {
        posix_spawn_file_actions_t& value;
        ~Actions() { posix_spawn_file_actions_destroy(&value); }
    } cleanup{actions};
    checked(posix_spawn_file_actions_addopen(&actions, STDIN_FILENO, input.c_str(), O_RDONLY, 0));
    checked(posix_spawn_file_actions_addopen(&actions, STDOUT_FILENO, output.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0600));
    const auto stderr_path = output.string() + ".stderr";
    checked(posix_spawn_file_actions_addopen(&actions, STDERR_FILENO, stderr_path.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0600));
    std::vector<std::string> command{binary.string()};
    command.insert(command.end(), arguments.begin(), arguments.end());
    std::vector<char*> argv;
    for (auto& arg : command) argv.push_back(arg.data());
    argv.push_back(nullptr);
    pid_t pid{};
    checked(posix_spawn(&pid, binary.c_str(), &actions, nullptr, argv.data(), environ));
    int status = 0;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) checked(errno);
    }
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
#endif
}
}  // namespace detail

namespace {
using detail::require;
constexpr std::uint64_t max_panel_bytes = 64ull * 1024 * 1024;
const std::map<std::string, std::string, std::less<>> source_dirs{
    {"old", "old256"}, {"cancel_buy", "cancel-buy24"}, {"cancel_sell", "cancel-sell24"}, {"depth", "depth24"}
};

Json artifact(ReceiptStore& store, const std::string& relative, const Digest& digest,
              const char* role, bool with_bytes) {
    const auto utf8 = store.artifact_path(relative).make_preferred().u8string();
    Json result{{"path", std::string(utf8.begin(), utf8.end())}, {"sha256", digest.sha256}, {"role", role}};
    if (with_bytes) result["bytes"] = digest.bytes;
    return result;
}

void require_attempt(std::string_view id) {
    constexpr std::string_view alnum = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
    require(!id.empty() && alnum.find(id.front()) != alnum.npos &&
            id.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-") == id.npos,
            "invalid publication attempt");
}

Json read_small_file(const fs::path& path, std::optional<std::string> sha256 = {}) {
    std::ifstream input(path, std::ios::binary);
    if (!input || fs::file_size(path) > detail::control_limit) throw std::runtime_error("cannot read bounded control file");
    std::string raw;
    detail::copy_stream(input, [&](std::string_view part) {
        if (part.size() > detail::control_limit - raw.size()) throw std::runtime_error("control file exceeds byte limit");
        raw.append(part);
    });
    if (sha256 && hash_bytes(raw).sha256 != *sha256) throw std::runtime_error("control file SHA-256 differs");
    return Json::parse(raw);
}

Json validated_gaps(const Json& proofs, const std::string& day, const std::optional<GapRegistry>& registry) {
    require(proofs.is_array(), "invalid source gap proofs");
    std::set<std::string> codes;
    if (!registry) {
        require(proofs.empty(), "registered source gaps require a signed registry");
        return Json::array();
    }
    const auto document = read_small_file(registry->path, registry->sha256);
    require(document.at("schema_version") == "open5m-calibration-source-gaps-v1" &&
            document.at("entries").is_array(), "invalid source gap registry");
    std::set<std::string> expected;
    for (const auto& row : document.at("entries")) {
        if (row.at("date") == day) expected.insert(row.at("code").get<std::string>());
    }
    for (const auto& proof : proofs) {
        const auto code = proof.at("code").get<std::string>();
        require(proof.at("date") == day && proof.at("registry_sha256") == registry->sha256 &&
                proof.at("status") == "data_source_gap_unavailable" && proof.size() == 6 &&
                codes.insert(code).second, "registered gap proof identity differs");
        int matches = 0;
        for (const auto& row : document.at("entries")) {
            if (row.at("date") == day && row.at("code") == code && row.at("source_identity") == proof.at("source_identity") &&
                row.at("rejection_reason") == proof.at("rejection_reason")) ++matches;
        }
        require(matches == 1, "registered gap proof differs from the frozen registry");
    }
    require(codes == expected, "registered source-gap coverage differs");
    return codes;
}

Json merger_identity(const fs::path& merger, const fs::path& scratch) {
    const auto in = scratch / "empty";
    const auto out = scratch / "merger-identity.json";
    durable_bytes(in, {});
    if (detail::run_program(merger, in, out, {"--identity"}) != 0)
        throw std::runtime_error("native merger identity request failed");
    auto result = read_small_file(out);
    require(result.at("abi") == 1 && result.at("source_sha256") == SIRUI_MERGE_SOURCE_SHA &&
            result.at("parquet_header_sha256") == SIRUI_MERGE_PARQUET_SHA &&
            result.at("json_header_sha256") == SIRUI_MERGE_JSON_SHA &&
            !result.at("arrow_version").get<std::string>().empty(), "native merger source identity differs");
    result["binary_sha256"] = hash_file(merger).sha256;
    return result;
}
}  // namespace

Json publish_source(ReceiptStore& store, const SourcePublication& input) {
    const auto source = source_dirs.find(input.source);
    require(source != source_dirs.end(), "unknown four-source publication name");
    require_attempt(input.attempt);
    const auto& stock_key = store.identity().at("stock_keys_sha256").at(input.day);
    require(std::find(store.identity().at("canonical_dates").begin(), store.identity().at("canonical_dates").end(),
                      Json(input.day)) != store.identity().at("canonical_dates").end(), "source date lies outside run identity");
    const auto& columns = store.columns(input.source);
    const auto expected_panel = detail::validate_source_panel(input.panel, input.day, input.rows, columns,
        stock_key.get<std::string>(), max_panel_bytes);
    const auto root = source->second + "/days/" + input.day + "/" + input.attempt + "/";
    Json artifacts = Json::array();
    artifacts.push_back(artifact(store, root + "factors.parquet",
        store.publish_artifact(root + "factors.parquet", input.panel, expected_panel), "panel", true));
    artifacts.push_back(artifact(store, root + "audit.parquet", store.publish_artifact(root + "audit.parquet", input.audit), "audit", true));
    for (const auto& [name, value] : {std::pair{"telemetry.json", &input.telemetry}, std::pair{"acceptance.json", &input.acceptance}}) {
        const auto key = root + name;
        artifacts.push_back(artifact(store, key, store.write_json(key, *value, WriteMode::create_only), "evidence", true));
    }
    const Json manifest{{"date", input.day}, {"source", input.source}, {"attempt", input.attempt},
        {"rows", input.rows}, {"columns", columns}, {"artifacts", artifacts}, {"acceptance", input.acceptance},
        {"run_identity_sha256", store.identity_sha256()}, {"scope_resource_observation", input.scope_resources}};
    const auto key = root + "manifest.json";
    artifacts.push_back(artifact(store, key, store.write_json(key, manifest, WriteMode::create_only), "manifest", false));
    Json receipt{{"date", input.day}, {"source", input.source}, {"attempt", input.attempt}, {"status", "accepted"},
        {"columns", columns}, {"run_identity_sha256", store.identity_sha256()}, {"stock_keys_sha256", stock_key},
        {"artifacts", artifacts}, {"business_correctness_passed", true}, {"resource_passed", true},
        {"scope_resource_observation", input.scope_resources}};
    if (input.acceptance.contains("registered_source_gaps") && !input.acceptance.at("registered_source_gaps").empty())
        receipt["registered_source_gaps"] = input.acceptance.at("registered_source_gaps");
    return receipt;
}

Json merge_factor_sources(ReceiptStore& store, const MergeDay& request) {
    require_attempt(request.attempt);
    require(request.business_wall_seconds > 0 && std::isfinite(request.business_wall_seconds), "invalid merge business clock");
    const auto& identity = store.identity();
    const auto& stock_key = identity.at("stock_keys_sha256").at(request.day);
    require(hash_bytes(canonical_json(request.codes)).sha256 == stock_key.get<std::string>(), "merge universe differs from run identity");
    const auto& order = store.columns("model328");
    const auto hot = fs::weakly_canonical(fs::absolute(request.scratch_root));
    const auto durable = fs::weakly_canonical(store.artifact_root());
    const auto shares_prefix = [](const fs::path& child, const fs::path& parent) {
        const auto pair = std::mismatch(parent.begin(), parent.end(), child.begin(), child.end());
        return pair.first == parent.end();
    };
    require(!shares_prefix(hot, durable) && !shares_prefix(durable, hot), "hot staging and durable receipts must be disjoint");
    detail::Scratch scratch(hot);
    const auto native = merger_identity(request.merger, scratch.path());
    Json bindings = Json::object(), sources = Json::object(), gaps;
    for (const auto source : four_sources) {
        const auto loaded = store.load(request.day, source);
        require(loaded.has_value(), "the merge requires four accepted source receipts");
        const auto& receipt = loaded->document;
        const auto& artifacts = receipt.at("artifacts");
        const auto panel = std::find_if(artifacts.begin(), artifacts.end(), [](const auto& item) { return item.at("role") == "panel"; });
        const std::string name(source);
        const auto local = scratch.path() / (name + ".parquet");
        const auto key = store.artifact_key(detail::path_from_utf8(panel->at("path").get<std::string>()));
        const auto sha = panel->at("sha256").get<std::string>();
        std::optional<std::uint64_t> bytes;
        if (panel->contains("bytes")) bytes = panel->at("bytes").get<std::uint64_t>();
        stage_verified(store.objects(), key, local, sha, bytes, max_panel_bytes);
        Json fields = Json::array();
        for (const auto& feature : store.manifest().at("features")) {
            if (feature.at("source").get<std::string>() == source)
                fields.push_back({{"original_column", feature.at("original_column")}, {"model_column", feature.at("model_column")}});
        }
        sources[name] = {{"path", detail::path_utf8(local)}, {"sha256", sha}, {"features", fields}};
        bindings[name] = loaded->sha256;
        const auto proofs = receipt.value("registered_source_gaps", Json::array());
        if (gaps.is_null()) gaps = proofs;
        else require(gaps == proofs, "four-source registered gap evidence differs");
    }
    const Json spec{{"date", request.day}, {"codes", request.codes}, {"gap_codes", validated_gaps(gaps, request.day, request.gap_registry)},
                    {"model_columns", order}, {"sources", sources}};
    const auto spec_path = scratch.path() / "merge.json";
    const auto output = scratch.path() / "merged.parquet";
    durable_bytes(spec_path, canonical_json(spec));
    const auto status = detail::run_program(request.merger, spec_path, output);
    if (status != 0) {
        std::ifstream errors(fs::path(output).concat(".stderr"));
        std::string reason;
        std::getline(errors, reason);
        throw std::runtime_error("native four-source merge failed (" + std::to_string(status) + "): " + reason);
    }
    const auto panel_path = "model328/shards/date=" + request.day + ".parquet";
    const auto audit_path = "model328/audits/" + request.day + ".json";
    const auto manifest_path = "model328/manifests/" + request.day + ".json";
    const auto result = store.publish_artifact(panel_path, output);
    Json audit{{"date", request.day}, {"rows", request.codes.size()}, {"columns", order},
        {"source_receipts", bindings}, {"stock_keys_sha256", stock_key}};
    if (!gaps.empty()) {
        audit["registered_source_gaps"] = gaps;
        audit["availability_reason"] = "registered_source_gap";
    }
    const auto audit_hash = store.write_json(audit_path, audit, WriteMode::create_only);
    Json manifest{{"date", request.day}, {"source_receipts", bindings}, {"native_panel_merge", native},
        {"parquet_sha256", result.sha256}, {"scope_resource_observation", request.scope_resources},
        {"run_identity_sha256", store.identity_sha256()}};
    // A retry can observe a fresh resource scope after publishing the final
    // manifest and before preparing the receipt. Keep the first evidence for
    // the same verified output and accepted source set.
    if (auto previous = store.read_json(manifest_path)) {
        require(previous->contains("scope_resource_observation") && previous->contains("native_panel_merge"),
                "prepared merged manifest lacks original evidence");
        const auto observed_native = previous->at("native_panel_merge");
        for (const auto* field : {"abi", "source_sha256", "parquet_header_sha256", "json_header_sha256", "arrow_version"})
            require(observed_native.at(field) == native.at(field), "prepared merged manifest build identity differs");
        require(detail::is_sha256(observed_native.at("binary_sha256").get<std::string>()),
                "prepared merged manifest lacks a valid binary hash");
        manifest["scope_resource_observation"] = previous->at("scope_resource_observation");
        manifest["native_panel_merge"] = observed_native;
        require(manifest == *previous, "prepared merged manifest input or output differs");
    }
    const auto manifest_hash = store.write_json(manifest_path, manifest, WriteMode::create_only);
    const auto& priority = identity.at("priority_dates");
    const bool pressure = std::find(priority.begin(), priority.end(), Json(request.day)) != priority.end();
    Json receipt{{"date", request.day}, {"source", "model328"}, {"status", "accepted"}, {"attempt", request.attempt},
        {"columns", order}, {"run_identity_sha256", store.identity_sha256()}, {"stock_keys_sha256", stock_key},
        {"source_receipts", bindings}, {"business_correctness_passed", true}, {"resource_passed", true},
        {"business_wall_seconds", request.business_wall_seconds}, {"date_class", pressure ? "pressure" : "ordinary"},
        {"performance_target_kind", pressure ? "best_effort" : "300_seconds"},
        {"performance_passed", pressure || request.business_wall_seconds <= 300},
        {"timing_scope", "first date source work through complete 328-column durable artifacts; process benchmark separately binds startup and final exit"},
        {"scope_resource_observation", request.scope_resources},
        {"artifacts", Json::array({artifact(store, panel_path, result, "panel", false),
                                  artifact(store, audit_path, audit_hash, "audit", false),
                                  artifact(store, manifest_path, manifest_hash, "manifest", false)})}};
    if (request.defer_completion_timing) {
        receipt["requires_completion_timing"] = true;
        receipt["performance_passed"] = nullptr;
        receipt["complete_business_timing"] = false;
    }
    return receipt;
}
}  // namespace sirui::publication
