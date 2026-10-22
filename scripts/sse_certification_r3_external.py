"""Bounded cumulative-interval, monotone and native queue evidence."""
from collections import Counter
from decimal import Decimal,InvalidOperation
import json
import numpy as np
import pandas as pd
from sse_certification_r2_external import ExternalAudit, snapshot_ns, snapshot_signature
from sse_certification_r2_independent import parse_queue
from sse_certification_r3_forensics import ForensicAudit

QUEUE_FIELDS = ('buyorderqueue', 'sellorderqueue', 'buynumordersqueue', 'sellnumordersqueue')


def has_queue(row):
    return all(field in row and row[field] is not None and str(row[field]).upper() not in
        ('NULL','\\N','NAN','NONE','<NA>') for field in QUEUE_FIELDS)


def queue_signature(book):
    result = []
    for side in ('B', 'S'):
        prices, _ = book.depth(side, 10)
        levels = [tuple(book.orders[oid].remaining for oid in book.queues.get((side, price), ())
                        if book.orders[oid].remaining > 0) for price in prices]
        result.append(levels[0] if levels else ())
        result.append(tuple(len(q) for q in levels) + (0,) * (10-len(levels)))
    return result[0], result[2], result[1], result[3]


def external_queue(row):
    return (parse_order_prefix(row['buyorderqueue']),parse_order_prefix(row['sellorderqueue']),
        parse_level_order_counts(row['buynumordersqueue']),parse_level_order_counts(row['sellnumordersqueue']))


def native_slots(value):
    raw=str(value).strip()
    return json.loads(raw) if raw.startswith('[') else raw.split('|') if raw else []


def parse_level_order_counts(value):
    if len(native_slots(value))!=10:
        raise ValueError('native order-count queue requires ten published levels')
    return parse_queue(value)


def parse_order_prefix(value):
    values=native_slots(value)
    if len(values)>50:
        raise ValueError('native best-price queue exceeds fifty slots')
    numbers=[Decimal(str(v)) for v in values]
    if any(v<0 or v!=int(v) for v in numbers):
        raise ValueError('native queue requires nonnegative integer quantities')
    result=[int(v) for v in numbers]
    while result and result[-1]==0:
        result.pop()
    if 0 in result:
        raise ValueError('native positive queue prefix contains an empty interior slot')
    return tuple(result)


def queue_equal(expected, actual):
    # Source queues may publish a bounded prefix of the best-level queue.
    return (all(tuple(a[:len(e)]) == tuple(e) for e, a in zip(expected[:2], actual[:2]))
            and expected[2:] == actual[2:])


