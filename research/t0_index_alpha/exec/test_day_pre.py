"""Synthetic native snapshot to the independently versioned factor reader."""
from collections import Counter
from hashlib import sha256
import io
import os
from pathlib import Path
import subprocess
import zipfile

import pyarrow.parquet as pq
import pytest

from research.t0_index_alpha.exec import day_pre as p

FACTOR = "bb6446e378281dd761b45b21658733751519ac41"
CAPACITY = "d4632c95a1a747a4c4e962dc98a11ec87119114a"
DAY = "2024-09-25"
CODES = ["000001", "300001", "600001", "688001"]


@pytest.fixture(scope="module")
def native():
    if not os.getenv("EXEC_DAY_SAMPLES"):
        pytest.skip("build test_day_pre.cpp and set EXEC_DAY_SAMPLES")
    return Path(os.environ["EXEC_DAY_SAMPLES"]).resolve(strict=True)


def export_deps(dest):
    for name, rev in (("factor", FACTOR), ("capacity", CAPACITY)):
        obj = rev+":research/t0_index_alpha/"+name
        data = subprocess.check_output(["git", "archive", "--format=zip", obj],
                                       env=dict(os.environ, GIT_NO_LAZY_FETCH="1"))
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for entry in archive.namelist():
                if entry.endswith(".py") and "/" not in entry:
                    archive.extract(entry, dest/name)


def source(tmp, native, day, *, projection=False, cut=False):
    folder = tmp/"source"/day
    folder.mkdir(parents=True)
    roster = dict(date=day, scope="all_date_valid", source_sha256="a"*64,
                  available_ns=34000*p.SEC, sigma_bp=dict.fromkeys(CODES, None))
    p._save(folder/"roster.json", roster)
    lines = (native/("projection.csv" if projection else day+".csv")).read_bytes().splitlines(True)
    if cut:
        lines.pop(0)
    stream = b"".join(lines)
    (folder/"pre.csv").write_bytes(stream)
    market = Counter(line.split(b",")[1].decode() for line in lines)
    info = dict(date=day, version=p.VERSION, spec=p.SPEC, mode="snapshot" if projection else "synthetic",
                producer=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                native_sha256=p.digest(native/"example"), stream_sha256=sha256(stream).hexdigest(),
                max_age_ns=6*p.SEC, roster=p.digest(folder/"roster.json"), markets={
                    m: dict(source=sha256((day+m+"fixture").encode()).hexdigest(),
                            timezone="Asia/Shanghai", rows=n, covered=not projection,
                            independent_r=not projection) for m, n in market.items()})
    p._save(folder/"source.json", info)
    return p.digest(folder/"source.json")


def test_boundary(tmp_path):
    with pytest.raises(ValueError, match="development"):
        p.publish(tmp_path/"absent", tmp_path/"out", "2025-10-01", "a"*64)


def test_reentry(native, tmp_path, monkeypatch):
    pin = source(tmp_path, native, DAY)
    args = tmp_path/"source", tmp_path/"out", DAY, pin
    with monkeypatch.context() as patch:
        real = p._emit

        def interrupt(db, root, market, info, source_pin):
            if market == "XSHG":
                raise InterruptedError
            real(db, root, market, info, source_pin)

        patch.setattr(p, "_emit", interrupt)
        with pytest.raises(InterruptedError):
            p.publish(*args)
    folder = tmp_path/"out"/DAY
    assert not folder.exists()
    doc = p.publish(*args)
    stamp = {x.name: x.stat().st_mtime_ns for x in folder.iterdir()}
    accepted = p.digest(folder/"receipt.json")
    assert p.publish(*args, resume_pin=accepted) == doc
    assert stamp == {x.name: x.stat().st_mtime_ns for x in folder.iterdir()}
    with pytest.raises(ValueError):
        p.publish(*args, resume_pin="0"*64)
    with (tmp_path/"source"/DAY/"pre.csv").open("ab") as file:
        file.write(b"drift")
    with pytest.raises(ValueError, match="resume identity"):
        p.publish(*args, resume_pin=accepted)
    path = folder/"XSHE.books.parquet"
    with path.open("ab") as file:
        file.write(b"drift")
    with pytest.raises((ValueError, OSError)):
        p.publish(*args, resume_pin=accepted)


