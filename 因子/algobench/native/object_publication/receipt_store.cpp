#include "receipt_store.hpp"
#include "internal.hpp"

#include <algorithm>
#include <cmath>
#include <set>

namespace sirui::publication {
namespace {
using detail::require;

std::string field(const Json& document, const char* key) {
    return document.at(key).get<std::string>();
}

bool flag(const Json& document, const char* key) {
    const auto found = document.find(key);
    return found != document.end() && found->is_boolean() && found->get<bool>();
}

bool safe_identifier(std::string_view text) {
    constexpr std::string_view alnum = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
    return !text.empty() && alnum.find(text.front()) != alnum.npos &&
           text.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-") == text.npos;
}

bool valid_date(std::string_view day) {
    return day.size() == 10 && day[4] == '-' && day[7] == '-' &&
           day.substr(0, 4).find_first_not_of("0123456789") == day.npos &&
           day.substr(5, 2).find_first_not_of("0123456789") == day.npos &&
           day.substr(8, 2).find_first_not_of("0123456789") == day.npos;
}

bool contains(const Json& array, std::string_view value) {
    return std::find(array.begin(), array.end(), Json(value)) != array.end();
}

bool below(const fs::path& root, const fs::path& candidate) {
    auto matched = std::mismatch(root.begin(), root.end(), candidate.begin(), candidate.end());
    return matched.first == root.end() && matched.second != candidate.end();
}

std::string attempt_key(std::string_view attempt, std::string_view day, std::string_view source) {
    return "attempts/" + std::string(attempt) + "/source_states/" + std::string(day) + "/" +
           std::string(source) + ".json";
}

bool transition(std::string_view previous, std::string_view next) {
    if (previous == "pending") return next == "running" || next == "failed";
    if (previous == "running") return next == "computed" || next == "failed";
    return previous == "computed" && next == "failed";
}

std::optional<std::uint64_t> artifact_size(const Json& artifact) {
    const auto found = artifact.find("bytes");
    if (found == artifact.end()) return std::nullopt; // Older manifests recorded only SHA-256.
    require(found->is_number_unsigned() || (found->is_number_integer() && found->get<std::int64_t>() >= 0),
            "invalid artifact byte count");
    return found->get<std::uint64_t>();
}

}  // namespace

ReceiptStore::ReceiptStore(ObjectStore& storage, fs::path artifact_root, std::string key_prefix,
                           Json identity, Json feature_manifest)
    : storage_(storage), artifact_root_(std::move(artifact_root)), prefix_(std::move(key_prefix)),
      identity_(std::move(identity)), manifest_(std::move(feature_manifest)),
      identity_hash_(hash_bytes(canonical_json(identity_)).sha256) {
    require(artifact_root_.is_absolute(), "receipt artifact root must be absolute");
    artifact_root_ = artifact_root_.lexically_normal();
    if (artifact_root_.filename().empty() && artifact_root_ != artifact_root_.root_path())
        artifact_root_ = artifact_root_.parent_path();
    if (!prefix_.empty()) detail::validate_key(prefix_);
    require(identity_.at("canonical_dates").is_array() && identity_.at("priority_dates").is_array() &&
            identity_.at("stock_keys_sha256").is_object(), "invalid receipt run identity");
    std::set<std::string> dates;
    for (const auto& date : identity_.at("canonical_dates")) {
        const auto day = date.get<std::string>();
        require(valid_date(day) && dates.insert(day).second &&
                detail::is_sha256(field(identity_.at("stock_keys_sha256"), day.c_str())), "invalid date or stock identity");
    }
    for (const auto& day : identity_.at("priority_dates"))
        require(dates.count(day.get<std::string>()) == 1, "priority date lies outside the run identity");

    if (manifest_.contains("publication_sources")) {
        const auto& sources = manifest_.at("publication_sources");
        require(sources.is_object() && !sources.empty() && !manifest_.contains("features"),
                "invalid independent source column manifest");
        for (auto entry = sources.begin(); entry != sources.end(); ++entry) {
            require(safe_identifier(entry.key()) && entry.key() != "model328", "invalid independent source name");
            auto names = entry->get<std::vector<std::string>>();
            require(!names.empty() && std::set<std::string>(names.begin(), names.end()).size() == names.size(),
                    "independent source columns must be nonempty and unique");
            columns_.emplace(entry.key(), std::move(names));
        }
    } else {
        for (auto source : four_sources) columns_.emplace(source, std::vector<std::string>{});
        require(manifest_.at("features").is_array(), "invalid four-source feature manifest");
        auto& model = columns_["model328"];
        for (const auto& feature : manifest_.at("features")) {
            const auto source = field(feature, "source");
            require(source != "model328" && columns_.count(source) == 1, "unknown four-source feature");
            columns_.at(source).push_back(field(feature, "original_column"));
            model.push_back(field(feature, "model_column"));
        }
        for (const auto& [source, names] : columns_) {
            if (names.empty() || std::set<std::string>(names.begin(), names.end()).size() != names.size())
                throw std::invalid_argument("missing or duplicate columns for " + source);
        }
    }
}

const std::vector<std::string>& ReceiptStore::columns(std::string_view source) const {
    const auto found = columns_.find(source);
    if (found == columns_.end()) throw std::invalid_argument("receipt source lies outside the feature manifest");
    return found->second;
}

std::string ReceiptStore::base(std::string_view day, std::string_view source) const {
    require(valid_date(day) && contains(identity_.at("canonical_dates"), day), "receipt date lies outside run identity");
    columns(source);
    return "day_receipts/" + std::string(day) + "/" + std::string(source) + "/";
}

std::string ReceiptStore::object_key(std::string_view relative) const {
    detail::validate_key(relative);
    return prefix_.empty() ? std::string(relative) : prefix_ + "/" + std::string(relative);
}

fs::path ReceiptStore::artifact_path(std::string_view relative) const {
    detail::validate_key(relative);
    const auto path = detail::path_from_utf8(relative);
    require(!path.has_root_path(), "artifact path escapes receipt root");
    return artifact_root_ / path;
}

std::string ReceiptStore::artifact_key(const fs::path& path) const {
    const auto normalized = path.lexically_normal();
    require(path.is_absolute() && below(artifact_root_, normalized), "artifact path escapes receipt root");
    return object_key(detail::path_utf8(normalized.lexically_relative(artifact_root_)));
}

std::optional<Json> ReceiptStore::read_json(std::string_view relative) {
    const auto raw = detail::read_control(storage_, object_key(relative));
    if (!raw) return std::nullopt;
    return Json::parse(raw->bytes);
}

Digest ReceiptStore::write_json(std::string_view relative, const Json& document, WriteMode mode) {
    const auto raw = canonical_json(document) + "\n";
    require(raw.size() <= detail::control_limit, "receipt exceeds control byte limit");
    return publish_bytes(storage_, object_key(relative), raw, mode);
}

Digest ReceiptStore::publish_artifact(std::string_view relative, const fs::path& source, std::optional<Digest> expected) {
    return publish_file(storage_, object_key(relative), source, WriteMode::create_only, std::move(expected));
}

void ReceiptStore::state(std::string_view day, std::string_view source, std::string_view status,
                         std::string_view attempt, Json details) {
    const auto path = base(day, source);
    require(safe_identifier(attempt) && details.is_object(), "invalid attempt identity or state detail");
    require(status == "pending" || status == "running" || status == "computed" || status == "failed",
            "accepted state requires a verified receipt");
    if (storage_.head(object_key(path + "COMMIT.json")) || storage_.head(object_key(path + "receipt.json")))
        throw Conflict("a prepared or committed receipt must be recovered");
    Json document{{"date", day}, {"source", source}, {"status", status}, {"attempt", attempt},
                  {"run_identity_sha256", identity_hash_}};
    for (auto item = details.begin(); item != details.end(); ++item) {
        require(!document.contains(item.key()), "state detail replaces reserved identity field");
        document[item.key()] = item.value();
    }
    const auto attempt_path = attempt_key(attempt, day, source);
    const auto previous = read_json(attempt_path);
    if (previous) {
        require(field(*previous, "date") == day && field(*previous, "source") == source &&
                field(*previous, "attempt") == attempt && previous->at("run_identity_sha256") == identity_hash_,
                "attempt state identity differs");
        const auto prior = field(*previous, "status");
        require(*previous == document || transition(prior, status), "invalid source state transition");
    } else {
        require(status != "computed", "computed state requires a running attempt");
    }
    write_json(attempt_path, document, WriteMode::replace);
    write_json(path + "state.json", document, WriteMode::replace);
}

void ReceiptStore::verify_artifacts(const Json& receipt) {
    for (const auto& artifact : receipt.at("artifacts")) {
        const auto key = artifact_key(detail::path_from_utf8(field(artifact, "path")));
        verify(storage_, key, field(artifact, "sha256"), artifact_size(artifact));
    }
}

void ReceiptStore::validate(const Json& receipt, bool check_artifacts) {
    const auto day = field(receipt, "date");
    const auto source = field(receipt, "source");
    base(day, source);
    require(safe_identifier(field(receipt, "attempt")) && receipt.at("status") == "accepted" &&
            receipt.at("run_identity_sha256") == identity_hash_, "accepted source identity/status differs");
    require(receipt.at("columns") == Json(columns(source)) &&
            receipt.at("stock_keys_sha256") == identity_.at("stock_keys_sha256").at(day),
            "receipt columns or stock-day coverage differs");
    require(flag(receipt, "business_correctness_passed") && flag(receipt, "resource_passed"),
            "source correctness/resource acceptance is missing");
    require(receipt.at("artifacts").is_array(), "receipt artifacts must be an array");

    std::set<std::string> paths;
    std::map<std::string, int> roles;
    for (const auto& artifact : receipt.at("artifacts")) {
        const auto key = artifact_key(detail::path_from_utf8(field(artifact, "path")));
        require(paths.insert(key).second && detail::is_sha256(field(artifact, "sha256")),
                "duplicate artifact path or invalid SHA-256");
        ++roles[field(artifact, "role")];
        artifact_size(artifact);
    }
    require(roles["panel"] == 1 && roles["audit"] >= 1 && roles["manifest"] == 1,
            "receipt requires one panel, at least one audit, and one manifest");

    if (source == "model328") {
        const bool pressure = contains(identity_.at("priority_dates"), day);
        const auto& wall = receipt.at("business_wall_seconds");
        require(wall.is_number() && wall.get<double>() > 0 && std::isfinite(wall.get<double>()) &&
                receipt.at("date_class") == (pressure ? "pressure" : "ordinary"),
                "merged day timing/classification differs");
        if (pressure) {
            require(receipt.at("performance_target_kind") == "best_effort", "pressure day requires best effort");
        } else if (flag(receipt, "requires_completion_timing") && !receipt.contains("completion_timing")) {
            require(receipt.at("performance_passed").is_null(), "day performance is pending durable timing");
        } else {
            const bool performance = wall.get<double>() <= 300 &&
                                     receipt.value("complete_business_timing", true);
            require(receipt.at("performance_passed") == performance, "ordinary day performance result differs");
        }
        const auto& binding = receipt.at("source_receipts");
        require(binding.is_object() && binding.size() == 4, "merged day requires four source receipt digests");
        for (const auto name : four_sources) {
            const auto accepted = raw_receipt(day, name, true);
            require(accepted && binding.at(std::string(name)) == accepted->sha256,
                    "merged day source receipt binding differs");
            validate(accepted->document, check_artifacts);
        }
    }
    if (check_artifacts) verify_artifacts(receipt);
}

std::optional<AcceptedReceipt> ReceiptStore::raw_receipt(std::string_view day, std::string_view source,
                                                        bool committed_only, bool* committed) {
    const auto path = base(day, source);
    const auto marker = read_json(path + "COMMIT.json");
    if (committed) *committed = marker.has_value();
    if (!marker && committed_only) return std::nullopt;
    const auto raw = detail::read_control(storage_, object_key(path + "receipt.json"));
    if (!raw && !marker) return std::nullopt;
    require(raw && (!marker || (marker->at("run_identity_sha256") == identity_hash_ &&
                marker->at("receipt_sha256") == raw->digest.sha256)), "receipt COMMIT hash/identity differs");
    auto receipt = Json::parse(raw->bytes);
    require(field(receipt, "date") == day && field(receipt, "source") == source, "receipt key differs");
    return AcceptedReceipt{std::move(receipt), raw->digest.sha256};
}

void ReceiptStore::seal(const AcceptedReceipt& receipt) {
    const auto day = field(receipt.document, "date");
    const auto source = field(receipt.document, "source");
    write_json(base(day, source) + "COMMIT.json",
        Json{{"receipt_sha256", receipt.sha256}, {"run_identity_sha256", identity_hash_}}, WriteMode::create_only);
}

void ReceiptStore::mark_accepted(const AcceptedReceipt& receipt) {
    const auto day = field(receipt.document, "date");
    const auto source = field(receipt.document, "source");
    const auto attempt = field(receipt.document, "attempt");
    const Json status{{"date", day}, {"source", source}, {"status", "accepted"}, {"attempt", attempt},
                      {"receipt_sha256", receipt.sha256}, {"run_identity_sha256", identity_hash_}};
    const auto key = attempt_key(attempt, day, source);
    const auto previous = read_json(key);
    if (!previous || *previous != status) write_json(key, status, WriteMode::replace);
}

std::string ReceiptStore::accept(const Json& receipt) {
    const auto day = field(receipt, "date");
    const auto source = field(receipt, "source");
    require(!receipt.contains("completion_timing"), "persist completion timing with finish_day");
    validate(receipt, true);
    const auto digest = write_json(base(day, source) + "receipt.json", receipt, WriteMode::create_only);
    const AcceptedReceipt accepted{receipt, digest.sha256};
    seal(accepted);
    mark_accepted(accepted);
    return digest.sha256;
}

std::optional<AcceptedReceipt> ReceiptStore::finished(AcceptedReceipt receipt) {
    auto& value = receipt.document;
    if (value.at("source") == "model328" && flag(value, "requires_completion_timing")) {
        const auto day = field(value, "date");
        const auto timing = read_json(base(day, "model328") + "completion_timing.json");
        if (!timing) return std::nullopt;
        const auto elapsed = timing->at("finish_active_seconds").get<double>() - timing->at("start_active_seconds").get<double>();
        require(elapsed > 0 && std::isfinite(elapsed) && timing->at("business_wall_seconds") == elapsed &&
                timing->at("receipt_sha256") == receipt.sha256 && timing->at("run_identity_sha256") == identity_hash_ &&
                timing->at("date") == day && timing->at("attempt") == value.at("attempt"),
                "completion timing identity/clock differs");
        const auto complete = timing->at("complete_business_timing").get<bool>();
        require(!complete || !timing->value("finalization_pending", false), "completion timing finalization differs");
        value["business_wall_seconds"] = elapsed;
        value["complete_business_timing"] = complete;
        value["completion_timing"] = *timing;
        value["performance_passed"] = contains(identity_.at("priority_dates"), day) || (complete && elapsed <= 300);
    }
    return receipt;
}

std::optional<AcceptedReceipt> ReceiptStore::load(std::string_view day, std::string_view source) {
    auto raw = raw_receipt(day, source, true);
    if (!raw) return std::nullopt;
    validate(raw->document, true);
    return finished(std::move(*raw));
}

Recovery ReceiptStore::recover(std::string_view day, std::string_view source) {
    bool committed = false;
    auto raw = raw_receipt(day, source, false, &committed);
    if (!raw) {
        auto last = read_json(base(day, source) + "state.json");
        if (last) {
            require(field(*last, "date") == day && field(*last, "source") == source &&
                    last->at("run_identity_sha256") == identity_hash_ && safe_identifier(field(*last, "attempt")) &&
                    (last->at("status") == "pending" || last->at("status") == "running" ||
                     last->at("status") == "computed" || last->at("status") == "failed"), "checkpoint state identity differs");
        }
        return {last ? RecoveryState::in_progress : RecoveryState::missing, std::nullopt, std::move(last)};
    }
    validate(raw->document, true);
    if (!committed) seal(*raw);
    mark_accepted(*raw);
    auto complete = finished(*raw);
    if (!complete || (complete->document.contains("completion_timing") &&
                      flag(complete->document.at("completion_timing"), "finalization_pending")))
        return {RecoveryState::timing_pending, std::move(raw), std::nullopt};
    return {RecoveryState::accepted, std::move(complete), std::nullopt};
}

void ReceiptStore::finish_day(std::string_view day, double started, double finished_time,
                               bool complete, bool finalization_pending) {
    const auto raw = raw_receipt(day, "model328", true);
    require(raw && flag(raw->document, "requires_completion_timing"), "day has no committed receipt awaiting timing");
    require(std::isfinite(started) && std::isfinite(finished_time) && finished_time > started &&
            std::isfinite(finished_time - started) && !(complete && finalization_pending), "invalid completion clock");
    validate(raw->document, true);
    const auto relative = base(day, "model328") + "completion_timing.json";
    Json timing{{"date", day}, {"attempt", raw->document.at("attempt")}, {"run_identity_sha256", identity_hash_},
        {"receipt_sha256", raw->sha256}, {"start_active_seconds", started}, {"finish_active_seconds", finished_time},
        {"business_wall_seconds", finished_time - started}, {"complete_business_timing", complete},
        {"finalization_pending", finalization_pending},
        {"boundary", "first source work through verified durable day COMMIT; repair stages are identified separately"}};
    if (const auto previous = finished(*raw)) {
        const auto& clock = previous->document.at("completion_timing");
        const auto normal_boundary = timing.at("boundary");
        timing["boundary"] = clock.at("boundary");
        if (clock == timing) return;
        require(flag(clock, "finalization_pending") && !finalization_pending &&
                clock.at("start_active_seconds") == started && clock.at("finish_active_seconds").get<double>() <= finished_time,
                "completed clock is immutable");
        timing["boundary"] = complete ? Json("first source work through verified durable day COMMIT and accepted-order audit release")
                                      : normal_boundary;
        write_json(relative, timing, WriteMode::replace);
    } else {
        write_json(relative, timing, WriteMode::create_only);
    }
}

std::string canonical_json(const Json& document) {
    return detail::canonical_json(document);
}

void durable_json(const fs::path& path, const nlohmann::ordered_json& document) {
    durable_bytes(path, detail::pretty_json(document) + "\n");
}
}  // namespace sirui::publication
