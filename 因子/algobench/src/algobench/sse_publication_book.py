"""Resting quantities reconstructed exclusively from native SSE publications."""
from __future__ import annotations

from .paths import ensure_reuse_paths
ensure_reuse_paths()
from snapshot.orderbook import OrderBook, normalize_side


class SSEPublicationBook(OrderBook):
    """Require observed resting identities and quantities without inferring submissions."""

    def __init__(self):
        super().__init__(strict=True)

    def apply_source_event(self, event):
        kind, qty = str(event.etype), int(event.qty)
        if qty <= 0:
            raise ValueError('invalid SSE published quantity')
        if kind == 'order':
            oid, price = int(event.order_id), int(event.price_tick)
            if oid <= 0 or price <= 0 or oid in self.orders:
                raise ValueError('invalid or duplicate SSE published resting order')
            self.apply_order(oid, normalize_side(event.side), price, qty, 'L')
        elif kind == 'cancel':
            oid = int(event.order_id)
            state = self.orders.get(oid)
            side = str(event.side).upper()
            if state is None or (side in ('B', 'S') and state.side != side):
                raise ValueError('SSE cancellation has no matching published resting order')
            self.apply_cancel(oid, qty)
        elif kind == 'trade':
            bid, ask, price = int(event.bid_id), int(event.ask_id), int(event.price_tick)
            if min(bid, ask, price) <= 0 or bid == ask:
                raise ValueError('invalid SSE published trade identity or price')
            side = str(event.side).upper()
            if side not in ('', 'N', 'B', 'S'):
                raise ValueError('invalid SSE published aggressor side')
            seconds = event.ts.hour * 3600 + event.ts.minute * 60 + event.ts.second
            continuous = 34200 <= seconds <= 41400 or 46800 <= seconds < 53820
            active = bid if side == 'B' else ask if side == 'S' else None
            resting = []
            for leg, oid in (('B', bid), ('S', ask)):
                state = self.orders.get(oid)
                if state is None:
                    if not continuous or oid != active:
                        raise ValueError('SSE trade has no published passive resting order')
                    continue
                if state.side != leg or qty > state.remaining:
                    raise ValueError('SSE published trade side or quantity conflicts with resting order')
                resting.append(oid)
            if not resting:
                raise ValueError('SSE published trade has no resting leg')
            for oid in resting:
                self._reduce_order(oid, qty, reason='trade')
        else:
            raise ValueError('unknown SSE publication event')
