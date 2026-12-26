from pathlib import Path

import pyarrow as pa
import pytest

from research.t0_index_alpha.exec import gate


def test_restart_and_integrity(tmp_path, monkeypatch):
    out = tmp_path / "result.csv"
    stage = tmp_path / "result.csv.part"
    stage.write_bytes(b"first")
    identity = {"date": gate.DAYS[0], "science": "one"}
    rename = gate.os.replace

    def crash(src, dst):
        if Path(dst).suffix == ".json":
            raise OSError("power loss")
        rename(src, dst)

    with monkeypatch.context() as m:
        m.setattr(gate.os, "replace", crash)
        with pytest.raises(OSError):
            gate.commit(out, stage, identity, {})
    assert gate.recover(out, identity) is None
    stage.write_bytes(b"second")
    sealed = gate.commit(out, stage, identity, {"events": 1})
    assert gate.recover(out, identity) == sealed and out.read_bytes() == b"second"
    with pytest.raises(FileExistsError):
        gate.commit(out, stage, identity, {})
    with pytest.raises(ValueError):
        gate.recover(out, dict(identity, science="two"))
    out.write_bytes(b"X")
    with pytest.raises(ValueError):
        gate.recover(out, identity)


def test_firewall_precedes_io():
    for day in ("2025-10-01", "2024-02-30", "../2024-03-01"):
        with pytest.raises(ValueError):
            gate.load(day, "XSHE", None, None, False)


def test_join_uses_exact_time_and_trigger():
    day = gate.DAYS[0]

    class Fixture:
        shift = 0

        def head(self, key):
            return {"bytes": 1}

        def get_large(self, key):
            return b"a"

        def read_parquet_bytes(self, raw, columns, **kwargs):
            d = 34500000000000
            shift = self.shift if "l2" in columns[-1] else 0
            return pa.table(dict(zip(columns, [[day], ["000001"], [d+shift], [1], [0], [d]])))

    s = Fixture()
    assert gate.load(day, "XSHE", s, s, False)[0].startswith(b"000001 34500000000000 ")
    s.shift = 1
    with pytest.raises(ValueError, match="exact key"):
        gate.load(day, "XSHE", s, s, False)
