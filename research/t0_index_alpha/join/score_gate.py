"""Synthetic-only signed partitions for the four-day score comparison."""

import argparse
import json
from dataclasses import replace
from pathlib import Path

from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.ledger import run

from . import active, score_accounts, score_feed
from . import agreement_gate as gate
from .agreement_feed import CUTS, prior

PARENT = sorted([*gate.CODES, "300114", "302132"])
VALID = [c for c in PARENT if c != "302132"]


def save(path, obj):
    valuation.commit_bytes(path, run.encode(obj))
    return prior.digest(path)


class Roster:
    @staticmethod
    def load_usable(parent, root, d, pin):
        path = root / (d.isoformat() + ".json")
        doc = json.loads(path.read_bytes())
        if (
            prior.digest(path) != pin
            or doc["day"] != d.isoformat()
            or doc["parent"] != prior.digest(parent / path.name)
        ):
            raise ValueError("usable binding")
        return doc["codes"]

    @staticmethod
    def coverage(d, codes, positions):
        return {
            "covered": len(positions),
            "positive_covered": sum(p["shares"] > 0 for p in positions),
            "absent": sum(p["code"] not in codes for p in positions),
        }

    @staticmethod
    def bind_batch(d, codes, ns, stream):
        return tuple(row for row in stream if row["code"] in VALID)


class Tables:
    read_pre = staticmethod(gate.reader("pre"))
    read_post = staticmethod(gate.reader("post"))

    @staticmethod
    def reader_revision():
        return prior.digest(Path(__file__))

    @classmethod
    def verify_pair(cls, root, day, expected):
        path = root / day / "summary.json"
        if prior.digest(path) != expected["summary"] or json.loads(
            path.read_bytes()
        ) != {k: v for k, v in expected.items() if k != "summary"}:
            raise ValueError("pair binding")
        return {
            "day": day,
            "summary": expected["summary"],
            "mode": "synthetic",
            "producer_git": None,
            "reader_sha256": cls.reader_revision(),
        }


READERS = score_feed.Readers(Roster, Tables)


def predictions(day, roster):
    rows = []
    for c in VALID:
        if c.startswith("6"):
            continue
        values = dict.fromkeys(score_feed.ARMS)
        values.update(
            D=1.0 if c in ("000001", "000002", "300001") else -1.0,
            T=1.0 if c in ("000002", "000003", "300001") else -2.0,
        )
        rows.append(
            {
                "code": c,
                "board": c[:2],
                "scores": values,
                "ready_ns": dict.fromkeys(score_feed.ARMS),
            }
        )
    return {
        "date": day,
        "decision_ns": CUTS[0],
        "roster_sha256": roster,
        "synthetic": True,
        "research_only": True,
        "trading_eligible": False,
        "arms": list(score_feed.ARMS),
        "sources": {
            a: run.digest(["synthetic", day, a]) if a in ("D", "T") else "not provided"
            for a in score_feed.ARMS
        },
        "rows": rows,
    }


def fixture(root, mutate=None, change_feed=None, final_price=1000):
    root = Path(root)
    base = gate.fixture(root / "base", mutate=change_feed, final_price=final_price)
    src = replace(base, roster_root=root / "parent", feed_root=root / "feed")
    inputs = score_feed.ScoreInputs(src, root / "usable", root / "scores", {}, {}, {})
    for day, pins in src.days.items():
        name = day + ".json"
        parent = {
            "date": day,
            "prior_date": prior.PRIOR[day],
            "scope": prior.SCOPE,
            "codes": PARENT,
            "source_sha256": run.digest([day, PARENT]),
        }
        pins["roster"] = save(src.roster_root / name, parent)
        inputs.usable_pins[day] = save(
            inputs.usable_root / name,
            {"day": day, "parent": pins["roster"], "codes": VALID},
        )
        doc = predictions(day, pins["roster"])
        if mutate:
            mutate(doc)
        inputs.score_pins[day] = save(inputs.score_root / name, doc)
        folder = src.feed_root / day
        for kind in ("pre", "post"):
            sample = json.loads((base.feed_root / day / (kind + ".json")).read_bytes())
            sample_by_key = {(r["decision_ns"], r["code"]): r for r in sample}
            table = []
            for ns in CUTS:
                for c in PARENT:
                    row = sample_by_key.get((ns, c))
                    if row is None:
                        row = dict(sample_by_key[ns, "688001"], exchange="XSHE", code=c)
                    table.append(row)
            pins[kind] = save(folder / (kind + ".json"), table)
        expected = {k: pins[k] for k in ("pre", "post", "roster")}
        expected.update(
            mode="synthetic",
            git=None,
            binary=run.digest("fixture"),
            sources={"fixture": Tables.reader_revision()},
        )
        expected["summary"] = save(folder / "summary.json", expected)
        inputs.pair_pins[day] = expected
    return inputs


def alias_control():
    """Synthetic pre-filter ranking only. No invalid code reaches an account."""
    raw = {f"300{i:03}": {"scores": {"D": -i, "T": i}} for i in range(1, 20)}
    raw["300114"] = {"scores": {"D": 0, "T": 0}}
    raw["302132"] = {"scores": {"D": 100, "T": 100}}
    result = {}
    for key, pool in (("before", set(raw)), ("after", set(raw) - {"302132"})):
        result[key] = {a: score_feed.order(raw, pool, a, "30")[1] for a in ("D", "T")}
    for a in ("D", "T"):
        if (result["before"][a]["slots"], result["after"][a]["slots"]) != (2, 1):
            raise ArithmeticError("dated roster cutoff")
    return result


def check(root, engine):
    inputs = fixture(root / "inputs", final_price=1050)
    out = root / "accounts"
    start = engine.requests
    receipt, days = score_accounts.paired(inputs, out, engine, injected=READERS)
    calls = engine.requests - start
    again, replayed = score_accounts.paired(inputs, out, engine, injected=READERS)
    if (
        again != receipt
        or replayed
        or engine.requests - start != calls
        or any(not d["comparisons"]["new_old"] for d in receipt["days"])
    ):
        raise ArithmeticError("account reentry")
    result = {
        "synthetic": True,
        "research_only": True,
        "trading_eligible": False,
        "replayed": days,
        "native_calls": calls,
        "synthetic_alias_control": alias_control(),
        "reentry_calls": 0,
        "sha256": run.digest(receipt),
        "totals": receipt["totals"],
    }
    run.publish(root / "gate.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    with active.worker() as engine:
        print(json.dumps(check(parser.parse_args().root, engine)))
