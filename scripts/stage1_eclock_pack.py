"""Join signed Stage 1 projections by security and date for the native screen."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import struct

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

import _bootstrap  # Adds the project source directories for signed side recovery.
from algobench.ml.szse344_fill_correction import window_side_fill
from stage1_eclock_sources import END, LOAD_CUTS, START


BASE_FIELDS = ('code', 'industry', 'i25', 'f54', 'f70', 'f72', 'b0_morning', 'b0_close',
               'open', 'high', 'low', 'close', 'prev_close', 'volume',
               'mid_morning', 'mid_close', 'ask_entry', 'mid_entry', 'bid_morning', 'bid_close',
               'entry_fraction', 'morning_fraction', 'close_fraction', 'morning_quote_mark')
LOAD_FIELDS = tuple(f'{metric}_{cut.replace(":", "")}' for cut in LOAD_CUTS for metric in
                    ('order', 'trade', 'cancel', 'cancel_submit_1s'))


def projected(path):
    return pq.ParquetFile(path).read(use_threads=False).to_pandas(ignore_metadata=True)


def indexed(frame):
    return frame.set_index('code', verify_integrity=True)


def days_of(frame):
    return {d: indexed(group.drop(columns='date')) for d, group in frame.groupby('date', sort=False)}


def daily(source, tag, day):
    panel = projected(source / f'{tag}-{day}.parquet')
    if 'date' in panel and not panel['date'].eq(day).all():
        raise ValueError(f'daily projection date differs: {tag} {day}')
    return panel.drop(columns='date', errors='ignore')


def frozen_dates(source, market):
    account = 'wangly' if market == 'sz' else 'wenjie'
    doc = json.loads((source / f'{account}-factors.json').read_bytes())
    first = doc['dates'].index(START)
    return [d for d in doc['dates'][first - 20:] if d <= END]


def quote_prices(frame, limits):
    def side_values(block, side):
        limit_name = 'limit_up' if side == 'ask' else 'limit_down'
        limit = limits[limit_name].reindex(block.index)
        partial = block[f'no_{side}_seconds'].gt(0) & block[f'no_{side}_seconds'].lt(block.window_seconds)
        enough = ~(partial & ~limit.gt(0))
        selected = block.loc[enough]
        fill = window_side_fill(selected, limit.loc[enough].to_numpy(), side)
        price = pd.Series(fill.price, index=selected.index).reindex(block.index)
        fraction = pd.Series(fill.fraction, index=selected.index).reindex(block.index)
        return price, fraction

    windows = {name: indexed(block) for name, block in frame.groupby('window', sort=False)}
    entry = windows['entry']
    ask_entry, entry_fraction = side_values(entry, 'ask')
    bid_morning, morning_fraction = side_values(windows['morning'], 'bid')
    ask_morning, _ = side_values(windows['morning'], 'ask')
    bid_close, close_fraction = side_values(windows['close'], 'bid')
    full = entry['uncovered_seconds'].eq(0) & ~entry['missing_quote']
    mid = ((entry['ask_mean'] + entry['bid_mean']) / 2).where(
        full & entry['no_bid_seconds'].eq(0) & entry['no_ask_seconds'].eq(0))
    return dict(ask_entry=ask_entry, mid_entry=mid, entry_fraction=entry_fraction,
                bid_morning=bid_morning, morning_fraction=morning_fraction,
                bid_close=bid_close, close_fraction=close_fraction,
                morning_quote_mark=bid_morning.combine_first(ask_morning))


def stock_industry(path):
    panel = indexed(projected(path))
    if not panel['mode'].isin(['missing', 'historical']).all():
        raise ValueError('industry reference is not historical')
    return panel['industry'].where(panel['mode'].eq('historical')).fillna('').map(
        lambda v: int.from_bytes(hashlib.sha256(v.encode()).digest()[:4], 'little') if v else 0)


def pack(source, market, target, *, wide=False, through=None):
    calendar = frozen_dates(source, market)
    eval_dates = [d for d in calendar if d >= START]
    if len(eval_dates) != 566:
        raise ValueError('incomplete R01 evaluation calendar')
    if through is not None:
        if through not in eval_dates:
            raise ValueError('inspection cutoff must be an evaluation date')
        calendar = [d for d in calendar if d <= through]
    dates_by_month = {}
    for day in calendar:
        dates_by_month.setdefault(day[:7], []).append(day)
    prices, auction, scores = {}, {}, {}
    for month in dates_by_month:
        current = projected(source / f'sz-l1-{month}.parquet')
        selected = current[current.market.eq('szse' if market == 'sz' else 'sse')]
        prices.update(days_of(selected.drop(columns='market')))
    auction_market = 'szse' if market == 'sz' else 'sse'
    for year in sorted({d[:4] for d in calendar if d >= START}):
        auction.update(days_of(projected(source / f'sz-auction-{auction_market}-{year}.parquet')))
    for horizon in ('morning', 'close'):
        stages = [projected(source / f'{market}-predictions-{horizon}-{stage}.parquet')
                  for stage in ('oof', 'seen', 'unseen')]
        if [len(frame.date.unique()) for frame in stages] != [308, 176, 82]:
            raise ValueError('B0 segment sizes differ')
        if list(pd.concat(stages).date.drop_duplicates()) != eval_dates:
            raise ValueError('B0 signed dates differ')
        scores[horizon] = days_of(pd.concat(stages, ignore_index=True))
    industries = {p.stem.rsplit('industry-', 1)[-1]: stock_industry(p)
                  for p in source.glob(f'{market}-industry-*.parquet')}
    def columns(tag):
        file = source / f'{market}-{tag}-{eval_dates[0]}.parquet'
        return tuple(k for k in pq.ParquetFile(file).schema_arrow.names if k not in ('date', 'code'))

    normal = columns('factors')
    extra = columns('wide') if wide else ()
    legacy = (*normal, *extra)
    fields = (*BASE_FIELDS, *(LOAD_FIELDS if market == 'sz' else ()), *legacy)
    temporary = target.with_suffix('.partial')
    with temporary.open('wb') as stream:
        stream.write(b'S1EC0001')
        stream.write(struct.pack('<III', len(calendar), len(fields), len(BASE_FIELDS) + (len(LOAD_FIELDS) if market == 'sz' else 0)))
        for field in fields:
            blob = (f'ord__{field}' if field in extra else field).encode('ascii')
            stream.write(struct.pack('<I', len(blob)) + blob)
        for day in calendar:
            f = indexed(daily(source, f'{market}-factors', day)).sort_index()
            fields_day = {c: f[c] for c in normal}
            fields_day['code'] = f.index.astype(int)
            stamp = max((s for s in industries if s < (date.fromisoformat(day)-timedelta(days=1)).isoformat()), default=None)
            if stamp:
                fields_day['industry'] = industries[stamp].reindex(f.index).fillna(0)
            for key in ('f54', 'f70', 'f72'):
                left, = [c for c in legacy if c.removeprefix('old__').startswith(key + '_')
                         and '_eventmatch_' not in c and '__side_buy__' in c]
                right = left.replace('__side_buy__', '__side_sell__')
                fields_day[key] = f[left] - f[right]
            if day in prices:
                for key in ('open', 'high', 'low', 'close', 'prev_close', 'volume'):
                    fields_day[key] = prices[day][key].reindex(f.index)
            if day in auction:
                fields_day['i25'] = auction[day].iloc[:, 0].reindex(f.index)
            load = source / f'sz-load-{day}.parquet'
            if market == 'sz' and load.exists():
                values = indexed(daily(source, 'sz-load', day)).reindex(f.index)
                fields_day.update({c: values[c] for c in LOAD_FIELDS})
            if day >= START:
                if wide:
                    other = indexed(daily(source, f'{market}-wide', day)).sort_index()
                    if not other.index.equals(f.index):
                        raise ValueError(f'wide legacy keys differ: {market} {day}')
                fields_day.update({k: v.reindex(f.index) for k, v in quote_prices(
                    daily(source, f'{market}-windows', day), prices[day]).items()})
                for horizon in ('morning', 'close'):
                    label = indexed(daily(source, f'{market}-{horizon}', day))
                    score = scores[horizon][day]['ensemble']
                    if set(score.index) != set(label.index[label.selection_eligible]):
                        raise ValueError(f'B0 keys differ from signed eligible labels: {market} {day} {horizon}')
                    fields_day[f'b0_{horizon}'] = score.reindex(f.index)
                    fields_day[f'mid_{horizon}'] = label['mid_return'].reindex(f.index)
            ordinary_fields = fields[:len(fields) - len(extra)]
            matrix = pd.DataFrame(fields_day, index=f.index).reindex(columns=ordinary_fields).to_numpy(dtype='<f8')
            stream.write(struct.pack('<II', int(day.replace('-', '')), len(matrix)))
            stream.write(np.ascontiguousarray(matrix).tobytes())
            if extra:
                encoded = (other[list(extra)].fillna(65535).to_numpy(dtype='<u2') if day >= START
                           else np.full((len(matrix), len(extra)), 65535, dtype='<u2'))
                stream.write(np.ascontiguousarray(encoded).tobytes())
    temporary.replace(target)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source', type=Path)
    cli.add_argument('market', choices=('sz', 'sh'))
    cli.add_argument('target', type=Path)
    cli.add_argument('--wide', action='store_true')
    cli.add_argument('--through', help='truncate the packed calendar for native inspection only')
    args = cli.parse_args()
    pack(args.source, args.market, args.target, wide=args.wide, through=args.through)


if __name__ == '__main__':
    main()
