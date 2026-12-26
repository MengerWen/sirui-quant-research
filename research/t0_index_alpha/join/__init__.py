"""Single-writer, all-arm daily commits. Day sources and executor factories are supplied by the caller."""

import json
from dataclasses import asdict
from pathlib import Path

from research.t0_index_alpha.factor.accounting import INHERITED, fingerprint
from research.t0_index_alpha.ledger import account, run

from .selector import HeadFirst
from .session import AccountDay, Quote, Session, freeze
from .signals import ARMS, Projection, prepare_fold, sha

__all__ = [
    "ARMS",
    "HeadFirst",
    "Projection",
    "Quote",
    "Session",
    "paired",
    "prepare_fold",
]


def _summary(day, accounts, complete, trials):
    metrics = {arm: v["metrics"] for arm, v in accounts.items()}
    bp = {arm: v["daily_total_net_bp"] for arm, v in metrics.items()}
    cover = {}
    keys = {}
    audit = {}
    chosen = {}
    for arm, data in accounts.items():
        entries = [i for i in data["intents"] if i["kind"] == "open"]
        signals = [
            i["signal"] for i in entries if i.get("selection", {}).get("scope", True)
        ]
        chosen[arm] = {
            tuple(
                i["signal"][k]
                for k in ("exchange", "code", "decision_ns", "event_id", "side")
            ): i
            for i in entries
            if i["requested"]
        }
        audit[arm] = _bridge(data)
        audit[arm]["trial"] = trials[arm]
        audit[arm]["eligible_requests"] = len(chosen[arm])
        audit[arm]["submitted"] = sum(
            o["kind"] == "open" and not o["reject"] for o in data["orders"]
        )
        if any(
            i["reject"]
            in (
                "missing_release",
                "missing_quote_or_limits",
                "missing_pretrade_capacity",
                "unsupported_passive_exchange",
            )
            for i in entries
        ) or any(o.get("observed_report") is False for o in data["orders"]):
            complete[arm] = False
        keys[arm] = {
            (s["exchange"], s["code"], s["decision_ns"], s["event_id"], s["side"])
            for s in signals
            if s["status"] == "ok"
        }
        cover[arm] = {
            "events": len(signals),
            "outside_scope": len(entries) - len(signals),
            "eligible": len(keys[arm]),
            "diagnostic": sum(s["status"] == "diagnostic" for s in signals),
        }
        complete[arm] = complete[arm] and len(signals) == len(keys[arm])

    for arm, base in (("F", "T"), ("T", "D"), ("TR", "D"), ("R", "D"), ("B", "D")):
        new = chosen[arm].keys() - chosen[base].keys()
        lost = chosen[base].keys() - chosen[arm].keys()
        audit[arm].update(
            compare_to=base, new_requests=len(new), displaced_requests=len(lost)
        )
        for key in new:
            chosen[arm][key]["new_vs"] = base
        for key in sorted(lost):
            chosen[base][key].setdefault("displaced_by", []).append(arm)

    def difference(a, b):
        return bp[a] - bp[b] if complete[a] and complete[b] else None

    return {
        "date": day,
        "metrics": metrics,
        "audit": audit,
        "coverage": cover,
        "complete": dict(complete),
        "common_model_events": len(
            set.intersection(*(keys[a] for a in ("B", "D", "R", "T", "TR")))
        ),
        "common_events": len(set.intersection(*(keys[a] for a in ARMS[1:]))),
        "vs_C": {a: difference(a, "C") for a in ARMS[1:]},
        "vs_D": {a: difference(a, "D") for a in ARMS[2:]},
        "F_minus_T": difference("F", "T"),
    }


