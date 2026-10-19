from __future__ import annotations

import pandas as pd

from .config import BenchConfig
from .paths import ensure_reuse_paths


def build_l1_series(events: pd.DataFrame, cfg: BenchConfig | None = None, *, replay_version='native-corrected-v1') -> pd.DataFrame:
    if cfg is not None:
        ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    else:
        ensure_reuse_paths()
    from lowlat.events import standardize_events
    from snapshot.orderbook import BUY, SELL
    from snapshot.native_replay import prepare_replay, apply_replay_event

    ev = standardize_events(events)
    book,ev = prepare_replay(ev,replay_version=replay_version)
    rows: list[dict[str, object]] = []
    previous = (0,0,0,0)
    for row in ev.itertuples(index=False):
        apply_replay_event(book,row)
        bid_prices, bid_qtys = book.depth(BUY, top_n=1)
        ask_prices, ask_qtys = book.depth(SELL, top_n=1)
        bid = int(bid_prices[0]) if bid_prices else 0
        ask = int(ask_prices[0]) if ask_prices else 0
        quote = (bid,ask,int(bid_qtys[0]) if bid_qtys else 0,int(ask_qtys[0]) if ask_qtys else 0)
        rows.append(
            {
                "event_pos": int(row.event_pos),
                "seq": int(row.seq),
                "ts": row.ts,
                "bid": bid,
                "ask": ask,
                "bidqty": int(bid_qtys[0]) if bid_qtys else 0,
                "askqty": int(ask_qtys[0]) if ask_qtys else 0,
                "mid": (bid + ask) / 2.0 if bid and ask else 0.0,
                "quote_changed": True if replay_version == 'original' else quote != previous,
            }
        )
        previous = quote
    result = pd.DataFrame(rows)
    result.attrs['native_replay_contract'] = replay_version
    return result


def sample_bars(events: pd.DataFrame, cfg: BenchConfig | None = None, *, seconds: float | None = None, replay_version='native-corrected-v1') -> pd.DataFrame:
    freq_s = float(seconds if seconds is not None else (cfg.raw["runtime"]["time_bucket_s"] if cfg is not None else 1))
    l1 = build_l1_series(events, cfg=cfg,replay_version=replay_version)
    if l1.empty:
        return pd.DataFrame(columns=["bucket_ts", "mid_1s", "bid_1s", "ask_1s", "bidqty_1s", "askqty_1s"])
    if not 0 < freq_s < float('inf'):
        raise ValueError('bar interval must be positive and finite')
    frame = l1.sort_values(['ts','event_pos'],kind='stable').set_index('ts')
    sampling = {} if replay_version == 'original' else dict(closed='right',label='right')
    sampled = frame.resample(f"{freq_s:g}s",**sampling).last().ffill()
    out = sampled.reset_index(names="bucket_ts")
    result = out.rename(
        columns={
            "mid": "mid_1s",
            "bid": "bid_1s",
            "ask": "ask_1s",
            "bidqty": "bidqty_1s",
            "askqty": "askqty_1s",
        }
    )[["bucket_ts", "mid_1s", "bid_1s", "ask_1s", "bidqty_1s", "askqty_1s"]]
    result.attrs.update(native_replay_contract=replay_version,
        sample_timestamp_contract='asof-right-boundary-v1' if replay_version != 'original' else 'bucket-start-last-v1')
    return result


def bucketize(df: pd.DataFrame, ts_col: str = "ts", *, seconds: int = 60) -> pd.Series:
    ts = pd.to_datetime(df[ts_col])
    return ts.dt.floor(f"{int(seconds)}s")


def aggregate_day(bucket_panel: pd.DataFrame, *, metric_prefix: str) -> pd.DataFrame:
    numeric = bucket_panel.select_dtypes("number").columns.tolist()
    cols = [c for c in numeric if c.startswith(metric_prefix)]
    keys = [c for c in ["code", "date"] if c in bucket_panel.columns]
    if not cols or not keys:
        return pd.DataFrame()
    return bucket_panel.groupby(keys, as_index=False)[cols].sum()
