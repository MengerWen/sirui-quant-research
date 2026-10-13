import pandas as pd
from algobench.sse_order_id_audit import first_appearances, collision_summary, audit_scope, gap_summary


def appearances(rows):
    return pd.DataFrame(rows, columns=["channel_no", "code", "order_id", "seq", "data_time"]).assign(
        data_time=lambda f: pd.to_datetime(f.data_time))


def test_first_appearance_uses_both_trade_legs_and_earliest_bizindex():
    orders = appearances([(1, "600000", 10, 7, "2024-01-02 09:30:00")])
    trades = pd.DataFrame(dict(channel_no=[1], code=["600000"], seq=[5],
                               bid_id=[10], ask_id=[3], data_time=["2024-01-02 09:30:00"]))
    result = first_appearances(dict(order=orders, trade=trades))
    assert result.set_index("order_id").seq.to_dict() == {3: 5, 10: 5}


def test_uniqueness_and_gaps_are_independent_of_message_sequence():
    first = appearances([(1, "600000", 1, 10, "2024-01-02 09:30:00"),
                         (1, "600001", 4, 30, "2024-01-02 09:30:01"),
                         (2, "600002", 1, 2, "2024-01-02 09:30:00")])
    collisions = collision_summary(first)
    assert collisions["numbers_reused_across_channels_or_securities"] == 1
    assert collisions["channel_numbers_reused_across_securities"] == 0
    summary, gaps = audit_scope(first, ("channel_no",))
    assert summary.missing_numbers.sum() == 2
    assert gaps[["lower", "upper"]].values.tolist() == [[2, 3]]
    assert gap_summary(gaps)["prefix_pairs"][0]["missing_numbers"] == 2


def test_same_bizindex_has_unknown_internal_order_and_later_backwards_number_is_counted():
    first = appearances([(1, "600000", 8, 1, "2024-01-02 09:30:00"),
                         (1, "600000", 2, 1, "2024-01-02 09:30:00"),
                         (1, "600000", 3, 2, "2024-01-02 09:30:01")])
    summary, _ = audit_scope(first, ("channel_no",))
    assert summary.arrival_reversals.iloc[0] == 1


def test_security_scope_detects_reuse_inside_channel():
    first = appearances([(1, "600000", 1, 1, "2024-01-02 09:30:00"),
                         (1, "600001", 1, 2, "2024-01-02 09:30:01")])
    assert collision_summary(first)["channel_numbers_reused_across_securities"] == 1
    summary, _ = audit_scope(first, ("channel_no", "code"))
    assert summary.repeated_numbers.sum() == 0
