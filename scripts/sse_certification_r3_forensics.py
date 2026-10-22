"""Opening auction and full-cancellation facts from bounded replay callbacks."""
from collections import Counter, defaultdict
from types import SimpleNamespace
import numpy as np
import pandas as pd
from sse_certification_r2_external import ExternalAudit, snapshot_signature


class ReferenceView:
    """Read-only quote/remaining view of the independent ledger for known failures."""
    def __init__(self, reference):
        self.reference = reference
        self.orders = self

    @property
    def bid_book(self):
        return self.reference.levels['B']

    @property
    def ask_book(self):
        return self.reference.levels['S']

    def get(self, oid):
        state = self.reference.resting.get(oid)
        return None if state is None else SimpleNamespace(side=state[0],price_i=state[1],remaining=state[2])

    def depth(self, side, n=10):
        return self.reference.depth(side,n)

    def best_price(self, side):
        prices,_ = self.reference.depth(side,1)
        return prices[0] if prices else None


def auction_price_volume(bids, asks):
    """SSE 2023 trading rule 3.5.2, applied to submitted price levels."""
    if not bids or not asks:
        return dict(price=None, volume=0, candidate_prices=0)
    prices = np.array(sorted(set(bids) | set(asks)), dtype=np.int64)
    b = np.array([bids.get(int(p), 0) for p in prices], dtype=np.int64)
    s = np.array([asks.get(int(p), 0) for p in prices], dtype=np.int64)
    demand = np.cumsum(b[::-1])[::-1]
    supply = np.cumsum(s)
    volume = np.minimum(demand, supply)
    best = int(volume.max())
    if best == 0:
        return dict(price=None, volume=0, candidate_prices=0)
    strict_b, strict_s = demand-b, supply-s
    valid = (volume == best) & (strict_b <= best) & (strict_s <= best)
    valid &= ((demand <= best) | (supply <= best))
    unmatched = demand+supply-2*volume
    valid &= unmatched == unmatched[valid].min()
    selected = prices[valid]
    midpoint=(int(selected[0])+int(selected[-1]))//2
    return dict(price=((midpoint+50)//100)*100, midpoint_price=midpoint,volume=best,
        candidate_prices=len(selected), candidate_min=int(selected[0]), candidate_max=int(selected[-1]),
        unmatched_volume=int(unmatched[valid][0]))


def price_position(book, side, price):
    own = book.best_price(side)
    opposite = book.best_price('S' if side == 'B' else 'B')
    sign = 1 if side == 'B' else -1
    if opposite is not None and sign*(price-opposite) >= 0:
        return 'immediately_executable'
    if own is None or sign*(price-own) > 0:
        return 'improves_own_best'
    return 'equals_own_best' if price == own else 'worse_than_own_best'


class ForensicAudit:
    def __init__(self, events, auction, day):
        self.day = day
        self.events = events
        self.auction = auction
        self.targets = set(events.loc[events.etype.eq('cancel'), 'order_id'].astype(int))
        self.last_related = {}
        self.arrivals = {}
        self.counts = Counter()
        self.seconds = Counter()
        self.continuous_seconds = Counter()
        self.samples = defaultdict(list)
        opening = events.loc[events.etype.eq('trade') & events.ts.lt(day+' 09:30:00')]
        self.first_trade = int(opening.index[0]) if len(opening) else None
        self.actual = dict(trades=len(opening), volume=int(opening.qty.sum()),
            prices=sorted(int(p) for p in opening.price_tick.unique()))
        self.calculated = None
        self.last_preopen = int(np.searchsorted(pd.to_datetime(events.ts).to_numpy('datetime64[ns]'),
            np.datetime64(day+'T09:30:00'), side='left')-1)
        rows = [dict(r, external_last_price=True) for r in auction.to_dict('records')
                if int(r['mdtime']) >= 92500000 and int(r['mdtime']) < 93000000
                and str(r.get('tradingphasecode')) not in ('1','None','NULL','nan')
                and int(r['totalvolumetrade']) >= self.actual['volume'] and int(r['numtrades']) >= self.actual['trades']
                and int(r['totalvolumetrade']) > 0]
        self.after = ExternalAudit(events, rows, pd.DataFrame(), day)
        self.legacy_first = next((r for r in sorted(auction.to_dict('records'), key=lambda r:int(r['mdtime']))
                                 if int(r['mdtime']) > 92500000), None)
        self.legacy_final_book = None

    def before(self, pos, row, book):
        if pos == self.first_trade:
            self.calculated = auction_price_volume(book.bid_book, book.ask_book)
        if row.etype == 'cancel':
            oid = int(row.order_id)
            state = book.orders.get(oid)
            prior = self.last_related.get(oid)
            if state is not None and int(row.qty) == state.remaining and prior is not None:
                seq, ts, kind = prior
                dt = (pd.Timestamp(row.ts)-ts).total_seconds()
                same = dt == 0
                adjacent = int(row.seq) == seq+1
                groups = []
                if same:
                    groups.append('same_timestamp_adjacent' if adjacent else 'same_timestamp_nonadjacent')
                if 0 <= dt <= 1:
                    groups.append('within_one_second')
                seconds = row.ts.hour*3600+row.ts.minute*60+row.ts.second
                period = ('0915_0920' if 33300 <= seconds < 33600 else '0920_0925' if seconds < 33900
                          else '0925_0930' if seconds < 34200 else '0930_0935')
                arrival = self.arrivals.get(oid, {})
                position = arrival.get('price_position', 'unknown')
                for group in groups:
                    key = '|'.join((group, period, kind, state.side, position))
                    self.counts[key] += 1
                    if 33300 <= seconds < 33360:
                        self.seconds[group+'|'+str(seconds-33300)] += 1
                    if 34200 <= seconds < 34500:
                        self.continuous_seconds[group+'|'+str(seconds-34200)] += 1
                    if len(self.samples[group]) < 20:
                        self.samples[group].append(dict(order_id=oid, preceding_kind=kind, preceding_seq=seq,
                            cancel_seq=int(row.seq), time=str(row.ts), side=state.side, price=state.price_i,
                            quantity=int(row.qty), latency_seconds=dt, price_position=position,
                            add_seq=arrival.get('seq'), add_time=arrival.get('time')))
        if row.etype == 'order' and int(row.order_id) in self.targets:
            oid = int(row.order_id)
            self.arrivals[oid] = dict(seq=int(row.seq), time=str(row.ts),
                price_position=price_position(book, str(row.side), int(row.price_tick)))
            self.last_related[oid] = (int(row.seq), pd.Timestamp(row.ts), 'A')
        elif row.etype == 'trade':
            for oid in (int(row.bid_id), int(row.ask_id)):
                if oid in self.targets:
                    self.last_related[oid] = (int(row.seq), pd.Timestamp(row.ts), 'trade')

    def needs_signature(self, pos):
        return self.after.needs_signature(pos) or pos == self.last_preopen

    def consume(self, pos, signature):
        if pos == self.last_preopen:
            self.legacy_final_book = signature
        self.after.consume(pos, signature)

    def result(self, processed):
        exact = [r for r in self.auction.to_dict('records') if int(r['mdtime']) == 92500000]
        virtual = [r for r in exact if str(r.get('tradingphasecode')) == '1']
        calculation = self.calculated
        opening = dict(calculated=calculation, actual=self.actual, virtual_frames=len(virtual),
            exact_0925_nonvirtual_frames=len(exact)-len(virtual),
            virtual_nonzero_statistics_frames=sum(int(r['numtrades'])!=0 or int(r['totalvolumetrade'])!=0
                or int(r['lastpx'])!=0 for r in virtual),
            actual_comparable=calculation is not None and bool(self.actual['trades']),
            actual_price_equal=calculation is not None and self.actual['prices'] == [calculation['price']],
            actual_volume_equal=calculation is not None and self.actual['volume'] == calculation['volume'],
            virtual_price_compared=0, virtual_price_equal=0, virtual_volume_equal=0,
            after_cumulative=self.after.result(processed=processed)['counts'])
        for row in virtual:
            signature = snapshot_signature(row)
            if calculation is not None:
                opening['virtual_price_compared'] += 1
                opening['virtual_price_equal'] += signature[0][0] == signature[2][0] == calculation['price']
                opening['virtual_volume_equal'] += signature[1][0] == signature[3][0] == calculation['volume']
        if self.legacy_first is None or self.legacy_final_book is None:
            opening['legacy_comparison'] = 'missing_frame_or_replay'
        elif snapshot_signature(self.legacy_first) == self.legacy_final_book:
            opening['legacy_comparison'] = 'equal'
        elif int(self.legacy_first['numtrades']) < self.actual['trades'] or int(self.legacy_first['totalvolumetrade']) < self.actual['volume']:
            opening['legacy_comparison'] = 'first_frame_precedes_auction_cumulative_publication'
        else:
            probes = [p for p in self.after.probes if p['kind'] == 'existence'
                      and int(self.after.rows[p['index']]['mdtime']) == int(self.legacy_first['mdtime'])]
            opening['legacy_comparison'] = ('first_frame_matches_intermediate_postauction_state'
                if any(p['matched'] for p in probes) else 'first_frame_no_cumulative_interval_match')
        return dict(opening=opening, cancellation_counts=dict(self.counts),
            cancellation_first_minute=dict(self.seconds), cancellation_samples=dict(self.samples),
            cancellation_continuous_second=dict(self.continuous_seconds))
