"""Local contract checks against the actual isolated ledger and capacity modules."""

import json
import sys
from pathlib import Path

import pytest
from launch import install


def check(root, mp):
    install(root / "deps")
    from research.t0_index_alpha.capacity import projection
    from research.t0_index_alpha.join.full_accounts.evidence import (
        MODELS,
        probe,
        verify_slice,
    )
    from research.t0_index_alpha.join.full_accounts.paired import (
        ARMS,
        load,
        replay,
        unique_stocks,
    )
    from research.t0_index_alpha.join.full_accounts.synthetic import generate
    from research.t0_index_alpha.ledger import run, terminal

    with pytest.raises(ValueError, match="unrecognized"):
        probe({"wave": 27, "revision": MODELS[26][0]}, MODELS[27][1])
    with pytest.raises(ValueError, match="unrecognized"):
        probe({"wave": 26, "revision": MODELS[26][0]}, MODELS[27][1])
    duplicate = root / "duplicate.json"
    duplicate.write_bytes(b'{"T":1,"T":2}')
    with pytest.raises(ValueError):
        load(duplicate, projection.sha(duplicate.read_bytes()))
    with pytest.raises(ValueError, match="security key"):
        unique_stocks(
            projection.DAYS[0], [["XSHE", "000001", 2], ["XSHE", "000001", 3]]
        )
    src = root / "input"
    pin = generate(src, mp, n=4)

    def invoke(tag="a", digest=pin, **kw):
        return replay(src, digest, root / tag, "test", synthetic=True, n=4, **kw)

    def crash(arm, commit):
        if arm == "D4b":
            raise InterruptedError

    with pytest.raises(InterruptedError):
        invoke(on_commit=crash)
    counts = []
    result = invoke(on_commit=lambda a, c: counts.append(c["reused"]))
    assert sum(counts) == 2 and len(counts) == 16
    assert invoke() == result
    a, b, c, d = result["days"].values()
    assert set(a["metrics"]) == set(ARMS)
    assert a["metrics"]["new"]["reserve"] == pytest.approx(2200.198)
    assert b["metrics"]["new"]["reserve"] == 0
    assert b["metrics"]["new"]["relative_index_prev_bp"] is None
    assert a["metrics"]["off"]["relative_index_fixed_bp"] == -1
    assert a["metrics"]["new"]["basis_net_rmb"] is None
    assert a["pairs"]["new_minus_D4b"]["net_fen"] == -118
    assert a["pairs"]["new_minus_B0"]["net_fen"] == -50
    assert a["pairs"]["new_minus_off"]["net_fen"] == -186
    assert all(x["opening_rmb"] == 0 for x in d["metrics"].values())
    assert c["metrics"]["B0"]["stock_fees"] == 0
    index = src / "manifest.json"
    raw = index.read_bytes()
    first, second = list(map(str, projection.DAYS[:2]))

    assert a["terminal"]["T"]["sell_qty"] == 200
    assert a["terminal"]["T"]["required_reserve"] == pytest.approx(2200.198)
    assert b["terminal"]["T"]["sell_qty"] == 0
    assert a["comparison"]["arms"]["C"]["relative_bp"] == -1
    assert b["comparison"]["arms"]["T"]["relative_bp"] is None
    for day in (a, b, c, d):
        for account in day["terminal"].values():
            assert account["t_net"] == pytest.approx(
                account["realized"] + account["open_change"]
            )
    # Independent close evidence can be missing even when the ledger has a mark.
    signed = json.loads((root / "a" / "new" / f"{first}.json").read_bytes())
    evidence = {
        "date": first,
        "arm": "T",
        "scope": "test",
        "predecessor": None,
        "actions": {"000001": "none"},
        "limit_up": {"000001": 11},
    }
    assert terminal.mark_day(first, signed, signed["sha256"], evidence) is None
    evidence["close"] = {"000001": 10}
    assert (
        terminal.mark_day(first, signed, signed["sha256"], evidence)["sell_qty"] == 200
    )
    with pytest.raises(ValueError):
        terminal.mark_day(first, signed, "0" * 64, evidence)
    doc = json.loads(raw)
    doc["days"][second]["end"] = None
    index.write_bytes(run.encode(doc))
    incomplete = invoke("no_end", projection.sha(index.read_bytes()))
    assert incomplete["days"][first] == a
    assert all(
        not r["metrics"] and all(x is None for x in r["comparison"]["pairs"].values())
        for day, r in incomplete["days"].items()
        if day != first
    )
    assert (
        incomplete["groups"]["all"]["pairs"]["new_minus_off"]["mean_fixed_bp"] is None
    )
    index.write_bytes(raw)

    def mutate(callback, folder="new/pre", field="pre", arm="new"):
        path = src / folder / f"{first}.json"
        if not hasattr(mutate, "cache"):
            mutate.cache = {}
        base = mutate.cache.setdefault(path, path.read_bytes())
        obj = json.loads(base)
        callback(obj)
        data = run.encode(obj)
        path.write_bytes(data)
        doc = json.loads(raw)
        target = doc["days"][first]
        if arm:
            target = target["arms"][arm]
        target[field] = projection.sha(data)
        index.write_bytes(run.encode(doc))
        return projection.sha(index.read_bytes())

    doc = json.loads(raw)
    del doc["days"][second]["arms"]["D4b"]
    index.write_bytes(run.encode(doc))
    newpin = projection.sha(index.read_bytes())
    with pytest.raises(ValueError, match="identity"):
        invoke(digest=newpin)
    hole = invoke("hole", newpin)
    assert hole["groups"]["all"]["pairs"]["new_minus_D4b"]["mean_fixed_bp"] is None
    assert hole["groups"]["all"]["pairs"]["new_minus_B0"]["covered"] == 4
    assert hole["days"][second]["pairs"]["new_minus_D4b"] is None
    comparisons = hole["days"][second]["comparison"]["pairs"]
    assert comparisons["T-D"] is None and comparisons["T-C"] and comparisons["T-B"]
    with pytest.raises(ValueError, match="external digest"):
        invoke("drift")
    for n, clock in enumerate([0, 99999999999999]):
        newpin = mutate(
            lambda o, t=clock: o["intents"][0].update(feature_available_ns=t)
        )
        with pytest.raises(ValueError, match="intent evidence|future feature"):
            invoke(f"clock{n}", newpin)
    bad = mutate(lambda o: o["intents"][0].update(code="000002"))
    with pytest.raises(ValueError, match="unlisted intent"):
        invoke("stock", bad)
    mutate(lambda o: None)
    broken = mutate(lambda o: o["orders"].pop("exit"), "new/post", "post")
    with pytest.raises(ValueError, match="missing order"):
        invoke("missing", broken)
    poisoned = mutate(
        lambda o: o["orders"]["entry"].update(intent_sha256="0" * 64),
        "new/post",
        "post",
    )
    with pytest.raises(ValueError, match="receipt key"):
        invoke("tampered", poisoned)
    mutate(lambda o: None, "new/post", "post")
    terminal = mutate(lambda o: o.update(marks=[]), "end", "end", None)
    with pytest.raises(ValueError, match="missing closing mark"):
        invoke("closing", terminal)
    with pytest.raises(ValueError, match="overstated"):
        verify_slice({"account_net": 0, "totals": {}}, {})
    mutate(lambda o: None, "end", "end", None)
    # A corporate action during an outstanding repurchase needs settlement proof.
    opening = src / "shared" / "opening" / f"{second}.json"
    capacity = src / "shared" / "manifest.json"
    old_open, old_meta = opening.read_bytes(), capacity.read_bytes()
    action = json.loads(old_open)
    action["rows"][0]["action"] = "split"
    opening.write_bytes(run.encode(action))
    meta = json.loads(old_meta)
    meta["days"][second]["opening_sha256"] = projection.sha(opening.read_bytes())
    capacity.write_bytes(run.encode(meta))
    doc = json.loads(raw)
    doc["capacity_sha256"] = projection.sha(capacity.read_bytes())
    index.write_bytes(run.encode(doc))
    with pytest.raises(ValueError, match="action"):
        invoke("action", projection.sha(index.read_bytes()))
    assert not (root / "action" / "new" / f"{second}.json").exists()
    opening.write_bytes(old_open)
    capacity.write_bytes(old_meta)
    index.write_bytes(raw)
    # Separate signed opening packets must agree on the underlying market.
    import shutil

    doc = json.loads(raw)
    doc["capacity_sha256"] = dict.fromkeys(ARMS, doc["capacity_sha256"])
    for arm in ARMS:
        shutil.copytree(src / "shared", src / arm / "capacity")
    index.write_bytes(run.encode(doc))
    assert invoke("separate", projection.sha(index.read_bytes())) == result
    cap = src / "B0" / "capacity"
    opening = cap / "opening" / f"{second}.json"
    data = json.loads(opening.read_bytes())
    data["rows"][0]["limit_up"] = 10.5
    opening.write_bytes(run.encode(data))
    meta = json.loads((cap / "manifest.json").read_bytes())
    meta["days"][second]["opening_sha256"] = projection.sha(opening.read_bytes())
    (cap / "manifest.json").write_bytes(run.encode(meta))
    doc["capacity_sha256"]["B0"] = projection.sha(run.encode(meta))
    index.write_bytes(run.encode(doc))
    with pytest.raises(ValueError, match="opening drift"):
        invoke("drifting", projection.sha(index.read_bytes()))
    index.write_bytes(raw)
    with pytest.raises(ValueError, match="input contract"):
        replay(src, pin, root / "fake", "test")


if __name__ == "__main__":
    with pytest.MonkeyPatch.context() as patch:
        check(Path(sys.argv[1]), patch)
