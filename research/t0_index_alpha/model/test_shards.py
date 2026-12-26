import json
import shutil
from hashlib import sha256

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from . import comparison, run_folds, shards
from .shards import DECISION, NS, track
from .smoke import sample


def test_clockless_archive_cannot_produce_strict_score():
    days, frame = sample()
    frame["decision_ns"] = comparison.OPEN_NS + 5_000_000_000
    frame["event_id"] = "open_093505"
    for column in comparison.CLOCK:
        frame[column] = pd.array([None] * len(frame), dtype="Int64")
    args = (days, 0, frame, ["x_flow", "x_depth"])
    out, _ = comparison.compare_fold(*args, source_sha256="a" * 64, diagnostic=True)
    assert out.status.eq("diagnostic").all() and out.score_bp.notna().all()
    assert out[comparison.CLOCK].isna().all().all()
    strict, _ = comparison.compare_fold(*args, source_sha256="a" * 64)
    assert strict.score_bp.isna().all()
    frame["decision_ns"] = 580 * comparison.MINUTE_NS
    with pytest.raises(ValueError, match="时钟"):
        comparison.compare_fold(*args, source_sha256="a" * 64, diagnostic=True)


def test_strict_requires_proof_before_access():
    with pytest.raises(ValueError, match="实收"):
        shards.Source(None, "strict")


def encode(value):
    if isinstance(value, dict):
        return json.dumps(value).encode()
    sink = pa.BufferOutputStream()
    pq.write_table(value, sink)
    return sink.getvalue().to_pybytes()


def digest(raw):
    return sha256(raw).hexdigest()


class Store:
    """仅在内存中提供四日工程门涉及的日分片。"""

    synthetic = True

    def __init__(self, proof):
        self.raw = {}
        self.visited = []
        early = pd.bdate_range("2024-01-02", "2024-06-28").strftime("%Y-%m-%d").tolist()
        late = pd.bdate_range("2024-07-01", "2025-09-30").strftime("%Y-%m-%d").tolist()
        self.days = [early[0], *early[-116:], *late[:307], late[-1]]
        columns = [f"flow_{i}" for i in range(344)]
        f = {
            "dates": self.days,
            "columns": columns,
            "exchange": "XSHE",
            "unlock_clock_ns": DECISION,
            "day_to_rel_shard_path": {},
            "day_to_sha256": {},
            "day_to_rows": {},
        }
        q = {"complete": True, "days": []}
        self.proof = {
            "schema": "xshe344.pit.v1",
            "decision_ns": DECISION,
            "side": "buy",
            "independent_received_clock": True,
            "full_universe": True,
            "days": {},
        }
        for kind in ("clock", "labels"):
            (proof / kind).mkdir(parents=True)
        rng = np.random.default_rng(321)
        n = 12
        codes = [f"{i:06d}" for i in range(6)] + [str(300000 + i) for i in range(6)]
        for i, day in enumerate(self.days):
            qrow = {"date": day, "artifacts": {"morning": {}}}
            q["days"].append(qrow)
            if i >= 121:
                continue
            keys = {"date": [day] * n, "code": codes}
            vals = rng.normal(size=(344, n)).astype("float32")
            rel = f"shards/{day}.parquet"
            path = track.SZSE344_COLL_REL.replace("collection.json", rel)
            self.raw[path] = encode(pa.table({**keys, **dict(zip(columns, vals, strict=True))}))
            f["day_to_rel_shard_path"][day] = rel
            f["day_to_sha256"][day] = digest(self.raw[path])
            f["day_to_rows"][day] = n
            path = track.QUOTES_V3_COLL_REL.replace("collection.json", f"days/b01/{day}/morning.parquet")
            quotes = pa.table(
                {
                    **keys,
                    "horizon": ["morning"] * n,
                    "missing_reference": [False] * n,
                    "label_valid": [True] * n,
                    "quote_review_required": [False] * n,
                    "entry_mid": [10.0] * n,
                    "exit_mid": 10.0 + 0.01 * vals[0],
                }
            )
            self.raw[path] = encode(quotes.slice(1) if i == 120 else quotes)
            qrow["artifacts"]["morning"] = {"path": shards.ROOT + path, "sha256": digest(self.raw[path])}
            rec = self.proof["days"][day] = {"mature_max": day}
            clock = pa.table(
                {
                    **keys,
                    "decision_ns": [DECISION] * n,
                    "source_received_ns": [DECISION - 2] * n,
                    "feature_available_ns": [DECISION] * n,
                    "sigma_bp": [20.0] * n,
                }
            )
            label = pa.table(
                {
                    **keys,
                    "absolute_bp": vals[0] * 20,
                    "relative_bp": vals[1] * 10,
                    "mature_date": [day] * n,
                    "label_start_ns": [DECISION + 3 * NS] * n,
                    "label_end_ns": [39600 * NS] * n,
                    "mature_ns": [39600 * NS + 1] * n,
                }
            )
            for kind, table in (("clock", clock), ("labels", label.slice(1))):
                if i >= 117 and kind == "labels":
                    continue
                buf = encode(table)
                (proof / kind / (day + ".parquet")).write_bytes(buf)
                rec[kind + "_sha256"] = digest(buf)
        q["days"].append({"date": "2025-10-01"})
        self.raw[track.QUOTES_V3_COLL_REL] = encode(q)
        self.raw[track.SZSE344_COLL_REL] = encode(f)
        self.proof["factor_sha256"] = digest(self.raw[track.SZSE344_COLL_REL])
        (proof / "manifest.json").write_bytes(encode(self.proof))

    def get_bytes(self, path, *, expected_sha256):
        self.visited.append(path)
        return shards.checked(self.raw[path], expected_sha256)


