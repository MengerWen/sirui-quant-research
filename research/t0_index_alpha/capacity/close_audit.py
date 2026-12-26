"""Four-day offline control. Never connects to a quote source."""

import argparse
import json
from pathlib import Path

from research.t0_index_alpha.ledger import close_mark as cm

from .day_source import _unique, commit_bytes, encode
from .lineage import require
from .projection import bounded, document, sha

SIGNATURE = "ad7261c9d1c83034db73526b5b20b844eaa501c1cb9a7525a4f92e12ce22e704"
PINS = {
    "ledger-w9": "5a02aa34c70a3206c9f30c770f72858a53708b43149476e5255327362f1d22ba",
    "model-w28": "77da38362f483d6d8af99924e18bc02d3fb1c47e3147c281d2d2f581111dce7b",
    "capacity-w18": "1ee9c4b87f481d3cd6cc816c79d80014b754df9bba925f1cf4ec6a4e5f8c8e5b",
    "model-w27": "86b04f999093123efebc0e2ab759fd534dbf26eb328e391f786ba768a7da96b8",
    "join-w19": "83c19393e380d2f33557c8e7c7ff46afcd1bcb9836077d6a17b2a60a1c846b73",
}


def plan(task, output):
    dispatch = json.loads(
        bounded(task / "successor30.json", 1 << 20).read_bytes(),
        object_pairs_hook=_unique,
    )
    (job,) = [
        j
        for j in dispatch["shift_left"]
        if j["key"] == "capacity" and j["revision"] == "w19"
    ]
    contract = job["contract"]
    require(
        job["signature"] == SIGNATURE
        and contract["inputs"] | contract["deps"] == PINS
        and sha(encode(contract))
        == "48285068b2e414f80c0bca5a6627d2ea6707928c6e9aa13afd10e3543eb9cbba",
        "contract",
    )
    seals = {k: document(task / (k + "-verified.json"), v) for k, v in PINS.items()}
    sources = {k: document(Path(x["source"]), x["digest"]) for k, x in seals.items()}
    book = sources["ledger-w9"]["body"]
    model = sources["model-w28"]
    loaded = cm.verify_sources()
    require(
        book["sources"] == loaded
        and book["manifest"] == model["manifest_sha256"] == cm.PIN
        and book["budget"] == cm.budget(60)
        and book["needs"] == seals["model-w28"]["missing"]
        and list(book["needs"]) == list(cm.DAYS)
        and tuple(x["unique"] for x in book["needs"].values()) == cm.COUNTS
        and book["arm_rows"] == 105
        and book["unique"] == 60
        and model["revision"] == cm.MODEL
        and cm.sealed.RECEIPT == seals["model-w27"]["digest"],
        "frozen inputs",
    )
    spec = {
        "signature": SIGNATURE,
        "pins": PINS,
        "manifest": cm.PIN,
        "exchange": "XSHE",
        "sources": {
            k: {n: x[n] for n in ("revision", "digest")} for k, x in seals.items()
        },
        "loaded": loaded,
        "contracts": contracts(),
        "scripts": {
            n: sha(Path(__file__).with_name(n).read_bytes().replace(b"\r\n", b"\n"))
            for n in ("close_packet.py", "close_audit.py")
        },
        "needs": book["needs"],
        "budget": book["budget"],
        "fields": list(cm.COLUMNS),
        "output": "receipt.json",
        "real_queries": 0,
        "request_contract": "read_l1_day_page, XSHE, one frozen key, lower=upper",
        "clock": "terminal only, retrieval is not availability",
        "actual_original": "wangly:/tmp/wangly-t0ia-model-w28/daily",
        "scope": "offline synthetic",
    }
    commit_bytes(output / "plan.json", encode(spec))
    return spec, sources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--plan-only", action="store_true")
    args = parser.parse_args()
    spec, sources = plan(args.task, args.output)
    if args.plan_only:
        print(sha(encode(spec)))
    else:
        print(verify(args.output, spec, sources))


def contracts():
    from research.t0_index_alpha.ledger.tests import test_close_mark as fixture

    anchor = Path(cm.l1_io.__file__).parent
    paths = {
        "fixture": Path(fixture.__file__),
        "l1_fetch": anchor / "l1_fetch.py",
        "rqdata_fetch": anchor / "rqdata_fetch.py",
        "bounded": Path(__file__).resolve().parents[3]
        / "lv2_snapshot_workspace/src/snapshot/bounded_page_io.py",
    }
    hashes = {k: sha(p.read_bytes().replace(b"\r\n", b"\n")) for k, p in paths.items()}
    require(
        hashes
        == {
            "fixture": "1e03fb7e8d1499c00646d7700eea5d705ddbd74fe861784684089d789fa7f7b3",
            "l1_fetch": "57ca93c19a336fb10aa21ad0ba8681d86d0858a7a6afb5c71de86f26d113091f",
            "rqdata_fetch": "38ed660f2baa3c6929a601d4c34ab7cc9b83988b5276b8e0162083b645027e9a",
            "bounded": "f7a26bd544b51f6fe3813806a6302df89e9d7740355d4129e73318c80d5e0494",
        },
        "producer or fixture revision",
    )
    return hashes


