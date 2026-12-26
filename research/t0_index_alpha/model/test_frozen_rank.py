import numpy as np
import pandas as pd
import pytest

from . import frozen_rank as r
from . import scores, shards


def fixture():
    codes = [f"{i:06}" for i in range(101)] + ["300001"]
    x = pd.DataFrame(1.0, index=codes, columns=r.ARMS)
    x.loc[codes[-2], "B"] = np.nan
    x.loc[codes[0], "T_absolute_bp"] = 0
    return x


def test_roster_before_outcome_and_reference_order():
    x = fixture()
    plan = r.freeze(x)
    for scope in ("native", "common"):
        for m, lists in plan["00"][scope].items():
            values = x[m].to_dict()
            pool = lists["pool"]
            expected = scores.order(values, pool)
            for k in ("head", "extension", "top5"):
                assert scores.digest(lists[k]) == expected[k + "_sha256"]
    assert len(plan["00"]["native"]["T_absolute_bp"]["head"]) == 3
    assert len(plan["00"]["common"]["T_absolute_bp"]["head"]) == 2
    assert plan["00"]["native"]["B"]["head"] == ["000000", "000001"]
    empty = x.copy()
    empty["B"] = np.nan
    assert not r.freeze(empty)["00"]["common"]["B"]["head"]
    bad = x.copy()
    bad.iloc[0, 0] = np.inf
    with pytest.raises(ValueError):
        r.freeze(bad)


def test_missing_and_poisoned_labels_preserve_replacements():
    x = fixture()
    a = r.freeze(x)["00"]["common"]
    old = a["D"]["head"]
    new = a["T_absolute_bp"]["head"]
    assert new == ["000001", "000002"] and old == ["000000", "000001"]
    labels = dict.fromkeys(x.index, 5.0)
    labels[new[-1]] = np.nan
    row = r.pair(new, old, labels)
    assert row["shared"] == row["in_n"] == row["out_n"] == 1
    assert row["in_seen"] == 0 and row["out_seen"] == 1
    assert r.metric(new, labels)["missing"] == 1
    labels.update(dict.fromkeys(x.index, -1e9))
    assert a == r.freeze(x)["00"]["common"]
    assert r.metric([], labels)["n"] == 0


def test_crossed_missing_sets_and_halt_unknown():
    x = fixture().iloc[:6].copy()
    x.loc[x.index[:2], list(r.NEW)] = np.nan
    x.loc[x.index[:3], ["B", "D"]] = np.nan
    mask = x.iloc[:, 0].notna()
    y = pd.Series([np.nan, 1.0, np.nan, 1.0, np.nan, 1.0], index=x.index)
    flags = pd.DataFrame(False, index=x.index, columns=r.FLAGS)
    flags["halted"] = pd.array(
        [True, False, None, False, False, False], dtype="boolean"
    )
    z = r.coverage(x, mask, set(x.index[2:]), flags, y)
    assert (
        z["both_missing"] == 1
        and z["label_only_missing"] == 2
        and z["feature_only_missing"] == 1
    )
    assert z["halt_unknown"] == 1 and z["halted"] == 1
    assert z["B_old_row_xor_new"] == 0 and z["B_finite_xor_new"] == 1


def test_sigma_prior_only_and_board_isolation():
    x = fixture()
    rng = np.random.default_rng(19)
    history = [pd.Series(rng.normal(0, 80, len(x)), index=x.index) for _ in range(20)]
    expected = r.prior_sigma(history, x.index)
    a = np.r_[np.concatenate(history), np.full(2 * len(x), 500.0)]
    days = np.repeat(np.arange(22), len(x))
    codes = np.tile(np.arange(len(x)), 22)
    board = np.where(codes == len(x) - 1, 3, 2)

    def original():
        return shards.compute_causal_stock_slot_sigma_bp(
            a, days, codes, np.zeros_like(days), board
        )[days == 20]

    np.testing.assert_allclose(original(), expected, rtol=0, atol=1e-7)
    a[days >= 20] = -0.01
    np.testing.assert_allclose(original(), expected, rtol=0, atol=1e-7)


def test_atomic_resume_and_tamper(tmp_path):
    p = tmp_path / "day.json"
    calls = []

    def create():
        calls.append(1)
        return {"a": 1}

    with pytest.raises(RuntimeError):
        r.seal(p, "source", lambda: (_ for _ in ()).throw(RuntimeError()))
    assert not p.exists()
    r.seal(p, "source", create)
    before = p.stat().st_mtime_ns
    assert r.seal(p, "source", create) == {"a": 1}
    assert p.stat().st_mtime_ns == before and calls == [1]
    with pytest.raises(ValueError):
        r.seal(p, "changed", create)
    p.write_bytes(p.read_bytes().replace(b'"a":1', b'"a":2'))
    with pytest.raises(ValueError):
        r.seal(p, "source", create)


