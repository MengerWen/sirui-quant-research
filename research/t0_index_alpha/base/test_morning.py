"""Synthetic day partitions. No object store, historical positions or actual samples."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from . import morning as m
from .morning import CLOSE, CUT, NS, OPEN, D, sha

H, P = "2024-06-28", "2024-07-01"
CODES = ["000001", "000002", "300001", "300002", "000003", "000004", "000005", "000006"]
COLS, GROUPS = m.scope()


def encode(obj):
    return json.dumps(obj, sort_keys=True).encode()


def parquet(frame):
    sink = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), sink)
    return sink.getvalue().to_pybytes()


def execution(day):
    row = {"date": day, "decision_ns": D, "side": 0, "exit_ns": D + 180 * NS}
    for p, d, rate, cash in (
        ("open", D, 9, 100000),
        ("close", row["exit_ns"], 59, 101000),
    ):
        r = d + 3 * NS
        leg = {
            "requested": 100,
            "reason": "filled",
            "arrival_ns": r,
            "event_ns": d + NS,
            "received_ns": r,
            "shares": 100,
            "cash_cents": cash,
            "fee_1e7": cash * rate,
            "fill_ns": r,
            "ack_ns": r + 50_000_000,
            "terminal_ack_ns": r + 50_000_000,
        }
        row.update({"active_" + p + "_" + k: v for k, v in leg.items()})
    z = pd.DataFrame([dict(code=c, **row) for c in CODES[:-1]])
    z.loc[1, ["active_close_cash_cents", "active_close_fee_1e7"]] = [99000, 99000 * 59]
    z.loc[3, ["active_open_shares", "active_open_reason"]] = [0, "no_quote"]
    z.loc[4, "active_close_shares"] = 40
    z.loc[5, "active_open_event_ns"] = D
    z.loc[6, "active_close_fee_1e7"] += 1
    return z


class Fixture:
    def __init__(self, root, monkeypatch):
        self.root, self.out = root / "input", root / "run"
        root = self.root
        self.data = {}
        self.frames = {}
        self.days = {H: {}, P: {}}
        early = pd.bdate_range("2024-01-02", "2024-06-28").strftime("%Y-%m-%d").tolist()
        late = pd.bdate_range(P, "2025-09-30").strftime("%Y-%m-%d").tolist()
        dates = [early[0], *early[-116:], *late[:307], late[-1]]
        pins = {}
        for day in self.days:
            x = pd.DataFrame(
                np.full((len(CODES) - 1, 344), 0.25, dtype="float32"), columns=COLS
            )
            x = x.assign(date=day, code=CODES[:-1])
            pins[day] = self.put("shards", day, x)
            u = pd.DataFrame(
                {
                    "date": day,
                    "code": CODES,
                    "received_ns": OPEN - 60 * NS,
                    "available_ns": OPEN - 50 * NS,
                }
            )
            self.add(
                "roster", day, u, ["security_master"], rows=len(u), full_universe=True
            )
            self.add(
                "sigma",
                day,
                u.assign(sigma_bp=80.0, observations=19),
                ["prior_closes"],
                asof=dates[dates.index(day) - 1],
            )
            for g, cols in GROUPS.items():
                fields = {}
                for s in m.GROUPS[g]:
                    fields.update(
                        {
                            s + "_event_ns": CUT - NS,
                            s + "_received_ns": CUT + NS,
                            s + "_complete": True,
                        }
                    )
                self.add(
                    g,
                    day,
                    x[["date", "code", *cols]].assign(**fields, computed_ns=D - NS),
                    m.GROUPS[g],
                    scope_sha256=m.SCOPE_SHA,
                    factor_day_sha256=pins[day],
                )
        self.add(
            "fills",
            H,
            execution(H),
            ["ten_level", "frozen_intents", "first_fresh_replay"],
            mature_date=P,
            mature_ns=CLOSE + NS,
        )
        self.days[P]["fills"] = {"sha256": "must-not-open"}
        collection = encode(
            {
                "exchange": "XSHE",
                "dates": dates,
                "columns": COLS,
                "unlock_clock_ns": D,
                "day_to_rows": {d: len(CODES) - 1 for d in self.days},
                "day_to_sha256": pins,
                "day_to_rel_shard_path": {d: f"shards/{d}.parquet" for d in self.days},
            }
        )
        (root / "collection.json").write_bytes(collection)
        monkeypatch.setattr(m.track, "SZSE344_COLL_SHA", sha(collection))
        self.data[m.track.SZSE344_COLL_REL] = collection

    def put(self, kind, day, frame):
        rel = f"{kind}/{day}.parquet"
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = parquet(frame)
        path.write_bytes(raw)
        self.data[str(Path(m.track.SZSE344_COLL_REL).parent.as_posix()) + "/" + rel] = (
            raw
        )
        return sha(raw)

    def add(self, k, d, f, sources, **extra):
        self.frames[d, k] = f
        self.days[d][k] = dict(
            sha256=self.put(k, d, f),
            independent_received_clock=True,
            sources={s: sha((d + s).encode()) for s in sources},
            **extra,
        )

    def change(self, k, column, value, index=0, day=H):
        f = self.frames[day, k]
        f.loc[index, column] = value
        self.days[day][k]["sha256"] = self.put(k, day, f)

    def get_bytes(self, path, *, expected_sha256):
        raw = self.data[path]
        assert sha(raw) == expected_sha256
        return raw

    def run(self):
        raw = encode(
            {
                "schema": "xshe344.inputs.v1",
                "factor_sha256": m.track.SZSE344_COLL_SHA,
                "exchange": "XSHE",
                "days": self.days,
            }
        )
        (self.root / "inputs.json").write_bytes(raw)
        return m.compile_days(self.root, sha(raw), self.out, H, P, P)

    def read(self, k, d=H):
        return pd.read_parquet(self.out / k / (d + ".parquet")).set_index("code")


@pytest.fixture
def sample(tmp_path, monkeypatch):
    return Fixture(tmp_path, monkeypatch)


def test_scope():
    assert [len(cols) for cols in GROUPS.values()] == [272, 24, 24, 24]
    assert m.audit_344()["archive_proven_columns"] == []


def test_model_vertical(sample):
    from research.t0_index_alpha.model import comparison, shards

    sample.change("sigma", "observations", 0, index=3)
    sample.change("cancel_buy", "trade_received_ns", D + 1, index=4)
    result = sample.run()
    assert result["strict"]
    source = shards.Source(sample, "strict", sample.out, result["proof_sha256"])
    hist = source._strict(H, history=True)
    pred = source._strict(P, history=False)
    assert len(hist) == len(pred) == len(CODES) and len(source.features) == 344
    assert (
        "absolute_bp" not in pred
        and not (sample.out / "labels" / (P + ".parquet")).exists()
    )
    assert pred.loc[CODES[0], "source_received_ns"] == CUT + NS
    assert pred.loc[CODES[0], "feature_available_ns"] == D
    assert pd.isna(pred.loc[CODES[-1], "source_received_ns"])
    assert hist.loc[CODES[3:5], "feature_available_ns"].isna().all()
    assert hist.loc[CODES[0], "label_start_ns"] == D + 3 * NS
    assert hist.loc[CODES[0], "label_end_ns"] == D + 183 * NS
    assert hist.loc[CODES[0], "mature_date"] == P
    assert hist.loc[CODES[0], "mature_ns"] == CLOSE + NS
    panel = hist.reset_index().assign(
        date=H,
        exchange="XSHE",
        event_id="open_093505",
        side="buy",
        valid=hist.source_received_ns.notna().to_numpy(),
    )
    assert comparison._history(panel, H, P, source.days)[0].empty
    assert len(comparison._history(panel, H, source.days[118], source.days)[0]) == 3
    net = (101000 * 99941 - 100000 * 100009) / 100000 / 100000 * 10000
    assert hist.loc[CODES[0], "absolute_bp"] == pytest.approx(net)
    assert hist.loc[CODES[0], "relative_bp"] == pytest.approx(99.941)
    assert hist.loc[CODES[2], "relative_bp"] == 0
    assert hist.loc[CODES[3:], ["absolute_bp", "relative_bp"]].isna().all().all()
    assert sample.read("labels").loc[CODES[3:], "status"].tolist() == [
        "no_quote",
        "partial",
        "invalid",
        "invalid",
        "missing",
    ]


def test_causal_poison(sample):
    for i, (k, c, v) in enumerate(
        [
            ("old", "order_event_ns", CUT),
            ("depth", "computed_ns", D + 1),
            ("cancel_sell", "cancel_complete", False),
            ("cancel_buy", GROUPS["cancel_buy"][0], 0.5),
            ("sigma", "available_ns", OPEN),
            ("depth", "trade_received_ns", CUT - 2 * NS),
        ]
    ):
        sample.change(k, c, v, i)
    assert sample.run()["strict"]
    c = sample.read("clock")
    assert c.loc[CODES[:6] + CODES[7:], "source_received_ns"].isna().all()
    assert c.loc[CODES[6], "feature_available_ns"] == D


@pytest.mark.parametrize("gap", ["group", "independent", "fills", "prior", "source"])
def test_missing_evidence(sample, gap):
    r = sample.days[H]
    if gap == "group":
        del r["old"]
    if gap == "independent":
        r["old"]["independent_received_clock"] = False
    if gap == "source":
        del r["old"]["sources"]["quote_tick"]
    if gap == "fills":
        del r["fills"]
    if gap == "prior":
        r["sigma"]["asof"] = H
    assert sample.run()["proof_sha256"] is None
    assert not (sample.out / "manifest.json").exists()
    mask = sample.read("subset")
    assert mask.depth_received_ns.notna().sum() == 7
    if gap in ("group", "independent", "source"):
        assert mask.old_received_ns.isna().all()


def test_footer_before_data(sample, monkeypatch):
    sample.change("roster", "date", "2025-10-01")
    monkeypatch.setattr(
        m.DevSealedCatalog,
        "read_parquet_bytes",
        lambda *a, **kw: pytest.fail("payload"),
    )
    with pytest.raises(ValueError, match="physical partition"):
        sample.run()


def test_maturity_fence(sample):
    sample.days[H]["fills"]["mature_date"] = "2025-10-01"
    with pytest.raises(ValueError, match="label completion"):
        sample.run()


def test_fill_poison(sample):
    sample.change("fills", "active_open_received_ns", D + 6 * NS + 1)
    sample.change("fills", "active_close_ack_ns", D + 183 * NS + 49_999_999, 1)
    sample.change("fills", "exit_ns", CLOSE, 2)
    assert sample.run()["strict"]
    assert sample.read("labels").absolute_bp.isna().all()


def test_crash_and_reentry(sample, monkeypatch):
    original = m.publish

    def crash(p, d):
        if p.name == "manifest.json":
            raise InterruptedError()
        original(p, d)

    with monkeypatch.context() as patch:
        patch.setattr(m, "publish", crash)
        with pytest.raises(InterruptedError):
            sample.run()
    assert not (sample.out / "manifest.json").exists()
    assert sample.run() == sample.run()
    (sample.out / "clock" / (H + ".parquet")).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="existing receipt mismatch"):
        sample.run()


def test_signature_fences(sample):
    sample.days[H]["depth"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="partition digest"):
        sample.run()
    assert not (sample.out / "manifest.json").exists()


def test_premarket_roster(sample):
    sample.change("roster", "available_ns", D)
    with pytest.raises(ValueError, match="premarket roster"):
        sample.run()


def test_missing_group_member(sample):
    f = sample.frames[H, "old"].iloc[1:]
    sample.days[H]["old"]["sha256"] = sample.put("old", H, f)
    assert sample.run()["strict"]
    assert pd.isna(sample.read("clock").loc[CODES[0], "feature_available_ns"])
    subset = sample.read("subset")
    assert subset.loc[CODES[0], "depth_event_ns"] == CUT - NS
    assert subset.loc[CODES[0], "depth_received_ns"] == CUT + NS
    assert subset.loc[CODES[0], "depth_computed_ns"] == D - NS


def test_command_receipt(sample, monkeypatch, capsys):
    expected = sample.run()
    pin = sha((sample.root / "inputs.json").read_bytes())
    monkeypatch.setattr(
        "sys.argv",
        ["morning", "compile", str(sample.root), pin, str(sample.out), H, P, P],
    )
    m.main()
    assert json.loads(capsys.readouterr().out) == expected
    assert sha((sample.out / "manifest.json").read_bytes()) == expected["proof_sha256"]
    assert sha((sample.out / "audit.json").read_bytes()) == expected["audit_sha256"]
