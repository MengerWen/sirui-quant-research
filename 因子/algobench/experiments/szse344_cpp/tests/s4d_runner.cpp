#include "s4d_run.hpp"
#include "s4a_replacement_outer_runner.cpp"

namespace {
struct ExactFields {
    std::vector<std::uint64_t>& fields;
    void add(double value) { fields.push_back(std::bit_cast<std::uint64_t>(value)); }
    template<class T>
    requires (std::is_integral_v<T> || std::is_enum_v<T>)
    void add(T value) { fields.push_back(static_cast<std::uint64_t>(value)); }
    template<class... T>
    void row(const T&... values) { (add(values), ...); }
    template<class T>
    void range(const T& values) { for (const auto value : values) add(value); }
};

std::vector<Event> edge_cases() {
    EventBuilder b{{}, opening - second, 0, 881};
    b.submit(true, 99'500, 1'000);
    b.submit(false, 100'500, 1'000);
    b.time = opening + second;
    const auto old = b.submit(true, 99'700, 100);
    b.time += 25 * ms;
    b.submit(false, 100'400, 90);
    b.time += 25 * ms;
    b.cancel(old, 100);
    b.submit(true, 99'800, 100);
    ++b.time;
    b.submit(true, 99'800, 100);
    b.time += second;
    const auto boundary = b.submit(false, 100'300, 100);
    b.time += 25 * ms;
    b.submit(true, 99'900, 90);
    b.time += 25 * ms;
    b.cancel(boundary, 100);
    b.submit(false, 100'200, 140);
    b.time += second;
    const auto outside = b.submit(true, 99'700, 100'000'000'000);
    b.time += 25 * ms;
    b.submit(false, 100'100, 90);
    b.time += 25 * ms;
    b.cancel(outside, 100'000'000'000);
    b.submit(true, 99'800, 140'000'000'001);
    keep_opening_events(b.events, 0);
    return b.events;
}

void audit_templates(std::span<const Event> events, const ReplayPlan& plan, const OpeningScoredOrderOptions& options,
    const OpeningPrestate& tape, ExactFields fields, S4dRun& result) {
    const auto residual = options.repost.last(sizeof(Signature));
    const auto stock = prepare_opening_candidate_stock(events, plan, 0, options.candidate, residual, &tape);
    std::vector<std::uint64_t> evidence;
    ExactFields evidence_fields{evidence};
    const auto capture = [&](auto id, auto factor, const auto& item) {
        ++result.evidence;
        evidence_fields.row(id, factor, item.event_sequence, item.action_sequence, item.old_id,
            item.strength, item.score, item.profile);
    };
    std::vector<std::uint64_t> scores;
    ExactFields independent{scores};
    const auto sink = [&](auto id, auto factor, double score, bool observed) {
        independent.row(id, factor, score, observed);
    };
    const auto standalone = opening_template_actions(events, plan, 0, options.candidate, residual, options.templates);
    const auto telemetry = opening_response_templates(events, plan, 0, options.candidate, residual, options.templates,
        sink, capture, stock.get(), &tape, options.idle_slots);
    fields.row(standalone.orders.size(), standalone.actions.size(), telemetry.event_assignments, telemetry.actions);
    fields.range(telemetry.nonzero);
    fields.range(evidence);
    fields.range(scores);
#ifdef S4D_CURRENT
    OpeningTemplateActionSeed seed{options.templates.memory_limit};
    opening_repost_factors(events, plan, 0, options.candidate, options.repost, options.refresh_ticks,
        options.repost_price_ticks, options.priority_price_ticks, options.priority_queue, {}, nullptr,
        options.impact_response.quantity_reduction, stock.get(), nullptr, options.idle_slots, nullptr, nullptr, &seed);
    if (seed.stock != stock.get()) throw std::logic_error("expected a candidate seed");
    for (const auto& item : seed.selections) {
        result.fused += item.review == 0;
        result.ambiguous += item.review != 0;
        result.close_scores += (item.review & OpeningTemplateActionSeed::close_scores) != 0;
        result.quantity_boundary += (item.review & OpeningTemplateActionSeed::quantity_boundary) != 0;
    }
    const auto seeded_actions = opening_template_actions(events, plan, 0, options.candidate, residual, options.templates,
        stock.get(), options.idle_slots, &seed);
    const auto action_bits = [](const TemplateActions& actions) {
        std::vector<std::uint64_t> bits;
        ExactFields record{bits};
        for (const auto& order : actions.orders) record.row(order.id, order.timestamp, order.side);
        for (const auto& a : actions.actions) {
            record.row(a.position, a.id, a.old_id, a.timestamp, a.sequence, a.old_submit_sequence,
                a.old_terminal_sequence, a.side, a.replacement, a.market, a.quality, a.old_price, a.new_price,
                a.new_ahead, a.chase, a.active_priority, a.retreat);
        }
        return bits;
    };
    if (action_bits(seeded_actions) != action_bits(standalone)) throw std::logic_error("seed changed template actions");
    std::vector<std::uint64_t> seeded_scores, seeded_evidence;
    ExactFields score_out{seeded_scores}, evidence_out{seeded_evidence};
    const auto fused = opening_response_templates(events, plan, 0, options.candidate, residual, options.templates,
        [&](auto id, auto factor, auto score, auto observed) { score_out.row(id, factor, score, observed); },
        [&](auto id, auto factor, const auto& item) {
            evidence_out.row(id, factor, item.event_sequence, item.action_sequence, item.old_id,
                item.strength, item.score, item.profile);
        }, stock.get(), &tape, options.idle_slots, &seed);
    if (scores != seeded_scores || evidence != seeded_evidence || telemetry.nonzero != fused.nonzero
            || telemetry.actions != fused.actions || telemetry.event_assignments != fused.event_assignments) {
        throw std::logic_error("seed changed template scores, evidence or counts");
    }
#endif
}
}  // namespace

extern "C" __attribute__((visibility("default")))
void run_s4d(int shape, int workers, bool verify, S4dRun& result) {
    using namespace szse344;
    result = {};
    std::ofstream reset("/proc/self/clear_refs");
    reset << '5' << std::flush;
    if (!reset) throw std::runtime_error("process VmHWM reset failed");
    const Signature sig{shape == 3 ? 1e6 : .3, shape == 3 ? 1e16 : 4000., .45, 3.,
        1., 1., 1., 1., .4, 2., 0, 2, 0};
    auto repost = std::array{sig, sig, sig};
    repost[0].quantity_source = 0;
    repost[1].quantity_source = repost[2].quantity_source = 1;
    repost[0].include_price = repost[1].include_price = 1;
    const bool heavy = shape == 1 || shape == 5;
    const bool overlap_iceberg = shape == 1 && workers > 1;
    const auto idle = workers - 1 - static_cast<int>(overlap_iceberg);
    std::counting_semaphore<16> slots(idle);
    auto options = make_options((heavy ? 4096LL : shape == 2 ? 4LL : 160LL) << 20, &slots, sig, repost, 4000);
    options.parallel_iceberg = overlap_iceberg;
    if (shape == 2) options.templates.memory_limit = 4LL << 20;
    if (shape == 3) options.candidate.quantity_fraction = .5;
    const OpeningContextOptions context{100., 2., 2., 2., .3, 4000., 1., 2., 2.};
    ExactFields fields{result.fields};
    for (int i = 0; i < (shape == 0 ? 24 : 1); ++i) {
        const auto input = heavy ? build_heavy_full_fixture(false) : shape == 3 ? edge_cases() : small_window(i);
        const auto events = std::span<const Event>(input);
        const auto plan = make_replay_plan(events, 0);
        const auto tape = prepare_opening_prestate(events, plan, 0, true, true);
        if (shape == 0) options.impact_response.production_math = i % 4 != 0;
        OpeningStockMatchingEvidence matching{};
        std::vector<OpeningRetreat> retreat;
        const auto wall = clock_seconds(CLOCK_MONOTONIC);
        const auto cpu = clock_seconds(CLOCK_PROCESS_CPUTIME_ID);
        const auto rows = opening_scored_orders(events, plan, 0, options, &retreat, &matching, tape.get());
        const auto reduced_at = clock_seconds(CLOCK_MONOTONIC);
        const auto proxies = reduce_opening_proxies(events, plan, 0, rows, context, .0001, retreat, 2., tape.get());
        const auto done = clock_seconds(CLOCK_MONOTONIC);
        result.cpu += clock_seconds(CLOCK_PROCESS_CPUTIME_ID) - cpu;
        result.wall += done - wall;
        result.reduction += done - reduced_at;
        check_permits(slots, idle);
        result.orders += rows.size();
        result.bbo_edges += matching.bbo_edges;
        result.ordering += matching.bbo_ordering_nanoseconds;
        result.templates += matching.response_template_assignments;
        result.template_ns += matching.response_template_nanoseconds;
        result.repost_ns += matching.repost_nanoseconds;
        result.f40_ns += matching.f40_candidate_nanoseconds + matching.f40_graph_nanoseconds + matching.f40_assignment_nanoseconds;
        result.chain_ns += matching.chain_nanoseconds;
        result.bbo_ns += matching.bbo_nanoseconds;
        if (!verify) continue;
        fields.row(rows.size(), opening_scored_order_columns.size(), retreat.size(), matching.bbo_edges,
            matching.bbo_matches, matching.bbo_transitions, matching.bbo_enumerated_candidates, matching.bbo_scored_candidates,
            matching.f40_matches, matching.chain_matches, matching.response_template_assignments);
        for (const auto& order : rows) {
            fields.row(order.id, order.side);
            for (std::size_t col = 0; col < order.observed.size(); ++col) fields.row(order.observed[col], order.contributions[col]);
        }
        for (const auto& item : retreat) fields.row(item.order_id, item.action_time, item.score);
        for (const auto& row : proxies.consensus) fields.range(row);
        for (const auto& row : proxies.contexts) fields.range(row);
        for (const auto& row : proxies.windows) fields.range(row);
        for (const auto& row : proxies.purposes) fields.range(row);
        audit_templates(events, plan, options, *tape, fields, result);
        check_permits(slots, idle);
    }
    if (heavy && (result.bbo_edges < 262'144 || result.templates == 0)) {
        throw std::logic_error("heavy fixture missed BBO or templates");
    }
    result.rss = peak_rss_kib();
}
