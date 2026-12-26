"""Only synthetic terminal packets and in-memory page plans. No market reads."""

import json
import sys
from pathlib import Path
from pkgutil import get_data

import pytest
from research.t0_index_alpha.model import sealed_import as upstream

from research.t0_index_alpha.ledger import close_check, run
from research.t0_index_alpha.ledger import close_mark as cm

DAY = cm.DAYS[0]


def seal(path, identity, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    raw = run.encode({"identity": identity, "data": data, "sha256": upstream.fp(data)})
    path.write_bytes(raw)
    return upstream.digest(raw)


def end(day, arm, c, n):
    key = upstream.fp([upstream.VERSION, day, arm, c])
    row = {
        "date": day,
        "arm": arm,
        "exchange": "XSHE",
        "code": c,
        "event_id": key,
        "leg_id": key,
        "board": c[:2],
        "tag": "TDB",
    }
    return upstream.terminal(
        row,
        {"filled": n + 100, "gross_fen": (n + 100) * 1000},
        {"filled": 100, "gross_fen": 110000, "limit_loss": n, "depth_loss": 0},
        {"pending": n, "net": None},
        {},
    )


def fixture(root):
    identity = upstream.registration()
    daily = {}
    needs = {}
    for day, count, extra, equal in zip(cm.DAYS, cm.COUNTS, (12, 16, 10, 7), (2, 1, 1, 1), strict=True):
        daily[day] = {}
        rows = {k: [] for k in cm.ARMS}
        wanted = []
        for i in range(count):
            code = f"{i + 1:06d}"
            arms = list(cm.ARMS if i < equal else cm.ARMS[:2] if i < extra - equal else ("T",))
            wanted.append({"date": day, "exchange": "XSHE", "code": code, "arms": arms})
            for arm in arms:
                rows[arm].append(end(day, arm, code, 200 if arm == "D" and i >= equal else 100))
        for arm, data in rows.items():
            axis = upstream.fp([x["code"] for x in data])
            prev = upstream.fp([day, arm, "exit"])
            h = seal(
                root / day / arm / "terminal.json", [upstream.VERSION, day, arm, "terminal", prev], data
            )
            daily[day][arm] = {
                "n": len(data),
                "axis": axis,
                "phases": {"exit_report": prev, "terminal": h},
            }
        pin = seal(root / day / "missing.json", upstream.fp(daily[day]), wanted)
        needs[day] = {
            "unique": count,
            "arm_rows": count + extra,
            "keys_sha256": upstream.fp([r["code"] for r in wanted]),
            "file_sha256": pin,
        }
    return seal(
        root / "manifest.json",
        upstream.fp(identity),
        dict(**identity, daily=daily, needs=needs, evidence={}),
    )


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("reader invoked")

    for name in ("read_l1_day_page", "fetch_l1_day", "run_l1_query"):
        monkeypatch.setattr(cm.l1_io, name, offline)
    monkeypatch.setattr(cm.sealed, "__file__", str(tmp_path / "module"))
    Path(cm.sealed.__file__).write_bytes(
        get_data(cm.sealed.__package__, "sealed_import.py").replace(b"\r\n", b"\n")
    )
    root = tmp_path / "daily"
    pin = fixture(root)
    monkeypatch.setattr(cm, "PIN", pin)
    return root, pin


def cache(state):
    day = state["day"]
    doc = {
        "date": day,
        "manifest": state["manifest"],
        "exchange": "XSHE",
        "provider": "DorisL1",
        "table": "daily_bar",
        "fields": list(cm.COLUMNS),
        "currency": "CNY",
        "unit": "yuan_per_share",
        "adjustment": "none",
        "price_type": "official_close",
        "source_review_sha256": "a" * 64,
        "fetched_at": day + "T20:00:00+08:00",
        "pages": [],
        "records": [],
    }
    for c, pin in state["pages"].items():
        doc["pages"].append(
            {
                "date": day,
                "table": "daily_bar",
                "exchange": "XSHE",
                "lower": c,
                "upper": c,
                "sql_sha256": pin,
                "status": "complete",
                "query_count": 1,
                "read_rows": 1,
                "retained_rows": 1,
                "bytes_read": 63,
            }
        )
        doc["records"].append(
            {
                "date": day,
                "order_book_id": c + ".XSHE",
                "close": "10.01",
                "volume": "1000",
                "total_turnover": "10000",
            }
        )
    return doc


def test_four_days(frozen, tmp_path):
    root, pin = frozen
    result = close_check.original(root, None, None, None)
    assert (result["unique"], result["arm_rows"], result["difference_keys"]) == (60, 105, 55)
    assert result["matches_55"] and len(result["daily"]) == 4
    first = cm.freeze(root, pin, DAY)
    assert len(first["pages"]) == 20
    assert result["daily"][DAY] == cm.value(first)
    assert all(c + ".XSHE" not in str(result) for c in first["keys"])
    later = root / cm.DAYS[-1] / "T" / "terminal.json"
    later.write_bytes(b"poison")
    assert cm.freeze(root, pin, DAY) == first
    with pytest.raises(ValueError):
        cm.freeze(root, pin, cm.DAYS[-1])
    (tmp_path / "synthetic.json").write_bytes(
        run.encode({"synthetic": True, "daily": result, "queries": 0})
    )


def test_partial_and_offsets(frozen):
    s = cm.freeze(*frozen, DAY)
    doc = cache(s)
    full = cm.value(s, doc)
    x = full["arms"]["T"]
    assert x["pending_shares"] == 2000
    assert x["pending_cost_yuan"] == pytest.approx(20000 * 1.00009)
    assert x["paired_net_yuan"] == pytest.approx(20 * (1100 * 0.99941 - 1000 * 1.00009))
    assert x["known_flow_marked_yuan"] == pytest.approx(
        x["paired_net_yuan"] + 20020 - x["pending_cost_yuan"]
    )
    assert full["account_net_yuan"] is full["liquidation_fee_yuan"] is None
    doc["records"][0]["volume"] = "0"
    doc["records"][1]["close"] = None
    part = cm.value(s, doc)
    assert part["priced"] == 18
    assert part["arms"]["T"]["value_fen"] is None
    assert part["pairs"] == full["pairs"]
    doc["records"][2]["close"] = "10.001"
    diff = cm.value(s, doc)
    assert diff["remaining_difference_keys"] == 1
    assert diff["pairs"]["T-D"]["known_flow_marked_yuan"] is None
    assert diff["arms"]["T"]["cash_delta_1e7"] == x["cash_delta_1e7"]
    assert diff["arms"]["T"]["pending_cost_yuan"] == x["pending_cost_yuan"]


def test_wrong_identity(frozen):
    s = cm.freeze(*frozen, DAY)
    for k, v in (
        ("date", "2025-10-01"),
        ("adjustment", "forward"),
        ("currency", "USD"),
        ("unit", "fen"),
        ("fetched_at", DAY + "T14:59:59+08:00"),
    ):
        with pytest.raises(ValueError):
            cm.value(s, cache(s) | {k: v})
    for section, k, v in [
        ("records", "date", cm.DAYS[1]),
        ("records", "order_book_id", "000002.XSHE"),
        ("pages", "upper", "002999"),
        ("pages", "sql_sha256", "f" * 64),
    ]:
        packet = cache(s)
        packet[section][0][k] = v
        with pytest.raises(ValueError):
            cm.value(s, packet)
    with pytest.raises(ValueError):
        cm.freeze(*frozen, "2025-10-01")
    root, pin = frozen
    path = root / DAY / "missing.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError):
        cm.freeze(root, pin, DAY)


def test_immutable_reentry(frozen, tmp_path, monkeypatch):
    root, pin = frozen
    out = tmp_path / "receipt.json"
    argv = ["close_check", "--daily", str(root), "--day", DAY, "--output", str(out)]
    monkeypatch.setattr(sys, "argv", argv)
    with monkeypatch.context() as patch:

        def stop(*_):
            raise OSError("restart")

        patch.setattr(run.os, "replace", stop)
        with pytest.raises(OSError):
            close_check.main()
    assert not out.exists()
    close_check.main()
    first = out.read_bytes()
    close_check.main()
    assert first == out.read_bytes()
    packet = cache(cm.freeze(root, pin, DAY))
    path = tmp_path / (DAY + ".json")
    path.write_bytes(run.encode(packet))
    argv.extend(["--prices", str(path), "--pin", upstream.digest(path.read_bytes())])
    with pytest.raises(ValueError):
        close_check.main()
    assert first == out.read_bytes()
    argv[6] = str(tmp_path / "marked.json")
    close_check.main()
    report = json.loads(Path(argv[6]).read_bytes())["body"]
    assert report["daily"][DAY]["priced"] == 20 and not report["queries"]
    path.write_bytes(b"changed")
    with pytest.raises(ValueError):
        close_check.main()
