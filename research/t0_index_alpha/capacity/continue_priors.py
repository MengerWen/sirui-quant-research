"""Read-only W22 verification and serialized continuation. CLI never opens the SDK."""

import argparse
import json
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path

from . import day_source as ds
from . import gap_archive as archive
from . import gap_days as gd
from . import native_priors as gate
from . import stage_priors as stage
from .lineage import require
from .projection import bounded, document, sha
from .stage_check import CONSUMERS, W20, script

SIGNATURE = "d1984f5c56f1930d1bf01f84cb7bc3fde26af4062bc0b15d0519d6f83dc99454"
DISPATCH = "158eb91309f7d5ad42bbb8979c5f9ae592ecb39f0fbff920a187ce5f9f0e2040"
W22 = "b9d5da439c2c906864d9ac1928fb0dc4f66cc946d35de2db15b5a64db0c5b84b"
HEAD = "1dadafaaca8f7431e966df6299ef36f6e4ba4799"
GATE_CODE = "adb4f6bd9dd9b7cf7268663a6559a4ae8351344b6bdd8392ac5dafaf139775b3"
REG = "2a53e92c9bea55622aef23aa24bc1598bafdf185201a310e10c2d3bfeb6a719c"
REPORT = "204c01be22a284bda269acc32ea9428c04706bc6b88acefe1126e2e2073f7d53"
FIRST = "4cd0d481fb7680e62df1301fc14384937e027e19afc781318c5a8294728809fc"
REMAINING = "40a4d481f302b785bfce47c3b4b62bf86503b3db89eab7b3099af5906aba179d"
LIMIT = gate.LIMIT
TOTAL = 64 << 20
RUSH = ["2024-10-09", "2024-10-10", "2024-10-11", "2024-10-14", "2024-10-15"]


def schedule():
    plan = gate.frozen()
    pages = plan["conditional"]["pages"][4:]
    rem = {
        "pages": pages,
        "execution_authorized": False,
        "requires": ["new grant", "review", "quota", "lease"],
        "plan": gate.PLAN,
    }
    require(
        script(gate.__file__) == GATE_CODE
        and gd.fingerprint(rem) == REMAINING
        and [p["day"] for p in pages[:5]] == RUSH
        and len(pages) == 190
        and len({p["start_date"] for p in pages}) == 190
        and all(
            p["start_date"]
            == p["end_date"]
            == plan["axis"][p["day"]]
            < p["day"]
            <= "2025-09-30"
            and p["start_date"] not in gate.PRIOR
            for p in pages
        ),
        "queue",
    )
    return plan, rem


def _loaders():
    from research.t0_index_alpha.join.relay_days import weights
    from research.t0_index_alpha.model import exposure

    require(
        script(weights.__file__) == CONSUMERS["weights"]
        and script(exposure.__file__) == CONSUMERS["exposure"],
        "dependency",
    )
    return weights, exposure


def read_gate():
    """No source, no clock override and no writes to the original directory."""
    _loaders()
    _, rem = schedule()
    root = gate.ROOT
    require(
        document(root / "registration.json", REG)["git"] == HEAD
        and document(root / "remaining.json", REMAINING) == rem,
        "historical inputs",
    )
    expected = document(root / "anonymous.json", REPORT)
    require(
        document(root / "first.json", FIRST) == expected["first"]
        and expected["registration"] == REG
        and expected["remaining_sha256"] == REMAINING,
        "historical pins",
    )
    require(gate.run_gate(root, REG) == expected, "four page replay")
    return expected


def budget(pages, seconds):
    require([(x["day"], x["prior"]) for x in pages] == list(gate.PAIRS), "axis")
    sizes = [x["response_bytes"] for x in pages]
    deltas = [x["quota_delta"] for x in pages]
    charges = [
        max(x["archive_bytes"], x["response_bytes"], x["quota_delta"]) for x in pages
    ]
    require(
        (sum(sizes), sum(deltas), sum(charges), deltas.count(0))
        == (631245, 41283, 632397, 2)
        and pages[-1]["markets"]["BJSE"]["rows"] == 7,
        "W22 meters",
    )
    return {
        "response": sum(sizes),
        "quota_delta": sum(deltas),
        "charge": sum(charges),
        "zero_delta_pages": 2,
        "max_observed": max(charges),
        "squeeze_missing": RUSH,
        "bjse_2025_03_31": pages[-1]["markets"]["BJSE"]["rows"],
        "meter_basis": "page_max_response_archive_quota",
        "estimated_combined": sum(charges) + 190 * max(charges),
        "estimate_190_at_observed_max": 190 * max(charges),
        "wall_estimate_seconds": seconds * 190 / 4,
        "min_virtual_wait_seconds": LIMIT * 190 / gate.RATE,
        "full_reserve_pages": (TOTAL - sum(charges)) // LIMIT,
        "remaining_before_reserve": TOTAL - sum(charges),
    }


