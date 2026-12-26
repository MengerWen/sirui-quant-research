import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
from research.t0_index_alpha.exec import gate
from research.t0_index_alpha.exec.seal import coverage, fingerprint

DAY = gate.DAYS[0]


class Source:
    def __init__(self, days=(DAY,), stats=True, shift=0):
        self.reads = []
        self.objects = {}
        for family, name in [("snap-v4", "max_feature_available_at_ns"),
                             ("l2-v3", "max_l2_available_at_ns")]:
            t = 34500000000000
            d = t + (shift if family == "l2-v3" else 0)
            n = len(days)
            table = pa.table({"date": pa.array(days).dictionary_encode(),
                              "code": pa.array(["000001"]*n).dictionary_encode(),
                              "decision_at_ns": [d]*n, "slot_id": [1]*n, "trigger_kind": [0]*n,
                              name: [t]*n, "state_flags": [1]*n, "pre_bid1": [9.99]*n,
                              "pre_ask1": [10.]*n, "pre_d10_bid_rmb": [200]*n,
                              "pre_d10_ask_rmb": [100]*n, "snap_flow_signed_15s": [0.125]*n})
            buf = pa.BufferOutputStream()
            pq.write_table(table, buf, write_statistics=stats, row_group_size=1)
            self.objects[family] = buf.getvalue().to_pybytes()

    def data(self, key):
        return self.objects["snap-v4" if "snap-v4" in key else "l2-v3"]

    def head(self, key):
        return {"key": key, "bytes": len(self.data(key)), "etag": "pinned"}

    def read_range(self, key, first, last, etag, size):
        assert etag == "pinned" and size == len(self.data(key))
        self.reads.append((first, last))
        return self.data(key)[first:last+1]


def test_comparison_fields():
    rows, _, n = gate.load(DAY, "XSHE", Source(), DevSealedCatalog(max_date="2025-09-30"), True)
    assert n == 1 and rows.endswith(b" 200 100 0.125\n")


def test_exact_join_and_version():
    s = Source()
    catalog = DevSealedCatalog(max_date="2025-09-30")
    rows, sources, n = gate.load(DAY, "XSHE", s, catalog, False)
    assert n == 1 and rows.startswith(b"000001 34500000000000 ")
    assert len(sources) == 2 and len(s.reads) == 6
    with pytest.raises(ValueError, match="exact key"):
        gate.load(DAY, "XSHE", Source(shift=1), catalog, False)


@pytest.mark.parametrize("source", [Source(stats=False), Source((DAY, gate.DAYS[1]))])
def test_bad_footer_blocks_data(source):
    with pytest.raises(ValueError, match="mixed day"):
        gate.load(DAY, "XSHE", source, None, False)
    assert len(source.reads) == 2
    assert all(first > 4 for first, _ in source.reads)


def test_firewall_precedes_io():
    for day in ("2025-10-01", "2024-02-30", "../2024-03-01"):
        with pytest.raises(ValueError):
            gate.load(day, "XSHE", None, None, False)


def test_if_match_and_response_range():
    class Client:
        def object_path(self, key):
            return "/wenjie/" + key

        def _call(self, fn, method, path, headers, max_bytes):
            assert headers == {"if-match": "pinned", "range": "bytes=100-107"}
            assert max_bytes == 8
            return b"12345678", {"Content-Range": "bytes 100-107/108", "ETag": "changed"}

        _raw_request = None

    c = Client()
    c._ctrl = c
    with pytest.raises(ValueError, match="unverified"):
        gate.PinnedSource(c).read_range("test",100,107,"pinned",108)


def evidence(market="XSHE"):
    board = dict(stocks=1, intents=2, anchor_received=1, book_rows=4, usable_books=4,
                 ambiguous_frames=0, excess_depth=0, tail=1, unproved=0, no_exit_window=1,
                 rejected=1, independent_trades=0, directed_trades=0, usable_trades=0,
                 trade_rows=10, trade_invalid=10, trade_equal_clock=10, trade_duplicate=0, queued=0)
    for arm in ("active_", "passive_"):
        board.update({arm+k: 0 for k in ("open_shares", "close_shares", "carry_shares",
                                        "filled_orders", "partial", "open_prints", "matched_open_cents",
                                        "open_cents", "both_cents")})
        board[arm+"zero"] = 2
    src = dict(sha256="a"*64, max_bytes=10, max_rows=10, queries=1)
    names = ("00","30") if market == "XSHE" else ("60","68")
    return (dict(day=DAY, market=market, scope="engineering", events=4),
            dict(date=DAY, market=market, mode="fixture", boards={k:board.copy() for k in names},
                 snapshot=dict(src, rows=8), trade=dict(src, rows=20)))


@pytest.mark.parametrize("market", ["XSHE", "XSHG"])
def test_distinct_coverage(market):
    identity, report = evidence(market)
    assert all(v["active"] and not v["passive"] for v in coverage(identity,report).values())
    b = next(iter(report["boards"].values()))
    b.update(independent_trades=10,directed_trades=10,trade_invalid=0,trade_equal_clock=0,
             usable_trades=10)
    if market == "XSHG":
        with pytest.raises(ValueError, match="clock"):
            coverage(identity, report)
    else:
        assert coverage(identity,report)["00"]["passive"]


def test_restart_and_integrity(tmp_path, monkeypatch):
    out = tmp_path / "result.csv"
    stage = tmp_path / "result.csv.part"
    stage.write_bytes(b"first")
    identity, report = evidence()
    rename = gate.os.replace

    def crash(src, dst):
        if Path(dst).suffix == ".json":
            raise OSError("power loss")
        rename(src, dst)

    with monkeypatch.context() as m:
        m.setattr(gate.os, "replace", crash)
        with pytest.raises(OSError):
            gate.commit(out, stage, identity, report)
    assert gate.recover(out, identity) is None
    stage.write_bytes(b"second")
    sealed = gate.commit(out, stage, identity, report)
    assert gate.recover(out, identity) == sealed and out.read_bytes() == b"second"
    with pytest.raises(FileExistsError):
        gate.commit(out, stage, identity, report)
    with pytest.raises(ValueError):
        gate.recover(out, dict(identity, science="two"))
    out.write_bytes(b"X")
    with pytest.raises(ValueError):
        gate.recover(out, identity)


@pytest.mark.parametrize("damage", ["bytes", "board", "shares", "clock", "source", "coverage"])
def test_damaged_receipt(tmp_path, damage):
    identity, report = evidence()
    out = tmp_path / "result.csv"
    stage = tmp_path / "stage"
    stage.write_bytes(b"example")
    doc = gate.commit(out, stage, identity, report)
    if damage == "bytes":
        doc["bytes"] = 0
    if damage == "board":
        doc["report"]["boards"] = {}
    if damage == "shares":
        doc["report"]["boards"]["00"]["active_carry_shares"] = 3
    if damage == "clock":
        doc["report"]["boards"]["00"]["trade_invalid"] = 0
    if damage == "coverage":
        doc["coverage"]["00"]["passive"] = True
    if damage == "source":
        doc["report"]["trade"]["sha256"] = "b"*64
    else:
        doc.pop("seal")
        doc["seal"] = fingerprint(doc)
    out.with_suffix(".json").write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        gate.recover(out, identity)


def test_evidence_coverage():
    i, report = evidence()
    i["proof_version"] = 1
    for b in report["boards"].values():
        b.update(proof_anchor_events=1, proof_grid_events=1, proof_grid_ok=1)
    coverage(i, report)
    report["boards"]["00"]["proof_grid_aligned"] = 2
    with pytest.raises(ValueError, match="window"):
        coverage(i, report)
