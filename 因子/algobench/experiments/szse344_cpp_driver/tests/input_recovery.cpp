#include "input_recovery.hpp"

#include <iostream>

namespace {
using namespace b2;
const std::string anchor(64, 'a');

ds::Stock stock(std::array<int, 3> rows, bool corrupt = false) {
    const std::array sequence{2, 9, 3};
    const std::array channel{2, 1, 2};
    const std::array price{10.01, 10.02, 10.03};
    arrow::Int64Builder seq;
    arrow::Int32Builder chan;
    arrow::DoubleBuilder value;
    arrow::StringBuilder side;
    for (int row : rows) {
        if (row < 0) continue;
        checked(seq.Append(sequence[row]));
        checked(chan.Append(channel[row]));
        checked(value.Append(price[row] + (corrupt && row == 2 ? .01 : 0)));
        if (row == 0) checked(side.AppendNull());
        else checked(side.Append(row == 1 ? "B" : "S"));
    }
    const auto table = arrow::Table::Make(arrow::schema({arrow::field("seq", arrow::int64()),
        arrow::field("channel_no", arrow::int32()), arrow::field("price", arrow::float64()),
        arrow::field("side", arrow::utf8())}), std::vector<std::shared_ptr<arrow::Array>>{
        checked(seq.Finish()), checked(chan.Finish()), checked(value.Finish()), checked(side.Finish())});
    const ds::StockTable data{table, {}, false, false};
    return {"2024-12-30", "000721", {{"order", data}, {"trade", data}, {"cancel", data}}};
}

InputRecovery bound(const ds::Stock& frozen, bool signed_input = true) {
    ds::Plan plan;
    plan.date = frozen.date;
    plan.codes = {frozen.code};
    const auto expected = ds::input_identities(frozen);
    InputRecovery recovery;
    recovery.bind(plan, signed_input ? Json{{frozen.code, ds::identities_sha256(expected)}} : Json::object(),
        signed_input ? Json{{frozen.code, expected}} : Json::object());
    return recovery;
}

void rejects(const std::function<void()>& work, std::string_view text) {
    try { work(); }
    catch (const std::exception& error) {
        require(std::string_view(error.what()).find(text) != std::string_view::npos, error.what());
        return;
    }
    throw std::runtime_error("unexpected acceptance");
}

void orders() {
    const auto frozen = stock({0, 1, 2});
    const auto expected = ds::input_identities(frozen);
    // The frozen certificate ranks by (channel, seq). Its multiset ranks by
    // the unsigned pandas seq hashes (3, 9, 2) for these distinct sequences.
    auto multiset = ds::input_identities(stock({2, 1, 0})).at("order");
    multiset["schema_version"] = "formal-input-row-multiset-v1";
    auto recovery = bound(frozen);
    for (const auto* name : {"order", "trade", "cancel"}) {
        const bool order = std::string_view(name) == "order";
        Json cert{{"schema_version", order ? "szse344-signed-order-permutation-v1" :
            "szse344-signed-stock-table-permutation-v2"}, {"table", name}, {"date", frozen.date},
            {"code", frozen.code}, {"expected_input_sha256", ds::identities_sha256(expected)}, {"reference_sha256", anchor},
            {"identities", {{"ordered", expected.at(name)}, {"multiset", multiset}}}, {"canonical_ranks", {1, 0, 2}}};
        auto bad = cert;
        bad["canonical_ranks"] = {1, 1, 2};
        rejects([&] { recovery.add_certificate(bad, anchor); }, "repeats a row");
        rejects([&] { recovery.add_certificate(cert, std::string(64, 'b')); }, "outside its frozen stock scope");
        recovery.add_certificate(cert, anchor);
    }

    InputRecoveryOutcome outcome;
    auto drifted = stock({1, 0, 2});
    require(recovery.verify(drifted, false, {}, &outcome) == expected && ds::input_identities(drifted) == expected,
            "signed permutation did not restore exact three-table order");
    require(outcome.certificate && !outcome.canonical_reorder && !outcome.ordered_reread,
            "signed permutation did not report certificate recovery");
    require(recovery.verify(drifted, false, {}, &outcome) == expected && !outcome.certificate &&
            !outcome.canonical_reorder && !outcome.ordered_reread, "matching input reported a recovery");
    for (const auto* name : {"order", "trade", "cancel"}) {
        auto missing = frozen;
        missing.tables[name] = stock({0, 1, -1}).tables.at(name);
        const auto first = ds::input_identities(missing);
        rejects([&] { recovery.verify(missing, false, [&] { return frozen; }); },
            std::string(name) + " expected SHA-256 " + ds::identities_sha256(expected.at(name)) +
            ", observed SHA-256 " + ds::identities_sha256(first.at(name)));
        auto corrupt = frozen;
        corrupt.tables[name] = stock({1, 0, 2}, true).tables.at(name);
        rejects([&] { recovery.verify(corrupt, false, [&] { return frozen; }); },
            std::string(name) + " expected SHA-256 ");
    }
    const auto sequence_order = stock({0, 2, 1});
    auto sequence_drift = stock({1, 2, 0});
    require(bound(sequence_order).verify(sequence_drift, false, {}, &outcome) == ds::input_identities(sequence_order),
            "stable sequence did not restore the signed combined identity");
    require(!outcome.certificate && outcome.canonical_reorder && !outcome.ordered_reread,
            "stable sequence did not report canonical recovery");
    auto reread_drift = stock({1, 0, 2});
    require(bound(frozen).verify(reread_drift, false, [&] { return frozen; }, &outcome) == expected,
            "ordered reread rejected the original logical multisets");
    require(!outcome.certificate && !outcome.canonical_reorder && outcome.ordered_reread,
            "ordered reread did not report its recovery");
    auto unsigned_stock = stock({1, 0, 2});
    require(bound(frozen, false).verify(unsigned_stock, false, {}, &outcome) == ds::input_identities(unsigned_stock) &&
            !outcome.certificate && !outcome.canonical_reorder && !outcome.ordered_reread,
            "unsigned acquisition changed the observed stock identity");
    std::cout << "000721: signed permutation, stable ordering, bounded reread and per-table tamper rejection passed\n";
}

void runtime_fixture(const fs::path& fixture, const std::string& version) {
    auto runtime = read_json(fixture);
    auto& parameters = runtime.at("parameters");
    for (auto it = parameters.begin(); it != parameters.end();) {
        const auto& name = it.key();
        if (name == "theta_wall_seconds" || name == "theta_events" || name == "theta_qty" ||
                name == "theta_price_ticks" || name == "theta_bbo_ticks" || name == "theta_marketability_ticks")
            ++it;
        else it = parameters.erase(it);
    }
    auto& structural = runtime.at("structural_calibration");
    structural["schema_version"] = "open5m-structural-calibration-corrected-344-bundle-" + version;
    structural["replay_options"] = {{"version", "fixture"}};
    runtime["structural_calibration_content_sha256"] = ds::sha256(pub::canonical_json(structural));
    runtime["schema_version"] = "formal_open5m_runtime_parameters_corrected_344_" + version;
    runtime["execution_policy"] = "score_only_frozen_parameters_no_calibration";
    runtime["kernel_calibration"]["estimator"] = {{"kernel", "exp(-d/theta)"}, {"p", 1}};
    runtime["feature_scope_identity"] = {{"fixture", true}};
    runtime["bundle_content_sha256"] = ds::sha256(pub::canonical_json(runtime));
    std::cout << pub::canonical_json(runtime) << '\n';
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 4 && std::string_view(argv[1]) == "--runtime") runtime_fixture(utf8_path(argv[2]), argv[3]);
        else orders();
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
