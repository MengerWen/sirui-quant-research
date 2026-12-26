"""One writer for each Continuous.run_day queue, from the first decision onward."""

from dataclasses import replace

from research.t0_index_alpha import capacity


class TargetOrders:
    def __init__(self, queue, target_shares):
        self._queue = queue
        self._targets = dict(target_shares)
        for stock, qty in self._targets.items():
            capacity._board(stock)
            if type(qty) is not int or qty < 0:
                raise ValueError("invalid share target")
        self._pending = {}

    def _consume(self, updates):
        for u in updates:
            key = u["order_id"]
            intent, remaining = self._pending[key]
            if u["terminal"]:
                if remaining != u["cancelled"]:
                    raise ValueError("order remainder mismatch")
                del self._pending[key]
            else:
                self._pending[key] = intent, remaining - u["qty"]
        return updates

    def advance(self, ns):
        return self._consume(self._queue.advance(ns))

    def halt(self, code, received_ns, source_sha256):
        return self._consume(self._queue.halt(code, received_ns, source_sha256))

    def gap(self, stock):
        """Signed base demand at the current acknowledgement frontier."""
        target = self._targets[stock]
        _, code = stock
        held = self._queue.view(code, "")["held"]
        # Confirmed legs still include outstanding exits until each print is acknowledged.
        repair = sum(
            (1 if side == "sell" else -1) * self._queue.view(code, key)["confirmed"]
            for key, (symbol, side, _) in self._queue.open_legs().items()
            if symbol == code
        )
        pending = sum(
            qty if i.side == "buy" else -qty
            for i, qty in self._pending.values()
            if i.kind == "base" and (i.exchange, i.code) == stock
        )
        return {
            "target": target,
            "held": held,
            "repair": repair,
            "pending": pending,
            "gap": target - held - repair - pending,
        }

    def send(self, intent, execute):
        """Submit other legs unchanged. A base request caps one child, never the target."""
        self.advance(intent.decision_ns)
        i = intent
        audit = {}
        if i.kind == "base":
            stock = (i.exchange, i.code)
            if type(i.qty) is not int or i.qty <= 0 or i.side not in ("buy", "sell"):
                raise ValueError("invalid base request")
            if stock not in self._targets:
                return {"order_id": i.order_id, "reject": "missing_target", "sent": 0}
            audit = self.gap(stock)
            demand = audit["gap"] if i.side == "buy" else -audit["gap"]
            view = self._queue.view(i.code, i.leg_id)
            reason = ""
            if view["suspended"]:
                reason = "suspended"
            elif demand <= 0:
                reason = "no_net_demand"
            elif i.side == "sell" and not view["old"]:
                reason = "sellable_limit"
            else:
                cap = min(i.qty, demand)
                if i.side == "sell":
                    cap = min(cap, view["old"])
                i = replace(i, qty=capacity._lot(stock, cap))
                if not i.qty:
                    reason = "lot"
            if reason:
                return dict(audit, order_id=i.order_id, reject=reason, sent=0)
        result = self._queue.send(i, execute)
        if not result["reject"]:
            self._pending[i.order_id] = i, i.qty
        return dict(audit, **result, sent=0 if result["reject"] else i.qty)
