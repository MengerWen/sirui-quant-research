// The pinned producer is included in this translation unit by build.sh.
int main(int argc, char** argv) {
    using namespace d5;
    if (argc == 2 && std::string_view(argv[1]) == "--selftest") {
        prefund_test();
        cashbridge_test();
        headfirst_test();
        selftest();
        return 0;
    }
    w1::Panel p;
    auto& day = p.days.emplace_back();
    Input inputs;
    double weight, ref, score;
    while (std::cin >> weight >> ref >> score) {
        if (!std::isfinite(score) || !std::isfinite(weight) || !std::isfinite(ref)) return 2;
        day.observed.push_back(day.rows.size());
        auto& row = day.rows.emplace_back();
        row[weight_index] = weight;
        row[reference] = ref;
        // stock_days requires positive factors. Only that predicate enters ranks.
        row[factor] = 1;
        inputs.buy_scores[0].push_back(score);
    }
    if (!std::cin.eof() || day.rows.empty()) return 3;
    p.sz = day.rows.size();
    Spec spec{};
    spec.d5 = spec.pre_pool = spec.sz_only = true;
    const auto sorted = d5::ranks(p, inputs, 0, spec, true);
    std::cout << sorted[0].size() << " " << tails(sorted, 2, false).size();
    for (auto index : tails(sorted, 5, false)) std::cout << " " << index;
    std::cout << "\n";
}