def test_signed_gate(tmp_path, monkeypatch):
    proof = tmp_path / "proof"
    store = Store(proof)
    monkeypatch.setattr(track, "WanglyNativeMinIO", lambda: store)
    monkeypatch.setattr(track, "SZSE344_COLL_SHA", digest(store.raw[track.SZSE344_COLL_REL]))
    monkeypatch.setattr(track, "QUOTES_V3_COLL_SHA", digest(store.raw[track.QUOTES_V3_COLL_REL]))
    args = [
        "--output",
        str(tmp_path / "run"),
        "--gate-days",
        "4",
        "--gate-end",
        store.days[120],
        "--threads",
        "1",
    ]
    diag = args + ["--mode", "diagnostic"]
    run_folds.main(diag)
    root = tmp_path / "run" / "diagnostic"
    data = pd.read_parquet(root / "f0.parquet")
    assert len(data) == 4 * 12 * 6 and set(data.fold) == {"f0"}
    assert data.score_bp.isna().all() and data.diagnostic_score_bp.notna().all()
    assert data[comparison.CLOCK].isna().all().all()
    assert data.decision_ns.eq(DECISION).all()
    assert not any("2025-10" in p for p in store.visited)
    store.visited.clear()
    assert run_folds.main(diag)["folds"][0]["reused"]
    assert len(store.visited) == 2
    strict = args + [
        "--mode",
        "strict",
        "--proof-dir",
        str(proof),
        "--proof-sha256",
        digest(encode(store.proof)),
    ]
    run_folds.main(strict)
    ok = pd.read_parquet(tmp_path / "run" / "strict" / "f0.parquet")
    assert len(ok) == len(data)
    # 实收和特征解锁不能替代逐模型预测完成证据。
    assert not ok.usable.any()
    assert ok.prediction_completed_ns.isna().all() and ok.status.eq("diagnostic").all()
    assert ok.score_bp.isna().all() and ok.diagnostic_score_bp.notna().all()
    assert ok.train_mature_date.max() == store.days[86]
    assert ok.calibration_mature_date.max() == store.days[116]
    assert ok.train_mature_ns.eq(39600 * NS + 1).all()
    assert ok.sigma_bp.eq(20).all()
    probe = tmp_path / "bad_labels"
    shutil.copytree(proof, probe)
    signed = shards.Source(store, "strict", probe, digest(encode(store.proof)))
    day = store.days[0]
    path = probe / "labels" / (day + ".parquet")
    label = pd.read_parquet(path)
    label.loc[0, "label_start_ns"] = DECISION - 5 * NS
    label.to_parquet(path, index=False)
    signed.proof[day]["labels_sha256"] = digest(path.read_bytes())
    with pytest.raises(ValueError, match="标签起止"):
        signed._strict(day, True)
    signed.proof[day]["mature_max"] = "2025-10-01"
    with pytest.raises(ValueError, match="标签分片越界"):
        signed._strict(day, True)
    assert len(signed.windows) == 14 and signed.windows[-1][-1] == 425
    # 只改变最后一天报价，保留来源重签。预测与事前波动率必须逐行不变。
    q = json.loads(store.raw[track.QUOTES_V3_COLL_REL])
    rec = q["days"][120]["artifacts"]["morning"]
    key = rec["path"].removeprefix(shards.ROOT)
    old = track.QUOTES_V3_COLL_SHA
    changed = pq.ParquetFile(pa.BufferReader(store.raw[key])).read().slice(3)
    store.raw[key] = encode(changed)
    rec["sha256"] = digest(store.raw[key])
    original = store.raw[track.QUOTES_V3_COLL_REL]
    store.raw[track.QUOTES_V3_COLL_REL] = encode(q)
    monkeypatch.setattr(track, "QUOTES_V3_COLL_SHA", digest(encode(q)))
    run_folds.main(["--output", str(tmp_path / "poison"), *diag[2:]])
    poisoned = pd.read_parquet(tmp_path / "poison" / "diagnostic" / "f0.parquet")
    cols = comparison.KEY + ["model_id", "status", "sigma_bp", "diagnostic_score_bp"]
    pd.testing.assert_frame_equal(poisoned[cols], data[cols], check_exact=True)
    store.raw[track.QUOTES_V3_COLL_REL] = original
    monkeypatch.setattr(track, "QUOTES_V3_COLL_SHA", old)
    source = shards.Source(store, "diagnostic")
    with pytest.raises(ValueError, match="签收"):
        source._quotes(store.days[120])
    source.quotes[store.days[120]]["path"] = key.replace(store.days[120], "2025-10-01")
    before = len(store.visited)
    with pytest.raises(ValueError, match="错日"):
        source._quotes(store.days[120])
    assert len(store.visited) == before
    # 用断点副本验证损坏拒绝，完整证据留在 run。

    shutil.copytree(root, tmp_path / "damaged" / "diagnostic")
    diag = ["--output", str(tmp_path / "damaged"), *diag[2:]]
    (tmp_path / "damaged" / "diagnostic" / "f0.parquet").write_bytes(b"partial")
    with pytest.raises(ValueError, match="断点"):
        run_folds.main(diag)


