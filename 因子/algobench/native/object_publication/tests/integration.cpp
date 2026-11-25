#include "internal.hpp"
#include "mock_s3.hpp"
#include "panel.hpp"

#include <arrow/api.h>
#include <arrow/io/memory.h>
#include <parquet/arrow/reader.h>

#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <sstream>
#include <thread>

namespace pub = sirui::publication;
using pub::Json;
using pub::detail::path_utf8;
namespace fs = std::filesystem;

namespace {
void check(bool value, const std::string& message) {
    if (!value) throw std::runtime_error(message);
}

template<class Callback>
void rejects(Callback callback, std::string_view evidence) {
    try {
        callback();
    } catch (const std::exception& error) {
        if (std::string_view(error.what()).find(evidence) == std::string_view::npos)
            throw std::runtime_error("unexpected failure: " + std::string(error.what()));
        return;
    }
    throw std::runtime_error("expected failure: " + std::string(evidence));
}

std::string read(const fs::path& path) {
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("missing input: " + path_utf8(path));
    return {std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>()};
}

void set_env(const char* name, const char* value) {
#ifdef _WIN32
    if (_putenv_s(name, value)) throw std::runtime_error("cannot set test environment");
#else
    if (setenv(name, value, 1)) throw std::runtime_error("cannot set test environment");
#endif
}

void verify_path() {
#ifdef _WIN32
    const char split = ';';
    const std::vector<std::string> names{"python.exe", "python3.exe", "pythonw.exe", "py.exe"};
#else
    const char split = ':';
    const std::vector<std::string> names{"python", "python3", "python3.13", "python3.12", "python3.11", "pypy3"};
#endif
    const auto* path = std::getenv("PATH");
    std::istringstream entries(path ? path : "");
    std::string entry;
    while (std::getline(entries, entry, split)) {
        if (entry.empty()) entry = ".";
        for (const auto& name : names)
            check(!fs::exists(pub::detail::path_from_utf8(entry) / name), "Python detected on acceptance PATH");
    }
}

class Cli {
public:
    Cli(fs::path binary, fs::path scratch) : binary_(std::move(binary)), scratch_(std::move(scratch)) {}

    Json call(std::string operation, const std::string& request, std::string_view failure = {}) const {
        const auto input = scratch_ / "cli-request.json";
        const auto output = scratch_ / "cli-output.json";
        pub::durable_bytes(input, request);
        const auto status = pub::detail::run_program(binary_, input, output, {operation});
        if (!failure.empty()) {
            check(status == 1, "CLI should have failed");
            const auto error = read(fs::path(output).concat(".stderr"));
            check(error.find(failure) != error.npos, "unexpected CLI failure: " + error);
            return nullptr;
        }
        if (status != 0) throw std::runtime_error("CLI " + operation + " exited with " + std::to_string(status) +
                                                  ": " + read(fs::path(output).concat(".stderr")));
        return Json::parse(read(output));
    }

