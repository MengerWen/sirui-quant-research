#include "stage4a_pipeline.hpp"

#include <algorithm>
#include <utility>

namespace sse340::driver {
namespace {

using Span = std::pair<Tick, Tick>;
using Spans = std::vector<Span>;

double milliseconds(Span span) {
    return std::chrono::duration<double, std::milli>(span.second - span.first).count();
}

double total(const Spans& spans) {
    double elapsed = 0;
    for (const auto& span : spans) elapsed += milliseconds(span);
    return elapsed;
}

Spans coalesce(Spans spans) {
    std::ranges::sort(spans);
    Spans result;
    for (const auto& span : spans) {
        if (result.empty() || result.back().second < span.first) result.push_back(span);
        else result.back().second = std::max(result.back().second, span.second);
    }
    return result;
}

Spans joined(Spans left, const Spans& right) {
    left.insert(left.end(), right.begin(), right.end());
    return coalesce(std::move(left));
}

double overlap(const Spans& left, const Spans& right) {
    return std::max(0.0, total(left) + total(right) - total(joined(left, right)));
}

class MeasuredStore final : public pub::ObjectStore {
public:
    MeasuredStore(std::unique_ptr<pub::ObjectStore> backend, PhaseTrace& trace, Integer corrupt, unsigned delay)
        : backend_(std::move(backend)), trace_(trace), corrupt_(corrupt), delay_(delay) {}

    std::optional<pub::ObjectInfo> head(std::string_view key) override {
        const auto start = PhaseTrace::now();
        auto result = backend_->head(key);
        trace_.record(Phase::io, start);
        return result;
    }

    void get(std::string_view key, const pub::ObjectInfo& observed, const pub::Sink& sink) override {
        const auto start = PhaseTrace::now();
        delay(key);
        const auto needle = "-channel-" + std::to_string(corrupt_) + ".npz";
        if (corrupt_ && key.ends_with(needle)) {
            bool first = true;
            backend_->get(key, observed, [&](std::string_view block) {
                if (!block.empty() && std::exchange(first, false)) {
                    auto copy = std::string(block);
                    copy.front() ^= 1;
                    sink(copy);
                } else sink(block);
            });
        } else backend_->get(key, observed, sink);
        trace_.record(Phase::io, start);
    }

    void put(std::string_view key, std::istream& content, const pub::Digest& expected, pub::WriteMode mode) override {
        const auto start = PhaseTrace::now();
        delay(key);
        backend_->put(key, content, expected, mode);
        trace_.record(Phase::io, start);
    }

    bool is_source(std::string_view key, const fs::path& path) const override {
        return backend_->is_source(key, path);
    }

private:
    void delay(std::string_view key) const {
        if (delay_ && (key.ends_with(".npz") || key.ends_with("factors.parquet")))
            std::this_thread::sleep_for(std::chrono::milliseconds(delay_));
    }

