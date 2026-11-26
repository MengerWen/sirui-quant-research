#include "stage4a_pipeline.hpp"
#include "sse_priority_pool.hpp"

#include <algorithm>
#include <sstream>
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

Spans intersect(const Spans& left, const Spans& right) {
    Spans result;
    auto a = left.begin(), b = right.begin();
    while (a != left.end() && b != right.end()) {
        const auto first = std::max(a->first, b->first), last = std::min(a->second, b->second);
        if (first < last) result.emplace_back(first, last);
        if (a->second < b->second) ++a;
        else ++b;
    }
    return result;
}

double overlap(const Spans& left, const Spans& right) {
    return total(intersect(left, right));
}

class MeasuredStore final : public pub::ObjectStore {
public:
    MeasuredStore(std::shared_ptr<pub::ObjectStore> backend, PhaseTrace& trace, Integer corrupt, unsigned delay)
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
        if (delay_ && (key.ends_with(".npz") || key.ends_with("factors.parquet") ||
                      (key.ends_with(".parquet") && key.find("/shards/date=") != key.npos)))
            std::this_thread::sleep_for(std::chrono::milliseconds(delay_));
    }

    std::shared_ptr<pub::ObjectStore> backend_;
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

void PhaseTrace::append_date(const PhaseTrace& date) {
    const std::scoped_lock lock(mutex_, date.mutex_);
    const auto index = [](Phase phase) { return static_cast<std::size_t>(phase); };
    const auto score = coalesce(date.spans_[index(Phase::score)]);
    const auto source = coalesce(date.spans_[index(Phase::source_publish)]);
    const auto extract = coalesce(date.spans_[index(Phase::extract)]);
    const auto work = joined(extract, score);
    if (!work.empty()) {
        const auto expired = [&](const Span& span) { return span.second <= work.front().first; };
        std::erase_if(recent_scores_, expired);
        std::erase_if(recent_sources_, expired);
        const auto simultaneous = joined(intersect(recent_scores_, work), intersect(recent_sources_, work));
        auto& cross_day = spans_[index(Phase::cross_day)];
        cross_day.insert(cross_day.end(), simultaneous.begin(), simultaneous.end());
    }
    recent_scores_ = joined(std::move(recent_scores_), score);
    recent_sources_ = joined(std::move(recent_sources_), source);
    for (const auto phase : {Phase::extract, Phase::score, Phase::clock_encode, Phase::clock_publish,
            Phase::source_publish, Phase::panel_slot_wait, Phase::clock_publish_wait, Phase::clock_queue_wait,
            Phase::clock_cpu_slot_wait, Phase::clock_object_io, Phase::commit_order_wait}) {
        const auto intervals = coalesce(date.spans_[index(phase)]);
        auto& accumulated = spans_[index(phase)];
        accumulated.insert(accumulated.end(), intervals.begin(), intervals.end());
    }
}

Json PhaseTrace::profile(bool live, bool async) const {
    const std::lock_guard lock(mutex_);
    const auto raw = [&](Phase phase) -> const Spans& { return spans_[static_cast<std::size_t>(phase)]; };
    const auto spans = [&](Phase phase) { return coalesce(raw(phase)); };
    const auto elapsed = [&](Phase phase) { return total(spans(phase)); };
    const auto clocks = joined(spans(Phase::clock_encode), spans(Phase::clock_publish));
    const auto scoring = spans(Phase::score);
    const auto sources = spans(Phase::source_publish);
    const auto clock_wait = spans(Phase::clock_publish_wait);
    const auto panel_wait = spans(Phase::panel_slot_wait);
    const auto commit_wait = spans(Phase::commit_order_wait);
    const auto publication = joined(joined(clocks, sources), joined(joined(clock_wait, panel_wait), commit_wait));
    const auto extraction = spans(Phase::extract);
    const auto compute = joined(extraction, scoring);
    const auto merge = spans(Phase::merge);
    const auto scored_and_published = joined(joined(scoring, sources), merge);
    const auto clock_overlap = overlap(clocks, scored_and_published);
    const auto source_parallel = std::max(0.0, total(raw(Phase::source_publish)) - total(sources));
    const auto io = elapsed(Phase::io);
    return {{"extract_ms", elapsed(Phase::extract)}, {"clock_build_ms", elapsed(Phase::clock_build)},
        {"clock_encode_ms", elapsed(Phase::clock_encode)}, {"clock_publish_verify_ms", elapsed(Phase::clock_publish)},
        {"clock_publish_parallel_ms", std::max(0.0, total(raw(Phase::clock_publish)) - elapsed(Phase::clock_publish))},
        {"score_ms", total(scoring)}, {"source_publish_ms", total(sources)}, {"merge_ms", total(merge)},
        {"final_verify_ms", elapsed(Phase::final_verify)}, {"overlap_saved_ms", clock_overlap + source_parallel},
        {"clock_score_overlap_ms", overlap(clocks, scoring)}, {"clock_source_overlap_ms", overlap(clocks, sources)},
        {"clock_publish_wait_ms", total(clock_wait)}, {"source_score_overlap_ms", overlap(sources, scoring)},
        {"clock_queue_wait_ms", elapsed(Phase::clock_queue_wait)}, {"clock_cpu_slot_wait_ms", elapsed(Phase::clock_cpu_slot_wait)},
        {"clock_object_io_ms", elapsed(Phase::clock_object_io)},
        {"commit_order_wait_ms", total(commit_wait)},
        {"panel_slot_wait_ms", total(panel_wait)}, {"cross_day_overlap_ms", elapsed(Phase::cross_day)},
        {"source_extract_overlap_ms", overlap(sources, extraction)},
        {"publication_exposed_ms", std::max(0.0, total(publication) - overlap(publication, compute))},
        {"source_parallel_overlap_ms", source_parallel},
        {"external_io_floor_ms", io}, {"external_io_includes_clock_build", false},
        {"external_io_scope", live ? "Doris drains and S3 HEAD/GET/PUT elapsed union" :
            "offline replay drains and object-store HEAD/GET/PUT elapsed union"},
        {"m2_io_floor_advisory", io >= 6000 ?
            (live ? "External I/O service time is at least 6000 ms. Review the M2 P75 stopping criterion."
                  : "Offline I/O reached 6000 ms. Apply the M2 stopping criterion only after guarded Doris/S3 measurement.")
            : Json(nullptr)}, {"pipeline", async ? "overlapped" : "serial"}};
}

