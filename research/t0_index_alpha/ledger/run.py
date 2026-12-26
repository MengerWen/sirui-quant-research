"""Paired accounts with immutable daily commits in a single-writer directory."""

import hashlib
import json
import os
from dataclasses import asdict
from pathlib import Path

from .account import check_day, initial
from .events import settle_day


def encode(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def digest(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


def publish(path, body):
    payload = encode({"body": body, "sha256": digest(body)})
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    if path.read_bytes() != payload:
        raise OSError("checkpoint readback mismatch")


def paired(seed, calendar, load_day, *, root, revision, source_hashes):
    """load_day(date) -> (Day, intents, new_executor). Factory isolates depth by arm."""
    dates = tuple(calendar)
    for date in dates:
        check_day(date)
    if (
        not dates
        or dates != tuple(sorted(set(dates)))
        or not revision
        or not all(source_hashes.get(d) for d in dates)
    ):
        raise ValueError("calendar, code and source identity required")
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    chain = digest([asdict(seed), dates, revision, "ledger.w1.1"])
    states = {k: initial(seed) for k in ("C", "X")}
    replay = []
    for date in dates:
        path = root / (date + ".json")
        identity = digest([chain, date, source_hashes[date]])
        if path.exists():
            data = json.loads(path.read_bytes())
            body = data["body"]
            if data["sha256"] != digest(body) or body["identity"] != identity or body["date"] != date:
                raise ValueError("invalid checkpoint or changed source")
            states = body["states"]
        else:
            day, intents, new_executor = load_day(date)
            if day.date != date:
                raise ValueError("wrong partition")
            intents = tuple(intents)
            metrics = {}
            audit = {}
            for k in states:
                states[k], metrics[k], audit[k] = settle_day(
                    states[k], day, intents, new_executor(), enabled=k != "C"
                )
            metrics["increment_bp"] = (
                metrics["X"]["daily_total_net_bp"] - metrics["C"]["daily_total_net_bp"]
            )
            body = {
                "identity": identity,
                "date": date,
                "states": states,
                "metrics": metrics,
                "orders": audit,
            }
            publish(path, body)
        chain = digest(body)
        replay.append(body["metrics"])
    return replay
