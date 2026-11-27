#include "../driver.hpp"
#include "../../../native/object_publication/tests/mock_s3.hpp"

#include <parquet/arrow/reader.h>

#include <bit>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <sys/wait.h>
#include <unistd.h>

namespace sse340::driver {
namespace {

constexpr std::string_view fixture_date = "2024-07-22";
constexpr std::array campaign_dates{"2024-07-22", "2024-07-23", "2024-07-24", "2024-07-25", "2024-07-26"};

Json json(const fs::path& path) { return Json::parse(read_bytes(path, 8 * mib)); }

Json sign(const fs::path& path) {
    return {{"path", path.string()}, {"sha256", pub::hash_file(path).sha256}};
}

void write(const fs::path& path, const Json& value) { pub::durable_bytes(path, value.dump() + "\n"); }

void replace_date(std::string& data, const std::string& date) {
    for (auto pos = data.find(fixture_date); pos != data.npos; pos = data.find(fixture_date, pos + date.size()))
        data.replace(pos, fixture_date.size(), date);
}

void prepare(const fs::path& root) {
    const auto base = json(root / "async.json");
    for (const auto mode : {"fast", "fallback"}) {
        auto cfg = base;
        cfg["driver_mode"] = "production-fast";
        cfg["fast_transport"] = std::string_view(mode) == "fast" ? "in-process" : "subprocess";
        if (std::string_view(mode) == "fast") {
            cfg["page_core"] = base.at("probe").at("dependencies").at(0);
            cfg.erase("probe");
            cfg.erase("merger");
        }
        cfg["scratch_root"] = (root / mode / "scratch").string();
        cfg["store"]["root"] = (root / mode / "objects").string();
        write(root / (std::string(mode) + ".json"), cfg);
    }

    auto public_qv = json(root / "fast.json");
    public_qv.erase("reference");
    public_qv["depth_mode"] = "public_qv";
    public_qv["scratch_root"] = (root / "public-qv/scratch").string();
    public_qv["store"]["root"] = (root / "public-qv/objects").string();
    write(root / "public-qv.json", public_qv);

    Json paths = Json::array();
    for (const std::string date : campaign_dates) {
        auto cfg = base;
        auto input = signed_json(root, base.at("input"));
        const auto target = root / "campaign" / date;
        fs::create_directories(target);
        cfg["date"] = date;
        cfg["scratch_root"] = (root / "campaign/scratch").string();
        cfg["store"]["root"] = (root / "campaign/objects").string();
        cfg["resources"]["query_workers"] = date == fixture_date ? 4 : 1;
        cfg["resources"]["page_bytes"] = 8 * mib;
        cfg["resources"]["pending_packet_bytes"] = 8 * mib;
        cfg["resources"]["fast_clock_bytes"] = 32 * mib;
        cfg["resources"]["heavy_rows"] = 80'000;
        if (date != fixture_date) cfg["reference"] = nullptr;
        auto& plan = input.at("plan");
        plan["date"] = date;
        plan["data_time_upper_bound"] = date + " 09:35:00";
        plan["range_priority_codes"] = {"600839"};
        for (auto& [table, source] : input.at("replay_tables").items()) {
            auto contents = read_bytes(resolve(root, source, "path"), 16 * mib);
            replace_date(contents, date);
            const auto file = target / (table + ".tsv");
            pub::durable_bytes(file, contents);
            source = sign(file);
        }
        const auto input_file = target / "input.json";
        write(input_file, input);
        cfg["input"] = sign(input_file);
        write(target / "day.json", cfg);
        if (paths.size() < 3) paths.push_back((target / "day.json").string());
    }
    write(root / "campaign.json", Json{{"schema_version", "sse340-driver-campaign-v1"}, {"attempt", "campaign"},
        {"days", paths}, {"heavy_workers", 2}, {"memory_bytes", 1500 * mib}, {"light_stock_max_rows", 256}});
}

void s3_campaign(const fs::path& root, const fs::path& driver) {
    test::MockS3 mock;
    require(setenv("AWS_ACCESS_KEY_ID", test::access_key, 1) == 0
        && setenv("AWS_SECRET_ACCESS_KEY", test::secret_key, 1) == 0
        && setenv("AWS_SESSION_TOKEN", test::session_token, 1) == 0, "cannot set loopback S3 fixture credentials");
    auto campaign = json(root / "campaign.json");
    campaign.erase("heavy_workers");
    campaign["memory_bytes"] = 94 * gib;
    campaign["prefetch_days"] = 1;
    const auto manifest = root / "loopback.json";
    const auto result_path = root / "loopback-result.json";
    const auto configure = [&](const std::string& prefix, const fs::path& baseline_core = {}) {
        campaign["days"] = Json::array();
        const bool pressure = prefix.starts_with("pressure");
        campaign["slots"] = pressure ? 10 : 16;
        campaign["prefetch_days"] = pressure ? 2 : 1;
        for (const auto* date : campaign_dates) {
            const auto dir = root / "campaign" / date;
            auto day = json(dir / "day.json");
            day["scratch_root"] = (root / "loopback-scratch").string();
            day["resources"].erase("graph_overrides");
            if (pressure) {
                day["resources"]["query_workers"] = 1;
                day["resources"]["heavy_rows"] = 0;
                // 模拟大页与频道钟的预留，实物仍使用小型回放。
                day["resources"]["page_bytes"] = 4 * gib;
                day["resources"]["pending_packet_bytes"] = 4 * gib;
                day["resources"]["fast_clock_bytes"] = 9 * gib;
            } else if (date == campaign_dates.back()) day["resources"]["query_workers"] = 16;
            if (!baseline_core.empty()) day["page_core"] = sign(baseline_core);
            day["store"] = {{"backend", "s3"}, {"endpoint", mock.endpoint()}, {"bucket", "a2mock"}, {"prefix", prefix}};
            write(dir / "loopback.json", day);
            campaign["days"].push_back((dir / "loopback.json").string());
        }
        write(manifest, campaign);
    };
    const auto run = [&](const fs::path& executable, bool delay = false, const fs::path& core = {}) {
        std::cout.flush();
        const auto pid = fork();
        require(pid >= 0, "cannot fork SSE campaign fixture");
        if (!pid) {
            if (!std::freopen(result_path.c_str(), "w", stdout)) _exit(126);
            if (!core.empty()) {
                const auto* original = std::getenv("LD_LIBRARY_PATH");
                const auto paths = core.parent_path().string() + (original ? ":" + std::string(original) : "");
                if (setenv("LD_LIBRARY_PATH", paths.c_str(), 1)) _exit(126);
            }
            if (delay)
                execl(executable.c_str(), executable.c_str(), "campaign", manifest.c_str(),
                    "--test-heavy-delay-ms", "650", "--test-io-delay-ms", "75", nullptr);
            else execl(executable.c_str(), executable.c_str(), "campaign", manifest.c_str(), nullptr);
            _exit(127);
        }
        int status;
        require(waitpid(pid, &status, 0) == pid && WIFEXITED(status), "SSE campaign fixture terminated");
        return WEXITSTATUS(status);
    };
    configure("sse");
    const auto missing = root / "campaign" / campaign_dates.back() / "loopback.json";
    auto last = json(missing);
    last.erase("reference");
    write(missing, last);
    pub::S3Options config;
    config.endpoint = mock.endpoint();
    config.bucket = "a2mock";
    config.access_key = test::access_key;
    config.secret_key = test::secret_key;
    config.session_token = test::session_token;
    auto store = pub::s3_store(std::move(config));
    const auto marker = [](const std::string& prefix, const std::string& date) {
        return prefix + "/day_receipts/" + date + "/model328/COMMIT.json";
    };
    const auto panel_key = [](const std::string& prefix, const std::string& date) {
        return prefix + "/model328/shards/date=" + date + ".parquet";
    };
    const auto clock_key = [](const std::string& prefix, const std::string& date, const Json& commit, const Json& artifact) {
        return prefix + "/clocks/" + date + "/" + commit.at("run_identity_sha256").get<std::string>() +
            "/" + fs::path(artifact.at("path").get<std::string>()).filename().string();
    };
    require(run(driver) == 1 && !store->head(marker("sse", std::string(fixture_date))),
        "campaign accepted a missing reference or published before preflight");
    last["reference"] = nullptr;
    write(missing, last);
    require(run(driver, true) == 0, "five-day delayed loopback S3 campaign failed");
    const auto result = json(result_path);
    write(root / "loopback-delayed-result.json", result);
    const auto& metrics = result.at("metrics");
    require(metrics.at("matching_pool_bytes") == 60 * gib && metrics.at("peak_matching_reserved_bytes") > 0
            && metrics.at("peak_reserved_bytes") <= 94 * gib,
        "five-day campaign did not use its bounded matching pool");
    require(metrics.at("source_score_overlap_ms") > 0 && metrics.at("source_extract_overlap_ms") > 0,
        "panel publication did not overlap next-date extraction and scoring");
    for (const auto& day : result.at("days"))
        require(day.at("run_profile").at("clock_score_overlap_ms") > 0,
            "channel publication did not overlap same-date scoring");
    require(run(driver) == 0 && json(result_path).at("metrics").at("scored_stocks") == 0,
        "five-day loopback S3 readback rescored an accepted date");

    configure("pressure");
    require(run(driver, true) == 0, "five-day shared-slot publication pressure fixture failed");
    const auto pressure = json(result_path);
    write(root / "loopback-pressure-result.json", pressure);
    const auto& pressure_metrics = pressure.at("metrics");
    require(pressure_metrics.at("memory_backpressure_waits") == 0 &&
        pressure_metrics.at("unused_clock_reservation_returned_bytes") > 44 * gib &&
        pressure_metrics.at("publication_exposed_ms").get<double>() < 500.0 * campaign_dates.size(),
        "five-day publication pressure exceeded the exposure or reservation bounds");
    for (const auto& day : pressure.at("days")) {
        const auto& profile = day.at("run_profile");
        require(profile.at("clock_score_overlap_ms") > 0 && profile.at("publication_exposed_ms") < 500.0,
            "delayed day lost same-date overlap or exceeded 500 ms of publication exposure");
    }
    const auto read_commit = [&](const std::string& prefix, const std::string& date) {
        auto bytes = pub::read_object(*store, marker(prefix, date), 4 * mib);
        require(bytes.has_value(), "missing loopback S3 COMMIT");
        auto commit = Json::parse(bytes->bytes);
        auto body = commit;
        body.erase("content_sha256");
        require(bytes->bytes == pub::canonical_json(commit) + "\n" &&
            digest(body) == commit.at("content_sha256").get<std::string>(), "loopback S3 COMMIT signature differs");
        require(commit.at("signed_factor_comparison") == (date == fixture_date),
            "S3 campaign did not preserve the requested signed-reference scope");
        return commit;
    };
    const auto read_bound = [&](const std::string& key, const Json& artifact) {
        auto object = pub::read_object(*store, key, 8 * mib);
        require(object && object->digest.sha256 == artifact.at("sha256").get<std::string>() &&
            object->digest.bytes == artifact.at("bytes").get<std::uint64_t>(),
            "loopback S3 artifact SHA-256 or byte count differs");
        return std::move(object->bytes);
    };
    const auto first = std::string(fixture_date);
    const auto first_commit = read_commit("sse", first);
    for (const std::string date : campaign_dates) {
        const auto commit = read_commit("sse", date);
        (void)read_bound(panel_key("sse", date), commit.at("panel"));
        for (const auto& binding : commit.at("clock_receipts"))
            for (const auto* role : {"payload", "manifest"})
                (void)read_bound(clock_key("sse", date, commit, binding.at(role)), binding.at(role));
    }

    if (const auto* baseline = std::getenv("SSE340_W45_BASELINE_DRIVER")) {
        const auto core = fs::path(baseline).parent_path() / "libsse340_page_core.so";
        configure("pressure-baseline", core);
        require(run(baseline, true, core) == 0, "pre-change five-day shared-slot pressure fixture failed");
        write(root / "loopback-pressure-baseline-result.json", json(result_path));
        for (const std::string date : campaign_dates) {
            const auto before = read_commit("pressure-baseline", date);
            const auto after = read_commit("pressure", date);
            require(read_bound(panel_key("pressure-baseline", date), before.at("panel")) ==
                read_bound(panel_key("pressure", date), after.at("panel")), "pressure fixture panel bytes differ");
            for (const auto& [channel, clocks] : before.at("clock_receipts").items()) {
                for (const auto* role : {"payload", "manifest"}) {
                    const auto& old_object = clocks.at(role);
                    const auto& new_object = after.at("clock_receipts").at(channel).at(role);
                    require(read_bound(clock_key("pressure-baseline", date, before, old_object), old_object) ==
                        read_bound(clock_key("pressure", date, after, new_object), new_object), "pressure fixture clock bytes differ");
                }
            }
        }
    }

    if (const auto* baseline = std::getenv("SSE340_E2_BASELINE_DRIVER")) {
        configure("serial");
        require(run(baseline, true) == 0, "pre-change loopback S3 campaign failed");
        const auto serial = json(result_path);
        write(root / "loopback-baseline-result.json", serial);
        std::size_t compared = 0;
        for (std::size_t i = 0; i < campaign_dates.size(); ++i) {
            const std::string date = campaign_dates[i];
            // The old receipt subtracts rounded elapsed sums. Allow its fractional-ns residual.
            require(serial.at("days").at(i).at("run_profile").at("clock_score_overlap_ms").get<double>() < 1e-6,
                "pre-change fixture unexpectedly overlaps clock publication and scoring");
            auto old_commit = read_commit("serial", date), new_commit = read_commit("sse", date);
            require(read_bound(panel_key("serial", date), old_commit.at("panel")) ==
                read_bound(panel_key("sse", date), new_commit.at("panel")), "baseline panel bytes differ");
            ++compared;
            for (const auto& [channel, clock] : old_commit.at("clock_receipts").items()) {
                auto& candidate = new_commit.at("clock_receipts").at(channel);
                for (const auto* role : {"payload", "manifest"}) {
                    const auto& old_artifact = clock.at(role);
                    auto& new_artifact = candidate.at(role);
                    require(read_bound(clock_key("serial", date, old_commit, old_artifact), old_artifact) ==
                        read_bound(clock_key("sse", date, new_commit, new_artifact), new_artifact),
                        "baseline clock bytes differ");
                    new_artifact["path"] = old_artifact.at("path");
                    ++compared;
                }
            }
            for (const auto* field : {"run_identity_sha256", "content_sha256"}) {
                old_commit.erase(field);
                new_commit.erase(field);
            }
            require(old_commit == new_commit, "baseline COMMIT differs beyond its executable identity and clock paths");
        }
        require(metrics.at("wall_seconds").get<double>() * 1.25 <
            serial.at("metrics").at("wall_seconds").get<double>(), "delayed campaign wall did not improve by at least 20%");
        std::cout << "Compared " << compared << " byte-identical data objects over five dates; "
            << "serial/async wall seconds " << serial.at("metrics").at("wall_seconds") << '/' << metrics.at("wall_seconds") << '\n';
    }

    const auto with_failure = [&](const std::string& prefix, const auto& inject) {
        configure(prefix);
        inject();
        require(run(driver) == 1, "campaign accepted a failed upload or readback: " + prefix);
        for (const auto* date : campaign_dates)
            require(!store->head(marker(prefix, date)), "campaign wrote COMMIT after a publication failure");
    };
    const auto& channel = first_commit.at("clock_receipts").at("1");
    with_failure("bad-clock-get", [&] {
        mock.corrupt_get_once("/a2mock/" + clock_key("bad-clock-get", first, first_commit, channel.at("payload")));
    });
    with_failure("bad-manifest-put", [&] {
        mock.fail_put_once("/a2mock/" + clock_key("bad-manifest-put", first, first_commit, channel.at("manifest")));
    });
    with_failure("bad-manifest-get", [&] {
        mock.corrupt_get_once("/a2mock/" + clock_key("bad-manifest-get", first, first_commit, channel.at("manifest")));
    });
    with_failure("bad-panel-get", [&] {
        // The mock matches the percent-encoded request target.
        mock.corrupt_get_once("/a2mock/bad-panel-get/model328/shards/date%3D" + first + ".parquet");
    });
    require(run(driver) == 0, "S3 campaign could not resume after a corrupt panel readback");
    require(run(driver) == 0 && json(result_path).at("metrics").at("scored_stocks") == 0,
        "S3 campaign could not reverify recovery after a corrupt panel readback");
    require(mock.signed_requests() > 0 && mock.auth_failures() == 0, "loopback S3 authentication failure");
    std::cout << "Five delayed dates, clock/manifest/panel fault rejection and recovery; "
        << "publication exposed " << metrics.at("publication_exposed_ms") << " ms, panel/next score overlap "
        << metrics.at("source_score_overlap_ms") << " ms, panel/next extraction overlap "
        << metrics.at("source_extract_overlap_ms") << " ms\n";
}

std::shared_ptr<arrow::Table> parquet_table(const fs::path& path) {
    const auto file = checked(arrow::io::ReadableFile::Open(path.string()));
    return checked(checked(parquet::arrow::OpenFile(file, arrow::default_memory_pool()))->ReadTable());
}

void parity(const fs::path& audit_path, const fs::path& fast_path) {
    const auto audit = parquet_table(audit_path);
    const auto fast = parquet_table(fast_path);
    require(audit->num_rows() == 6 && fast->num_rows() == 6 && audit->num_columns() == 342 &&
        audit->schema()->Equals(*fast->schema(), true), "6 x 340 Parquet dimensions, schema or pandas metadata differ");
    std::size_t finite = 0, missing = 0, negative_zero = 0, positive_zero = 0;
    for (int i = 0; i < audit->num_columns(); ++i) {
        const auto& left = audit->column(i);
        const auto& right = fast->column(i);
        if (i < 2) {
            require(left->Equals(*right), "Parquet stock-day row order or keys differ");
            continue;
        }
        for (int row = 0; row < audit->num_rows(); ++row) {
            const auto a = checked(left->GetScalar(row));
            const auto b = checked(right->GetScalar(row));
            require(a->is_valid == b->is_valid, "Parquet factor missing mask differs");
            if (!a->is_valid) {
                ++missing;
                continue;
            }
            const auto x = static_cast<const arrow::DoubleScalar&>(*a).value;
            const auto y = static_cast<const arrow::DoubleScalar&>(*b).value;
            require(std::isfinite(x) && std::bit_cast<std::uint64_t>(x) == std::bit_cast<std::uint64_t>(y),
                "Parquet factor value differs at " + std::to_string(row) + "/" + audit->field(i)->name());
            ++finite;
            negative_zero += x == 0 && std::signbit(x);
            positive_zero += x == 0 && !std::signbit(x);
        }
    }
    require(finite && missing && finite + missing == 6 * 340, "fixture must check observed and missing factors");
    std::cout << Json{{"stocks", 6}, {"factor_columns", 340}, {"finite_0_ulp", finite}, {"missing", missing},
        {"negative_zero", negative_zero}, {"positive_zero", positive_zero}, {"schema_and_pandas_metadata", true}}.dump() << '\n';
}

void signed_zero(const fs::path& root) {
    const auto scope = json(root / "async.json").at("scope");
    const auto names = signed_json(root, scope).at("columns").get<std::vector<std::string>>();
    ds::Codes codes{"600000", "600520", "600580", "600839", "601069", "601318"};
    std::vector<OpeningFactorRow> rows(codes.size());
    std::map<std::string, Json> legacy;
    for (std::size_t i = 0; i < codes.size(); ++i) {
        auto& row = rows[i];
        row.fill(NAN);
        row[0] = i % 2 ? -0.0 : 0.0;
        Json values = Json::array();
        for (const double value : row) values.push_back(std::isnan(value) ? Json(nullptr) : Json(value));
        legacy[codes[i]] = {{"result", {{"panels", {{"test", std::move(values)}}}}}};
    }
    const auto fast = root / "signed-zero-fast.parquet";
    const auto audit = root / "signed-zero-audit.parquet";
    const auto bytes = fast_parquet(std::string(fixture_date), codes, names, rows);
    pub::durable_bytes(fast, {reinterpret_cast<const char*>(bytes->data()), static_cast<std::size_t>(bytes->size())});
    write_parquet(audit, std::string(fixture_date), codes, legacy, "test", names, false);
    parity(audit, fast);
    for (const auto& path : {audit, fast}) {
        const auto table = parquet_table(path);
        for (std::size_t i = 0; i < codes.size(); ++i) {
            const auto value = checked(table->column(2)->GetScalar(i));
            require(value->is_valid && std::bit_cast<std::uint64_t>(static_cast<const arrow::DoubleScalar&>(*value).value) ==
                std::bit_cast<std::uint64_t>(rows[i][0]), "Parquet writer changed the sign of zero");
        }
    }
}

void public_qv_check(const fs::path& strict_path, const fs::path& public_path) {
    const auto strict = parquet_table(strict_path);
    const auto candidate = parquet_table(public_path);
    require(strict->num_rows() == candidate->num_rows() && strict->num_columns() == 342 &&
        candidate->num_columns() == 370, "public_qv panel dimensions differ");
    for (int col = 0; col < strict->num_columns(); ++col) {
        const auto& name = strict->field(col)->name();
        require(name == candidate->field(col)->name(), "public_qv reordered model factors");
        if (name.starts_with("dm")) continue;
        require(strict->column(col)->Equals(candidate->column(col)), "public_qv changed " + name);
    }
    const auto total = [&](const std::string& name) {
        const auto column = candidate->GetColumnByName(name);
        require(column && column->null_count() == 0, "missing public_qv diagnostic " + name);
        double value = 0;
        for (const auto& chunk : column->chunks()) {
            const auto& values = static_cast<const arrow::DoubleArray&>(*chunk);
            for (std::int64_t i = 0; i < values.length(); ++i) value += values.Value(i);
        }
        return value;
    };
    const auto orders = total("pure_t_orders");
    require(orders > 0 && total("pure_t_exhausted_orders") <= orders &&
        total("public_aggressiveness_orders_buy") + total("public_aggressiveness_orders_sell") == orders,
        "fixture must contain matching positive pure T populations");
}

void tamper_panel(const fs::path& path) {
    auto bytes = read_bytes(path, 8 * mib);
    require(!bytes.empty(), "empty panel fixture");
    bytes[bytes.size() / 2] ^= 1;
    pub::durable_bytes(path, bytes);
}

}  // namespace
}  // namespace sse340::driver

int main(int argc, char** argv) {
    using namespace sse340::driver;
    try {
        const std::string_view command(argc > 1 ? argv[1] : "");
        if (command == "prepare" && argc == 3) prepare(argv[2]);
        else if (command == "s3-campaign" && argc == 4) s3_campaign(argv[2], argv[3]);
        else if (command == "parity" && argc == 4) parity(argv[2], argv[3]);
        else if (command == "signed-zero" && argc == 3) signed_zero(argv[2]);
        else if (command == "public-qv" && argc == 4) public_qv_check(argv[2], argv[3]);
        else if (command == "tamper-panel" && argc == 3) tamper_panel(argv[2]);
        else throw std::invalid_argument("unknown SSE E2 check command");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
