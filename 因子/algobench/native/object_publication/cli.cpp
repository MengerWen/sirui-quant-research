#include "multicutoff.hpp"
#include "panel.hpp"
#include "internal.hpp"

#include <cstdlib>
#include <fstream>
#include <iostream>
#include <limits>
#ifdef _WIN32
#define NOMINMAX
#include <fcntl.h>
#include <io.h>
#include <windows.h>
#endif

namespace pub = sirui::publication;
namespace {
using pub::Json;
using pub::detail::require;

pub::fs::path path(const Json& doc, const char* key) {
    return pub::detail::path_from_utf8(doc.at(key).get<std::string>());
}

pub::fs::path default_merger(const pub::fs::path& invoked_as) {
#ifdef _WIN32
    std::wstring executable(32768, L'\0');
    const auto length = GetModuleFileNameW(nullptr, executable.data(), static_cast<DWORD>(executable.size()));
    if (length > 0 && length < executable.size()) {
        executable.resize(length);
        return pub::fs::path(executable).parent_path() / "merge_factor_panels.exe";
    }
    return pub::fs::absolute(invoked_as).parent_path() / "merge_factor_panels.exe";
#else
    std::error_code error;
    const auto executable = pub::fs::read_symlink("/proc/self/exe", error);
    const auto app = error ? pub::fs::absolute(invoked_as) : executable;
    return app.parent_path() / "merge_factor_panels";
#endif
}

std::string env(const char* key) {
#ifdef _WIN32
    char* value = nullptr;
    if (_dupenv_s(&value, nullptr, key) != 0) throw std::runtime_error("cannot read S3 credential environment");
    const std::unique_ptr<char, decltype(&std::free)> owned(value, std::free);
    return owned ? std::string(owned.get()) : std::string{};
#else
    const auto* value = std::getenv(key);
    return value ? value : "";
#endif
}

std::unique_ptr<pub::ObjectStore> open_store(const Json& config) {
    const auto backend = config.at("backend").get<std::string>();
    if (backend == "file") return pub::file_store(path(config, "root"));
    require(backend == "s3", "backend must be file or s3");
    pub::S3Options options;
    options.endpoint = config.at("endpoint").get<std::string>();
    options.bucket = config.at("bucket").get<std::string>();
    options.region = config.value("region", options.region);
    options.access_key = env("AWS_ACCESS_KEY_ID");
    options.secret_key = env("AWS_SECRET_ACCESS_KEY");
    options.session_token = env("AWS_SESSION_TOKEN");
    options.single_put_max_bytes = config.value("single_put_max_bytes", options.single_put_max_bytes);
    options.part_bytes = config.value("part_bytes", options.part_bytes);
    options.connect_timeout_seconds = config.value("connect_timeout_seconds", options.connect_timeout_seconds);
    options.stall_timeout_seconds = config.value("stall_timeout_seconds", options.stall_timeout_seconds);
    if (config.contains("ca_bundle")) options.ca_bundle = path(config, "ca_bundle");
    return pub::s3_store(std::move(options));
}

Json digest(const pub::Digest& value) {
    return Json{{"sha256", value.sha256}, {"bytes", value.bytes}};
}

std::uint64_t unsigned_integer(const Json& value, const char* message) {
    require(value.is_number_unsigned() || (value.is_number_integer() && value.get<std::int64_t>() >= 0), message);
    return value.get<std::uint64_t>();
}

std::optional<std::uint64_t> size(const Json& doc) {
    if (!doc.contains("bytes")) return std::nullopt;
    return unsigned_integer(doc.at("bytes"), "byte count must be a nonnegative integer");
}

Json receipt(const std::optional<pub::AcceptedReceipt>& value) {
    if (!value) return nullptr;
    return Json{{"receipt", value->document}, {"receipt_sha256", value->sha256}};
}

Json recovery(const pub::Recovery& result) {
    const char* label = "missing";
    switch (result.state) {
    case pub::RecoveryState::missing: break;
    case pub::RecoveryState::in_progress: label = "in_progress"; break;
    case pub::RecoveryState::accepted: label = "accepted"; break;
    case pub::RecoveryState::timing_pending: label = "timing_pending"; break;
    }
    return Json{{"status", label}, {"accepted", receipt(result.receipt)},
                {"last_state", result.last_state ? *result.last_state : Json(nullptr)}};
}

std::int64_t cutoff_integer(const Json& value) {
    const auto validated = unsigned_integer(value, "multicutoff integer must be nonnegative");
    require(validated <= static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max()), "multicutoff integer exceeds int64");
    return static_cast<std::int64_t>(validated);
}