std::unique_ptr<pub::ObjectStore> instrument_store(std::shared_ptr<pub::ObjectStore> backend,
    PhaseTrace& trace, Integer corrupt, unsigned delay) {
    return std::make_unique<MeasuredStore>(std::move(backend), trace, corrupt, delay);
}

ClockPublicationWorkers::ClockPublicationWorkers(unsigned count) {
    workers_.reserve(count);
    try {
        for (unsigned i = 0; i < count; ++i) workers_.emplace_back([this] { worker(); });
    } catch (...) {
        close();
        throw;
    }
}

ClockPublicationWorkers::~ClockPublicationWorkers() { close(); }

std::future<Json> ClockPublicationWorkers::submit(std::function<Json()> publish) {
    std::packaged_task<Json()> task(std::move(publish));
    auto result = task.get_future();
    {
        const std::lock_guard lock(mutex_);
        require(!closed_, "clock publication workers are closed");
        queue_.push_back(std::move(task));
    }
    pending_.notify_one();
    return result;
}

void ClockPublicationWorkers::close() {
    {
        const std::lock_guard lock(mutex_);
        closed_ = true;
    }
    pending_.notify_all();
    workers_.clear();
}

void ClockPublicationWorkers::worker() {
    for (;;) {
        std::packaged_task<Json()> task;
        {
            std::unique_lock lock(mutex_);
            pending_.wait(lock, [&] { return closed_ || !queue_.empty(); });
            if (queue_.empty()) return;
            task = std::move(queue_.front());
            queue_.pop_front();
        }
        task();
    }
}

PublicationCpuLease::PublicationCpuLease(PriorityPool* pool) : pool_(pool) {
    if (pool_) pool_->acquire_publication_cpu();
}

PublicationCpuLease::~PublicationCpuLease() {
    if (pool_) pool_->release_publication_cpu();
}

ClockPublication::ClockPublication(pub::ReceiptStore& store, PhaseTrace& trace, const std::string& day,
    const fs::path& checkpoint, bool async, ClockPublicationWorkers* workers, PriorityPool* cpu,
    std::function<void()> check, std::function<void(std::exception_ptr)> fail)
    : store_(store), trace_(trace), day_(day), relative_("clocks/" + day + "/" + store.identity_sha256() + "/"),
      checkpoint_(checkpoint), workers_(workers), cpu_(cpu), check_(std::move(check)), fail_(std::move(fail)) {
    queued_.reserve(6);
    if (async && !workers_ && !ready()) workers_ = &own_workers_.emplace(1);
}

ClockPublication::~ClockPublication() {
    for (auto& job : queued_)
        if (job.valid()) job.wait();
}

bool ClockPublication::ready() const { return !checkpoint_.empty() && fs::is_regular_file(checkpoint_); }

Json ClockPublication::load() const {
    const auto saved = Json::parse(read_bytes(checkpoint_, mib));
    const auto& clocks = saved.at("clocks");
    require(saved.at("run_identity_sha256").get<std::string>() == store_.identity_sha256() && saved.at("sha256").get<std::string>() == digest(clocks) &&
        clocks.size() == 6, "online clock checkpoint identity differs");
    return clocks;
}

