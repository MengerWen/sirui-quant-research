"""Reconcile signed local disclosures without accessing any trading or replay interface."""

import hashlib
import json
from pathlib import Path

from .account import CAPITAL
from .im_gate import MANIFEST, SLICE
from .reference import DAYS, _difference, _returns, agree, compare_four, number
from .run import digest, publish

ACTIVE = Path("E:/MG/_TaskRuntime/sirui/active")
TASK = ACTIVE / "t0-index-alpha-20261226"
DAILY = ACTIVE / "t0-live-20261221/wangly"
CATALOG = ACTIVE / "t0-fp-20261222/stage01-shiftleft-kernel/catalog_manifest.json"
OUTPUT = Path(__file__).resolve().parent / "outputs" / "w5-reference.json"
BASE = "be15b33bd5691c1093269abfef1be73a8c45360a"
SIZES = {"cashbridge": 781364, "cashfive": 902419, "headfirst": 626152}
PINS = {
    "base-w8-verified": "5dc7a6467e147a34a4dd9f31a6bd4723889403986408c15f2a00f56e974fa8c9",
    "ledger-w3-verified": "384102d83ea5d04855fb47e94a6d7487c219a077a5546924f018382ec041f0b0",
    "wave_spec": "acb5609e5ccfdecbfa27b3174ec05b8443e19a963b26841381f85160b97a0337",
    "join-w8-verified": "f090aaab402c171427a655ccfcf9739527cb8add88748e2284ad9acb3dafa4e2",
    "join-w8-handoff": "08f8ad45e31b4affbc486ce5b4049e1579bf100c730b743d75786b13a486d889",
    "capacity-w10-verified": "91fd28e7c7db9595b1245ea0ab2d3179e37d22e4272f301acdfaf87370aef619",
}


def _signed(path, pin):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError(f"incorrect receipt {path.name}")
    return json.loads(raw)


def _column(path, size, pin):
    if path.resolve() != path or path.stat().st_size != size:
        raise ValueError("source identity")
    wanted = {d.encode("ascii"): d for d in DAYS}
    values = {}
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != pin:
            raise ValueError("unverified daily source")
        stream.seek(0)
        header = stream.readline()
        proof = hashlib.sha256(header)
        fields = header.decode("utf-8-sig").strip().split(",")
        if fields[0] != "date" or fields.count("index2000_bp") != 1:
            raise ValueError("index header")
        column = fields.index("index2000_bp")
        for line in stream:
            proof.update(line)
            d = wanted.get(line[:10])
            if d is None or line[10:11] != b",":
                continue
            if d in values:
                raise ValueError("duplicate reference")
            values[d] = number(float(line.split(b",", column + 1)[column]))
        if proof.hexdigest() != pin or tuple(values) != DAYS:
            raise ValueError("source mutated or incomplete calendar")
    return values


def reference(root, base):
    if base["origin"] != BASE or base["source"].keys() != SIZES.keys():
        raise ValueError("history version")
    columns = [
        _column(root / k / (k + "-daily.csv"), size, base["source"][k]) for k, size in SIZES.items()
    ]
    if not all(c == columns[0] for c in columns):
        raise ValueError("historical index disagreement")
    return columns[0]


