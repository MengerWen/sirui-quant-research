"""Separate point holdout, second-window and cumulative-interval evidence."""
from collections import Counter, defaultdict
import numpy as np
import pandas as pd
from certify_native_replay_foundation import offset_fit
from diagnose_szse_snapshots import align_positions
from sse_certification_r2_independent import parse_queue

QUEUE_COLUMNS = ('buypricequeue', 'buyorderqtyqueue', 'sellpricequeue', 'sellorderqtyqueue')


def snapshot_signature(row):
    return tuple(parse_queue(row[c]) for c in QUEUE_COLUMNS)


def snapshot_ns(day, mdtime):
    digits = f'{int(mdtime):09d}'
    return pd.Timestamp(day+' '+digits[:2]+':'+digits[2:4]+':'+digits[4:6]+'.'+digits[6:]).value


def aligned_external(cached, supplement, day):
    counters = Counter(cached_rows=len(cached), supplement_rows=len(supplement))
    lookup = defaultdict(set)
    for r in supplement.to_dict('records'):
        lookup[int(r['mdtime'])].add((int(r['numtrades']), int(r['totalvolumetrade']), int(r['lastpx'])))
    output = []
    for row in cached.to_dict('records'):
        candidates = lookup.get(int(row['mdtime']), set())
        same = [(n, v, p) for n, v, p in candidates if n == int(row['numtrades']) and v == int(row['totalvolumetrade'])]
        if len(same) == 1:
            output.append(dict(row, lastpx=same[0][2], external_last_price=True))
            counters['aligned_rows'] += 1
        else:
            counters['missing_key' if not candidates else 'cumulative_mismatch_or_ambiguous'] += 1
            counters['count_mismatch'] += bool(candidates) and not any(n == int(row['numtrades']) for n, _, _ in candidates)
            counters['volume_mismatch'] += bool(candidates) and not any(v == int(row['totalvolumetrade']) for _, v, _ in candidates)
            output.append(dict(row, lastpx=None, external_last_price=False))
    return output, dict(counters)