    std::unique_ptr<pub::ObjectStore> backend_;
    PhaseTrace& trace_;
    const Integer corrupt_;
    const unsigned delay_;
};

}  // namespace

void PhaseTrace::record(Phase phase, Tick first, Tick last) {
    if (last <= first) return;
    const std::lock_guard lock(mutex_);
    spans_[static_cast<std::size_t>(phase)].emplace_back(first, last);
}

Json PhaseTrace::profile(bool live, bool async) const {
    const std::lock_guard lock(mutex_);
    const auto raw = [&](Phase phase) -> const Spans& { return spans_[static_cast<std::size_t>(phase)]; };
    const auto spans = [&](Phase phase) { return coalesce(raw(phase)); };
    const auto elapsed = [&](Phase phase) { return total(spans(phase)); };
    const auto clocks = joined(spans(Phase::clock_encode), spans(Phase::clock_publish));
    const auto scoring = spans(Phase::score);
    const auto sources = spans(Phase::source_publish);
    const auto merge = spans(Phase::merge);
    const auto scored_and_published = joined(joined(scoring, sources), merge);
    const auto clock_overlap = overlap(clocks, scored_and_published);
    const auto source_parallel = std::max(0.0, total(raw(Phase::source_publish)) - total(sources));
    const auto io = elapsed(Phase::io);
    return {{"extract_ms", elapsed(Phase::extract)}, {"clock_build_ms", elapsed(Phase::clock_build)},
        {"clock_encode_ms", elapsed(Phase::clock_encode)}, {"clock_publish_verify_ms", elapsed(Phase::clock_publish)},
        {"score_ms", total(scoring)}, {"source_publish_ms", total(sources)}, {"merge_ms", total(merge)},
        {"final_verify_ms", elapsed(Phase::final_verify)}, {"overlap_saved_ms", clock_overlap + source_parallel},
        {"clock_score_overlap_ms", overlap(clocks, scoring)}, {"clock_source_overlap_ms", overlap(clocks, sources)},
        {"source_parallel_overlap_ms", source_parallel},
        {"external_io_floor_ms", io}, {"external_io_includes_clock_build", false},
        {"external_io_scope", live ? "Doris drains and S3 HEAD/GET/PUT elapsed union" :
            "offline replay drains and file-store HEAD/GET/PUT elapsed union"},
        {"m2_io_floor_advisory", io >= 6000 ?
            (live ? "External I/O service time is at least 6000 ms. Review the M2 P75 stopping criterion."
                  : "Offline I/O reached 6000 ms. Apply the M2 stopping criterion only after guarded Doris/S3 measurement.")
            : Json(nullptr)}, {"pipeline", async ? "overlapped" : "serial"}};
}

std::unique_ptr<pub::ObjectStore> instrument_store(std::unique_ptr<pub::ObjectStore> backend,
    PhaseTrace& trace, Integer corrupt, unsigned delay) {
    return std::make_unique<MeasuredStore>(std::move(backend), trace, corrupt, delay);
}

ClockPublication::ClockPublication(pub::ReceiptStore& store, PhaseTrace& trace, const std::string& day,
    const fs::path& checkpoint, bool async)
    : store_(store), trace_(trace), day_(day), relative_("clocks/" + day + "/" + store.identity_sha256() + "/"),
      checkpoint_(checkpoint) {
    if (async && !ready()) worker_ = std::jthread([this] { worker(); });
}

ClockPublication::~ClockPublication() { close(); }

bool ClockPublication::ready() const { return !checkpoint_.empty() && fs::is_regular_file(checkpoint_); }

Json ClockPublication::load() const {
    const auto saved = Json::parse(read_bytes(checkpoint_, mib));
    const auto& clocks = saved.at("clocks");
    require(saved.at("run_identity_sha256").get<std::string>() == store_.identity_sha256() && saved.at("sha256").get<std::string>() == digest(clocks) &&
        clocks.size() == 6, "online clock checkpoint identity differs");
    return clocks;
}

void ClockPublication::submit(std::shared_ptr<const BuiltClock> clock) {
    if (!worker_.joinable()) {
        publish(*clock);
        return;
    }
    {
        const std::lock_guard lock(mutex_);
        if (failure_) std::rethrow_exception(failure_);
        queue_.push_back(std::move(clock));
    }
    pending_.notify_one();
}

void ClockPublication::close() {
    if (!worker_.joinable()) return;
    {
        const std::lock_guard lock(mutex_);
        closed_ = true;
    }
    pending_.notify_one();
    worker_.join();
}

void ClockPublication::worker() {
    try {
        for (;;) {
            std::shared_ptr<const BuiltClock> clock;
            {
                std::unique_lock lock(mutex_);
                pending_.wait(lock, [&] { return closed_ || !queue_.empty(); });
                if (queue_.empty()) return;
                clock = std::move(queue_.front());
                queue_.pop_front();
            }
            publish(*clock);
        }
    } catch (...) {
        const std::lock_guard lock(mutex_);
        failure_ = std::current_exception();
        queue_.clear();
    }
}

void ClockPublication::publish(const BuiltClock& clock) {
    const auto begin = PhaseTrace::now();
    const auto payload = encode_clock(clock.axis);
    trace_.record(Phase::clock_encode, begin);
    const auto start = PhaseTrace::now();
    const auto relative = relative_ + clock_filename(day_, clock.axis.number);
    const auto key = store_.object_key(relative);
    const auto manifest_key = relative + ".json";
    const auto published = pub::publish_bytes(store_.objects(), key, payload);
    Json identity = clock.identity;
    identity["payload_sha256"] = published.sha256;
    identity["array_encoding"] = "positive_deltas_v1";
    const auto manifest = store_.write_json(manifest_key, identity);
    const auto readback = pub::read_object(store_.objects(), key, 256 * mib);
    const auto signed_manifest = store_.read_json(manifest_key);
    require(readback && readback->digest == published && signed_manifest == identity,
        "online channel independent object readback differs: " + key);
    const auto restored = decode_clock(readback->bytes, *signed_manifest, day_);
    require(restored.number == clock.axis.number && restored.source_sha == clock.axis.source_sha,
        "online channel readback identity differs: " + key);
    const auto artifact = [&](const std::string& path, const pub::Digest& hash, const char* role) {
        return Json{{"path", store_.artifact_path(path).string()}, {"sha256", hash.sha256}, {"bytes", hash.bytes}, {"role", role}};
    };
    clocks_.emplace(std::to_string(clock.axis.number), Json{{"clock_source_sha256", clock.axis.source_sha},
        {"payload", artifact(relative, published, "clock_payload")},
        {"manifest", artifact(manifest_key, manifest, "clock_manifest")}});
    trace_.record(Phase::clock_publish, start);
}

Json ClockPublication::finish() {
    close();
    if (failure_) std::rethrow_exception(failure_);
    if (ready()) return load();
    require(clocks_.size() == 6, "day requires six verified online channel clocks");
    if (!checkpoint_.empty())
        pub::durable_bytes(checkpoint_, Json{{"run_identity_sha256", store_.identity_sha256()},
            {"sha256", digest(clocks_)}, {"clocks", clocks_}}.dump() + "\n");
    return clocks_;
}

}  // namespace sse340::driver