def _local(task):
    packet = document(task / "successor46.json", DISPATCH)
    (job,) = [j for j in packet["shift_left"] if j["key"] == "capacity"]
    c = job["contract"]
    require(
        job["signature"] == SIGNATURE
        and c["access"] == "local"
        and c["probe"]["sample_sha256"] == REMAINING
        and c["inputs"] | c["deps"]
        == gd.PINS | {"capacity-w20": W20, "capacity-w22": W22},
        "dispatch",
    )
    seal = document(task / "capacity-w22-verified.json", W22)
    source = document(Path(seal["source"]), seal["digest"])
    require(
        seal["revision"] == source["head"] == HEAD
        and source["sha256"] == REPORT
        and source["registration"] == REG
        and source["remaining_sha256"] == REMAINING
        and source["first_sha256"] == FIRST
        and source["sample"] == gate.PLAN,
        "W22 ancestry",
    )
    w20 = document(task / "capacity-w20-verified.json", W20)
    require(
        document(Path(w20["source"]), w20["digest"])["plan_sha256"] == gate.PLAN, "W20"
    )
    require(gd.local(task)[0] == schedule()[0], "old contracts")
    return budget(source["pages"], source["guards"]["gate"]["wall_seconds"])


class MockSource:
    """Full-size response fixture with a virtual quota meter. No SDK imports."""

    rate = gate.RATE
    __version__ = "3.5.3.1"

    def __init__(self):
        self.calls = []
        self.offset = 0
        self.checks = 0
        self.balance = TOTAL
        self.virtual_wait = 0.0

    def _remaining(self):
        self.checks += 1
        return self.balance

    def _prepare(self):
        self.virtual_wait += LIMIT / self.rate
        return self, self._remaining()

    def index_weights_ex(self, index, *, start_date, end_date):
        require(
            index == ds.INDEX
            and start_date == end_date
            and start_date not in gate.PRIOR,
            "request",
        )
        self.calls.append(start_date)
        frame = stage.MockFrame(
            dict(r, date=start_date) for r in archive.fixture(start_date)["data"]
        )
        frame.extend(
            {"date": start_date, "order_book_id": f"{i:06d}.XSHE", "weight": "0.0004"}
            for i in range(3, 1999)
        )
        self.balance -= 13000 if (len(self.calls) + self.offset) % 2 else 0
        return frame


@lru_cache(maxsize=1)
def _allowed():
    return frozenset((x["day"], x["start_date"]) for x in schedule()[1]["pages"])


def _request(folder, page, source, bind, authority):
    p = page["start_date"]
    ds._guard(date.fromisoformat(p), "weights")
    require(
        (page["day"], p) in _allowed()
        and p not in gate.PRIOR
        and p == page["end_date"] == gd.li.AXIS[page["day"]]
        and 0 < source.rate <= gate.RATE,
        "page",
    )
    if type(source) is MockSource:
        check = lambda: None
    else:
        from .prior_authority import NativeSession

        require(
            type(authority) is NativeSession
            and source is authority.source
            and folder == authority.root / "cache" / ds.INDEX / p,
            "native",
        )
        check = authority.check
    check()
    sdk, before = source._prepare()
    require(
        gate._quota(before) >= LIMIT and sdk.__version__ == "3.5.3.1", "quota or sdk"
    )
    check()
    gate._claim(folder / "weights.request", p, bind)
    try:
        frame = sdk.index_weights_ex(ds.INDEX, start_date=p, end_date=p)
        stamp = None if type(source) is MockSource else datetime.now(UTC).isoformat()
    finally:
        after = gate._quota(source._remaining())
    require(0 <= before - after <= LIMIT, "meter")
    if frame is None or not len(frame):
        ds.commit_bytes(folder / "empty.json", ds.encode({"prior": p, "rows": 0}))
        raise ValueError("empty response")
    item = gate.decode(frame, p)
    item.update(
        response_bytes=len(ds.encode(item)),
        quota_before=before,
        quota_after=after,
        retrieved_utc=stamp,
        rate=source.rate,
        registration=bind,
        synthetic=type(source) is MockSource,
    )
    raw = ds.encode(item)
    require(len(raw) <= LIMIT, "oversize")
    ds.commit_bytes(folder / f"weights.{sha(raw)}.json", raw)
    return sha(raw)