class ExternalAudit:
    def __init__(self, events, rows, auction, day):
        self.rows, self.auction, self.day = rows, auction.to_dict('records'), day
        self.signatures = [snapshot_signature(r) for r in rows]
        self.counts = Counter(snapshot_rows=len(rows), auction_rows=len(auction))
        self.samples = []
        self.times = pd.to_datetime(events.ts).to_numpy('datetime64[ns]').astype(np.int64)
        self.events = events
        self.open = pd.Timestamp(day+' 09:30:00').value
        self.end = pd.Timestamp(day+' 09:35:00').value
        self.starts = defaultdict(list)
        self.points = defaultdict(list)
        self.active = []
        self.probes = []
        self.fit = dict(status='no_training', training=0, heldout=0)
        self.window_fit = dict(status='no_training', training=0, heldout=0)
        self.distinct = Counter()
        self.auction_book = None
        self.last_preopen_pos = int(np.searchsorted(self.times, self.open, side='left')-1)
        trades = np.flatnonzero(events.etype.to_numpy() == 'trade')
        self.trade_positions = trades
        volumes = np.cumsum(events.qty.to_numpy(np.int64)[trades], dtype=np.int64)
        prices = events.price_tick.to_numpy(np.int64)[trades]
        by_volume = {int(v): j for j, v in enumerate(volumes)}
        valid, valid_indices = [], []
        for i, row in enumerate(rows):
            v, n = int(row['totalvolumetrade']), int(row['numtrades'])
            j = by_volume.get(v)
            zero = v == n == 0
            if zero:
                low, high = -1, int(trades[0]-1) if len(trades) else len(events)-1
            elif j is not None and n == j+1:
                low, high = int(trades[j]), int(trades[j+1]-1) if j+1 < len(trades) else len(events)-1
            else:
                low = high = -2
            self.counts['volume_mismatch'] += not zero and j is None
            self.counts['count_mismatch'] += j is not None and n != j+1
            if row['external_last_price']:
                self.counts['last_price_compared'] += j is not None
                self.counts['last_price_mismatch'] += j is not None and int(row['lastpx']) != int(prices[j])
            else:
                self.counts['last_price_blocked'] += 1
            if low >= -1:
                self.add_probe(low, high, i, 'existence')
                self.counts['existence_compared'] += 1
            if low >= 0 and row['external_last_price'] and int(row['lastpx']) == int(prices[j]):
                valid.append(dict(source_event_time=pd.Timestamp(snapshot_ns(day, row['mdtime'])),
                    total_volume=v, num_trades=n, last_price=int(row['lastpx'])/10000))
                valid_indices.append(i)
        if valid:
            positions, _ = align_positions(events, pd.DataFrame(valid))
            self.fit, selected = offset_fit(positions, self.times, start=self.open, end=self.end)
            if self.fit['status'] == 'no_training_triples':
                self.fit['status'] = 'no_training'
            for i, ts in selected:
                self.points[int(np.searchsorted(self.times, ts, side='right')-1)].append(valid_indices[i])
            training = [(i, r) for i, r in enumerate(positions) if (r['snapshot_ns']-self.open)//3_000_000_000 % 2 == 0]
            held = [(i, r) for i, r in enumerate(positions) if (r['snapshot_ns']-self.open)//3_000_000_000 % 2 == 1]
            if training:
                lower = max(int(self.times[r['interval_low']])-r['snapshot_ns']-1_000_000_000 for _, r in training)
                upper = min((int(self.times[r['interval_high']+1]) if r['interval_high']+1 < len(self.times) else self.end)-r['snapshot_ns'] for _, r in training)
                self.window_fit = dict(status='fitted' if lower < upper else 'no_fixed_offset', training=len(training), heldout=len(held), lower_ns=lower, upper_ns=upper)
                if lower < upper:
                    for i, r in held:
                        a, b = r['interval_low'], r['interval_high']
                        lo_time, hi_time = r['snapshot_ns']+lower, r['snapshot_ns']+1_000_000_000+upper
                        # Include the state already in force at the lower boundary.
                        lo = max(a, int(np.searchsorted(self.times, lo_time, side='right')-1))
                        hi = min(b, int(np.searchsorted(self.times, hi_time, side='left')-1))
                        self.add_probe(lo, hi, valid_indices[i], 'window')
        if not len(events):
            self.consume(-1, (tuple([0]*10),)*4)

    def add_probe(self, low, high, index, kind):
        probe = dict(low=low, high=high, index=index, kind=kind, states=set(), matched=False, visited=0)
        self.probes.append(probe)
        if low <= high:
            self.starts[low].append(probe)

    def consume(self, pos, signature):
        self.active = [p for p in self.active if p['high'] >= pos]
        self.active.extend(self.starts.get(pos, []))
        if pos == self.last_preopen_pos:
            self.auction_book = signature
        for i in self.points.get(pos, []):
            self.counts['heldout_compared'] += 1
            equal = signature == self.signatures[i]
            self.counts['heldout_equal'] += equal
            self.counts['heldout_fields_compared'] += 40
            self.counts['heldout_fields_equal'] += sum(a == b for actual, expected in zip(signature, self.signatures[i]) for a, b in zip(actual, expected))
        for probe in self.active:
            probe['visited'] += 1
            probe['matched'] |= signature == self.signatures[probe['index']]
            if probe['kind'] == 'window':
                probe['states'].add(signature)

    def needs_signature(self, pos):
        return bool(self.active or pos in self.starts or pos in self.points or pos == self.last_preopen_pos)

    def result(self, *, processed):
        for probe in self.probes:
            kind = probe['kind']
            complete = processed > probe['high']
            if kind == 'existence':
                self.counts['existence_equal'] += probe['matched']
                self.counts['existence_incomplete'] += not complete
                if not probe['matched'] and len(self.samples) < 10:
                    row = self.rows[probe['index']]
                    self.samples.append(dict(kind='interval_no_match' if complete else 'replay_unavailable',
                        mdtime=int(row['mdtime']), count=int(row['numtrades']), volume=int(row['totalvolumetrade']),
                        low=probe['low'], high=probe['high'], visited=probe['visited']))
            else:
                if not complete:
                    self.counts['window_incomplete'] += 1
                    continue
                n = len(probe['states'])
                self.distinct[str(n)] += 1
                self.counts['window_compared'] += 1
                if n == 1:
                    self.counts['window_unique_compared'] += 1
                    self.counts['window_unique_equal'] += probe['matched']
                elif n > 1:
                    self.counts['window_multiple_compared'] += 1
                    self.counts['window_multiple_exists'] += probe['matched']
        opening = self.events.loc[self.events.etype.eq('trade') & self.events.ts.lt(self.day+' 09:30:00')]
        auction = sorted(self.auction, key=lambda r: int(r['mdtime']))
        if auction:
            expected = (len(opening), int(opening.qty.sum()), int(opening.price_tick.iloc[-1]) if len(opening) else 0)
            first = auction[0]
            first_rows=[r for r in auction if int(r['mdtime'])==int(first['mdtime'])]
            first_variants={(int(r['numtrades']),int(r['totalvolumetrade']),int(r['lastpx'])) for r in first_rows}
            self.counts['auction_first_timestamp_ambiguous_stock_days'] += len(first_variants)>1
            self.counts['auction_exact_0925_rows'] += sum(int(r['mdtime'])==92500000 for r in auction)
            for observed in sorted(first_variants):
                self.counts['auction_statistics_compared'] += 1
                for name, a, b in zip(('count', 'volume', 'last_price'), observed, expected):
                    self.counts['auction_'+name+'_mismatch'] += a != b
                if observed!=expected and len(self.samples)<15:
                    self.samples.append(dict(kind='auction_first_statistics_mismatch',mdtime=int(first['mdtime']),
                        external_statistics=observed,raw_auction_statistics=expected))
            after=[r for r in auction if int(r['mdtime'])>92500000]
            if after:
                first_after=int(after[0]['mdtime'])
                variants={snapshot_signature(r) for r in after if int(r['mdtime'])==first_after}
                self.counts['auction_first_after_0925_ambiguous_stock_days'] += len(variants)>1
                for signature in variants:
                    self.counts['auction_book_compared'] += self.auction_book is not None
                    self.counts['auction_book_equal'] += self.auction_book == signature
            else:
                self.counts['auction_no_strictly_after_0925_stock_days'] += 1
            initial = (int(first['numtrades']), int(first['totalvolumetrade']), int(first['lastpx']), snapshot_signature(first))
            for row in auction[1:]:
                now = (int(row['numtrades']), int(row['totalvolumetrade']), int(row['lastpx']), snapshot_signature(row))
                self.counts['auction_followup_rows'] += 1
                for name,a,b in zip(('count','volume','last_price','ten_levels'),now,initial):
                    self.counts['auction_changed_'+name+'_rows'] += a!=b
                if now != initial:
                    self.counts['auction_changed_rows'] += 1
                    if len(self.samples) < 15:
                        self.samples.append(dict(kind='auction_changed', mdtime=int(row['mdtime']), first_mdtime=int(first['mdtime']), statistics=now[:3]))
        else:
            self.counts['auction_missing_stock_days'] += 1
        return dict(counts=dict(self.counts), fixed_fit=self.fit, second_window_fit=self.window_fit,
            window_distinct_states=dict(self.distinct), samples=self.samples)