def test_day_zones_recovery_and_causal_chain(tmp_path, monkeypatch):
    import json

    from .test_shards import Store, digest

    store = Store(tmp_path / "proof")
    track = shards.track
    for field in ("SZSE344", "QUOTES_V3"):
        monkeypatch.setattr(
            track,
            field + "_COLL_SHA",
            digest(store.raw[getattr(track, field + "_COLL_REL")]),
        )
    src = shards.Source(store, "diagnostic")
    panel = src.panel(0, 121)
    days = src.days[117:121]
    codes = sorted(panel.code.unique())
    keys = {
        "days": {d: {"keys_sha256": r.fingerprint(codes)} for d in src.days},
        "column_order_sha256": r.fingerprint(src.factor["columns"]),
    }
    parent = {"inputs": {"sources": src.pins}, "daily": {}}
    monkeypatch.setattr(r, "ROOT", tmp_path / "out")
    monkeypatch.setattr(r, "PARENT", tmp_path / "in")
    for day in days:
        sig = panel[panel.date == day].set_index("code").sigma_bp
        event = pd.DataFrame(
            [(c, m, 1.0, sig[c]) for c in codes for m in r.NEW],
            columns=["code", "model_id", "diagnostic_score_bp", "sigma_bp"],
        )
        event = event.assign(
            date=day,
            mode="diagnostic",
            usable=False,
            decision_ns=shards.DECISION,
            prediction_completed_ns=None,
            score_bp=np.nan,
            source_received_ns=None,
            feature_available_ns=None,
        )
        dest = r.PARENT / "archive"
        path = dest / "events" / (day + ".parquet")
        r.atomic_write_bytes(path, event.to_parquet(index=False))
        legacy = dest / "legacy" / (day + ".json")
        r.atomic_write_bytes(
            legacy,
            r.encode(
                {"date": day, "values": {k: dict.fromkeys(codes, 1.0) for k in r.OLD}}
            ),
        )
        rec = {"date": day, "fold": "f0", "trading_eligible": False}
        pin = r.fingerprint(rec)
        r.atomic_write_bytes(dest / (day + ".json"), r.encode(dict(rec, sha256=pin)))
        parent["daily"][day] = dict(
            **keys["days"][day],
            receipt_sha256=pin,
            fold="f0",
            events_sha256=r.sha256_file(path),
            legacy_sha256=r.sha256_file(legacy),
            rows=len(codes),
            events=len(event),
            scores=dict.fromkeys(r.NEW, len(codes)),
        )
    monkeypatch.setattr(
        r, "inputs", lambda full: (parent, keys, [], src.days[97:117], days)
    )
    monkeypatch.setattr(r, "SignedReader", lambda *_: store)
    original = shards.Source._quotes

    def quotes(self, day):
        assert (r.ROOT / "gate/lock.json").exists()
        y = original(self, day).reindex(codes)
        store.flags = pd.DataFrame(False, index=codes, columns=r.FLAGS)
        if day == days[-1]:
            store.flags.loc[codes[0], "halted"] = True
            y.iloc[0] = np.nan
        return y

    monkeypatch.setattr(shards.Source, "_quotes", quotes)
    r.run(False)
    file = r.ROOT / "gate/summary.json"
    a = json.loads(file.read_bytes())["data"]
    assert a["groups"]["all/all"]["coverage"]["raw"] == 48
    assert a["groups"]["all/all"]["coverage"]["halted_with_score"] == 1
    assert a["groups"]["all/all"]["common/head/D"]["missing"] == 1
    store.visited.clear()
    before = (file.stat().st_mtime_ns, r.sha256_file(file))
    r.run(False)
    assert not store.visited and before == (
        file.stat().st_mtime_ns,
        r.sha256_file(file),
    )


def test_date_firewall_before_body(monkeypatch):
    import struct

    from .test_shards import digest

    blob = pd.DataFrame({"date": ["2025-10-09"], "code": ["000001"]}).to_parquet(
        index=False
    )
    length = struct.unpack("<I", blob[-8:-4])[0]
    requests = []

    class Client:
        def __init__(self, host):
            assert host == "wangly"

        def object_path(self, k):
            return k

        def request(self, method, k, headers):
            lo, hi = map(int, headers["range"][6:].split("-"))
            requests.append(lo)
            return blob[lo : hi + 1], {
                "ETag": "t",
                "Content-Range": f"bytes {lo}-{hi}/{len(blob)}",
            }

    monkeypatch.setattr(r, "NativeS3", Client)
    day = "2025-09-30"
    objects = [
        {
            "key": "outputs/sirui/" + day + t,
            "date": day,
            "bytes": len(blob),
            "sha256": digest(blob),
            "etag": "t",
            "footer_sha256": digest(blob[-8 - length :]),
        }
        for t in ("a", "b")
    ]
    reader = r.SignedReader(objects, [day])
    with pytest.raises(ValueError, match="越界"):
        reader.get_bytes(day + "a", expected_sha256=digest(blob))
    assert len(requests) == 2 and min(requests) > 0