def test_cpu_boundaries(tmp_path, monkeypatch):
    from . import phases

    monkeypatch.setattr(phases, "discover_current_cgroup", lambda: tmp_path)
    path = tmp_path / "cpu.stat"
    path.write_text("usage_usec 10\nthrottled_usec 2\nnr_throttled 4\n")
    meter = phases.PhaseMeter()
    meter.mark("load")
    path.write_text("usage_usec 14\nthrottled_usec 5\nnr_throttled 5\n")
    meter.mark("fit")
    path.write_text("usage_usec 1\n")
    meter.mark(None)
    first, last = meter.rows
    assert first["cpu_stat"]["usage_usec"] == 4
    assert first["cpu_stat"]["throttled_usec"] == 3
    assert first["cpu_stat"]["nr_throttled"] == 1
    assert first["cpu_stat"]["system_usec"] is None
    assert all(v is None for v in last["cpu_stat"].values())
    assert first["wall_ns"] > 0 and last["process_cpu_ns"] >= 0


def test_trace_matches_uninstrumented(tmp_path, monkeypatch):
    from . import phases

    monkeypatch.setattr(phases, "discover_current_cgroup", lambda: None)
    proof = tmp_path / "proof"
    store = Store(proof)
    monkeypatch.setattr(track, "WanglyNativeMinIO", lambda: store)
    monkeypatch.setattr(track, "SZSE344_COLL_SHA", digest(store.raw[track.SZSE344_COLL_REL]))
    monkeypatch.setattr(track, "QUOTES_V3_COLL_SHA", digest(store.raw[track.QUOTES_V3_COLL_REL]))
    for mode in ("diagnostic", "strict"):
        args = ["--gate-days", "4", "--gate-end", store.days[120], "--threads", "16", "--mode", mode]
        if mode == "strict":
            args += ["--proof-dir", str(proof), "--proof-sha256", digest(encode(store.proof))]
        base, measured = tmp_path / "base", tmp_path / "measured"
        control = run_folds.main([*args, "--output", str(base)])
        assert not (base / "phases").exists()
        traced = [*args, "--output", str(measured), "--phase-trace"]
        summary = run_folds.main(traced)
        assert control["run_id"] == summary["run_id"]
        for file in ("identity.json", "f0.parquet"):
            assert (base / mode / file).read_bytes() == (measured / mode / file).read_bytes()
        (receipt,) = (measured / "phases").glob(mode + "-*.json")
        doc = json.loads(receipt.read_bytes())
        report = doc["report"]
        assert run_folds.fingerprint(report) == doc["sha256"]
        assert report["summary"] == summary and report["threads"] == 16
        assert report["cgroup"] is None and str(tmp_path) not in str(report)
        assert "filepath" not in str(report)
        stages = report["stages"]
        assert {"load", "ridge_fit", "bin", "tree_fit", "tree_predict", "publish"} <= {
            s["phase"] for s in stages
        }
        assert all(s["cpu_stat"]["throttled_usec"] is None for s in stages)
        for row in stages:
            if row["phase"] == "tree_fit":
                assert row["lightgbm_threads"] == 16
                assert row["arrow_cpu"] == 2 and row["arrow_io"] == 4
                assert row["pools"] and all(0 < p["num_threads"] <= 16 for p in row["pools"])
        assert run_folds.main(traced)["folds"][0]["reused"]
        (resume,) = set((measured / "phases").glob(mode + "-*.json")) - {receipt}
        assert "tree_fit" not in resume.read_text()


def test_maturity_footer_precedes_signed_body(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    day = "2024-07-01"
    path = tmp_path / "labels" / f"{day}.parquet"
    path.parent.mkdir()
    pd.DataFrame({"date": [day], "code": ["000001"], "mature_date": ["2025-10-01"]}).to_parquet(
        path, index=False
    )
    source = SimpleNamespace(
        days=[day],
        proof_dir=tmp_path,
        proof={day: {"mature_max": day, "labels_sha256": digest(path.read_bytes())}},
    )
    monkeypatch.setattr(Path, "read_bytes", lambda *a: pytest.fail("标签越界时不得整读"))
    with pytest.raises(ValueError, match="越界"):
        shards.Source._proof(source, day, "labels", ["mature_date"])