def rehearse(output):
    from research.t0_index_alpha.ledger.tests import test_close_mark as fixture

    from . import close_packet as cp

    cache = output / "synthetic"
    root = cache / "daily"
    if not root.exists():
        require(fixture.fixture(root) == cp.DEMO, "fixture")
    for name, doc in (("original", cp.DEMO_SOURCE), ("review", cp.DEMO_REVIEW)):
        commit_bytes(cache / (name + ".json"), encode(doc))
    needs = document(root / "manifest.json", cp.DEMO)["data"]["needs"]
    reader = cp.SyntheticReader()
    daily = {}
    for day in cm.DAYS:
        plan_only = cp.compile_only(root, day, needs[day], synthetic=True)
        pin = cp.assemble(root, day, cache, reader)
        n = reader.calls
        require(
            cp.assemble(root, day, cache, reader) == pin and reader.calls == n,
            "duplicate page",
        )
        path = cache / (day + ".json")
        state = cp.freeze(root, day, synthetic=True)
        result = cp.mark(state, document(path, pin), cache)
        require(
            result["priced"] == result["unique"]
            and plan_only["page_plan_sha256"] == result["page_plan_sha256"]
            and all(
                x["value_fen"] == 1001 * x["pending_shares"]
                for x in result["arms"].values()
            )
            and result["historical_availability_ns"] is None
            and result["account_net_yuan"] is None,
            "ledger mark",
        )
        daily[day] = {
            "packet_sha256": pin,
            "plan": plan_only,
            "priced": result["priced"],
            "arm_rows": result["arm_rows"],
            "differences": result["difference_keys"],
            "ledger_sha256": sha(encode(result)),
        }
    require(
        sum(x["priced"] for x in daily.values()) == 60
        and sum(x["arm_rows"] for x in daily.values()) == 105,
        "demo union",
    )
    return {"fixture": cp.DEMO, "days": daily, "reentry_reads": 0, "price_fen": 1001}


def verify(output, spec, sources):
    m = sources["model-w28"]
    labels = m["mark_sources"]["labels"]
    book = sources["ledger-w9"]["body"]
    previous = sources["capacity-w18"]["days"]
    require(
        m["summary"]["missing"] == spec["needs"]
        and m["proof_hashes"]["daily/summary.json"] == book["summary_sha256"]
        and m["mark_sources"]["raw_marks_available"] is False
        and labels == m["summary"]["mark_check"]
        and labels["raw_reference_overlap"] == 0
        and set(labels["morning_labels"]) == set(cm.DAYS)
        and all(not x["verified_close"] for x in labels["morning_labels"].values())
        and "closing_marks" in sources["join-w19"]["missing"]["common"]
        and "unclosed_marks" in sources["join-w19"]["missing"]["execution"]
        and sources["model-w27"]["revision"] == spec["sources"]["model-w27"]["revision"]
        and all(previous[d]["account_net"] is None for d in cm.DAYS),
        "source status",
    )
    result = {
        "schema": "capacity.close.audit.v1",
        "plan_sha256": sha(encode(spec)),
        "manifest": spec["manifest"],
        "needs": spec["needs"],
        "budget": spec["budget"],
        "source_contracts": contracts(),
        "machine": m["server"],
        "root": m["root"] + "/daily",
        "execution_authorized": False,
        "queries": 0,
        "exact_singleton_supported": True,
        "real_pages_compiled": 0,
        "real_approved_close_days": 0,
        "prior_reference_inventory": m["mark_sources"]["approved_raw_manifest_sha256"],
        "morning_inventory": m["mark_sources"]["day_objects_inventory_sha256"],
        "raw_producer_revision": None,
        "unadjusted": None,
        "official_daily_close": None,
        "currency_scale": None,
        "halt_status": None,
        "corporate_actions": None,
        "published": None,
        "received": None,
        "completed": None,
        "historical_availability_ns": None,
        "liquidation_fee_yuan": None,
        "account_net_yuan": None,
        "difference_keys": None,
        "formal_days": 0,
        "reopen": [
            "producer spec and deployed revision for l1.daily_bar.close",
            "official unadjusted CNY per share, scale, revision and date semantics",
            "per-key halt, actions, terminal quantities and availability clocks",
            "independent signed page and review manifest, original-machine approval",
        ],
        "synthetic": rehearse(output),
        "local_evidence": {
            "gateway": "l1_io.sql_l1_day_page/read_l1_day_page selects string fields, no adjustment or scale metadata",
            "derived": "l1_fetch.build_daily_price drops volume<=0, build_adjusted_daily multiplies by ex_cum_factor ratio",
            "alternative": "rqdata_fetch daily get_price 1d none skips suspended, no signed day packet or W9 provider support",
            "model": "sealed_import.mark_inventory has no signed close on the four dates",
            "halts": "activity filter only. Independent status, corporate action and share basis unverified",
        },
    }
    raw = encode(result)
    commit_bytes(output / "receipt.json", raw)
    return sha(raw)


if __name__ == "__main__":
    main()
