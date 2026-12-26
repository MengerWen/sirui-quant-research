"""Single-writer, all-arm daily commits. Day sources and executor factories are supplied by the caller."""

import json
from dataclasses import asdict
from pathlib import Path

from research.t0_index_alpha.ledger import account, run

from .session import AccountDay, Quote, Session, freeze
from .signals import ARMS, Projection, prepare_fold, sha

__all__ = ["ARMS", "Projection", "Quote", "Session", "paired", "prepare_fold"]


def _summary(day, accounts, complete):
    metrics = {arm: v["metrics"] for arm, v in accounts.items()}
    bp = {arm: v["daily_total_net_bp"] for arm, v in metrics.items()}
    cover = {}
    keys = {}
    for arm, data in accounts.items():
        signals = [i["signal"] for i in data["intents"] if i["kind"] == "open"]
        keys[arm] = {
            (s["exchange"], s["code"], s["decision_ns"], s["event_id"], s["side"])
            for s in signals
            if s["status"] == "ok"
        }
        cover[arm] = {
            "events": len(signals),
            "eligible": len(keys[arm]),
            "diagnostic": sum(s["status"] == "diagnostic" for s in signals),
        }
        complete[arm] = complete[arm] and len(signals) == len(keys[arm])

    def difference(a, b):
        return bp[a] - bp[b] if complete[a] and complete[b] else None

    return {
        "date": day,
        "metrics": metrics,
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
    seed, calendar, load_day, select, *, root, revision, source_hashes, index="CSI2000"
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
    chain = run.digest(["join.w1.1", revision, asdict(seed), index, dates])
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
                a: AccountDay(states[a], session, executors[a], index).run(
                    requests.get(a, {})
                )
                for a in ARMS
            }
            body = {
                "date": day,
                "identity": identity,
                "accounts": accounts,
                "daily": _summary(day, accounts, complete),
            }
            run.publish(path, body)
        states = {a: body["accounts"][a]["state"] for a in ARMS}
        chain = run.digest(body)
        daily.append(body["daily"])
    return daily
