"""Date-bounded, independently authenticated weight vintages on wenjie."""

import json
import lzma
import re
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha1, sha256
from pathlib import Path

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.capacity import day_source as ds
from research.t0_index_alpha.capacity import projection

from ..reconcile import require

REPORT = Path("/home/wenjie/src/sirui-quant-research/reports/2026-11")
BASE = REPORT / "2026-11-12-baseline-base-position-events"
ZERO = REPORT / "2026-11-13-csi2000-membership-weight-audit"
SEED = "2024-06-28"
RANGES = {
    "2024-08": [
        "2024-08-06",
        "2024-09-03",
        21,
        "994f839e10e375b681d84f812ffe9ff675d2b85aba77c72d7eb61991b39924ef",
        "4484264ad543a6c6a77931c19e696497dd9d043da6210d89bfe1d0cf9b6554fd",
    ],
    "2024-12": [
        "2024-12-13",
        "2025-01-03",
        15,
        "0913fa1ef61e83fdad4c30ea9a966cefbe9859819d91b1cb36858cf0e74f9e97",
        "5785d8383e3c00b57b62eadae4043e22daec816d539a75bf30cd7fcd106dc8f7",
    ],
    "2025-04-05": [
        "2025-04-11",
        "2025-06-03",
        34,
        "6972c88074629a0804310bb6c9b1c961f861c5ca5ed8b03f2fc4eb7978fcd91b",
        "4572bb85a8abf66416cd661a9cefd60573cede723092ec2434ac6e6227ca1355",
    ],
    "2025-06": [
        "2025-06-13",
        "2025-07-03",
        15,
        "a1a6ef4313cdab009aa20539d9b62ad558f0484e43a0dd98ef1f65679efca6c7",
        "a4e9946ac164412c21fa3c0f6095b850ef952745bd5f12d2dc4b891b35f1f49c",
    ],
    "2025-08": [
        "2025-08-08",
        "2025-09-03",
        19,
        "ef6a48a8096bd2a04ffcaf133a1e16c1536c45d5e10eda1fae17034de63b853f",
        "01f779fe7540ae1d10dba5839a471a16e985200ff2cb5d6dd48c7d6a98ebd5e9",
    ],
}
COUNTS = {
    "2024-08-07": 2000,
    "2024-08-12": 2000,
    "2024-08-26": 2000,
    "2024-09-11": 2000,
    "2024-09-18": 2000,
    "2024-12-16": 1993,
    "2025-03-17": 1993,
    "2025-04-14": 1993,
    "2025-05-12": 1993,
    "2025-06-16": 1980,
    "2025-08-11": 1979,
    "2025-09-15": 1979,
}
SDK = {
    "2024-09-24": "bdd15c7a2574ca0dd5f6818715981187f14912e4b5fc3e3c04eb83544bf3dc07",
    "2024-09-25": "148dbf19abccd09048b3587120db47d2808429e3f446cf60478a3664ff843c48",
    "2024-09-26": "da6b5a93be6f2830d165cad56a9f054f34399187406a219cbc5a2b8b265ebc4d",
    "2024-09-27": "1b17d2f966b17b0368e6be46e11c2683c1d31a695d53f6e1bee26953af4e5585",
    "2025-06-12": "1b59fcf35d3b12645225d4fec7fea858cc70e76d07d770a2f453635270cd35be",
    "2025-06-13": "113bedb7af5039f85f0e39b8e0245c21bd9f429e627e9b8172d0df4e36599835",
    "2025-06-16": "c6c1f96179066c7cf3eecc347e0c9f2c6343c98339d4295ceb36c1bf7312ee36",
    "2025-06-17": "5fabcbaa843908fdd958bc445420abe4199dd299ad151bdd0e88a05f5f476899",
}
PRIOR = {str(d): d for d in projection.PREV.values()}
CALENDAR = "129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94"


def raw(p):
    require(
        p.is_file() and p.resolve() == p and p.stat().st_size < 2**21,
        "signed file path",
    )
    return p.read_bytes()


