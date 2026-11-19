import numpy as np
import pandas as pd


def test_sse_clock_handles_later_add_with_earlier_sequence():
    from algobench.formal_sse_clock_stream import StreamingEquityClock
    from algobench.sse_channel_sequence import EQUITY_CLOCK, build_channel_index
    from intraday_r06_sse_clock import AXES, RollingClocks, stock_projection
    from snapshot.query_plan import RawCodeFrames

    day = "2024-07-02"
    cuts = tuple(pd.Timestamp(f"{day} {label}") for label in ("09:35", "09:36", "09:37"))
    code = "600000"

    def table(data, columns):
        frame = pd.DataFrame(data, columns=["seq", "data_time", *columns])
        frame["data_time"] = pd.to_datetime(day + " " + frame["data_time"], errors="raise")
        return frame.assign(code=code, channel_no=1)

    orders = table([(1, "09:29:00", 10), (2, "09:36:00", 100), (5, "09:35:03", 101)], ["order_id"])
    trades = table([(3, "09:35:01", 100, 10, "B"), (4, "09:35:02", 101, 10, "B")],
                   ["bid_id", "ask_id", "side"])
    cancels = table([(6, "09:36:59", 10)], ["order_id"])
    item = RawCodeFrames(day, code, orders, trades, cancels)
    opening, projection = stock_projection(item, cutoffs=cuts, expected_channels={1})
    stream = StreamingEquityClock(day)
    stream.merge(opening)
    clock_map, _ = stream.finish()
    clock = RollingClocks.__new__(RollingClocks)
    clock.day, clock.cutoffs, clock.version, clock.source_sha256 = day, cuts, "test", "fixture"
    _, _, buckets, overrides = projection
    clock.parts = {1: (buckets, [(buckets, overrides)])}
    clock.opening = clock_map
    for cutoff in cuts:
        exact = build_channel_index(trades, orders, cancels, day=day, channel_no=1,
                                    clock=EQUITY_CLOCK, cutoff=str(cutoff.time()))
        result = clock.at(cutoff, 1)
        for name in AXES:
            np.testing.assert_array_equal(getattr(result, name), getattr(exact, name))
        assert result.completeness == exact.completeness
    assert clock.at(cuts[1], 1).births.tolist() == [3, 4]
    assert clock.at(cuts[2], 1).births.tolist() == [4]
