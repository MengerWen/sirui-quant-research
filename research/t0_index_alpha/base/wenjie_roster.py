"""Fixed four-day, L1-only prior-session roster for wenjie."""

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from algobench.anchors import l1_io

from . import reference as ref
from .gate import publish
from .ledger import require, sha

ROOT = Path("/tmp/wenjie-t0ia-base-w7")
LAST_START = datetime(2026, 12, 26, 11, 37, tzinfo=UTC)
# Signed aggregate counts only. The order is sh_main, star, sz_main, growth.
BASELINE_SHA = "cdfa5d09e8409ae988341d56b3488c84b9105517ca38a73d0149236d95942dfb"
BOARDS = ("sh_main", "star", "sz_main", "growth")
BASELINE = {
    "2024-09-25": ("2024-09-24", (1691, 574, 1482, 1352)),
    "2024-09-26": ("2024-09-25", (1691, 574, 1482, 1352)),
    "2024-09-27": ("2024-09-26", (1691, 575, 1482, 1353)),
    "2024-09-30": ("2024-09-27", (1691, 575, 1481, 1353)),
}


def authorize(user, cwd, cgroup, now):
    require(
        user == "wenjie"
        and cwd == ROOT / "repo"
        and "guard-" in cgroup
        and now < LAST_START,
        "guard or lease",
    )


def isolated(root):
    require(
        ref.PRIOR == {k: v[0] for k, v in BASELINE.items()}
        and tuple(BASELINE) == ref.DAYS,
        "date contract",
    )
    cache = root / "anchors/raw/reference"
    paths = [root / "receipt.json", root / "roster.json", cache / "batch.json"]
    for day, prior in ref.PRIOR.items():
        paths.extend((root / "universe" / (day + ".json"), cache / (prior + ".json")))
    for path in paths:
        require(
            path.resolve() == path.absolute() and not path.is_symlink(),
            "partition path",
        )


def summarize(root, revision, pin):
    lists = ref.frozen(root, revision, pin)
    batch = ref.read(root / "roster.json")
    cache = root / "anchors/raw/reference"
    identity = ref.read(cache / "batch.json")
    require(
        identity
        == {
            "provider": "DorisL1",
            "fetched_at": batch["fetched_at"],
            "revision": revision,
        }
        and batch["preopen_verified"] is False
        and batch["provider"] == "DorisL1",
        "batch identity",
    )
    days = {}
    for day, codes in lists.items():
        prior, counts = BASELINE[day]
        source = cache / (prior + ".json")
        raw = ref.read(source)
        entry = batch["days"][day]
        require(
            all(raw[k] == v for k, v in identity.items())
            and entry["prior_date"] == prior
            and entry["path"] == str(root / "universe" / (day + ".json"))
            and entry["total"] == len(codes)
            and codes == sorted(set(codes)),
            "day identity",
        )
        days[day] = {
            **{
                k: entry[k]
                for k in (
                    "path",
                    "sha256",
                    "source_sha256",
                    "prior_date",
                    "total",
                    "boards",
                    "queries",
                    "bytes_read",
                )
            },
            "source_path": str(source),
            "codes_sha256": sha(
                json.dumps(codes, separators=(",", ":"), ensure_ascii=False).encode(
                    "utf-8"
                )
            ),
            "delta_vs_w6": {
                k: entry["boards"][k] - n for k, n in zip(BOARDS, counts, strict=True)
            },
        }
    return {
        **identity,
        "scope": ref.SCOPE,
        "preopen_verified": False,
        "trading_eligible": False,
        "roster_sha256": pin,
        "base_w6_verified_sha256": BASELINE_SHA,
        "days": days,
    }


def run(root, revision, reader, expected=None):
    isolated(root)
    receipt = root / "receipt.json"
    if expected is not None or receipt.exists():
        actual = ref.digest(receipt)
        require(expected is None or actual == expected, "receipt pin")
        prior = ref.read(receipt)
        require(
            prior == summarize(root, revision, prior["roster_sha256"]),
            "receipt mismatch",
        )
        return actual
    pin = ref.freeze(root, revision, reader)
    publish(receipt, summarize(root, revision, pin))
    return ref.digest(receipt)


def main(mode, expected):
    import pwd

    authorize(
        pwd.getpwuid(os.getuid()).pw_name,
        Path.cwd(),
        Path("/proc/self/cgroup").read_text(),
        datetime.now(UTC),
    )
    require(
        (mode == "build" and not expected)
        or (mode == "verify" and re.fullmatch("[a-f0-9]{64}", expected)),
        "mode or pin",
    )
    require(
        l1_io.default_database() == "l1"
        and Path(l1_io.__file__).resolve()
        == Path.cwd() / "因子/algobench/src/algobench/anchors/l1_io.py"
        and shutil.disk_usage(ROOT).free >= 8 << 30,
        "L1 gateway or capacity",
    )
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    root = ROOT / ("reference-" + revision[:12])
    digest = run(
        root,
        revision,
        l1_io.read_l1_day_page if mode == "build" else None,
        expected or None,
    )
    print(json.dumps({"mode": mode, "revision": revision, "receipt_sha256": digest}))


if __name__ == "__main__":
    main(*sys.argv[1:])
