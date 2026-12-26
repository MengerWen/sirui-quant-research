"""Read-only primary checkpoints, one independent continuous D-head/T-tail account."""

import json
import math
from fractions import Fraction
from pathlib import Path

from research.t0_index_alpha.capacity import valuation
from research.t0_index_alpha.ledger import account, run

from .. import score_accounts as sa
from .. import score_feed as sf
from ..agreement_feed import DAYS, initialize, prior
from .attribution import detail

LABEL = dict(
    sa.LABEL,
    experiment="score-v1-d-head-t-extension",
    additional_candidates=1,
    selection="D_head_2pct_then_T_excluding_D_head_to_5pct",
)
PAIRS = {"mixed_old": ("H", "D"), "new_mixed": ("T", "H")}


def ranking(rows, pool, name, quotes, *, scope=("00", "30")):
    if name != "H":
        raise ValueError("fixed diagnostic")
    audit, _, boards = sf.ranking(rows, pool, "D", quotes, scope=scope)
    chosen = []
    for board, stats in boards.items():
        order, _ = sf.order(rows, pool, "T", board)
        head = {c for c in order if audit[c]["tier"] == "head"}
        i = len(head)
        for rank, c in enumerate(order, 1):
            r = audit[c]
            r.update(d_rank=r["rank"], t_rank=rank, source="D" if c in head else "T")
            if c not in head:
                i += 1
                tier = "tail" if i <= stats["slots"] else "outside"
                r.update(
                    tier=tier,
                    rank=i,
                    score=rows[c]["scores"]["T"],
                    ready_ns=rows[c]["ready_ns"]["T"],
                    reject="" if tier == "tail" else "not_selected",
                )
            if r["tier"] != "outside":
                chosen.append((r["tier"], Fraction(r["rank"], len(order)), c))
        ordered = sorted(order, key=lambda c: audit[c]["rank"])
        stats.update(
            order_sha256=run.digest(ordered),
            extension_sha256=run.digest(ordered[stats["head"] : stats["slots"]]),
            top5_sha256=run.digest(ordered[: stats["slots"]]),
        )
    return audit, [c for _, _, c in sorted(chosen)], boards


def head_diff(day, old, mix):
    def snapshot(plan):
        codes = [c for c, r in plan["ranking"].items() if r["tier"] == "head"]
        codes.sort(
            key=lambda c: (
                Fraction(plan["ranking"][c]["rank"], plan["ranking"][c]["pool"]),
                c,
            )
        )
        orders = [
            o for o in plan["submitted"] if o["kind"] == "open" and o["code"] in codes
        ]
        return codes, orders

    d, left = snapshot(old)
    h, right = snapshot(mix)
    if d != h or (day == DAYS[0] and left != right):
        raise ArithmeticError("head identity")

    def by_code(orders):
        return {o["code"]: (o["qty"], o["limit"]) for o in orders}

    a, b = by_code(left), by_code(right)
    return {
        "identical_tickets": left == right,
        "D_sha256": run.digest(left),
        "H_sha256": run.digest(right),
        "D_budget": old["budget"],
        "H_budget": mix["budget"],
        "differences": [
            {
                "code": c,
                "D": list(a[c]) if c in a else None,
                "H": list(b[c]) if c in b else None,
                "D_reject": old["ranking"][c]["reject"],
                "H_reject": mix["ranking"][c]["reject"],
            }
            for c in d
            if a.get(c) != b.get(c)
            or old["ranking"][c]["reject"] != mix["ranking"][c]["reject"]
        ],
    }


def read(path, pin=None):
    if path.is_symlink():
        raise ValueError("indirect checkpoint")
    doc = json.loads(path.read_bytes(), object_pairs_hook=prior.unique)
    if doc["sha256"] != run.digest(doc["body"]) or (
        pin is not None and doc["sha256"] != pin
    ):
        raise ValueError("checkpoint digest")
    return doc["body"], doc["sha256"]


