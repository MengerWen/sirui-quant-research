"""In-process account callback to one persistent, single-threaded C++ replay worker."""

import hashlib
import os
import subprocess
import tempfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.ledger import account, events

from .session import exact_units

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
FLAGS = (
    "-std=c++20",
    "-pipe",
    "-O2",
    "-Wall",
    "-Wextra",
    "-I",
    "lv2_snapshot_workspace/native",
)
WSL = ("wsl.exe", "-d", "sirui-dev-debian12", "--exec") if os.name == "nt" else ()
Levels = tuple[tuple[int, int], ...]


class InvalidClock(ValueError):
    """Unplaceable snapshot. Never synthesize a replacement receipt."""


class InvalidDepth(ValueError):
    """The selected frame cannot support a price/quantity claim."""


@dataclass(frozen=True)
class Book:
    date: str
    exchange: str
    code: str
    event_ns: int | None
    received_ns: int | None
    official: bool
    asks: Levels
    bids: Levels
    ask_total: int
    bid_total: int

    def wire(self, key):
        if (self.date, self.exchange, self.code) != key or type(
            self.official
        ) is not bool:
            raise ValueError("book partition or source")
        e, r = self.event_ns, self.received_ns
        if e in (0, None) or r in (0, None):
            raise InvalidClock("missing_clock")
        if not (
            events.clock(e)
            and events.clock(r)
            and 0 < e < r
            and events.window(e)
            and events.window(e) == events.window(r)
        ):
            raise InvalidClock("invalid_clock")
        fields = [self.event_ns, self.received_ns, int(self.official), 1]
        maximum = (2**63 - 1) // 1_000_000
        for levels, total in ((self.asks, self.ask_total), (self.bids, self.bid_total)):
            if (
                not isinstance(levels, (tuple, list))
                or len(levels) > 10
                or type(total) is not int
                or not 0 <= total <= maximum
            ):
                raise InvalidDepth("depth or total")
            fields.append(total)
            for level in levels:
                if not isinstance(level, (tuple, list)) or len(level) != 2:
                    raise InvalidDepth("price and quantity pair")
                cents, qty = level
                if not (
                    type(cents) is int
                    and type(qty) is int
                    and (
                        (cents == qty == 0)
                        or (0 < cents <= 10_000_000 and 0 < qty <= maximum)
                    )
                ):
                    raise InvalidDepth("expected positive price and quantity or (0,0)")
                fields.extend((cents, qty))
            # Preserve internal holes. Only omitted trailing levels are empty.
            fields.extend([0, 0] * (10 - len(levels)))
        return " ".join(map(str, fields))

    def stream_row(self, key):
        try:
            return self.wire(key)
        except InvalidDepth:
            # Keep the timestamp in the native stream. Reject a corrupt frame
            # when selected, without skipping forward to a more favorable one.
            return f"{self.event_ns} {self.received_ns} {int(self.official)} 0"


@dataclass(frozen=True)
class ActiveTape(events.Tape):
    book_event_ns: int | None = None
    book_received_ns: int | None = None


def decode(line, i, prefix, limit):
    if not line.startswith(prefix + ","):
        raise ValueError("wrong native child")
    *numbers, reason, terminal, raw = line[len(prefix) + 1 :].split(",")
    (
        requested,
        arrival,
        e,
        r,
        price,
        ahead,
        shares,
        cash,
        impact,
        fee,
        last,
        ack,
        count,
    ) = map(int, numbers)
    fills = (
        tuple(
            events.Print(*map(int, p.split(":")))
            for p in raw.removesuffix("|").split("|")
        )
        if raw
        else ()
    )
    sign = 1 if i.side == "buy" else -1
    end = events.window(i.decision_ns)
    delay = events.relay.DEFAULT_ACK_LAG_NS
    if r:
        if not (i.decision_ns < e < r < end and arrival <= r <= arrival + events.LAG):
            raise ValueError("native quote clock")
    elif e or reason != "no_fresh_book" or fills:
        raise ValueError("missing book")
    if (
        requested != i.qty
        or arrival != i.decision_ns + events.LAG
        or ahead
        or len(fills) != count
        or sum(f.qty for f in fills) != shares
        or not 0 <= shares <= requested
        or sum(f.qty * f.cents for f in fills) != cash
        or sign * (cash - price * shares) != impact
        or sum(f.fee_1e7 for f in fills) != fee
        or (last, ack) != ((r, r + delay) if fills else (0, 0))
        or int(terminal) != (r or min(arrival + events.LAG, end)) + delay
        or any(
            (f.event_ns, f.received_ns, f.ack_ns) != (e, r, r + delay)
            or sign * (f.cents - limit) > 0
            for f in fills
        )
    ):
        raise ValueError("native fill totals, limit or clocks")
    if reason == "invalid_depth":
        raise InvalidDepth(f"malformed selected book at receipt {r}")
    return ActiveTape(
        i.date,
        i.code,
        i.side,
        i.order_id,
        arrival,
        fills,
        int(terminal),
        reason,
        book_event_ns=e or None,
        book_received_ns=r or None,
    )


