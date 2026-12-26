import hashlib
import importlib
import io
import subprocess
import zipfile

import pytest

from . import depth_probe as p


@pytest.fixture
def rp(tmp_path, monkeypatch):
    prefix = "research/t0_index_alpha/exec/"
    z = zipfile.ZipFile(
        io.BytesIO(
            subprocess.check_output(["git", "archive", "--format=zip", p.EXEC, prefix])
        )
    )
    for item in z.namelist():
        if item.startswith(prefix) and item.endswith(".py"):
            (tmp_path / "exec").mkdir(exist_ok=True)
            (tmp_path / item[len("research/t0_index_alpha/") :]).write_bytes(
                z.read(item)
            )
    monkeypatch.syspath_prepend(str(tmp_path))
    return importlib.import_module("exec.relay_probe")


def test_build_binds_repository_bytes():
    source = subprocess.check_output(
        ["git", "show", f"{p.EXEC}:research/t0_index_alpha/exec/relay_page.cpp"]
    )
    script = p.Path(p.__file__).with_name("build_depth.sh").read_text("utf8")
    assert hashlib.sha256(source).hexdigest() in script


def book(d, quantity=10):
    return {
        "reason": "ok",
        "rows": 1,
        "ask": [[1001 + i, quantity] for i in range(10)],
        "bid": [[999 - i, quantity] for i in range(10)],
        "e": d + 2 * p.S,
        "r": d + 3 * p.S,
    }


def test_selection_and_no_backfill():
    codes = ["000003", "000002", "300000", "000001"]
    lists = {"T": codes, "D": codes[-2:], "B": codes[-2:]}
    plan = p.roster(p.w.book(lists, dict.fromkeys(codes, ("positive", ".01"))))
    chosen = p.select(p.DAYS[0], plan)
    assert [z["code"] for z in chosen] == ["000001", "000002"]
    assert [set(z["amounts"]) for z in chosen] == [set("TDB"), {"T"}]
    with pytest.raises(ValueError):
        p.select("2025-10-01", plan)
    with pytest.raises(ValueError):
        p.select(p.DAYS[-1], plan)


def test_ten_levels_fees_and_missing(rp):
    a, b = map(book, p.TIMES)
    z = p.pairing(rp, a, b, [0] * 6)
    assert z["entry"]["impact_fen"] == z["exit"]["impact_fen"] == 450
    assert z["entry"]["gross_fen"] == 100550 and z["exit"]["gross_fen"] == 99450
    assert z["net_1e7"] == -1100 * 100000 - 100550 * 9 - 99450 * 59
    assert z["tick_net_1e7"] == z["net_1e7"] - 200 * 100000
    absent = {"reason": "no_frame", "rows": 0}
    unknown = p.pairing(rp, absent, b, None)
    opened = p.pairing(rp, a, absent, None)
    assert unknown["net_1e7"] is None and unknown["pending"] is None
    assert opened["exit_unknown_shares"] == opened["pending"] == 100
    x = p.aggregate(
        [
            {"pair": unknown, "books": [absent, b], "no_long": False},
            {"pair": opened, "books": [a, absent], "no_long": False},
        ]
    )
    assert x["closed_net_1e7"] is None and x["counts"]["entry_unknown_shares"] == 100
    assert x["counts"]["pending_no_confirmed_close"] == 100


def test_lot_and_partial_close(rp):
    a, b = map(book, p.TIMES)
    partial = p.pairing(rp, book(p.TIMES[0], 6), b, None)
    assert partial["pending"] == 60 and partial["exit"] is None
    pending = p.pairing(rp, a, book(p.TIMES[1], 6), None)
    assert pending["pending"] == 40 and pending["net_1e7"] is None
    assert pending["exit"]["fee_1e7"] == pending["exit"]["gross_fen"] * 59


def test_crash_and_reentry(rp, tmp_path, monkeypatch):
    monkeypatch.setattr(p, "ROOT", tmp_path)
    calls = []

    def invoke(*args):
        if args[-2] == "page":
            calls.append(1)
            if len(calls) == 1:
                raise InterruptedError()
            return b'{"rows":0,"queries":1,"bytes":0}\n'
        return b'{"reason":"no_frame","rows":0}'

    monkeypatch.setattr(p, "invoke", invoke)
    params = ((p.DAYS[0], "000001", p.TIMES[0]), b"plan", "admit")
    with pytest.raises(InterruptedError):
        p.fetch(rp, 0, *params, False)
    with pytest.raises(ValueError, match="unsealed"):
        p.fetch(rp, 0, *params, False)
    result = p.fetch(rp, 1, *params, False)
    assert result == p.fetch(rp, 1, *params, True)
    assert len(calls) == 2
    (tmp_path / "pages/01.raw").write_bytes(b"bad")
    with pytest.raises(ValueError):
        p.fetch(rp, 1, *params, False)
    assert len(calls) == 2


def test_end_batch_and_scope(monkeypatch):
    d = p.TIMES[0]
    for req in (
        ("2025-10-01", "000001", d),
        (p.DAYS[0], "600001", d),
        (p.DAYS[0], "000001", d + 1),
    ):
        with pytest.raises(ValueError, match="scope"):
            p.invoke(*req, "plan")
    req = (p.DAYS[0], "000001", d)
    for raw in (
        b'{"queries":2,"rows":0,"bytes":0}\n',
        b'{"queries":1,"rows":50001,"bytes":0}\n',
    ):
        with pytest.raises(ValueError, match="page"):
            p.decode(raw, req)
    monkeypatch.setattr(
        p, "invoke", lambda *args: b'{"reason":"ok","rows":1,"e":0,"r":0}'
    )
    with pytest.raises(ValueError, match="clock"):
        p.decode(b'{"queries":1,"rows":1,"bytes":1}\n\n', req)