def metadata(p, pin, commit):
    b = raw(p)
    require(
        sha256(b.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")).hexdigest() == pin,
        "weight manifest",
    )
    doc = json.loads(b, object_pairs_hook=ds._unique)
    require(
        doc.get("commit", doc.get("code_sha")) == commit
        and doc.get("exit", doc.get("exit_code")) == 0,
        "weight producer",
    )
    return [v for v in doc["records"] if v.get("status") == "completed"]


def unpack(p, record, n, pins, api):
    require(
        (
            record["file"],
            record["api"],
            record["rows"],
            record["compressed_sha256"],
            record["payload_sha256"],
        )
        == (p.name, api, n, *pins),
        "weight record",
    )
    blob = raw(p)
    require(sha256(blob).hexdigest() == pins[0], "compressed weights")
    b = lzma.decompress(blob)
    require(sha256(b).hexdigest() == pins[1], "weight payload")
    return json.loads(b, object_pairs_hook=ds._unique, parse_float=Decimal)


def table(key, rows, n):
    day = PRIOR[key]
    space = ds._space(day, [r["order_book_id"] for r in rows])
    values = {}
    for r in rows:
        symbol = r["order_book_id"]
        require(re.fullmatch(r"[0-9]{6}\.(?:XSHG|XSHE|BJSE)", symbol), "symbol")
        code, market = symbol.split(".")
        stock = (market, code)
        if market != "BJSE":
            stock = cap._exchange_stock(stock, day, space)
        require(stock not in values, "duplicate")
        x = r["weight"]
        if x is not None:
            x = Decimal(str(x))
            require(x.is_finite() and 0 <= x <= 1, "weight")
        values[stock] = x
    require(len(values) == n, "row count")
    return values


def sdk_root(day):
    key = day.isoformat()
    require(key in SDK and key in (*ds.SEPTEMBER, *ds.JUNE), "SDK calendar")
    wave = 8 if key in ds.SEPTEMBER else 7
    return Path(f"/tmp/wenjie-t0ia-capacity-w{wave}/cache")


def archive():
    require(
        projection.CALENDAR == CALENDAR and set(COUNTS) == set(ds._EVENT_BLOBS),
        "calendar or dictionary pins",
    )
    result = {k: {} for k in ("range", "dictionary", "seed", "sdk")}
    missing = []
    records = metadata(
        ZERO / "probe-r01.json",
        "6781fa3e2d021e407c469796edad505faa54f8a5f2114a272e19023725589ca0",
        "4e57a4b1c50ea3bf301bca5e39a1b068e76391b8",
    )
    for tag, (lo, hi, n, xz, payload) in RANGES.items():
        days = [d for d in PRIOR if lo <= d <= hi]
        require(
            SEED < lo <= hi <= "2025-09-30"
            and len(days) == n
            and days[0] == lo
            and days[-1] == hi
            and not set(days) & result["range"].keys(),
            "interval",
        )
        name = "zero-" + tag
        (record,) = [r for r in records if r.get("check") == name]
        p = ZERO / f"rq-{name}.json.xz"
        if not p.exists():
            missing.append(name)
            continue
        grouped = defaultdict(list)
        for row in unpack(p, record, n * 2000, (xz, payload), "index_weights_ex")[
            "data"
        ]:
            key = row["date"][:10]
            require(key in days, "interval mixed date")
            grouped[key].append(row)
        for key in days:
            result["range"][key] = table(key, grouped[key], 2000)
    for key, n in COUNTS.items():
        require(key in PRIOR, "dictionary day")
        p = BASE / f"rq-event-weights-{key}.json.xz"
        if not p.exists():
            missing.append("dictionary/" + key)
            continue
        blob = raw(p)
        require(
            sha1(
                f"blob {len(blob)}\0".encode() + blob, usedforsecurity=False
            ).hexdigest()
            == ds._EVENT_BLOBS[key],
            "dictionary object",
        )
        tab = json.loads(
            lzma.decompress(blob), object_pairs_hook=ds._unique, parse_float=Decimal
        )
        result["dictionary"][key] = table(
            key, [{"order_book_id": k, "weight": v} for k, v in tab.items()], n
        )
    records = metadata(
        BASE / "rq-initialization-probe.json",
        "0a4fb832fa197a00ae657f432157c2baa5e2a0aa9b3940c4e70734bcddebee2a",
        "2f610f91a5f844d196ed6ad7fd7896c367367843",
    )
    (record,) = [r for r in records if r.get("date") == SEED]
    p = BASE / f"rq-initialization-{SEED}.json.xz"
    if p.exists():
        tab = unpack(
            p,
            record,
            2000,
            (
                "dbcae62ba077f7c4ad40020129137329fc5c7944884e0d69a9b0718fa21fef9c",
                "92cc28acb0d876a618f2f3aaee96c7ee47d351f19b7299d2eede246ceec4bcda",
            ),
            "index_weights",
        )
        result["seed"][SEED] = table(
            SEED, [{"order_book_id": k, "weight": v} for k, v in tab.items()], 2000
        )
        require(
            sum(result["seed"][SEED].values()) == Decimal("0.99991999999999999141"),
            "seed",
        )
    else:
        missing.append("seed")
    for key, pin in SDK.items():
        day = PRIOR[key]
        root = sdk_root(day)
        path = root / ds.INDEX / key / f"weights.{pin}.json"
        if not path.exists():
            missing.append("sdk/" + key)
            continue
        require(sha256(raw(path)).hexdigest() == pin, "SDK seal")
        doc = ds.read_day(root, day, "weights", archive=False)
        require(doc["sha256"] == pin and doc["weight_unit"] == "fraction", "SDK source")
        result["sdk"][key] = table(key, doc["data"], 2000)
    coverage = {}
    for name, tabs in result.items():
        counts = Counter()
        for t in tabs.values():
            for (m, _), v in t.items():
                counts[
                    "other"
                    if m == "BJSE"
                    else "null"
                    if v is None
                    else "zero"
                    if not v
                    else "positive"
                ] += 1
        coverage[name] = {"days": len(tabs), "rows": counts}
    union = set().union(*result.values())
    return result, {
        "missing": missing,
        "sources": coverage,
        "unique_prior": len(union),
        "unknown_days": len(PRIOR) - len(union),
    }