void ClockPublication::submit(std::shared_ptr<const BuiltClock> clock) {
    const auto channel = std::to_string(clock->axis.number);
    if (!workers_) {
        clocks_.emplace(channel, publish(*clock));
        return;
    }
    const std::lock_guard lock(mutex_);
    if (failure_) std::rethrow_exception(failure_);
    require(queued_.size() < 6, "too many online channel clock submissions");
    const auto submitted = PhaseTrace::now();
    queued_.push_back(workers_->submit([this, channel, submitted, clock = std::move(clock)]() mutable {
        // 任务状态会保留到 get()，轴数据只需存活到当前作业结束。
        const auto axis = std::move(clock);
        try {
            trace_.record(Phase::clock_queue_wait, submitted);
            {
                const std::lock_guard lock(mutex_);
                if (failure_) std::rethrow_exception(failure_);
            }
            if (check_) check_();
            return Json::object({{channel, publish(*axis)}});
        } catch (...) {
            const auto error = std::current_exception();
            {
                const std::lock_guard lock(mutex_);
                if (!failure_) failure_ = error;
            }
            if (fail_) fail_(error);
            throw;
        }
    }));
}

Json ClockPublication::publish(const BuiltClock& clock) {
    auto payload = [&] {
        const auto waiting = PhaseTrace::now();
        const PublicationCpuLease cpu(cpu_);
        const auto begin = PhaseTrace::now();
        if (cpu_) trace_.record(Phase::clock_cpu_slot_wait, waiting, begin);
        auto bytes = encode_clock(clock.axis);
        trace_.record(Phase::clock_encode, begin);
        return bytes;
    }();
    const auto start = PhaseTrace::now();
    const auto relative = relative_ + clock_filename(day_, clock.axis.number);
    const auto manifest_key = relative + ".json";
    // 复用独立 HEAD/GET 的读回结果做解码，避免 A2 验完哈希后再下载同一个对象。
    const auto publish_readback = [&](const std::string& path, std::string bytes, std::uint64_t limit) {
        const auto key = store_.object_key(path);
        const auto expected = pub::hash_bytes(bytes);
        require(expected.bytes <= limit, "online channel object exceeds readback limit: " + key);
        const auto io_started = PhaseTrace::now();
        try {
            std::istringstream stream(std::move(bytes));
            store_.objects().put(key, stream, expected, pub::WriteMode::create_only);
        } catch (const pub::Conflict&) {
            // 只接受上次尝试留下的相同对象。
        }
        auto readback = pub::read_object(store_.objects(), key, limit);
        trace_.record(Phase::clock_object_io, io_started);
        require(readback && readback->digest == expected, "online channel readback SHA-256 or size differs: " + key);
        return std::move(*readback);
    };
    Json identity = clock.identity;
    const auto readback = publish_readback(relative, std::move(payload), 256 * mib);
    identity["payload_sha256"] = readback.digest.sha256;
    identity["array_encoding"] = "positive_deltas_v1";
    const auto manifest = publish_readback(manifest_key, pub::canonical_json(identity) + "\n", 16 * mib);
    const auto signed_manifest = Json::parse(manifest.bytes);
    require(signed_manifest == identity, "online channel independent manifest readback differs: " + manifest_key);
    trace_.record(Phase::clock_publish, start);
    {
        const auto waiting = PhaseTrace::now();
        const PublicationCpuLease cpu(cpu_);
        const auto verify_started = PhaseTrace::now();
        if (cpu_) trace_.record(Phase::clock_cpu_slot_wait, waiting, verify_started);
        const auto restored = decode_clock(readback.bytes, signed_manifest, day_);
        require(restored.number == clock.axis.number && restored.source_sha == clock.axis.source_sha,
            "online channel readback identity differs: " + relative);
        trace_.record(Phase::clock_publish, verify_started);
    }
    const auto artifact = [&](const std::string& path, const pub::Digest& hash, const char* role) {
        return Json{{"path", store_.artifact_path(path).string()}, {"sha256", hash.sha256}, {"bytes", hash.bytes}, {"role", role}};
    };
    return {{"clock_source_sha256", clock.axis.source_sha},
        {"payload", artifact(relative, readback.digest, "clock_payload")},
        {"manifest", artifact(manifest_key, manifest.digest, "clock_manifest")}};
}

Json ClockPublication::finish() {
    if (ready()) return load();
    for (auto& job : queued_) clocks_.update(job.get());
    require(clocks_.size() == 6, "day requires six verified online channel clocks");
    if (!checkpoint_.empty())
        pub::durable_bytes(checkpoint_, Json{{"run_identity_sha256", store_.identity_sha256()},
            {"sha256", digest(clocks_)}, {"clocks", clocks_}}.dump() + "\n");
    return clocks_;
}

}  // namespace sse340::driver
