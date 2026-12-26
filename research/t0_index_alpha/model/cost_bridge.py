"""Local, immutable reconciliation of signed W29 window summaries."""

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import inventory_rank as inv
from . import net_rank
from .frozen_rank import fingerprint, require
from .run_folds import encode

WORK = "t0-index-alpha-20261226"
HERE = Path(__file__).resolve().parent
LOCAL = HERE / ".local"
OUT = LOCAL / "w30"
RT = Path("E:/MG/_TaskRuntime/sirui/active") / WORK
PINS = {
    "19": "65097cadde84fb89f1bb77fbdc98a199dc612e2212b310bf929f6a5178e3de7f",
    "20": "dfeb53f7577ca845223c02bbad3c0c744d46869c2512c2009597246a364cc0a8",
    "21": "9f499ddc59e5350d5923e3c294c23d394422afc96f755cc6e0f8eb55dc96423b",
    "23": "47e03470858667bf7aa460feff46fb99083145065af132a6e53821c9740d2a30",
    "24": "6ac952f9b0658b6794eb9faf9246c23d1d7960793e058a1996707bd2eaf437a3",
    "29": "b45431e27c99177107a57040a1fa85993e532e6b272b755c1a32d77307bd521c",
}
LEFT = "6d99db2ccc4e0560dac687c1d7664d59a70a561a1797425d14a2d5486949025a"
GATE = ["2024-07-01", "2024-08-08", "2024-09-12", "2025-09-04"]
BUY, SELL = inv.w.BUY, net_rank.SELL
RECEIPT = "model-w30-receipt.json"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def immutable(path, obj, verify=False):
    raw = encode(obj)
    if not verify and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(f.name, path)
        except FileExistsError:
            pass
        finally:
            Path(f.name).unlink()
    require(path.read_bytes() == raw, "receipt conflict")
    return digest(raw)


def git(*args):
    return subprocess.check_output(
        ["git", "--no-lazy-fetch", *args], cwd=HERE, stderr=subprocess.DEVNULL
    )


def signed():
    docs, pins = {}, {}
    for n, pin in PINS.items():
        stem = "model-w" + n
        raw = (RT / (stem + "-verified.json")).read_bytes()
        require(digest(raw) == pin, "verification pin")
        binding = json.loads(raw.decode("utf-8-sig"))
        target = (LOCAL if n == "19" else LOCAL / ("w" + n)) / (stem + "-receipt.json")
        require(
            target == target.resolve() == Path(binding["source"]).resolve(), "source"
        )
        raw = target.read_bytes()
        pins[n] = digest(raw)
        require(pins[n] == binding["digest"].lower(), "digest")
        doc = docs[n] = json.loads(raw)
        require(
            doc["work"] == WORK
            and doc["wave"] == int(n)
            and doc["revision"] == binding["revision"],
            "revision",
        )
    for n in ("23", "24", "29"):
        for k, h in docs[n]["upstream_sha256"].items():
            require(
                h == (pins[k] if k != "22" else docs["29"]["upstream_sha256"]["22"]),
                "source chain",
            )
    return docs, pins


def versions(docs):
    rev = git("rev-parse", "HEAD").decode().strip()
    sources = {}
    for file in (
        "net_rank",
        "cost_bridge",
        "test_cost_bridge",
        "run_folds",
        "shards",
        "comparison",
        "oof",
        "frozen_rank",
        "evidence",
        "exposure",
        "attribution",
        "cash_windows",
        "inventory_rank",
    ):
        p = HERE / (file + ".py")
        local = p.read_bytes().replace(b"\r\n", b"\n")
        spec = ":research/t0_index_alpha/model/" + p.name
        require(local == git("show", rev + spec), "uncommitted dependency")
        if file in ("run_folds", "shards", "comparison", "oof"):
            require(local == git("show", docs["19"]["revision"] + spec), "W19 version")
        sources[file] = digest(local)
    for n, mod in (
        ("20", inv.f),
        ("21", inv.e),
        ("23", inv.a),
        ("24", inv.w),
        ("29", inv),
    ):
        file = Path(mod.__file__).resolve()
        pin = (
            docs[n]["summary"]["identity"]["code"]
            if n != "29"
            else docs[n]["model_source_sha256"]
        )
        require(file.parent == HERE and sources[file.stem] == pin, "loaded version")
    return rev, sources