def compare(inputs, primary, expected_sha256, output, engine, *, injected=None):
    """The pin is the signed receipt body digest returned by ledger.run.digest."""
    src = inputs.market
    primary, output = Path(primary).resolve(), Path(output).resolve()
    if not sf.cap._digest(expected_sha256) or any(
        output.is_relative_to(p.resolve()) or p.resolve().is_relative_to(output)
        for p in (
            primary,
            src.valuation_root,
            src.roster_root,
            src.feed_root,
            inputs.usable_root,
            inputs.score_root,
        )
    ):
        raise ValueError("separate roots and primary pin required")
    if any(
        set(pins) != set(DAYS)
        for pins in (src.days, inputs.score_pins, inputs.usable_pins, inputs.pair_pins)
    ):
        raise ValueError("four daily pins required")
    api = sf.readers(inputs, injected)
    original, _ = read(primary / "receipt.json", expected_sha256)
    version = sa.revision(api, engine)
    if (
        original["version"] != version
        or original["synthetic"] is not src.synthetic
        or original["initial_sha256"] != src.initial_sha256
        or tuple(x["date"] for x in original["days"]) != DAYS
        or any(original[k] != v for k, v in sa.LABEL.items())
    ):
        raise ValueError("primary identity")
    revision = {p.name: prior.digest(p) for p in Path(__file__).parent.glob("*.py")}
    chain = run.digest([LABEL, expected_sha256, revision])
    output.mkdir(parents=True, exist_ok=True)
    init, seed = initialize(src)
    previous = src.initial_sha256
    base_chain = run.digest([sa.LABEL, src.synthetic, previous, version])
    states = {k: account.initial(seed) for k in ("D", "T", "H")}
    origins = {k: {} for k in states}
    days = []
    replay = []
    for d, record in zip(valuation.DECISIONS, original["days"], strict=True):
        day = d.isoformat()
        verified = sf.verify(inputs, api, d, init)
        rows, sources = sf.load_scores(inputs, day, verified[1])
        pins = {
            "market": src.pins(day),
            "score": inputs.score_pins[day],
            "usable": inputs.usable_pins[day],
            "pair": inputs.pair_pins[day],
        }
        parent, base_chain_next = read(primary / (day + ".json"), record["sha256"])
        if (
            parent["identity"] != run.digest([base_chain, day, pins, verified[-1]])
            or parent["scores"] != rows
            or parent["sources"] != sources
            or dict(parent["summary"], sha256=base_chain_next) != record
        ):
            raise ValueError("primary input chain")
        base_chain = base_chain_next
        path = output / (day + ".json")
        identity = run.digest([chain, day, base_chain])
        native, _ = sf.pools(rows)
        pool = native["D"] & native["T"]
        eligible = bool(pool) and "H" in states
        if eligible != (record["mode"] == "common"):
            raise ValueError("primary common pool")
        if path.is_symlink():
            raise ValueError("indirect checkpoint")
        if not path.exists():
            result = dict(
                LABEL,
                synthetic=src.synthetic,
                identity=identity,
                primary=base_chain,
                summary={
                    "date": day,
                    "comparable": eligible,
                    "comparisons": dict.fromkeys(PAIRS),
                },
            )
            summary = result["summary"]
            if eligible:
                accounts, cuts, updates, expected = sa.settle(
                    src,
                    api,
                    engine,
                    d,
                    {"H": states["H"]},
                    init,
                    seed,
                    previous,
                    verified,
                    rows,
                    {"H": pool},
                    ranking,
                )
                if round(record["accounts"]["off"]["close_nav"] * 100) != expected:
                    raise ArithmeticError("control valuation")
                result.update(accounts=accounts, cuts=cuts, updates=updates)
                summary["head"] = head_diff(
                    day, parent["cuts"][0]["plans"]["D"], cuts[0]["plans"]["H"]
                )
                summary["H"] = accounts["H"]["metrics"]
                metrics = dict(record["accounts"], H=summary["H"])
                summary["comparisons"] = {
                    k: sa.bridge(metrics[l], metrics[r]) for k, (l, r) in PAIRS.items()
                }
                summary["groups"] = {
                    k: detail(
                        result if k == "H" else parent,
                        k,
                        states[k],
                        origins[k],
                        metrics["off"],
                    )
                    for k in states
                }
                result["origins"] = origins
            else:
                summary["reason"] = (
                    "prior_gap" if "H" not in states else "no_paired_scores"
                )
            run.publish(path, result)
            replay.append(day)
        body, chain = read(path)
        if (
            body["identity"] != identity
            or body["summary"]["comparable"] is not eligible
        ):
            raise ValueError("extension identity")
        if eligible:
            origins = body["origins"]
            states = {
                k: a["state"]
                for k, a in (parent["accounts"] | body["accounts"]).items()
                if k != "off"
            }
        else:
            states = {}
        days.append(dict(body["summary"], sha256=chain))
        previous = pins["market"]["end"]
    totals = dict.fromkeys(PAIRS)
    if all(x["comparable"] for x in days):
        for k in PAIRS:
            items = [x["comparisons"][k] for x in days]
            net = math.fsum(i["net_rmb"] for i in items)
            totals[k] = {
                "net_rmb": net,
                "fixed_bp": net / 10000,
                "daily_mean_bp": net / 10000 / len(days),
                **{
                    key: sum(i[key] for i in items)
                    for key in ("net_fen", "return_effect_fen", "capital_effect_fen")
                },
            }
    receipt = dict(
        LABEL,
        primary=expected_sha256,
        revision=revision,
        synthetic=src.synthetic,
        days=days,
        totals=totals,
    )
    run.publish(output / "receipt.json", receipt)
    return receipt, replay