Json multicutoff(std::string_view op, const Json& doc, pub::ObjectStore& storage) {
    pub::MulticutoffOptions options{doc.value("key_prefix", ""), doc.at("run_identity_sha256").get<std::string>(),
                                    path(doc, "scratch_root")};
    if (doc.contains("maximum_bytes"))
        options.maximum_bytes = unsigned_integer(doc.at("maximum_bytes"), "maximum_bytes must be a nonnegative integer");
    pub::MulticutoffDayStore days(storage, std::move(options));
    const auto day = doc.at("date").get<std::string>();
    if (op == "publish-multicutoff-day") {
        const auto& inputs = doc.at("cutoffs");
        require(inputs.is_array(), "multicutoff inputs must be an ordered array");
        std::vector<pub::CutoffPanel> cutoffs;
        for (const auto& input : inputs)
            cutoffs.push_back({cutoff_integer(input.at("cutoff_index")), cutoff_integer(input.at("cutoff_ts_ns")),
                               path(input, "panel")});
        return receipt(days.publish(day, doc.at("columns").get<std::vector<std::string>>(), cutoffs));
    }
    if (op == "verify-multicutoff-day") return receipt(days.verify_day(day));
    if (op == "recover-multicutoff-day") return receipt(days.recover(day));
    return receipt(days.read_slice(day, cutoff_integer(doc.at("first_cutoff")), cutoff_integer(doc.at("end_cutoff")),
                                   path(doc, "destination")));
}

Json execute(std::string_view op, const Json& doc, const pub::fs::path& app) {
    auto storage = open_store(doc.at("store"));
    if (op == "publish-multicutoff-day" || op == "verify-multicutoff-day" ||
        op == "recover-multicutoff-day" || op == "read-multicutoff-slice")
        return multicutoff(op, doc, *storage);
    if (op == "put" || op == "verify" || op == "stage") {
        const auto key = doc.at("key").get<std::string>();
        if (op == "put") {
            std::optional<pub::Digest> expected;
            if (doc.contains("sha256")) {
                const auto length = size(doc);
                require(length.has_value(), "expected SHA-256 requires an expected byte count");
                expected = pub::Digest{doc.at("sha256").get<std::string>(), *length};
            }
            const auto mode = doc.value("replace", false) ? pub::WriteMode::replace : pub::WriteMode::create_only;
            return digest(pub::publish_file(*storage, key, path(doc, "source_file"), mode, expected));
        }
        const auto sha = doc.at("sha256").get<std::string>();
        if (op == "verify") return digest(pub::verify(*storage, key, sha, size(doc)));
        return digest(pub::stage_verified(*storage, key, path(doc, "destination"), sha, size(doc),
                                         doc.at("maximum_bytes").get<std::uint64_t>()));
    }
    pub::ReceiptStore receipts(*storage, path(doc, "artifact_root"), doc.value("key_prefix", ""),
                               doc.at("identity"), doc.at("manifest"));
    if (op == "accept") return Json{{"receipt_sha256", receipts.accept(doc.at("receipt"))}};
    const auto day = doc.at("date").get<std::string>();
    if (op == "finish-day") {
        receipts.finish_day(day, doc.at("start_active_seconds").get<double>(), doc.at("finish_active_seconds").get<double>(),
                            doc.at("complete_business_timing").get<bool>(), doc.value("finalization_pending", false));
        return recovery(receipts.recover(day, "model328"));
    }
    if (op == "merge-day") {
        auto existing = receipts.recover(day, "model328");
        if (existing.receipt) return recovery(existing);
        const auto executable = doc.contains("merger") ? path(doc, "merger") : default_merger(app);
        std::optional<pub::GapRegistry> registry;
        if (doc.contains("gap_registry")) {
            const auto& config = doc.at("gap_registry");
            registry = pub::GapRegistry{path(config, "path"), config.at("sha256").get<std::string>()};
        }
        const auto output = pub::merge_factor_sources(receipts,
            {day, doc.at("attempt").get<std::string>(), doc.at("codes").get<std::vector<std::string>>(),
             path(doc, "scratch_root"), executable, doc.at("business_wall_seconds").get<double>(),
             doc.at("scope_resource_observation"), registry, doc.value("defer_completion_timing", true)});
        receipts.accept(output);
        return recovery(receipts.recover(day, "model328"));
    }
    const auto source = doc.at("source").get<std::string>();
    if (op == "load") return receipt(receipts.load(day, source));
    if (op == "recover") return recovery(receipts.recover(day, source));
    const auto attempt = doc.at("attempt").get<std::string>();
    if (op == "state") {
        receipts.state(day, source, doc.at("status").get<std::string>(), attempt, doc.value("detail", Json::object()));
        return recovery(receipts.recover(day, source));
    }
    if (op == "publish-source") {
        auto existing = receipts.recover(day, source);
        if (existing.receipt) return recovery(existing);
        const auto output = pub::publish_source(receipts, {day, source, attempt, path(doc, "panel"),
             path(doc, "audit"), doc.at("rows").get<std::uint64_t>(), doc.at("acceptance"), doc.at("telemetry"),
             doc.at("scope_resource_observation")});
        const auto sha = receipts.accept(output);
        return recovery({pub::RecoveryState::accepted, pub::AcceptedReceipt{output, sha}, std::nullopt});
    }
    throw std::invalid_argument("unknown publication command");
}

