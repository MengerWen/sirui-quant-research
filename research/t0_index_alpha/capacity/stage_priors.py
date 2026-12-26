"""Exercise the sealed W20 queue without importing the SDK or opening a connection."""

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import day_source as ds
from . import gap_archive as archive
from . import gap_days as gaps
from .lineage import require
from .projection import document

PLAN = "efb4baa70b254230249e6e5b98e6d661c5177d6c078af714a66ac372b4811cdb"
SIGNATURE = "d5bd7d70b525a881657dc75fa4e8b9d83b772ae8cf095d643a1fb276be276b7a"
MAX_BYTES = 64 << 20
RATE = 625_000
RESERVE = ds.REQUEST_BUDGET


@dataclass(frozen=True)
class MockPermit:
    """Independent simulation facts. No real execution grant is representable."""

    phase: str
    gate_sha: str | None = None
    signature: str = SIGNATURE
    plan_sha: str = PLAN
    account: str = "wenjie"
    owner_matches: bool = True
    regular: bool = True
    mode: int = 0o600
    permission: bool = True
    outside_session: bool = True
    bounded_init: bool = True
    sdk: str = "3.5.3.1"
    source: str = ds.SDK_SOURCE
    connection: str = ds.SDK_CONNECTION
    rate: int = RATE
    byte_limit: int = MAX_BYTES
    call_limit: int = 194


class MockFrame(list):
    """W8 consumes a date-indexed frame through reset_index()."""

    def reset_index(self):
        return {k: [row[k] for row in self] for k in self[0]}


@dataclass
class MockClient:
    initial: int = MAX_BYTES
    remaining: int = field(init=False)

    calls: list = field(default_factory=list)
    waits: list = field(default_factory=list)
    quota_checks: int = 0

    def __post_init__(self):
        self.remaining = self.initial

    def quota(self):
        self.quota_checks += 1
        return self.remaining

    def index_weights_ex(self, index, *, start_date, end_date):
        self.calls.append((index, start_date, end_date))
        rows = archive.fixture(start_date)["data"]
        frame = MockFrame(dict(row, date=start_date) for row in rows)
        self.remaining -= len(ds.encode(frame))
        return frame


def preflight(plan, permit, client):
    require(
        type(client) is MockClient and type(permit) is MockPermit, "simulation only"
    )
    require(
        plan["execution_authorized"] is False
        and gaps.fingerprint(plan) == permit.plan_sha == PLAN
        and plan == gaps.make_plan(plan["model"])
        and permit.signature == SIGNATURE
        and permit.phase in ("gate", "rest")
        and (
            (permit.phase == "gate" and permit.gate_sha is None)
            or (permit.phase == "rest" and ds._digest(permit.gate_sha))
        ),
        "scope",
    )
    require(
        permit.account == "wenjie"
        and permit.owner_matches is True
        and permit.regular is True
        and permit.mode == 0o600
        and permit.permission is True
        and permit.outside_session is True
        and permit.bounded_init is True
        and permit.sdk == "3.5.3.1"
        and permit.source == ds.SDK_SOURCE
        and permit.connection == ds.SDK_CONNECTION,
        "identity",
    )
    for value, cap in (
        (permit.rate, RATE),
        (permit.byte_limit, MAX_BYTES),
        (permit.call_limit, 194),
    ):
        require(type(value) is int and 0 < value <= cap, "limit")


def _claim(path, page):
    with path.open("xb") as f:
        f.write(ds.encode({"plan": PLAN, "page": page, "synthetic": True}))
        f.flush()
        os.fsync(f.fileno())
    if os.name == "posix":
        fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _decode(prior, frame):
    stamp = str(prior)
    require(
        type(frame) is MockFrame and frame and len(frame) <= 4096, "empty or malformed"
    )
    require(len(ds.encode(frame)) <= RESERVE, "oversize")
    table = frame.reset_index()
    require(
        set(table) == {"date", "order_book_id", "weight"}
        and all(len(v) == len(frame) for v in table.values())
        and {ds._response_date(d) for d in table["date"]} == {stamp},
        "mixed response",
    )
    rows = []
    for symbol, weight in zip(table["order_book_id"], table["weight"], strict=True):
        rows.append(
            {
                "order_book_id": symbol,
                "weight": None if weight is None else str(weight),
            }
        )
    item = {
        "synthetic": True,
        "kind": "weights",
        "index": ds.INDEX,
        "date": stamp,
        "request_start": stamp,
        "request_end": stamp,
        "response_date": stamp,
        "sdk": "3.5.3.1",
        "sdk_source_sha256": ds.SDK_SOURCE,
        "sdk_connection_sha256": ds.SDK_CONNECTION,
        "provider": "index_weights_ex",
        "response_shape": "dated_weight_table",
        "weight_unit_basis": "project_assumption",
        "weight_unit": "fraction",
        "code_space": ds._space(prior, [r["order_book_id"] for r in rows]),
        "data": rows,
    }
    ds._verify(item, prior, "weights")
    # Independently generated reference prevents a renamed mock page from signing itself.
    require(item == archive.fixture(stamp), "fixture mismatch")
    return item


def _balance(value):
    require(type(value) is int and value >= 0, "quota unknown")
    return value


