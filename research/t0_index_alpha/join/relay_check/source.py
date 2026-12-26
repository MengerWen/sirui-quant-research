"""Read only the two externally sealed development bundles. Never load project objects."""

import hashlib
import math
import os
import pickle
from pathlib import Path

from ..agreement_feed import DAYS
from ..reconcile import read, require
from .demand import Idea

BASE = Path("/tmp/wenjie-t0fp-w4-route1-merged/out/ckpt_step4b")
PRODUCER = "b67ef873bd958b382ab94d9cfea0e4957f5413da"
PINS = {
    "xshe": (
        "5d268c624ed751c17d8a6d936dcc0eb65e762263802c3d91e045b3ee7b9dde9b",
        "a8780625efff77cf3d496045bb0e70031f87becca3443c103b9528480a034757",
        1491929394,
        240942,
    ),
    "xshg": (
        "cedda13a72d6e40f522c413838f05246aaf0844e63a6174a158aff92d34e77eb",
        "3b56a504e678011555dcbbf88e409c05bbb0683e95d4392ebdfee2af3bc9902a",
        743796775,
        138348,
    ),
}


class Record:
    __slots__ = (
        "ask1",
        "bid1",
        "code",
        "date",
        "decision_at_ns",
        "exit_at_ns",
        "info_available_at_ns",
        "limit_up_px",
        "order_limit_px",
        "pool_slice",
        "ref_price",
        "side",
        "suggested_order_rmb",
        "w4_sizing_spec",
    )

    def __setstate__(self, state):
        for k in self.__slots__:
            if k in state:
                setattr(self, k, state[k])
        state.clear()


class Loader(pickle.Unpickler):
    def find_class(self, module, name):
        if module == "research.t0_relay_ledger.dynamic_t1_ledger" and name in (
            "CandidateSignal",
            "W4ConcaveSizingSpec",
        ):
            return Record
        allowed = {
            "collections": ("Counter", "defaultdict"),
            "builtins": ("float", "int", "list", "dict", "set"),
            "numpy": ("dtype", "ndarray"),
            "numpy.core.multiarray": ("scalar", "_reconstruct"),
            "numpy.core.numeric": ("_frombuffer",),
        }
        if name in allowed.get(module.replace("numpy._core.", "numpy.core."), ()):
            return super().find_class(module, name)
        raise pickle.UnpicklingError((module, name))


def decode(path, sha, size):
    require(path.is_file() and not path.is_symlink(), "signal source")
    with path.open("rb") as f:
        require(
            os.fstat(f.fileno()).st_size == size
            and hashlib.file_digest(f, "sha256").hexdigest() == sha,
            "sealed development payload",
        )
        f.seek(0)
        data = Loader(f).load()
        require(not f.read(1), "trailing data")
        return data


def price(x):
    return float(x) if x is not None and math.isfinite(x) and x > 0 else 0.0


def collect(market, days):
    pin, sha, size, count = PINS[market]
    stem = f"step4b_{market}_signals_bundle"
    meta = read(BASE / (stem + "_manifest.json"), pin)
    p = BASE / (stem + ".pkl")
    require(
        meta["stage"] == "step4-b-signals-bundle-" + market
        and meta["git_revision"] == PRODUCER
        and meta["files"][p.name]["sha256"] == sha
        and meta["files"][p.name]["bytes"] == size,
        "signed producer",
    )
    signals = decode(p, sha, size)["w4_sigs"]
    require(len(signals) == count, "signal count")
    for s in signals:
        require("2024-07-01" <= s.date <= "2025-09-30", "source calendar")
        if s.date not in DAYS or s.pool_slice != "CSI2000":
            continue
        sp = s.w4_sizing_spec
        days[s.date].append(
            Idea(
                market.upper(),
                str(s.code),
                s.side,
                int(s.decision_at_ns),
                int(s.info_available_at_ns),
                float(sp.ref_price),
                float(s.suggested_order_rmb),
                float(sp.limit_up_px),
                price(s.order_limit_px),
                price(sp.ask1 if s.side == "buy" else sp.bid1),
                int(s.exit_at_ns),
            )
        )