def _consume(plan, cache, page, pin, synthetic, bind, loaders):
    d, p = page["day"], page["start_date"]
    path = cache / ds.INDEX / p / f"weights.{pin}.json"
    item = document(bounded(path, LIMIT), pin)
    before, after = map(gate._quota, (item["quota_before"], item["quota_after"]))
    size = path.stat().st_size
    body = {
        k: v
        for k, v in item.items()
        if k
        not in (
            "registration",
            "response_bytes",
            "quota_before",
            "quota_after",
            "retrieved_utc",
            "rate",
            "synthetic",
        )
    }
    require(
        item["registration"] == bind
        and before >= LIMIT
        and 0 <= before - after <= LIMIT
        and 0 < item["rate"] <= gate.RATE
        and item["response_bytes"] == len(ds.encode(body))
        and item["received"] is None
        and item["published"] is None,
        "bounds",
    )
    meta, table = archive.load_for_join(
        plan, cache, date.fromisoformat(d), pin, synthetic=synthetic
    )
    weights, exposure = loaders
    require(
        meta["prior"] == p
        and not meta["strict"]
        and meta["sellable"] is None
        and table == weights.table(p, item["data"], len(item["data"])),
        "join",
    )
    model = archive.for_model(table)
    for stock in table:
        if stock[0] == "XSHE":
            state, v = archive.lookup(table, stock)
            require(
                exposure.state(stock[1], model)
                == (state, None if v is None else str(v)),
                "model",
            )
    if synthetic:
        require(
            archive.lookup(table, ("XSHE", "000002"))[0] == "no_row"
            and archive.lookup(table, ("XSHE", "000001"))[0] == "zero"
            and archive.lookup(table, ("XSHG", "600001"))[0] == "null",
            "fixture",
        )
    return {
        "prior": p,
        "day": d,
        "weight_sha256": pin,
        "response_bytes": item["response_bytes"],
        "archive_bytes": size,
        "quota_delta": before - after,
        "charged": max(size, before - after),
        "rows": len(table),
        "null": sum(v is None for v in table.values()),
        "zero": sum(v == 0 for v in table.values()),
        "markets": {m: sum(k[0] == m for k in table) for m in ("XSHE", "XSHG", "BJSE")},
        "squeeze": d in RUSH,
        "published": None,
        "received": None,
        "sellable": None,
        "unit_basis": meta["weight_unit_basis"],
        "synthetic": synthetic,
        "parent": bind,
    }


def _markers(root, page):
    folder = root / ds.INDEX / page["start_date"]
    require(folder.resolve() == folder.absolute(), "redirect")
    paths = [folder / n for n in ("weights.request", "seal.json", "empty.json")]
    require(not any(x.is_symlink() for x in paths), "redirect")
    return folder, paths, list(folder.glob("weights.*.json"))


def _prefix(root, pages):
    # A hole before a later page is not permission to repeat the lost request.
    seen = 0
    for i, page in enumerate(pages):
        folder, (marker, seal, empty), files = _markers(root, page)
        if folder.exists():
            require(folder.is_dir(), "partition")
        if files or marker.exists() or seal.exists() or empty.exists():
            require(
                seen == i
                and marker.exists()
                and seal.exists()
                and not empty.exists()
                and len(files) == 1,
                "unsealed or noncontiguous attempt",
            )
            seen += 1
    return seen


def initial_pin(synthetic=False):
    return gd.fingerprint(
        {
            "sample": REMAINING,
            "gate": REPORT,
            "synthetic": synthetic,
            "script": script(__file__),
            "authority": script(Path(__file__).with_name("prior_authority.py")),
            "signature": SIGNATURE,
        }
    )