class Worker:
    def __init__(self, process, binary_sha256):
        self.process = process
        self.binary_sha256 = binary_sha256
        self.requests = 0
        self.loads = 0
        self.generation = 0
        self.excluded_clocks = Counter()
        if self._read() != "active-v1":
            raise ValueError("native worker version")

    def _read(self):
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("native worker terminated")
        return line.strip()

    def _send(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()
        return self._read()

    def day(self, day, load):
        """Return a Session.new_executor factory. The loader runs only on first admission."""
        account.check_day(day)
        if self._send("day " + day) != "ready":
            raise RuntimeError("day reset")
        self.generation += 1
        generation = self.generation
        loaded = set()
        slot = 0

        def factory():
            nonlocal slot
            slot += 1
            return Active(self, generation, day, slot, loaded, load)

        return factory


class Active:
    active_only = True
    fee_rates = (0.00009, 0.00059)

    def __init__(self, worker, generation, day, slot, loaded, load):
        self.worker, self.generation, self.day = worker, generation, day
        self.slot, self.loaded, self.load = slot, loaded, load

    def __call__(self, i):
        w = self.worker
        if self.generation != w.generation or i.date != self.day:
            raise ValueError("inactive date partition")
        if i.passive is not False or events.validate(i, self.day) or i.qty > 10000000:
            raise ValueError("active admitted child required")
        return self._match(
            i, "active", f"{i.source_received_ns} {i.feature_available_ns}"
        )

    def research(self, i):
        from .agreement import Ticket
        from .agreement_feed import CUTS, DAYS

        if (
            type(i) is not Ticket
            or i.date not in DAYS
            or not events.clock(i.decision_ns)
            or i.decision_ns not in CUTS
            or i.trading_eligible is not False
            or i.research_only is not True
            or i.passive
            or i.side not in ("buy", "sell")
            or type(i.qty) is not int
            or not 0 < i.qty <= 1_000_000
            or not events.clock(i.source_received_ns)
            or not 0 < i.source_received_ns <= i.decision_ns - events.relay.SECOND
        ):
            raise ValueError("research ticket")
        return self._match(i, "research", str(i.source_received_ns))

    def _match(self, i, command, clocks):
        w = self.worker
        if self.generation != w.generation or i.date != self.day:
            raise ValueError("inactive date partition")
        cap._exchange_stock((i.exchange, i.code), date.fromisoformat(i.date))
        limit = exact_units(i.limit, 100)
        if not 0 < limit <= 10000000 or i.limit != limit / 100:
            raise ValueError("limit")
        stock = i.exchange + i.code
        if stock not in self.loaded:
            key = (i.date, i.exchange, i.code)
            rows = []
            for b in self.load(*key):
                try:
                    rows.append(b.stream_row(key))
                except InvalidClock as exc:
                    w.excluded_clocks[str(exc)] += 1
            if w._send("\n".join([f"load {stock} {len(rows)}", *rows])) != "ready":
                raise RuntimeError("tape load")
            self.loaded.add(stock)
            w.loads += 1
        side = int(i.side == "sell")
        oid = i.order_id.encode("utf8").hex()
        prefix = f"{self.day},{self.slot},{stock},{oid},{side}"
        reply = w._send(
            f"{command} {self.slot} {stock} {oid} {i.decision_ns} {i.qty} {side} {clocks} {limit}"
        )
        w.requests += 1
        return decode(reply, i, prefix, limit)


@contextmanager
def worker():
    """Compile once per context. Scratch stays inside the assigned worktree."""
    output = HERE / "outputs"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="active-", dir=output) as scratch:
        binary = Path(scratch) / "active"
        path = binary.relative_to(REPO).as_posix()
        source = (HERE / "active.cpp").relative_to(REPO).as_posix()
        startup = {
            "cwd": REPO,
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        }
        temp = binary.parent.relative_to(REPO).as_posix()
        subprocess.run(
            [*WSL, "env", f"TMPDIR={temp}", "g++", *FLAGS, source, "-o", path],
            check=True,
            timeout=90,
            **startup,
        )
        sha = hashlib.sha256(binary.read_bytes()).hexdigest()
        with subprocess.Popen(
            [*WSL, path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="ascii",
            **startup,
        ) as process:
            try:
                yield Worker(process, sha)
            finally:
                process.stdin.close()
                if process.wait(timeout=15):
                    raise RuntimeError("native replay failed")