def paired(
    seed,
    calendar,
    load_day,
    select=None,
    *,
    root,
    revision,
    source_hashes,
    index="CSI2000",
    attempt=None,
    passive=False,
):
    """Run a supplied OOF calendar including zero days. Hashes bind all inputs, policies and execution."""
    dates = list(calendar)
    if (
        not dates
        or dates != sorted(set(dates))
        or dates[0] < "2024-07-01"
        or len(dates) > 308
        or not revision
        or not index
    ):
        raise ValueError("calendar or identity")
    for day in dates:
        account.check_day(day)
        sha(source_hashes.get(day))
    if select is None:
        select = HeadFirst()
    policy = asdict(select) if isinstance(select, HeadFirst) else "custom"
    chain = run.digest(
        ["join.w4", revision, asdict(seed), index, dates, policy, attempt, passive]
    )
    evidence = run.digest([chain, [source_hashes[d] for d in dates]])
    trials = {}
    for arm in ARMS:
        identity = {
            "source_sha": evidence,
            "sample": run.digest(dates),
            "feature": revision,
            "label": revision,
            "model": arm,
            "parameters": {
                "policy": policy,
                "passive_open": passive,
                "buy": seed.buy_fee,
                "sell": seed.sell_fee,
            },
            "execution": revision,
            "basket": index,
            "attempt_id": revision,
        }
        if attempt is not None:
            identity.update(
                {k: attempt[k] for k in ("feature", "label", "execution", "attempt_id")}
            )
        trials[arm] = fingerprint(identity)
    states = {a: account.initial(seed) for a in ARMS}
    complete = dict.fromkeys(ARMS, True)
    daily = []
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    for day in dates:
        path = root / (day + ".json")
        identity = run.digest([day, chain, source_hashes[day]])
        if path.exists():
            obj = json.loads(path.read_bytes())
            body = obj["body"]
            if (
                obj["sha256"] != run.digest(body)
                or body["identity"] != identity
                or body["date"] != day
                or body["trial_source"] != evidence
            ):
                raise ValueError("invalid checkpoint or changed inputs")
            complete = dict(body["daily"]["complete"])
        else:
            session = load_day(day)
            if session.day.date != day:
                raise ValueError("wrong partition")
            requests = freeze(session, select)
            executors = {a: session.new_executor() for a in ARMS}
            if len({id(x) for x in executors.values()}) != len(ARMS):
                raise ValueError("shared executor")
            accounts = {
                a: AccountDay(
                    states[a], session, executors[a], index, passive=passive
                ).run(requests.get(a, {}))
                for a in ARMS
            }
            body = {
                "date": day,
                "identity": identity,
                "accounts": accounts,
                "trial_counts_inherited": INHERITED,
                "trial_source": evidence,
                "daily": _summary(day, accounts, complete, trials),
            }
            run.publish(path, body)
        states = {a: body["accounts"][a]["state"] for a in ARMS}
        chain = run.digest(body)
        daily.append(body["daily"])
    return daily


def _bridge(data):
    m = data["metrics"]
    pnl = m["close_nav"] - m["prev_nav"] - m["net_external_flow"]
    signed = (
        m["hold_pnl"]
        + m["trade_gross"]
        - m["stock_fees"]
        + m["futures_gross"]
        - m["futures_fee"]
    )
    if (
        abs(pnl - signed) > account.EPS
        or abs(pnl - m["daily_total_net_bp"] * 10000) > account.EPS
    ):
        raise ValueError("daily net bridge")
    detail = {}
    for side in ("buy", "sell"):
        opens = [o for o in data["orders"] if o["kind"] == "open" and o["side"] == side]
        exits = [
            o
            for o in data["orders"]
            if o["kind"] in ("close", "repair") and o["side"] != side
        ]
        carry = [l for l in data["state"]["legs"].values() if l["side"] == side]
        detail[side] = {
            "opened_shares": sum((o.get("report") or {}).get("qty", 0) for o in opens),
            "opened_rmb": sum(o["gross"] for o in opens),
            "matched_rmb": sum(o["matched"] for o in exits),
            "closed_shares": sum((o.get("report") or {}).get("qty", 0) for o in exits),
            "closed_rmb": sum(o["gross"] for o in exits),
            "entry_fees": sum(o["fee"] for o in opens),
            "exit_fees": sum(o["fee"] for o in exits),
            "carry_shares": sum(l["remaining_shares"] for l in carry),
            "carry_mv": m[side + "_carry_mv"],
            "unrealized": m[side + "_unrealized"],
        }
    return {"nav_pnl_rmb": pnl, "component_pnl_rmb": signed, "sides": detail}