def _page(root, page, permit, client, spent, ordinal, sealed):
    require(type(client) is MockClient, "simulation only")
    stamp = page["start_date"]
    prior = date.fromisoformat(stamp)
    ds._guard(prior, "weights")
    require(
        page["end_date"] == stamp == gaps.li.AXIS[page["day"]]
        and stamp not in gaps.SDK_PRIORS
        and ordinal < permit.call_limit,
        "page",
    )
    folder = root / ds.INDEX / stamp
    require(folder.resolve() == folder.absolute(), "redirect")
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / "weights.request"
    receipt = folder / "receipt.json"
    expected = archive.fixture(stamp)
    pin = gaps.fingerprint(expected)
    path = folder / f"weights.{pin}.json"
    files = list(folder.glob("weights.*.json"))
    require(not any(f.is_symlink() for f in (marker, receipt, path)), "redirect")
    if files or marker.exists() or receipt.exists():
        require(
            files == [path] and marker.exists() and receipt.exists(),
            "unverified attempt",
        )
        document(
            marker, gaps.fingerprint({"plan": PLAN, "page": page, "synthetic": True})
        )
        document(path, pin)
        return pin, False
    require(not sealed, "missing signed page")
    require(spent + RESERVE <= permit.byte_limit, "byte reserve")
    before = _balance(client.quota())
    require(before == client.initial - spent, "quota drift")
    require(before >= RESERVE, "quota reserve")
    client.waits.append(RESERVE / permit.rate)  # virtual clock only
    _claim(marker, page)
    try:
        frame = client.index_weights_ex(ds.INDEX, start_date=stamp, end_date=stamp)
    finally:
        after = _balance(client.quota())
    require(0 < before - after <= RESERVE, "quota delta")
    item = _decode(prior, frame)
    require(before - after == len(ds.encode(frame)), "meter")
    ds.commit_bytes(path, ds.encode(item))
    document(path, pin)
    return pin, True


def _summary(records, permit, initial):
    first = records[0]["bytes"]
    charged = sum(row["bytes"] for row in records)
    budget = min(initial, permit.byte_limit)
    return {
        "signature": SIGNATURE,
        "plan": PLAN,
        "synthetic": True,
        "execution_authorized": False,
        "real_requests": 0,
        "formal_days": 0,
        "first_bytes": first,
        "estimate_remaining_after_first": first * 193,
        "estimated_total_bytes": first * 194,
        "meter": "simulated_response_bytes",
        "real_quota": None,
        "real_time_estimate": None,
        "daily_source": "synthetic.index_weights_ex",
        "charged_mock_bytes": charged,
        "budget_remaining": budget - charged,
        "reserve": RESERVE,
        "calls_limit": permit.call_limit,
        "byte_limit": permit.byte_limit,
        "rate": permit.rate,
        "pages": records,
        "account_net": None,
        "squeeze_missing": 7,
        "squeeze_total": 11,
        "real_missing": 194,
    }


def simulate(plan, output: Path, permit: MockPermit, client: MockClient):
    """Run a single serialized prefix, replaying sealed pages before any new call."""
    preflight(plan, permit, client)
    root = output / "synthetic"
    require(output.resolve() == output.absolute() and not root.is_symlink(), "redirect")
    gate = permit.phase == "gate"
    prior_gate = None if gate else document(output / "gate.json", permit.gate_sha)
    require(gate or isinstance(prior_gate, dict), "missing gate")
    pages = plan["conditional"]["pages"][: 4 if gate else 194]
    report = output / (permit.phase + ".json")
    require(not report.is_symlink(), "redirect")
    sealed = report.exists()
    initial = _balance(client.initial)
    records = []
    spent = 0
    for i, page in enumerate(pages):
        if i == 4:
            require(prior_gate == _summary(records, permit, initial), "gate mismatch")
        p = page["start_date"]
        pin, fresh = _page(
            root, page, permit, client, spent, i, sealed or (not gate and i < 4)
        )
        day = date.fromisoformat(page["day"])
        meta, table = archive.load_for_join(plan, root, day, pin, synthetic=True)
        require(
            meta["prior"] == p and not meta["strict"] and meta["sellable"] is None,
            "consumer",
        )
        rows = archive.fixture(p)["data"]
        size = len(ds.encode([dict(row, date=p) for row in rows]))
        require(spent + RESERVE <= min(initial, permit.byte_limit), "reserve")
        record = {
            "day": page["day"],
            "prior": p,
            "pin": pin,
            "bytes": size,
            "quota_before": initial - spent,
            "quota_after": initial - spent - size,
            "synthetic": True,
            "plan": PLAN,
            "rate": permit.rate,
            "rows": len(table),
            "squeeze": page["day"] in plan["squeeze"],
            "published": None,
            "received": None,
            "sellable": None,
            "unit_basis": meta["weight_unit_basis"],
        }
        if i == 0:
            balance = min(initial, permit.byte_limit) - size
            record["after_first"] = {
                "remaining_estimate": size * 193,
                "remaining_budget": balance,
                "further_pages_at_first_size": min(
                    permit.call_limit - 1,
                    max(0, 1 + (balance - RESERVE) // size),
                ),
                "basis": "simulated_response_bytes",
            }
        receipt = root / ds.INDEX / p / "receipt.json"
        if fresh:
            require(client.remaining == record["quota_after"], "meter mismatch")
            ds.commit_bytes(receipt, ds.encode(record))
        document(receipt, gaps.fingerprint(record))
        spent += size
        if not fresh and not client.calls:
            client.remaining = initial - spent
        records.append(record)
    result = _summary(records, permit, initial)
    if not sealed:
        ds.commit_bytes(report, ds.encode(result))
    document(report, gaps.fingerprint(result))
    return result