def test_missing_key(native, tmp_path):
    pin = source(tmp_path, native, DAY, cut=True)
    with pytest.raises(ValueError, match="incomplete keys"):
        p.publish(tmp_path/"source", tmp_path/"out", DAY, pin)


@pytest.fixture
def consumer(tmp_path, monkeypatch):
    import sys
    export_deps(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    def deps():
        return {k: v for k, v in sys.modules.items() if k.split(".")[0] in {"factor", "capacity"}}
    saved = deps()
    try:
        for name in saved:
            del sys.modules[name]
        from factor import day_intents
        import capacity
        assert Path(day_intents.__file__).parent == tmp_path/"factor"
        assert Path(capacity.__file__).parent == tmp_path/"capacity"
        yield day_intents
    finally:
        for name in deps():
            del sys.modules[name]
        sys.modules.update(saved)


def test_pipeline(native, tmp_path, consumer):
    factor = consumer
    assert factor.FIELDS == p.FIELDS and set(factor.standalone.SLOTS) == set(p.GRID)
    for day, projection in (("2024-07-09", False), ("2024-08-30", False), (DAY, False), (DAY, True)):
        root = tmp_path/("projection" if projection else "synthetic")
        pin = source(root, native, day, projection=projection)
        out = root/"out"
        doc = p.publish(root/"source", out, day, pin)
        frozen = factor.freeze_day(out, root/"factor_out", day, doc["manifest_sha256"])
        assert frozen == factor.freeze_day(out, root/"factor_out", day, doc["manifest_sha256"])
        assert frozen["events"] == 2*1396 and not frozen["trading_eligible"]
        assert (sum(frozen["selected"].values()) == 0) == projection
        pre = pq.read_table(out/day/"XSHE.pre.parquet").to_pandas()
        books = pq.read_table(out/day/"XSHE.books.parquet").to_pandas()
        assert len(pre[pre.code == "300001"]) == 19
        assert pre[pre.code == "300001"].feature_complete_ns.eq("").all()
        events = [pq.read_table(root/"factor_out"/day/f["file"]).to_pandas() for f in frozen["files"]]
        if projection:
            assert not any(e.timely_proven.any() for e in events)
            assert pre.feature_complete_ns.eq("").all() and pre.window_sequences.eq("").all()
            assert "trigger_unproved" in set(pre.proof_reason)
            continue
        one = books[(books.code == "000001") & (books.decision_ns == str(p.ANCHOR))].iloc[0]
        if day == DAY:
            assert one.proof_reason == "conflict" and one.book_reason == "ok" and one.book_levels
        else:
            assert one.proof_reason == "no_predecessor" and one.book_reason != "ok"
        sh = pq.read_table(out/day/"XSHG.pre.parquet").to_pandas()
        assert sh[sh.trigger == "-2"].feature_complete_ns.eq(sh[sh.trigger == "-2"].decision_ns).all()
        late = sh[(sh.code == "688001") & (sh.trigger == "-1")].iloc[0]
        assert late.proof_reason == "factor_clock" and late.feature_complete_ns == ""
        assert sum(len(e[e.timely_proven & (e.group == "tail_frame")]) for e in events) == 2640
        assert all(e.evidence_sha256.notna().eq(e.timely_proven).all() for e in events)
        assert sum(len(e[e.timely_proven & (e.group == "anchor")]) for e in events) == 2


def test_capture_only(native, tmp_path):
    import json
    source(tmp_path, native, DAY)
    root = tmp_path/"source"
    path = root/DAY/"source.json"
    info = json.loads(path.read_bytes())
    info["mode"] = "snapshot"
    for market in info["markets"].values():
        market["covered"] = False
    p._save(path, info)
    with pytest.raises(ValueError, match="proof binding"):
        p.publish(root, tmp_path/"out", DAY, p.digest(path))
