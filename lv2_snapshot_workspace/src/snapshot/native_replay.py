"""公共消费者的原生回放适配；撮合规则由统一快照状态机维护。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .orderbook import OrderBook
from .snapshot import _native_snapshot_book, _validate_snapshot_input


def prepare_replay(events, *, code=None, date=None, replay_version='native-corrected-v1', strict=True):
    if replay_version not in ('native-corrected-v1','original'):
        raise ValueError('unknown native replay contract')
    source = events.rename(columns={'etype':'evtype','price_tick':'price_i'}).copy()
    source = source.sort_values(['channel_no','seq'],kind='stable').reset_index(drop=True)
    if len(source):
        code = str(source.code.iloc[0]) if code is None else code
        date = pd.Timestamp(source.ts.iloc[0]).date().isoformat() if date is None else date
    if replay_version == 'native-corrected-v1':
        _validate_snapshot_input(source,code=code,date=date,price_scale=10000,strict=True)
        if not pd.to_datetime(source.ts).is_monotonic_increasing:
            raise ValueError('native replay time regresses in source sequence')
        book,native = _native_snapshot_book(source,date=date)
    else:
        book,native = OrderBook(strict=strict),None
    if native is None:
        native = source.rename(columns={'evtype':'etype','price_i':'price_tick'})
        native['event_pos'] = np.arange(len(native),dtype=np.int64)
    native.attrs['native_replay_contract'] = replay_version
    return book,native


def apply_replay_event(book,event):
    if hasattr(book,'begin_event') or hasattr(book,'apply_source_event'):
        from .snapshot import apply_native_snapshot_event
        apply_native_snapshot_event(book,event)
    elif event.etype == 'order':
        book.apply_order(event.order_id,event.side,event.price_tick,event.qty,event.ord_type)
    elif event.etype == 'trade':
        book.apply_trade(event.bid_id,event.ask_id,event.qty)
    else:
        book.apply_cancel(event.order_id,event.qty)