def register(docs, pins):
    r = docs["29"]
    s, params = r["summary"], r["params"]
    days, axis = s["days"], sorted(s["calendar"])
    require(
        s["lock"] == net_rank.W29_LOCK
        and len(days) == 109
        and days == sorted(s["plans"])
        and len(axis) == 308
        and axis == sorted(docs["19"]["daily"])
        and axis[0] == "2024-07-01"
        and axis[-1] == "2025-09-30"
        and set(GATE) <= set(days)
        and s["sizes"]["unknown"] == 199,
        "calendar",
    )
    for d in axis:
        row = s["calendar"][d]
        require(
            row["prior"] < d
            and row["status"] == ("proxy" if d in days else "unknown")
            and row.get("plan_sha256") == s["plans"].get(d),
            "plan",
        )
    require(
        tuple(params["arms"]) == inv.f.ARMS
        and tuple(params["budgets"]) == inv.CASH
        and params["nominal"] == 97000000
        and params["sell"] == SELL
        and params["buy"] == BUY,
        "fixed params",
    )
    revision, scripts = versions(docs)
    return {
        "work": WORK,
        "wave": 30,
        "revision": revision,
        "script_sha256": scripts,
        "python": sys.version.split()[0],
        "signed_contracts": PINS,
        "upstream_sha256": pins,
        "left_signature": LEFT,
        "input_revisions": {n: d["revision"] for n, d in docs.items()},
        "calendar": s["calendar"],
        "days": days,
        "synthetic_gate": GATE,
        "w29_lock": s["lock"],
        "result": RECEIPT,
        "params": params,
        "methods": ["market2", "fill"],
        "trials": {
            "version": net_rank.VERSION,
            "fit": False,
            "w19_base": docs["19"]["trial_count_ledger_base"],
            "rank": "new six restored bp minus static L1 roundtrip cost, board slots fixed",
            "skip": "absolute only, keep positive residual on original names, no refill",
            "reference": "gross and covered gross, daily smaller principal across both boards",
            "cost_bp": "10000*(1+buy-(1-sell)*bid_fen/ask_fen)",
            "legacy": "B and D diagnostics only",
            "decision_ns": net_rank.D,
        },
        "reuse": [
            "inventory_rank.allocate/portfolio/values",
            "cash_windows.BUY",
            "evidence window fee identity",
            "run_folds.encode/fingerprint",
        ],
        "scope": "local aggregate reconciliation and synthetic orders only",
    }


def fees(principal, net):
    buy = principal * BUY
    sell = (net + principal + buy) * SELL / (1 - SELL)
    return buy, sell


def agree(x, y):
    require(math.isclose(x, y, abs_tol=1e-7, rel_tol=1e-12), "identity")


def per_day(row, detail):
    n = row["days"]
    require(row["priced"] == n > 0 and row["missing"] == 0, "incomplete price")
    p, net = row["principal"] / n, row["net_per_day"]
    buy, sell = fees(p, net)
    out = {
        "principal": p,
        "net": net,
        "buy_fee": buy,
        "sell_fee": sell,
        "after_spread": net + buy + sell,
        "count": row["n"] / n,
        "no_long": row["no_long"] / n,
    }
    if detail:
        for k in inv.FIELDS:
            if k in out:
                agree(out[k], row[k] / n)
            out[k] = row[k] / n
        agree(out["mid"] - out["entry_drag"] - out["exit_drag"], out["after_spread"])
        out["flag_net"] = row["flag_net"] / n
    if row.get("idle") is not None:
        out["idle"] = row["idle"] / n
    return out


def bridge(base, fill, budget, board, detail):
    n = base["days"]
    require(n == fill["days"], "day denominator")
    old, new = per_day(base, detail), per_day(fill, detail)
    delta = {k: new[k] - v for k, v in old.items()}
    matched = fill["origin_matched_mean"]
    agree(delta["net"], fill["origin_delta_mean"])
    if detail:
        require(
            fill["removed_n"] == 0 and fill["added_n"] == fill["n"] - base["n"],
            "prefix",
        )
        for k in ("principal", "observed", "spread", "fees"):
            agree(fill["rescaled_" + k], 0)
        for k, v in (
            ("principal", delta["principal"]),
            ("observed", delta["net"]),
            ("spread", delta["entry_drag"] + delta["exit_drag"]),
            ("fees", delta["buy_fee"] + delta["sell_fee"]),
        ):
            agree(fill["added_" + k] / n, v)
        if board == "all":
            agree(fill["origin_common_capital"] / n, old["principal"])
    equal = {"net": matched, "mid": None, "entry_drag": None, "exit_drag": None}
    if board == "all":
        for v in (old, new):
            agree(v["principal"] * (1 + BUY) + v["idle"], budget)
            v["utilization"] = 1 - v["idle"] / budget
        agree(new["idle"], 0)
        equal.update(
            buy_fee=0,
            sell_fee=fees(0, matched)[1],
            after_spread=matched / (1 - SELL),
            spread_delta_at_zero_mid_delta=-matched / (1 - SELL),
        )
    return {
        "days": n,
        "before": old,
        "after": new,
        "added": delta,
        "equal": equal,
        "scale_net": delta["net"] - matched,
    }


