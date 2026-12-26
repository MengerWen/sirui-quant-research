import ast
import importlib
import json
import subprocess
from copy import deepcopy
from dataclasses import fields
from types import SimpleNamespace

import pytest

from . import prior_limits as p
from . import sealed_import as m
from .test_depth_probe import book
from .test_depth_probe import rp as exec_fixture

rp = exec_fixture
DAY = m.DAYS[0]
CODE = "000001"


def sample(rp, missing=False):
    row = m.member(
        DAY,
        CODE,
        "T",
        {"amounts": {"T": 2002.0}, "tag": "T"},
        "2024-12-13",
        ["positive", "0.001"],
    )
    quotes = [
        {"price": v, "e": d - 2 * m.S, "r": d, "reason": "ok"}
        for d, v in zip(p.TIMES, [1001, 999], strict=True)
    ]
    if missing:
        quotes[1] = {"price": None, "reason": "no_frame"}
    intent = p.order(2002.0, [q["price"] for q in quotes])
    books = [book(m.OPEN, 200), book(m.CLOSE, 120)]
    result = p.replay(rp, intent, books)
    return (
        [row],
        {CODE: {"quotes": quotes, "intents": {"T": intent}}},
        {CODE: {"books": books, "arms": {"T": result}}},
    )


def test_future_reports_cannot_change_prior(rp):
    rows, orders, reports = sample(rp)
    saved = {}
    data = m.build(rows, orders, reports, saved.__setitem__)
    assert set(saved) == set(m.PHASES)
    altered = deepcopy(reports)
    altered[CODE]["books"][1]["r"] = m.CLOSE
    changed = {}
    with pytest.raises(ValueError):
        m.build(rows, orders, altered, changed.__setitem__)
    assert list(changed) == list(m.PHASES[:4])
    assert all(changed[k] == saved[k] for k in changed)
    orders[CODE]["quotes"][1]["r"] += 1
    with pytest.raises(ValueError):
        m.build(rows, orders, reports, changed.__setitem__)
    assert changed["entry_plan"] == saved["entry_plan"]
    t = m.aggregate(data)
    assert t["pending_shares"] == 80 and t["paired_net_yuan"] == pytest.approx(
        120 * (9.99 * 0.99941 - 10.01 * 1.00009)
    )
    assert -t["cash_delta_1e7"] / 10**7 == pytest.approx(
        t["required_terminal_yuan"], abs=1e-7
    )
    assert t["conditional_marked_yuan"] is t["liquidation_fee_yuan"] is None


def test_no_quote_retains_cost_and_unknown(rp):
    t = m.aggregate(m.build(*sample(rp, True), lambda *_: None))
    assert t["causes"]["pending_shares"] == {"prior_no_frame": 200}
    assert t["pending_cost_yuan"] == pytest.approx(2002 * 1.00009)
    assert t["paired_net_yuan"] is None and t["conditional_marked_yuan"] is None
    assert t["exit_depth_loss"] == t["exit_limit_loss"] == 0


def test_stage_restart_and_separate_reader(tmp_path, rp):
    from .frozen_rank import seal, sha256_file

    rows, orders, reports = sample(rp)
    changed = deepcopy(reports)
    changed[CODE]["arms"]["T"]["exit"]["fee_1e7"] += 1
    with pytest.raises(ValueError):
        m.write_arm(tmp_path, DAY, "T", rows, orders, changed, False)
    first = tmp_path / DAY / "T" / "entry_plan.json"
    stamp = first.stat().st_mtime_ns
    info, _ = m.write_arm(tmp_path, DAY, "T", rows, orders, reports, False)
    assert stamp == first.stat().st_mtime_ns
    assert info == m.write_arm(tmp_path, DAY, "T", rows, orders, reports, True)[0]
    manifest = {
        "version": m.VERSION,
        "parent": m.RECEIPT,
        "ledger": m.LEDGER,
        "join": m.JOIN,
        "daily": {DAY: {"T": info}},
    }
    path = tmp_path / "manifest.json"
    seal(path, "test", lambda: manifest)
    sig = sha256_file(path)

    def read(phase, dt=DAY):
        return m.read_phase(tmp_path, sig, dt, "T", phase)

    z = read("entry_plan")
    (first.parent / "exit_report.json").write_text(
        json.dumps({"identity": "invalid", "data": [], "sha256": m.fp([])})
    )
    assert read("entry_plan") == z
    for phase, dt in [
        ("exit_report", DAY),
        ("entry_plan", "2025-10-01"),
        ("../entry_plan", DAY),
    ]:
        with pytest.raises(ValueError):
            read(phase, dt)
    with pytest.raises(ValueError):
        m.write_arm(tmp_path, DAY, "T", rows, orders, reports, True)


def test_locked_ledger_and_join_boundary(tmp_path, monkeypatch, rp):
    def source(rev, name):
        return subprocess.check_output(
            ["git", "show", rev + ":research/t0_index_alpha/" + name]
        )

    folder = tmp_path / "pinned_ledger"
    folder.mkdir()
    (folder / "__init__.py").touch()
    for name in ("account.py", "im.py", "events.py"):
        (folder / name).write_bytes(source(m.LEDGER, "ledger/" + name))
    monkeypatch.syspath_prepend(str(tmp_path))
    events = importlib.import_module("pinned_ledger.events")
    tree = ast.parse(source(m.JOIN, "join/session.py"))
    owner = next(
        z for z in tree.body if isinstance(z, ast.ClassDef) and z.name == "AccountDay"
    )
    method = next(
        z for z in owner.body if isinstance(z, ast.FunctionDef) and z.name == "_execute"
    )
    (folder / "boundary.py").write_text(
        "from . import events\n" + ast.unparse(method), encoding="utf-8"
    )
    boundary = importlib.import_module("pinned_ledger.boundary")
    saved = {}
    m.build(*sample(rp), saved.__setitem__)
    for phase in ("entry", "exit"):
        i = events.Intent(**saved[phase + "_plan"][0]["intent"])
        assert events.validate(i, DAY) == "missing_evidence"
        raw = saved[phase + "_report"][0]["report_fields"]
        assert set(raw) == {f.name for f in fields(events.Report)}
        with pytest.raises(ValueError):
            boundary._execute(SimpleNamespace(execute=lambda _, raw=raw: raw), i)
        with pytest.raises(ValueError):
            events.execution(None, i, events.Report(**raw))
