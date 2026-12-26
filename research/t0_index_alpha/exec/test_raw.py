"""Cross-tree tests. The reference consumer is imported read-only at its pinned commit."""
import csv
import json
import os
from pathlib import Path
import subprocess

import pytest

from research.t0_index_alpha.exec import gate, verify
from research.t0_index_alpha.exec.seal import coverage, digest, fingerprint
from research.t0_index_alpha.exec.test_gate import evidence

FACTOR = "09facd605a8bc9a193ec4e3f013ce44b52df92f1"


def test_projection_cannot_certify():
    identity, report = evidence()
    identity.update(sequence_version="raw-r-v1", capture_source="snapshot_projection")
    for board in report["boards"].values():
        board.update(raw_observed_rows=4, missing_receipts=0, bundled_receipts=1,
                     bundled_rows=2, raw_reason_unavailable=2)
    coverage(identity, report)
    b = report["boards"]["00"]
    b.update(raw_reason_unavailable=1, raw_reason_ok=1, proof_grid_raw_proven=1)
    with pytest.raises(ValueError, match="unverified raw"):
        coverage(identity, report)


@pytest.fixture(scope="module")
def native():
    if not os.getenv("EXEC_NATIVE_SAMPLES"):
        pytest.skip("set EXEC_NATIVE_SAMPLES to the synthetic C++ sample directory")
    return Path(os.environ["EXEC_NATIVE_SAMPLES"]).resolve(strict=True)


def test_frozen_identity(native, tmp_path):
    day, market, d = gate.DAYS[0], "XSHE", verify.ANCHOR
    path, requests = native/"sample.csv", tmp_path/"requests.txt"
    lines = [f"{day} {market} 000001 {d} {event} m 0 300 {oid} {d} {d}\n"
             for event, oid in (("a", 1), ("b", 2))]
    requests.write_text("".join(lines))
    assert verify.audit_frozen(path, requests, day, market)["intents"] == 2
    with pytest.raises(ValueError):
        verify.audit(path, day, market)
    for a, b in (("1AO", "2AO"), (",b,m,2,", ",a,m,2,"), (",b,m,2,", ",b,z,2,"),
                 (",b,m,2,", ",b,m,1,")):
        wrong = tmp_path/"wrong.csv"
        wrong.write_text(path.read_text().replace(a, b))
        with pytest.raises(ValueError):
            verify.audit_frozen(wrong, requests, day, market)
    requests.write_text(lines[0]*2)
    with pytest.raises(ValueError, match="duplicate"):
        verify.audit_frozen(path, requests, day, market)


def consumer(tmp_path, monkeypatch):
    import importlib
    from uuid import uuid4

    root = Path(os.environ["EXEC_FACTOR_TREE"]).resolve(strict=True)
    cmd = ["git", "-C", str(root)]
    # 独立包名让指定提交的相对导入与已加载的本地因子包互不干扰。
    package = tmp_path / f"_t0_factor_{uuid4().hex}"
    package.mkdir()
    for name in ("__init__", "sources", "screen", "accounting", "adapter", "run_adapter",
                 "window_signal", "run_window"):
        blob = FACTOR+":research/t0_index_alpha/factor/"+name+".py"
        (package/(name+".py")).write_bytes(subprocess.check_output(cmd+["show", blob]))
    monkeypatch.syspath_prepend(str(tmp_path))
    run_window = importlib.import_module(f"{package.name}.run_window")
    assert Path(run_window.__file__).resolve().parent == package
    return run_window


def make_bundle(native, folder, mode, run):
    folder.mkdir()
    docs = []
    git = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    for day in gate.DAYS:
        for market in run.PREFIX:
            src = native/f"{mode}-{day}-{market}.csv"
            path = folder/f"{day}-{market}.csv"
            path.write_bytes(src.read_bytes())
            assert verify.audit(path, day, market, projection=mode == "projection")["intents"] == 38
            with path.open(newline="", encoding="ascii") as stream:
                rows = list(csv.DictReader(stream))
            boards = {r["code"][:2]: dict(intents=19, stocks=1) for r in rows}
            # Only synthetic identifiers. The consumer requires the engineering envelope.
            token = digest(path)
            sources = {k: dict(key=gate.key_for(day, market, k), etag="synthetic",
                               sha256=token, footer_sha256=token, bytes=path.stat().st_size)
                       for k in ("snap-v4", "l2-v3")}
            identity = dict(spec=gate.SPEC, scope="engineering", synthetic=True, git=git,
                            binary=digest(native/"test"), proof_version=1, sequence_version="raw-r-v1",
                            day=day, market=market, sources=sources, events=36, request_sha=token)
            report = dict(date=day, market=market, mode="fixture", boards=boards,
                          snapshot=dict(sha256=token, queries=1, rows=146+2*(mode=="bundle")))
            doc = dict(identity=identity, report=report, sha256=token, bytes=path.stat().st_size)
            doc["seal"] = fingerprint(doc)
            path.with_suffix(".json").write_text(json.dumps(doc))
            docs.append(doc)
    (folder/"summary.json").write_text(json.dumps(docs))
    return git, digest(folder/"summary.json")


def test_consumer(native, tmp_path, monkeypatch):
    import pandas as pd
    import sys
    from types import ModuleType

    existing = sys.modules.get("factor", ModuleType("factor"))
    monkeypatch.setitem(sys.modules, "factor", existing)
    run = consumer(tmp_path, monkeypatch)
    assert sys.modules["factor"] is existing
    assert run.__package__ != "factor"
    receipt = {"factor": FACTOR, "synthetic": True, "cases": {}}
    for mode, expected in (("raw", 228), ("projection", 0), ("late", 216), ("bundle", 216)):
        src, dst = tmp_path/mode, tmp_path/(mode+"_factor")
        git, pin = make_bundle(native, src, mode, run)
        argv = ["--input", str(src), "--out", str(dst), "--exec-git", git,
                "--summary-sha256", pin, "--sequence-version", "raw-r-v1"]
        if mode == "raw":
            with monkeypatch.context() as patch:
                def crash(*args):
                    raise InterruptedError
                patch.setattr(run, "sign", crash)
                with pytest.raises(InterruptedError):
                    run.main(argv)
        run.main(argv)
        seal = digest(dst/"summary.json")
        run.main(argv)
        assert digest(dst/"summary.json") == seal
        outputs = sorted(dst.glob("*.parquet"))
        assert len(outputs) == 6
        frame = pd.concat([pd.read_parquet(p) for p in outputs], ignore_index=True)
        anchor = frame.group.eq("anchor")
        assert len(frame) == 456 and frame.path_verified.all()
        assert frame.timely_proven.sum() == 2*expected and frame.request.sum() == expected
        assert frame.loc[anchor, "request"].sum() == (12 if mode=="raw" else 0)
        assert frame.loc[~frame.timely_proven, "feature_available_ns"].isna().all()
        assert frame.loc[frame.request, "side"].eq("sell").all()
        if mode == "raw":
            with pytest.raises(ValueError, match="capture source"):
                verify.audit(src/f"{gate.DAYS[0]}-XSHE.csv", gate.DAYS[0], "XSHE", projection=True)
        receipt["cases"][mode] = dict(rows=len(frame), requests=int(frame.request.sum()),
                                      anchor=int(frame.loc[anchor, "request"].sum()),
                                      reasons=frame.reason.value_counts().to_dict(), restart=True)
    (native/"consumer.json").write_text(json.dumps(receipt, indent=2))
