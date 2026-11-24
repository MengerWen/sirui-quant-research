#pragma once

#include "publication.hpp"
#include <json.hpp>
#include <map>
#include <vector>

namespace sirui::publication {

using Json = nlohmann::json;
inline constexpr std::string_view four_sources[] = {"old", "cancel_buy", "cancel_sell", "depth"};

struct AcceptedReceipt {
    Json document;
    std::string sha256;
};
enum class RecoveryState { missing, in_progress, timing_pending, accepted };
struct Recovery {
    RecoveryState state;
    std::optional<AcceptedReceipt> receipt;
    std::optional<Json> last_state;
};

class ReceiptStore {
public:
    // artifact_root is the original logical absolute path written in receipts.
    // key_prefix is its corresponding directory in ObjectStore.
    ReceiptStore(ObjectStore& storage, fs::path artifact_root, std::string key_prefix,
                 Json identity, Json feature_manifest);

    const std::string& identity_sha256() const { return identity_hash_; }
    const fs::path& artifact_root() const { return artifact_root_; }
    const Json& identity() const { return identity_; }
    const Json& manifest() const { return manifest_; }
    const std::vector<std::string>& columns(std::string_view source) const;
    fs::path artifact_path(std::string_view relative) const;
    std::string artifact_key(const fs::path& absolute_path) const;
    std::string object_key(std::string_view relative) const;
    std::optional<Json> read_json(std::string_view relative);
    Digest write_json(std::string_view relative, const Json& document, WriteMode mode = WriteMode::create_only);
    Digest publish_artifact(std::string_view relative, const fs::path& source,
                            std::optional<Digest> expected = std::nullopt);

    void state(std::string_view day, std::string_view source, std::string_view status,
               std::string_view attempt, Json detail = Json::object());
    std::string accept(const Json& receipt);
    std::optional<AcceptedReceipt> load(std::string_view day, std::string_view source);
    Recovery recover(std::string_view day, std::string_view source);

    // An accepted model result can wait for its durable wall-clock receipt.
    // Recovered or partial runs can close the clock with complete=false.
    void finish_day(std::string_view day, double started, double finished,
                    bool complete, bool finalization_pending = false);
    ObjectStore& objects() { return storage_; }

private:
    std::string base(std::string_view day, std::string_view source) const;
    void validate(const Json& receipt, bool check_artifacts);
    std::optional<AcceptedReceipt> raw_receipt(std::string_view day, std::string_view source,
                                              bool committed_only, bool* committed = nullptr);
    std::optional<AcceptedReceipt> finished(AcceptedReceipt receipt);
    void seal(const AcceptedReceipt& receipt);
    void mark_accepted(const AcceptedReceipt& receipt);
    void verify_artifacts(const Json& receipt);

    ObjectStore& storage_;
    fs::path artifact_root_;
    std::string prefix_;
    Json identity_;
    Json manifest_;
    std::string identity_hash_;
    std::map<std::string, std::vector<std::string>, std::less<>> columns_;
};

std::string canonical_json(const Json& document);
void durable_json(const fs::path& path, const nlohmann::ordered_json& document);

}  // namespace sirui::publication