def _prior_pair(index, handoff, verified, valuation):
    # This signed scenario has no external flows (agreement_feed constructs Day with defaults).
    # Its daily increment is the difference in yuan P&L, not a difference of NAV returns.
    if (
        handoff["initial_sha256"] != valuation["initial"]
        or handoff["valuation_git"] != valuation["sha"]
        or handoff["synthetic"]
        or not verified["quarantine"]
    ):
        raise ValueError("paired input identity")
    prev_off = prev_on = CAPITAL
    rows = []
    for d, v, p in zip(DAYS, valuation["days"], verified["days"], strict=True):
        pins = handoff["days"][d]
        if (
            p["date"] != d
            or v["date"] != d
            or v["end_sha256"] != pins["end"]
            or v["reference_sha256"] != pins["reference"]
            or v["nav_fen"] != handoff["off_nav_fen"][d]
        ):
            raise ValueError("fixed inventory proof")
        off = v["nav_fen"] / 100
        agree(off - prev_off, v["price_change_fen"] / 100)
        agree(p["increment"], p["bp"] * CAPITAL / 1e4)
        on = prev_on + (off - prev_off) + p["increment"]

        def metrics(prev, close, d=d):
            return {"date": d, "prev_nav": prev, "close_nav": close, "net_external_flow": 0}

        closed = _returns(d, index[d], metrics(prev_off, off))
        opened = _returns(d, index[d], metrics(prev_on, on))
        pair = _difference(opened, closed)
        agree(pair["pnl_gap"], p["increment"])
        rows.append(
            {
                "date": d,
                "index2000_bp": index[d],
                "off": closed,
                "on_derived": opened,
                "on_minus_off": pair,
                "reference_mismatches": v["reference_mismatches"],
                "reference_gap_fen": v["reference_gap_fen"],
            }
        )
        prev_on, prev_off = on, off
    agree(prev_on - prev_off, verified["total"])
    return rows


def availability(receipt, catalog):
    diag = receipt["diagnostic"]
    body = diag["body"]
    daily = catalog["slices"]["futures_daily"]
    if (
        digest(body) != diag["sha256"]
        or body["manifest_sha256"] != MANIFEST
        or body["daily_sha256"] != SLICE
        or daily["sha256"] != SLICE
        or not daily["read_only"]
        or daily["max_date"] > "2025-09-30"
        or body["executable"]
        or body["filled"]
        or not body["reentry"]
    ):
        raise ValueError("IM diagnostic mismatch")
    return {
        d: {
            "im_settlement_evidence": (
                "w3_session"
                if d in body["dates"]
                else "w3_prior_only"
                if d in body["prior_dates"]
                else "catalog_only"
            ),
            "im_settlement": None,
            "published_expiry": None,
            "post_decision_fills": None,
            "csi1000_return": None,
            "basis_net": None,
            "rebalance": None,
            "corporate_actions": None,
        }
        for d in DAYS
    }


def build():
    proofs = {k: _signed(TASK / (k + ".json"), pin) for k, pin in PINS.items()}
    evidence = availability(proofs["ledger-w3-verified"], _signed(CATALOG, MANIFEST))
    base = proofs["base-w8-verified"]
    index = reference(DAILY, base)
    prior = _prior_pair(
        index, proofs["join-w8-handoff"], proofs["join-w8-verified"], proofs["capacity-w10-verified"]
    )
    return {
        "schema": "ledger.reference.w5",
        "research_only": True,
        "formal_benchmark": False,
        "source": "shared historical index2000_bp",
        "base_revision": BASE,
        "inputs": PINS,
        "daily_sha256": base["source"],
        "catalog_sha256": MANIFEST,
        "futures_daily_sha256": SLICE,
        "index2000_bp": index,
        "availability": evidence,
        "target_status": "no signed three-account metrics supplied",
        "target": compare_four(index, {d: {} for d in DAYS}),
        "prior_pair": {
            "experiment": proofs["join-w8-handoff"]["experiment"],
            "scope": proofs["join-w8-handoff"]["scope"],
            "on_nav_source": "derived from fixed off NAV and signed daily P&L gaps, zero external flow",
            "days": prior,
        },
    }


def save(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    expected = {"body": body, "sha256": digest(body)}
    if not path.exists():
        publish(path, body)
    if json.loads(path.read_bytes()) != expected:
        raise ValueError("changed reference receipt")
    return expected["sha256"]


if __name__ == "__main__":
    report = build()
    print(json.dumps({"sha256": save(OUTPUT, report), "index2000_bp": report["index2000_bp"]}))
