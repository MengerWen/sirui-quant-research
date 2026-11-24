"""逐股归约 Q_equity 支持，原始行情在每个有界页结束后释放。"""
from collections import defaultdict

import numpy as np
import pandas as pd

from .formal_model328_manifest import content_hash
from .formal_exactness import frame_exactness_identity
from .formal_sse_clock_native import has_strict_sequence
from .formal_text import normalized_text
from .sse_channel_sequence import build_channel_index, ChannelSequenceIndex, clock_code_version, EQUITY_CLOCK, FIELDS


def clock_columns():
    return {name:tuple(dict.fromkeys((*columns, 'data_time'))) for name,columns in FIELDS.items()}


def clock_source_identity(item):
    result = {}
    for name,columns in clock_columns().items():
        frame = getattr(item,name).loc[:,list(columns)].copy(deep=False)
        frame['code'] = frame.code.astype('string', copy=False).str.slice(0, 6)
        if frame.data_time.dtype != np.dtype('datetime64[ns]'):
            frame['data_time'] = pd.to_datetime(frame.data_time, format='mixed')
        for column in ('seq','channel_no','order_id','bid_id','ask_id'):
            if column in frame:
                frame[column] = frame[column].astype('int64', copy=False)
        if 'side' in frame:
            frame['side'] = normalized_text(frame.side.fillna('').astype('string', copy=False), strip=True)
        if not has_strict_sequence(frame.seq.to_numpy()):
            frame = frame.drop_duplicates().sort_values('seq',kind='stable').reset_index(drop=True)
        result[name] = frame_exactness_identity(frame)
    return content_hash(result)


def stock_clock_part(item):
    frames = {name:getattr(item,name) for name in FIELDS}
    channels = {int(value) for frame in frames.values() for value in frame.channel_no.unique()}
    if not channels:
        return None
    if len(channels)!=1:
        raise ValueError('streaming clock stock spans channels')
    channel = channels.pop()
    source = clock_source_identity(item)
    index = build_channel_index(frames['trade'],frames['order'],frames['cancel'],
        day=item.date,channel_no=channel,clock=EQUITY_CLOCK,input_sha256=source,stock_code=item.code)
    return dict(date=item.date,code=item.code,channel=channel,source=source,index=index,
        input_rows=sum(len(frame) for frame in frames.values()))


class StreamingEquityClock:
    """订单身份按股票隔离，出生和残单支持先逐股计算，再按频道精确合并。"""
    def __init__(self, day):
        self.day = day
        self.parts = defaultdict(list)
        self.sources = {}
        self.stock_rows = {}

    def consume(self, item):
        if item.date != self.day:
            raise ValueError('streaming clock date differs')
        self.merge(stock_clock_part(item))

    def merge(self, part):
        if part is None:
            return
        if part['date']!=self.day:
            raise ValueError('streaming clock date differs')
        code = part['code']
        if code in self.sources:
            raise ValueError('duplicate streaming clock stock')
        self.sources[code] = part['source']
        self.stock_rows[code] = part['input_rows']
        self.parts[part['channel']].append(part['index'])

    def finish(self):
        proof = dict(schema_version='sse-streaming-equity-clock-v1', date=self.day,
            stocks=len(self.sources),stock_sources=dict(sorted(self.sources.items())),
            stock_rows=dict(sorted(self.stock_rows.items())),
            raw_rows_persisted=False,cutoff_exclusive=self.day+' 09:35:00')
        source = content_hash(proof)
        code_version = clock_code_version(__file__)
        result = {}
        additive = ('native_window_messages','births_window','residuals_window','reconstructed_window_messages','securities')
        for channel,parts in sorted(self.parts.items()):
            arrays = {name:np.sort(np.concatenate([getattr(part,name) for part in parts]))
                for name in ('births','residuals','observed')}
            observed = arrays['observed']
            if not len(observed) or np.any(np.diff(observed)<=0):
                raise ValueError('conflicting or nonunique channel message positions')
            span = int(observed[-1]-observed[0]+1)
            counts = {name:sum(part.completeness[name] for part in parts) for name in additive}
            counts.update(observed_messages=len(observed),native_min=int(observed[0]),native_max=int(observed[-1]),
                native_span=span,missing_positions=span-len(observed),births=len(arrays['births']),
                residuals=len(arrays['residuals']),cancel_window_known=all(p.completeness['cancel_window_known'] for p in parts),
                cutoff_exclusive=self.day+' 09:35:00',completeness_applicable=False,
                securities_basis='all observed equity prefixes',stock_messages=len(observed),
                birth_ratio=len(arrays['births'])/len(observed))
            result[channel] = ChannelSequenceIndex(self.day,channel,**arrays,completeness=counts,
                input_sha256=source,code_version=code_version,clock=EQUITY_CLOCK)
        return result, {**proof,'content_sha256':source}
