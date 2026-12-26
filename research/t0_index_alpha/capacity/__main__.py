"""本机合成验收，输出组合级回执。"""

import argparse
import json
import os
from dataclasses import replace
from datetime import date
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import SECOND, Account, Book, Intent, Release, compare, measure_depth


def synthetic():
    day = date(2025, 9, 30)
    t = 34500 * SECOND
    at = day, t
    prior = date(2025, 9, 29), t
    a, b, c, d = (
        ("XSHG", "600001"),
        ("XSHE", "000001"),
        ("XSHG", "688001"),
        ("XSHE", "300001"),
    )
    source = sha256(b"synthetic-intents").hexdigest()
    order = Intent(
        at,
        a,
        "1",
        "D",
        "buy",
        1,
        200,
        1000,
        1100,
        t - 1,
        t,
        "f1",
        date(2025, 8, 29),
        date(2025, 9, 1),
        source,
        True,
    )
    orders = [
        order,
        replace(order, event_id="2", sequence=2, shares=4800),
        replace(order, stock=b, sequence=3, shares=5000, side="sell"),
        replace(order, stock=c, sequence=4, shares=5000, upper_fen=1200),
    ]
    marks = {s: (1000, t) for s in (a, b, c, d)}
    releases = []
    accounts = []
    for index, s, q, w in (
        ("CSI2000", a, 320, 33_000),
        ("CSI1000", b, 5000, 515_000),
        ("CSI500", c, 201, 21_000),
    ):
        weights = ((s, w), (d, 10**9 - w))
        digest = sha256(json.dumps(weights).encode()).hexdigest()
        releases.append(Release(index, prior, prior, at, day, digest, (s, d), weights))
        held = {s: q, d: 9_700_000 - q}
        # 3% 非股票资产中仅剩 3003 元可自由支配。
        accounts.append(Account(index, at, 10_000_000_000, 300_300, held, held))
    frozen = compare(at, orders, accounts, releases, marks, buy_ppm=1000, sell_ppm=1000)
    book = Book(
        day,
        a,
        "buy",
        t + 1,
        t + 3 * SECOND,
        ((998, 100), (1000, 135), (1001, 200)),
        False,
    )
    books = [
        book,
        replace(book, stock=b, side="sell", levels=((1001, 2500),)),
        replace(book, stock=c, levels=((1000, 201),)),
    ]
    results = measure_depth(frozen, books)
    summary = {}
    for index, r in results.items():
        total = r["totals_fen"]
        if (
            sum(r["loss_fen"].values()) + total["depth"] != total["demand"]
            or r["free_left_fen"] + r["cash_used_fen"] != 300_300
        ):
            raise ArithmeticError("金额未守恒")
        summary[index] = {
            k: r[k]
            for k in (
                "totals_fen",
                "loss_fen",
                "cash_used_fen",
                "free_left_fen",
                "sweep_fen",
                "tracking",
            )
        }
        for field in ("sweep_cash_fen", "sweep_buyback_fen", "sweep_fee_fen"):
            summary[index][field] = sum(row[field] for row in r["rows"])
    files = ("__init__.py", "__main__.py")
    hashes = {
        f: sha256(
            Path(__file__).with_name(f).read_text(encoding="utf8").encode()
        ).hexdigest()
        for f in files
    }
    return {
        "schema": "capacity-v1",
        "scope": "synthetic",
        "source_sha256": hashes,
        "date": day.isoformat(),
        "decision_ns": t,
        "intents": len(orders),
        "nav_fen": accounts[0].nav_fen,
        "buy_ppm": 1000,
        "sell_ppm": 1000,
        "accounts": summary,
    }


def publish(directory: Path) -> Path:
    """按独立单写者目录原子提交，重入时整批复算并比对。"""
    data = (
        json.dumps(synthetic(), sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "capacity.json"
    if not path.exists():
        with NamedTemporaryFile(dir=directory, delete=False, suffix=".part") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, path)
    if path.read_bytes() != data:
        raise ValueError("回执身份或内容不一致")
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    result = publish(parser.parse_args().output)
    print(
        json.dumps(
            {"path": str(result), "sha256": sha256(result.read_bytes()).hexdigest()}
        )
    )
