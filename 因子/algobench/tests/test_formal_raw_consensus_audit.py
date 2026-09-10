import numpy as np

from algobench.formal_raw_consensus_audit import maximum_audit


def test_observed_zero_ties_and_directional_common_universe():
    ids = np.array([1, 2, 3, 4])
    columns = {"a": np.array([.8, 0., .4, .9]), "b": np.array([.8, 0., .7, 1.])}
    masks = {"a": np.array([1, 1, 0, 1], bool), "b": np.array([1, 1, 1, 1], bool)}
    base = np.array([1, 1, 1, 0], bool)
    sides = {"buy": np.array([1, 0, 1, 1], bool), "sell": np.array([0, 1, 0, 0], bool)}
    result = maximum_audit(ids, ("a", "b"), columns, masks, base, sides)
    buy, sell = result["by_side"]["buy"], result["by_side"]["sell"]
    assert buy["order_count"] == 2 and buy["canonical_winner_counts"] == {"a": 1, "b": 1}
    assert buy["runner_up"]["count"] == 1 and buy["winner_gap"]["total"] == 0
    assert sell["observable_count"] == 1 and sell["positive_count"] == 0
    assert sell["tied_member_sets"] == [{"members": ["a", "b"], "count": 1}]
    order = np.array([2, 0, 3, 1])
    reordered = maximum_audit(ids[order], ("a", "b"),
        {k: v[order] for k, v in columns.items()}, {k: v[order] for k, v in masks.items()},
        base[order], {k: v[order] for k, v in sides.items()})
    assert reordered == result