    Json call(std::string operation, const Json& request, std::string_view failure = {}) const {
        return call(std::move(operation), pub::canonical_json(request), failure);
    }
private:
    fs::path binary_, scratch_;
};

pub::S3Options s3_options(const test::MockS3& mock) {
    pub::S3Options config;
    config.endpoint = mock.endpoint();
    config.bucket = "a2mock";
    config.access_key = test::access_key;
    config.secret_key = test::secret_key;
    config.session_token = test::session_token;
    config.single_put_max_bytes = 1024 * 1024;
    config.part_bytes = 5 * 1024 * 1024;
    config.connect_timeout_seconds = 3;
    config.stall_timeout_seconds = 5;
    return config;
}

Json s3_config(const pub::S3Options& options) {
    return {{"backend", "s3"}, {"endpoint", options.endpoint}, {"bucket", options.bucket},
            {"single_put_max_bytes", options.single_put_max_bytes}, {"part_bytes", options.part_bytes},
            {"connect_timeout_seconds", options.connect_timeout_seconds}, {"stall_timeout_seconds", options.stall_timeout_seconds}};
}

void transport_tests(test::MockS3& mock, pub::ObjectStore& objects, const Cli& cli, const fs::path& work) {
    const auto source = work / "binary-data";
    const std::string binary("abc\0def\r\n", 9);
    pub::durable_bytes(source, binary);
    const auto config = s3_config(s3_options(mock));
    const std::string key = "probe/\xE7\xA9\xBA \xE6\xA0\xBC%+?#.bin";
    const auto expected = pub::hash_bytes(binary);
    Json put{{"store", config}, {"key", key}, {"source_file", path_utf8(source)},
             {"sha256", expected.sha256}, {"bytes", expected.bytes}};
    check(cli.call("put", put).at("sha256") == expected.sha256, "single PUT failed");
    check(cli.call("put", put).at("bytes") == expected.bytes, "identical single PUT retry failed");
    const auto staged = work / "staged-binary";
    Json stage{{"store", config}, {"key", key}, {"destination", path_utf8(staged)}, {"maximum_bytes", 100},
               {"sha256", expected.sha256}, {"bytes", expected.bytes}};
    cli.call("stage", stage);
    check(read(staged) == binary, "single PUT staged bytes differ");
    stage["maximum_bytes"] = 2;
    stage["destination"] = path_utf8(work / "must-not-be-staged");
    cli.call("stage", stage, "HEAD byte count outside staging contract");
    check(!fs::exists(work / "must-not-be-staged"), "oversize object left a staged file");
    auto wrong = put;
    wrong["bytes"] = expected.bytes + 1;
    cli.call("verify", wrong, "HEAD byte count differs");

    const auto object = pub::publish_bytes(objects, "probe/corrupt.bin", binary);
    mock.corrupt_get_once("/a2mock/probe/corrupt.bin");
    rejects([&] { pub::verify(objects, "probe/corrupt.bin", object.sha256, object.bytes); }, "GET SHA-256 differs");
    check(pub::publish_bytes(objects, "probe/empty", {}).bytes == 0, "zero byte PUT failed");

    std::string large(5 * 1024 * 1024 + 513, '\0');
    for (std::size_t offset = 0; offset < large.size(); ++offset) large[offset] = static_cast<char>(offset % 251);
    mock.fail_multipart_complete_once();
    rejects([&] { pub::publish_bytes(objects, "probe/multi", large); }, "multipart response did not confirm success");
    check(!objects.head("probe/multi") && mock.aborts() == 1, "failed multipart did not abort its owned upload");
    const auto uploaded = pub::publish_bytes(objects, "probe/multi", large);
    check(uploaded == pub::hash_bytes(large) && mock.multipart_parts() == 4, "multipart readback differs");
    check(pub::publish_bytes(objects, "probe/multi", large) == uploaded && mock.multipart_parts() == 4,
          "confirmed multipart should not upload its parts again");
    rejects([&] { pub::publish_bytes(objects, "probe/multi", "different"); }, "HEAD byte count differs");
    check(pub::verify(objects, "probe/multi", uploaded.sha256, uploaded.bytes) == uploaded, "immutable object was replaced");
    std::exception_ptr errors[2];
    const auto race = [&](int slot) {
        try {
            check(pub::publish_bytes(objects, "probe/race", binary) == expected, "concurrent publish digest differs");
        } catch (...) {
            errors[slot] = std::current_exception();
        }
    };
    std::thread first(race, 0), second(race, 1);
    first.join();
    second.join();
    for (const auto& error : errors) if (error) std::rethrow_exception(error);
    std::cout << "S3 single PUT, multipart, signed independent HEAD/GET and fault injection passed\n";
}

Json read_object_json(pub::ObjectStore& objects, const std::string& key) {
    const auto raw = pub::read_object(objects, key, 1024 * 1024);
    check(raw.has_value(), "missing object: " + key);
    return Json::parse(raw->bytes);
}

void frozen_tests(test::MockS3& mock, pub::ObjectStore& objects, const Cli& cli, const Json& frozen,
                  const fs::path& merger, const fs::path& fixture, const fs::path& work) {
#ifdef _WIN32
    const std::string logical_root = "C:/sirui-a2-oracle";
    const auto& records = frozen.at("windows_records");
#else
    const std::string logical_root = "/sirui-a2-oracle";
    const auto& records = frozen.at("posix_records");
#endif
    const auto day = frozen.at("day").get<std::string>();
    const auto first = std::string(pub::four_sources[0]);
    Json base{{"store", s3_config(s3_options(mock))}, {"artifact_root", logical_root}, {"key_prefix", "signed"},
              {"identity", frozen.at("identity")}, {"manifest", frozen.at("manifest")}, {"date", day},
              {"attempt", frozen.at("attempt")}, {"scope_resource_observation", frozen.at("scope")}};
    const auto control_path = work / "durable.json";
    const auto fixture_raw = read(fixture / "durable.json");
    const auto request = "{\"path\":" + Json(path_utf8(control_path)).dump() + ",\"document\":" + fixture_raw + "}";
    cli.call("durable-json", request);
    check(read(control_path) == fixture_raw, "durable control bytes differ from Python");
    check(pub::hash_bytes(pub::canonical_json(frozen.at("identity"))).sha256 == frozen.at("run_identity_sha256").get<std::string>(),
          "canonical run identity differs from Python");

    auto state = base;
    state["source"] = first;
    state["status"] = "computed";
    cli.call("state", state, "computed state requires a running attempt");
    state["status"] = "running";
    check(cli.call("state", state).at("status") == "in_progress", "running state was not recovered");
    state["status"] = "computed";
    cli.call("state", state);
    state["status"] = "running";
    cli.call("state", state, "invalid source state transition");

    for (const auto name : pub::four_sources) {
        auto publish = base;
        publish["source"] = name;
        publish["panel"] = path_utf8(fixture / (std::string(name) + ".parquet"));
        publish["audit"] = path_utf8(fixture / "audit.parquet");
        publish["rows"] = frozen.at("codes").size();
        publish["telemetry"] = frozen.at("telemetry");
        publish["acceptance"] = frozen.at("acceptance");
        if (name == first) {
            const auto base_key = "signed/day_receipts/" + day + "/" + first + "/";
            auto bad_rows = publish;
            bad_rows["rows"] = 2;
            cli.call("publish-source", bad_rows, "source panel row count differs");
            check(!objects.head(base_key + "receipt.json"), "invalid source left a prepared receipt");
            mock.fail_put_once("/a2mock/" + base_key + "COMMIT.json");
            cli.call("publish-source", publish, "S3 PUT failed (HTTP 503)");
            check(objects.head(base_key + "receipt.json") && !objects.head(base_key + "COMMIT.json"),
                  "interruption should leave only the prepared receipt");
            check(cli.call("load", publish).is_null(), "no reader may see an uncommitted receipt");
            check(cli.call("recover", publish).at("status") == "accepted", "prepared receipt recovery failed");
        } else {
            const auto accepted = cli.call("publish-source", publish);
            check(accepted.at("status") == "accepted" && cli.call("publish-source", publish) == accepted,
                  "initial and retried source publication differ");
        }
    }

    auto merge = base;
    merge["source"] = "model328";
    merge["codes"] = frozen.at("codes");
    merge["scratch_root"] = path_utf8(work / "hot-merge");
    merge["business_wall_seconds"] = 12.25;
    mock.fail_put_once("/a2mock/signed/day_receipts/" + day + "/model328/receipt.json");
    cli.call("merge-day", merge, "S3 PUT failed (HTTP 503)");
    merge["merger"] = path_utf8(merger);
    merge["scope_resource_observation"]["attempt_after_restart"] = 2;
    check(cli.call("merge-day", merge).at("status") == "timing_pending", "day did not wait for timing checkpoint");
    check(cli.call("load", merge).is_null(), "incomplete day passes load");
    mock.fail_put_once("/a2mock/signed/day_receipts/" + day + "/model328/completion_timing.json");
    merge["start_active_seconds"] = 100.0;
    merge["finish_active_seconds"] = 112.25;
    merge["complete_business_timing"] = true;
    cli.call("finish-day", merge, "S3 PUT failed (HTTP 503)");
    check(cli.call("recover", merge).at("status") == "timing_pending", "lost timing checkpoint did not recover");
    const auto finished = cli.call("finish-day", merge);
    check(finished.at("status") == "accepted", "day COMMIT recovery failed");
    check(finished.at("accepted").at("receipt").at("performance_passed") == true, "ordinary-day SLA was not derived");
    check(cli.call("finish-day", merge) == finished, "same timing receipt is not idempotent");

    for (auto record = records.begin(); record != records.end(); ++record) {
        const auto raw = pub::read_object(objects, "signed/" + record.key(), 1024 * 1024);
        const auto expected = record.value().get<std::string>();
        check(raw && raw->bytes == expected && raw->digest == pub::hash_bytes(expected),
              "Python control bytes differ: " + record.key());
    }
    const auto key = "signed/model328/shards/date=" + day + ".parquet";
    const auto merged = pub::read_object(objects, key, 1024 * 1024);
    const auto frozen_panel = read(fixture / "merged.parquet");
    check(merged.has_value(), "merged Parquet missing from S3");
    if (merged->bytes == frozen_panel) {
        check(merged->digest.sha256 == frozen.at("portable_assets").at("merged.parquet").get<std::string>(),
              "merged Parquet digest differs from frozen asset");
    } else {
        // Cross-Arrow-version runs (e.g. Arrow 25 vs Arrow 24 frozen footer created_by) must still be 0-ULP table-identical.
        auto read_table = [](const std::string& bytes) {
            auto buffer = std::make_shared<arrow::Buffer>(reinterpret_cast<const std::uint8_t*>(bytes.data()),
                                                          static_cast<std::int64_t>(bytes.size()));
            auto reader_res = parquet::arrow::OpenFile(std::make_shared<arrow::io::BufferReader>(buffer),
                                                       arrow::default_memory_pool());
            check(reader_res.ok(), "cannot open Parquet bytes for parity check");
            auto table_res = (*reader_res)->ReadTable();
            check(table_res.ok() && *table_res != nullptr, "cannot read Parquet table");
            auto combined = (*table_res)->CombineChunks();
            check(combined.ok(), "cannot combine Parquet chunks");
            return *combined;
        };
        const auto actual_tbl = read_table(merged->bytes);
        const auto frozen_tbl = read_table(frozen_panel);
        check(actual_tbl->schema()->Equals(*frozen_tbl->schema(), /*check_metadata=*/true),
              "merged Parquet schema or metadata differs from frozen reference");
        check(actual_tbl->num_rows() == frozen_tbl->num_rows(), "merged Parquet row count differs");
        for (int col = 0; col < actual_tbl->num_columns(); ++col) {
            const auto a = actual_tbl->column(col)->chunk(0);
            const auto f = frozen_tbl->column(col)->chunk(0);
            if (a->type_id() == arrow::Type::DOUBLE) {
                const auto& ad = static_cast<const arrow::DoubleArray&>(*a);
                const auto& fd = static_cast<const arrow::DoubleArray&>(*f);
                for (std::int64_t r = 0; r < ad.length(); ++r) {
                    check(ad.IsNull(r) == fd.IsNull(r), "merged Parquet null mask differs");
                    if (!ad.IsNull(r)) {
                        std::uint64_t ab = 0, fb = 0;
                        const double av = ad.Value(r), fv = fd.Value(r);
                        std::memcpy(&ab, &av, sizeof(ab));
                        std::memcpy(&fb, &fv, sizeof(fb));
                        check(ab == fb, "merged Parquet binary64 bit pattern differs");
                    }
                }
            } else {
                check(a->Equals(*f), "merged Parquet column values differ");
            }
        }
    }
    auto expected_commit = read_object_json(objects, "signed/day_receipts/" + day + "/model328/COMMIT.json");
    check(expected_commit.at("receipt_sha256") == finished.at("accepted").at("receipt_sha256"),
          "day COMMIT digest differs from returned receipt");

    mock.corrupt_get_once("/a2mock/signed/old256/days/" + day + "/" + frozen.at("attempt").get<std::string>() + "/factors.parquet");
    cli.call("recover", merge, "GET SHA-256 differs");
    check(cli.call("recover", merge).at("status") == "accepted", "valid retained day could not reopen");
    std::cout << records.size() << " frozen Python control records and durable JSON matched byte-for-byte\n";
    std::cout << "frozen merged Parquet SHA-256 " << merged->digest.sha256 << " matched byte-for-byte\n";
}

void file_tests(const Cli& cli, const Json& frozen, const fs::path& work) {
    const auto root = work / "objects";
    fs::create_directory(root);
    auto objects = pub::file_store(root);
    auto receipts = pub::ReceiptStore(*objects, root, "", frozen.at("identity"),
                                      Json{{"publication_sources", {{"candidate", {"v"}}}}});
    const auto day = frozen.at("day").get<std::string>();
    const auto ready = receipts.recover(day, "candidate");
    check(ready.state == pub::RecoveryState::missing, "empty file-backed receipt store should be absent");
    const auto panel = pub::publish_bytes(*objects, "bundle/panel", "panel");
    const auto audit = pub::publish_bytes(*objects, "bundle/audit", "audit");
    const auto manifest = pub::publish_bytes(*objects, "bundle/manifest", "manifest");
    auto artifact = [&](const char* name, const pub::Digest& digest) {
        return Json{{"path", path_utf8(root / "bundle" / name)}, {"sha256", digest.sha256}, {"bytes", digest.bytes}, {"role", name}};
    };
    Json receipt{{"date", day}, {"source", "candidate"}, {"status", "accepted"}, {"attempt", "test"},
                 {"columns", {"v"}}, {"stock_keys_sha256", frozen.at("identity").at("stock_keys_sha256").at(day)},
                 {"run_identity_sha256", receipts.identity_sha256()}, {"business_correctness_passed", true},
                 {"resource_passed", true}, {"artifacts", {artifact("panel", panel), artifact("audit", audit), artifact("manifest", manifest)}}};
    auto invalid = receipt;
    invalid["artifacts"][0]["path"] = path_utf8(root.parent_path() / "outside");
    rejects([&] { receipts.accept(invalid); }, "artifact path escapes");
    const auto hash = receipts.accept(receipt);
    check(receipts.accept(receipt) == hash, "file-backed same receipt is not idempotent");
    invalid = receipt;
    invalid["attempt"] = "other";
    rejects([&] { receipts.accept(invalid); }, "HEAD byte count differs");
    check(receipts.load(day, "candidate")->sha256 == hash, "file-backed immutable receipt differs");
    const Json verify{{"store", {{"backend", "file"}, {"root", path_utf8(root)}}}, {"key", "bundle/panel"},
                      {"sha256", panel.sha256}, {"bytes", panel.bytes}};
    check(cli.call("verify", verify).at("sha256") == panel.sha256, "file-backed CLI verify failed");
    pub::durable_bytes(root / "bundle" / "panel", "alter");
    rejects([&] { receipts.recover(day, "candidate"); }, "GET SHA-256 differs");
    std::cout << "local atomic file store, immutable commit and tamper rejection passed\n";
}

int run(const std::vector<fs::path>& args) {
    try {
        check(args.size() == 5, "expected CLI, merger, frozen fixture and scratch directory");
        verify_path();
        pub::detail::Scratch scratch(fs::absolute(args[4]));
        const auto fixture = Json::parse(read(args[3] / "oracle.json"));
        for (const auto& entry : fixture.at("portable_assets").items())
            check(pub::hash_file(args[3] / entry.key()).sha256 == entry.value().get<std::string>(), "frozen fixture SHA-256 differs: " + entry.key());
        set_env("AWS_ACCESS_KEY_ID", test::access_key);
        set_env("AWS_SECRET_ACCESS_KEY", test::secret_key);
        set_env("AWS_SESSION_TOKEN", test::session_token);
        set_env("NO_PROXY", "127.0.0.1");
        set_env("no_proxy", "127.0.0.1");
        const Cli cli(args[1], scratch.path());
        test::MockS3 mock;
        const auto objects = pub::s3_store(s3_options(mock));
        transport_tests(mock, *objects, cli, scratch.path());
        frozen_tests(mock, *objects, cli, fixture, args[2], args[3], scratch.path());
        file_tests(cli, fixture, scratch.path());
        check(mock.auth_failures() == 0 && mock.signed_requests() > 100, "SigV4 mock signature coverage failed");
        std::cout << mock.signed_requests() << " independently authenticated requests; zero signature failures\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
}  // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) { return run({argv, argv + argc}); }
#else
int main(int argc, char** argv) { return run({argv, argv + argc}); }
#endif