def run(root, source=None, *, synthetic=True, cap=TOTAL, stop=190, authority=None):
    """Validate the complete cached prefix before extending to an absolute page count."""
    plan, rem = schedule()
    pages = rem["pages"]
    require(
        type(stop) is int
        and 1 <= stop <= 190
        and type(cap) is int
        and 0 < cap <= TOTAL,
        "limits",
    )
    require(
        type(synthetic) is bool
        and root.resolve() == root.absolute()
        and not root.resolve().is_relative_to(gate.ROOT),
        "root",
    )
    if synthetic:
        require(source is None or type(source) is MockSource, "mock only")
    elif source is None:
        require(stop == 190 and (root / "anonymous.json").is_file(), "no receipt")
    else:
        from .prior_authority import NativeSession

        require(
            type(authority) is NativeSession
            and authority.root == root
            and source is authority.source
            and cap == authority.cap
            and stop == authority.stop,
            "authority",
        )
        authority.check()
    cache = root / ("synthetic" if synthetic else "cache")
    loaders = _loaders()
    prefix = _prefix(cache, pages)
    summary = root / ("simulation.json" if synthetic else "anonymous.json")
    require(
        not summary.is_symlink() and (not summary.exists() or prefix == 190),
        "sealed rollback",
    )
    require(stop >= prefix and (source is not None or prefix == stop), "prefix")
    if synthetic and source is not None and not source.calls:
        source.offset = prefix
        source.balance = min(source.balance, TOTAL - ((prefix + 1) // 2) * 13000)
    bind = initial_pin(synthetic)
    records = []
    spent = 632397  # per-page max(archive, response, observed quota) from the pinned W22 receipt
    for i, page in enumerate(pages[:stop]):
        p = page["start_date"]
        folder, (marker, seal, empty), files = _markers(cache, page)
        require(spent + LIMIT <= cap, "reserve")
        if i < prefix:
            (path,) = files
            pin = path.name.split(".")[1]
            require(ds._digest(pin) and path.name == f"weights.{pin}.json", "page name")
        else:
            require(
                not files
                and not marker.exists()
                and not seal.exists()
                and not empty.exists(),
                "collision",
            )
            if not synthetic and i == prefix:
                require(
                    authority.grant["prefix"] == prefix
                    and authority.grant["prefix_sha256"] == bind,
                    "external checkpoint",
                )
            folder.mkdir(parents=True, exist_ok=True)
            pin = _request(folder, page, source, bind, authority)
        document(
            marker,
            gd.fingerprint({"index": ds.INDEX, "prior": p, "registration": bind}),
        )
        row = _consume(plan, cache, page, pin, synthetic, bind, loaders)
        spent += row["charged"]
        require(spent <= cap, "charge")
        row["cumulative"] = spent
        bind = gd.fingerprint(row)
        if i >= prefix:
            ds.commit_bytes(seal, ds.encode(row))
        document(seal, bind)
        records.append(row)
    report = {
        "schema": "capacity.remaining.v1",
        "original_gate": REPORT,
        "sample": REMAINING,
        "synthetic": synthetic,
        "chain": bind,
        "charged": spent,
        "pages": records,
        "original_range": 104,
        "original_model": 109,
        "original_union": 114,
        "gate_union": 118,
        "gate_other_market_rows_2025_03_31": 7,
        "gate_unit": "fraction_assumption",
        "independent_history_proven": False,
        "response_bytes": sum(x["response_bytes"] for x in records),
        "quota_delta": sum(x["quota_delta"] for x in records),
        "new_charge": sum(x["charged"] for x in records),
        "remaining_real": 190 if synthetic else 190 - stop,
        "squeeze_total": 11,
        "squeeze_pending": RUSH if synthetic else RUSH[stop:],
        "gate_squeeze_missing": 5,
        "formal_days": 0,
        "account_net": None,
        "execution_authorized": False,
    }
    if stop == 190:
        if not summary.exists() and source is not None:
            ds.commit_bytes(summary, ds.encode(report))
        document(summary, gd.fingerprint(report))
    return report


def verify_completed(root, expected):
    document(root / "anonymous.json", expected)
    result = run(root, synthetic=False)
    require(gd.fingerprint(result) == expected, "receipt")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("gate-replay", "simulate", "verify"))
    parser.add_argument("--task", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.mode == "gate-replay":
        require(args.task is None and args.output is None, "original root only")
        proof = read_gate()
        print(
            json.dumps(
                {
                    "gate": REPORT,
                    "days": len(proof["pages"]),
                    "requests": 0,
                    "plan": REMAINING,
                    "execution_authorized": False,
                }
            )
        )
        return
    require(args.task and args.output, "local paths")
    root = args.output.absolute()
    require(root == root.resolve() and not root.is_relative_to(gate.ROOT), "redirect")
    metrics = _local(args.task)
    reg = {
        "signature": SIGNATURE,
        "script": script(__file__),
        "authority": script(Path(__file__).with_name("prior_authority.py")),
        "gate": REPORT,
        "sample": REMAINING,
        "real_gate_read": False,
        "real_requests": 0,
        "budget": metrics,
        "native_initial_pin": initial_pin(),
        "max_bytes": TOTAL,
        "reserve": LIMIT,
        "pages": 190,
        "rate": gate.RATE,
        "downstream": CONSUMERS,
        "execution_authorized": False,
    }
    if args.mode == "simulate":
        gd.publish(root, "registration.json", reg)
        client = MockSource()
    else:
        client = None
    document(root / "registration.json", gd.fingerprint(reg))
    result = run(root, client)
    calls = len(client.calls) if client else 0
    require(
        not client
        or (
            client.checks == 2 * calls
            and client.calls == [x["prior"] for x in result["pages"][190 - calls :]]
        ),
        "sequence",
    )
    print(
        json.dumps(
            {
                "summary": gd.fingerprint(result),
                "registration": gd.fingerprint(reg),
                "mock_calls": calls,
                "real_requests": 0,
                "chain": result["chain"],
            }
        )
    )


if __name__ == "__main__":
    main()