def retained(book, code, budget):
    p = book["allocation"]["own"][code]["principal"]
    agree(p, min(book["raw"][code], inv.w.LIMIT))
    limit = budget / (1 + BUY)
    take = min(p, limit)
    vector = book["vectors"]["own"][code][0]
    require(p > 0 and len(vector) == len(inv.FIELDS), "W24 reference")
    origin = [v * (take / p) for v in vector]
    return take, origin, [v * (take / limit - 1) for v in origin]


def split_reference(row, refs):
    n = row["days"]
    require(n == len(refs), "reference coverage")
    agree(math.fsum(r[0] for r in refs) / n, row["before"]["principal"])
    shift = {}
    for j, k in enumerate(inv.FIELDS):
        value = math.fsum(r[1][j] for r in refs) / n
        if k in row["before"]:
            agree(value, row["before"][k])
        row["before"][k] = value
        shift[k] = math.fsum(r[2][j] for r in refs) / n
    equal = row["equal"]
    equal["retained_shift"] = shift
    equal["added_scaled_net"] = equal["net"] - shift["net"]
    equal["added_scaled_principal"] = -shift["buy_fee"] / BUY
    agree(shift["net"], shift["mid"] - math.fsum(shift[k] for k in inv.FIELDS[1:-1]))
    require(
        -1e-7 <= equal["added_scaled_principal"] <= row["added"]["principal"] + 1e-7,
        "replacement amount",
    )


def reconcile(docs):
    s = docs["29"]["summary"]
    cells = s["all_cells"]
    available = {g: [] for g in s["sizes"]}
    for i, d in enumerate(sorted(s["calendar"])):
        if d in s["days"]:
            for g in inv.cuts(d, i, s["calendar"][d]["source"]):
                available[g].append(d)
    require({g: len(v) for g, v in available.items() if v} == s["available"], "cuts")
    coverage = {
        g: {"total": n, "known": len(available[g]), "unknown": n - len(available[g])}
        for g, n in s["sizes"].items()
    }
    groups = {"all": {}}
    for group, rows in s["cuts"].items():
        groups[group] = dict(
            zip(
                s["cut_order"],
                (dict(zip(s["cut_fields"], v, strict=True)) for v in rows),
                strict=True,
            )
        )
    result = {}
    for scope in inv.e.SCOPES:
        for budget in inv.CASH:
            for arm in inv.f.ARMS:
                prefix = f"{scope}/{budget}/{arm}/"
                key = prefix.rstrip("/")
                rows = result[key] = {}
                code = next((k for k, v in inv.w.ARMS.items() if v == arm), None)
                refs = {}
                if code:
                    for day in s["days"]:
                        book = docs["24"]["summary"]["daily"][day]["books"][
                            scope + "/head"
                        ]
                        refs[day] = retained(book, code, budget)
                for group, subset in groups.items():
                    detailed = group == "all"
                    source = cells if detailed else subset
                    for b in ("all", *inv.f.BOARDS) if detailed else ("all",):
                        row = bridge(
                            source[prefix + "market2/" + b],
                            source[prefix + "fill/" + b],
                            budget,
                            b,
                            detailed,
                        )
                        require(row["days"] == coverage[group]["known"], "period")
                        if refs and b == "all":
                            split_reference(row, [refs[d] for d in available[group]])
                        rows[group if b == "all" else b] = row
                for part, fields in (
                    ("added", (*inv.FIELDS, "principal", "count")),
                    ("equal", ("net",)),
                ):
                    for k in fields:
                        agree(
                            rows["all"][part][k],
                            rows["00"][part][k] + rows["30"][part][k],
                        )
                        if k in rows["first154"][part]:
                            agree(
                                rows["all"][part][k],
                                math.fsum(
                                    rows[h][part][k] * rows[h]["days"] / 109
                                    for h in ("first154", "last154")
                                ),
                            )
    return {"coverage": coverage, "per_observed_day_yuan": result}