int invoke(const std::vector<std::string>& args) {
    try {
#ifdef _WIN32
        if (_setmode(_fileno(stdin), _O_BINARY) < 0 || _setmode(_fileno(stdout), _O_BINARY) < 0)
            throw std::runtime_error("cannot select binary CLI streams");
#endif
        if (args.size() == 2 && args[1] == "--help") {
            std::cout << "sirui_object_publish COMMAND [REQUEST.json]\n"
                         "Commands: put verify stage state publish-source accept load recover merge-day finish-day durable-json\n"
                         "          publish-multicutoff-day verify-multicutoff-day recover-multicutoff-day read-multicutoff-slice\n"
                         "If no request path is supplied, the CLI reads the JSON object on standard input.\n";
            return 0;
        }
        require(args.size() == 2 || args.size() == 3, "usage: sirui_object_publish COMMAND [REQUEST.json]");
        std::ifstream file;
        if (args.size() == 3) {
            file.open(pub::detail::path_from_utf8(args[2]), std::ios::binary);
            if (!file) throw std::runtime_error("cannot open request");
        }
        std::string raw;
        pub::detail::copy_stream(args.size() == 3 ? static_cast<std::istream&>(file) : std::cin,
                                [&](std::string_view chunk) {
            if (chunk.size() > pub::detail::control_limit - raw.size()) throw std::runtime_error("request exceeds control byte limit");
            raw.append(chunk);
        });
        if (args[1] == "durable-json") {
            const auto request = nlohmann::ordered_json::parse(raw);
            pub::durable_json(pub::detail::path_from_utf8(request.at("path").get<std::string>()), request.at("document"));
            std::cout << "{}\n";
        } else {
            const auto result = execute(args[1], Json::parse(raw), pub::detail::path_from_utf8(args[0]));
            std::cout << pub::canonical_json(result) << '\n';
        }
        if (!std::cout) throw std::runtime_error("cannot write publication result");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
}  // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
    std::vector<std::string> args;
    for (int i = 0; i < argc; ++i) args.push_back(pub::detail::path_utf8(pub::fs::path(argv[i])));
    return invoke(args);
}
#else
int main(int argc, char** argv) {
    return invoke(std::vector<std::string>(argv, argv + argc));
}
#endif