class OrderedExternalAudit(ExternalAudit):
    def __init__(self, events, rows, auction, day, *, queue_semantics=False, subsecond=False, forensics=True):
        self.book = None
        self.queue_semantics = queue_semantics
        self.subsecond = subsecond
        self.queue_samples = []
        self.queue_description = Counter()
        self.ordered = []
        self.cursor = 0
        self.breakpoint = None
        self.last_selected = -1
        self.selected_positions = {}
        self.matched_frames = set()
        self.top10_exposed = False
        self.forensic = None
        super().__init__(events, rows, auction, day)
        self.forensic = ForensicAudit(events, auction, day) if forensics else None
        self.legacy_fixed_fit = self.fit
        by_index = {p['index']: p for p in self.probes if p['kind'] == 'existence'}
        self.ordered = [(i, by_index.get(i)) for i in sorted(range(len(rows)), key=lambda i: int(rows[i]['mdtime']))]
        for probe in by_index.values():
            probe['queue_matched'] = False
            probe['queue_compared'] = False
        if subsecond:
            self._subsecond_fit(by_index)

    def _subsecond_fit(self, by_index):
        valid = []
        for i, row in enumerate(self.rows):
            probe = by_index.get(i)
            if probe is None or probe['low'] < 0 or row.get('exchange_ns') is None:
                continue
            if not row.get('external_last_price', False):
                continue
            j = int(np.searchsorted(self.trade_positions, probe['low']))
            if j >= len(self.trade_positions) or int(self.events.price_tick.iloc[self.trade_positions[j]]) != int(row['lastpx']):
                continue
            valid.append((i, probe, int(row['exchange_ns']), snapshot_ns(self.day, row['mdtime'])))
        train = [r for r in valid if (r[3]-self.open)//3_000_000_000 % 2 == 0]
        held = [r for r in valid if (r[3]-self.open)//3_000_000_000 % 2 == 1]
        self.points.clear()
        self.fit = dict(status='no_training', training=len(train), heldout=len(held), grid='mdtime three-second parity')
        if not train:
            return
        lower = max(int(self.times[p['low']])-ts for _, p, ts, _ in train)
        upper = min((int(self.times[p['high']+1]) if p['high']+1 < len(self.times) else self.end)-ts
                    for _, p, ts, _ in train)
        if lower >= upper:
            self.fit.update(status='no_fixed_offset', lower_ms=lower/1e6, upper_ms=upper/1e6)
            return
        delta = 0 if lower <= 0 < upper else (lower+upper)//2
        self.fit.update(status='fitted', offset_ms=delta/1e6, lower_ms=lower/1e6, upper_ms=upper/1e6)
        for i, _, ts, _ in held:
            self.points[int(np.searchsorted(self.times, ts+delta, side='right')-1)].append(i)

    def bind_book(self, book):
        self.book = book

    def before_event(self, pos, row, book):
        if self.forensic is not None:
            self.forensic.before(pos, row, book)

    def needs_signature(self, pos):
        return super().needs_signature(pos) or (self.forensic is not None and self.forensic.needs_signature(pos))

    def consume(self, pos, signature):
        super().consume(pos, signature)
        if self.forensic is not None:
            self.forensic.consume(pos, signature)
        for probe in self.active:
            if probe['kind'] != 'existence' or signature != self.signatures[probe['index']]:
                continue
            self.matched_frames.add(probe['index'])
            row = self.rows[probe['index']]
            if probe.get('queue_matched') or self.book is None or not has_queue(row):
                continue
            try:
                expected, actual = external_queue(row), queue_signature(self.book)
            except (ValueError, TypeError, InvalidOperation, json.JSONDecodeError) as error:
                if not probe.get('queue_parse_failed'):
                    self.queue_description['parse_failures'] += 1
                    probe['queue_parse_failed'] = True
                continue
            probe['queue_compared'] = True
            probe['queue_matched'] |= queue_equal(expected, actual)
        while self.breakpoint is None and self.cursor < len(self.ordered):
            i, probe = self.ordered[self.cursor]
            if probe is None or probe['high'] < pos:
                self.breakpoint = dict(mdtime=int(self.rows[i]['mdtime']), index=i,
                    reason='no_cumulative_interval' if probe is None else 'no_matching_nondecreasing_state',
                    previous_selected_position=self.last_selected)
                break
            if probe['low'] <= pos <= probe['high'] and signature == self.signatures[i]:
                self.last_selected = pos
                self.selected_positions[i] = pos
                self.cursor += 1
            else:
                break

    def result(self, *, processed):
        value = super().result(processed=processed)
        if self.breakpoint is None and self.cursor < len(self.ordered):
            i, probe = self.ordered[self.cursor]
            self.breakpoint = dict(mdtime=int(self.rows[i]['mdtime']), index=i,
                reason='replay_incomplete' if probe and processed <= probe['high'] else 'no_matching_nondecreasing_state',
                previous_selected_position=self.last_selected)
        value['monotone'] = dict(frames=len(self.ordered), selected=self.cursor,
            path_exists=self.cursor == len(self.ordered), first_breakpoint=self.breakpoint)
        queued = [p for p in self.probes if p['kind'] == 'existence' and p['matched'] and p.get('queue_compared')]
        self.queue_description['matched_frames_missing_queue_fields'] = sum(
            p['kind']=='existence' and p['matched'] and not has_queue(self.rows[p['index']]) for p in self.probes)
        counts = Counter(frames=len(queued))
        for probe in queued:
            counts['equal'] += probe.get('queue_matched', False)
            row = self.rows[probe['index']]
            expected = external_queue(row)
            for side, k in (('buy', 0), ('sell', 1)):
                total = sum(expected[k])
                depth = snapshot_signature(row)[1 if side == 'buy' else 3][0]
                self.queue_description[side+'_sum_le_best_qty'] += total <= depth
                self.queue_description[side+'_sum_eq_best_qty'] += total == depth
                self.queue_description[side+'_published_orders'] += len(expected[k])
                self.queue_description[side+'_published_length_'+str(len(expected[k]))] += 1
                field='buyorderqueue' if side=='buy' else 'sellorderqueue'
                self.queue_description[side+'_raw_slots_'+str(len(native_slots(row[field])))] += 1
                if expected[k+2]:
                    self.queue_description[side+'_best_order_count_ge_published_length'] += expected[k+2][0] >= len(expected[k])
                self.queue_description[side+'_num_level_entries_'+str(len(expected[k+2]))] += 1
            if not probe.get('queue_matched') and len(self.queue_samples) < 30:
                self.queue_samples.append(dict(mdtime=int(row['mdtime']), published=expected,
                    low=probe['low'], high=probe['high']))
        value['queue_semantic_evidence'] = dict(self.queue_description)
        value['queue_candidate_matches'] = dict(counts)
        value['queue'] = dict(counts) if self.queue_semantics else dict(status='semantic_validation_pending', frames=len(queued))
        value['queue_samples'] = self.queue_samples
        value['legacy_fixed_fit'] = self.legacy_fixed_fit
        value['forensic'] = self.forensic.result(processed) if self.forensic is not None else {}
        return value


def decode_clock(values, day):
    text = values.astype('string').str.replace(r'\.0$', '', regex=True)
    output = pd.Series(pd.NaT, index=values.index, dtype='datetime64[ns]')
    short = text.str.len().le(9) & text.str.fullmatch(r'\d+')
    digits = text.loc[short].str.zfill(9)
    output.loc[short] = pd.to_datetime(day+' '+digits.str.slice(0, 2)+':'+digits.str.slice(2, 4)+':'+
        digits.str.slice(4, 6)+'.'+digits.str.slice(6), errors='coerce')
    long = text.str.startswith(day.replace('-', '')) & text.str.len().ge(14)
    digits = text.loc[long]
    output.loc[long] = pd.to_datetime(digits.str.slice(0, 4)+'-'+digits.str.slice(4, 6)+'-'+digits.str.slice(6, 8)+' '+
        digits.str.slice(8, 10)+':'+digits.str.slice(10, 12)+':'+digits.str.slice(12, 14)+'.'+
        digits.str.slice(14).str.pad(9, side='right', fillchar='0'), errors='coerce')
    return output


def describe_times(frame, day):
    rows = frame.loc[pd.to_numeric(frame.mdtime).ge(93000000) & pd.to_numeric(frame.mdtime).lt(93500000)].copy()
    rows = rows.sort_values(['code', 'mdtime'], kind='stable')
    md = decode_clock(rows.mdtime, day)
    output = dict(date=day, rows=len(rows), fields={})
    for field in ('exchangetime', 'receivedatetime'):
        parsed = decode_clock(rows[field], day)
        delta = (parsed-md).dt.total_seconds()*1000
        milli = parsed.dt.microsecond//1000
        subsecond = bool(milli.ne(0).any() and pd.DataFrame(dict(code=rows.code, second=md.dt.floor('s'), value=parsed))
            .groupby(['code', 'second']).value.nunique().gt(1).any())
        output['fields'][field] = dict(raw_samples=rows[field].head(8).astype(str).tolist(),
            decimal_lengths={str(k): int(v) for k, v in rows[field].astype(str).str.len().value_counts().items()},
            unparsed=int(parsed.isna().sum()), milliseconds={str(int(k)): int(v) for k, v in milli.dropna().value_counts().items()},
            delta_ms_quantiles={str(k): float(v) for k, v in delta.dropna().quantile([0, .01, .25, .5, .75, .99, 1]).items()},
            decreasing_adjacent_rows=int(parsed.groupby(rows.code).diff().lt(pd.Timedelta(0)).sum()),
            has_registered_subsecond_information=subsecond)
    return output