def synthetic(day, prior):
    codes = [b + f"{i:04d}" for b in inv.f.BOARDS for i in range(1, 52)]
    cap = {c: 300000.0 for c in codes}
    states = {c: ["positive", "synthetic"] for c in codes}
    boards = {
        b: inv.ranked([c for c in codes if c.startswith(b)], states)
        for b in inv.f.BOARDS
    }
    book = {
        "boards": boards,
        "budgets": {str(k): inv.portfolio(boards, cap, k) for k in inv.CASH},
    }
    plan = {
        "date": day,
        "prior": prior,
        "cap": cap,
        "arms": {s + "/" + a: book for s in inv.e.SCOPES for a in inv.f.NEW},
    }
    scores = {
        "day": day,
        "unit": "bp",
        "causal_pool": True,
        "max_input_received_ns": net_rank.D - 3,
        "prediction_done_ns": net_rank.D,
        "feature_available_ns": net_rank.D,
        "arm": "T_absolute_bp",
        "values": {c: 50.0 - int(c[2:]) for c in codes},
    }
    evidence = {
        "day": day,
        "weight_day": prior,
        "weights_available_ns": 0,
        "ranking_done_ns": net_rank.D,
        "quotes": {
            c: {
                "day": day,
                "code": c,
                "event_ns": net_rank.D - 5,
                "receive_ns": net_rank.D - 4,
                "done_ns": net_rank.D - 2,
                "source": "XSHE_unadjusted_L1",
                "bid_fen": 1000,
                "ask_fen": 1010 if c.endswith("01") else 1001,
            }
            for c in codes
        },
    }
    return plan, scores, evidence


def probe(reg):
    hashes = []
    for day in reg["synthetic_gate"]:
        plan, scores, proof = synthetic(day, reg["calendar"][day]["prior"])
        for name in plan["arms"]:
            scope, arm = name.split("/")
            scores["arm"] = arm
            for budget in inv.CASH:
                for method in reg["methods"]:
                    answer = net_rank.controls(
                        plan, scope, arm, budget, method, scores, proof
                    )
                    require(answer["added"] and answer["displaced"], "synthetic motion")
                    hashes.append(fingerprint(answer))
    return {
        "registration": fingerprint(reg),
        "cases": len(hashes),
        "synthetic_sha256": fingerprint(hashes),
    }


def summary(docs):
    w19 = docs["19"]
    require(
        not w19["clock_proven"]
        and w19["totals"]["usable"] == 0
        and all(v["ready"] == 0 for v in w19["daily"].values()),
        "clock boundary",
    )
    return dict(
        **reconcile(docs),
        eligible=False,
        account_net=None,
        live_cost_test=None,
        time_evidence={
            "input_columns": 344,
            "verified_inputs_before_D": 0,
            "unlock_ns": net_rank.D,
            "guaranteed_inference_budget_ns": 0,
            "pre_cost_coverage": None,
            "restoration": "comparison._predict: calibrated prediction times causal sigma_bp",
            "blocked": [
                "cross-D quotes",
                "volume and halt after decision",
                "outcome masks",
            ],
            "reopen": [
                "signed prior weight release and causal universe",
                "per-source receipt, unlock, inference and ranking completion",
                "same-key pre-D unadjusted L1 bid/ask fen and event/receive/processing clocks",
                "lagged sigma history maturity; no fitting in this trial",
            ],
            "column_sha": w19["source_column_order_sha256"],
            "features": w19["inputs"]["sources"]["features"],
            "gaps": w19["clock_gaps"],
            "outcomes": w19["totals"],
        },
        limitations=[
            "window proxies only; missing release, account inventory and settlement",
            "old scores not certified causal, no per-key pre-cost inputs",
            "matched mid and spread covariance unknown; no board-period cross",
            "unobserved days not zero; post quotes excluded from ranking",
        ],
    )


def main(mode):
    docs, pins = signed()
    reg = register(docs, pins)
    require(OUT.resolve() == OUT, "local only")
    rid = immutable(OUT / "registration.json", reg, mode != "register")
    if mode == "register":
        return rid
    gate = probe(reg)
    require(gate == probe(reg), "determinism")
    gid = immutable(OUT / "gate.json", gate, mode != "gate")
    if mode == "gate":
        return gid
    result = {
        "work": WORK,
        "wave": 30,
        "revision": reg["revision"],
        "left_signature": LEFT,
        "status": "local_proxy_only",
        "registration": rid,
        "gate": gid,
        "synthetic": gate,
        "signed_contracts": PINS,
        "upstream_sha256": pins,
        "script_sha256": reg["script_sha256"],
        "summary": summary(docs),
    }
    return immutable(OUT / RECEIPT, result, mode == "verify")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("mode", choices=["register", "gate", "run", "verify"])
    mode = cli.parse_args().mode
    start = time.perf_counter()
    try:
        sha = main(mode)
    except Exception as exc:  # noqa: BLE001 - redact all underlying provider errors
        trace = exc.__traceback__
        lines = []
        while trace:
            if trace.tb_frame.f_code.co_filename == __file__:
                lines.append(trace.tb_lineno)
            trace = trace.tb_next
        print(json.dumps({"status": "blocked", "mode": mode, "lines": lines}))
        sys.exit(1)
    print(
        json.dumps(
            {
                "mode": mode,
                "sha256": sha,
                "seconds": round(time.perf_counter() - start, 4),
            }
        )
    )
