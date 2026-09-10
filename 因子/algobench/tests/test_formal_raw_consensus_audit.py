import numpy as np
import pandas as pd
import pytest

from algobench.formal_raw_consensus_audit import maximum_audit, verify_order_audit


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
    from algobench.formal_raw_consensus_audit import tied_members
    assert sell["tied_member_sets"] == [{"member_bits": "0000000000000003", "count": 1}]
    assert tied_members(sell["tied_member_sets"][0], ["a", "b"]) == ["a", "b"]
    order = np.array([2, 0, 3, 1])
    reordered = maximum_audit(ids[order], ("a", "b"),
        {k: v[order] for k, v in columns.items()}, {k: v[order] for k, v in masks.items()},
        base[order], {k: v[order] for k, v in sides.items()})
    assert reordered == result


def test_persisted_attribution_preserves_all_63_tied_members_and_missing_values():
    ids = np.array([30, 10, 20])
    names = tuple(f"m{i}" for i in range(63))
    values = {name: np.array([.4, 0., np.nan]) for name in names}
    observable = {name: np.array([True, True, False]) for name in names}
    sides = {"buy": np.array([True, False, False]), "sell": np.array([False, True, False]),
        "unknown": np.array([False, False, True])}
    captured = []
    result = maximum_audit(ids, names, values, observable, np.ones(3, bool), sides,
        evidence_sink=captured.append)
    frame = pd.DataFrame(captured[0]).assign(mechanism_group=0)
    audit = {"order_audit_group_order": ["all"], "directional_maxima": {"all": result}}
    assert verify_order_audit(frame, audit) == 3
    from algobench.formal_raw_consensus_audit import tied_members
    assert tied_members(result["by_side"]["buy"]["tied_member_sets"][0], names) == list(names)
    assert tied_members({"members":list(names)}, names) == list(names)
    assert int(frame.loc[frame.order_id == 30, "tied_member_bits"].iloc[0]) == (1 << 63) - 1
    order = np.array([2, 0, 1])
    reordered = []
    maximum_audit(ids[order], names, {k: v[order] for k, v in values.items()},
        {k: v[order] for k, v in observable.items()}, np.ones(3, bool),
        {k: v[order] for k, v in sides.items()}, evidence_sink=reordered.append)
    pd.testing.assert_frame_equal(pd.DataFrame(captured[0]), pd.DataFrame(reordered[0]), check_exact=True)
    frame.loc[frame.order_id == 30, "tied_member_bits"] = np.uint64(1)
    with pytest.raises(ValueError, match="differ.*(scored trace|persisted order attribution)"):
        verify_order_audit(frame, audit)


@pytest.mark.parametrize("token", ["0000000000000000", "8000000000000000", "00000000000000FF", "3"])
def test_tie_bitmap_rejects_empty_out_of_axis_and_noncanonical_tokens(token):
    from algobench.formal_raw_consensus_audit import tied_members
    with pytest.raises(ValueError, match="bitmap"):
        tied_members({"member_bits":token}, ["a","b"])
